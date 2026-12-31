"""Views for artwork and metadata management"""
from functools import partial

from rest_framework import mixins, viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.generics import get_object_or_404
from django.db.models import Prefetch, Q

from audio.models import Audio
from channel.models import Channel
from audio.models_artwork import Artwork, MusicMetadata, ArtistInfo
from audio.artwork_images import InvalidArtworkImage, load_artwork_image
from common.permissions import WithinQuotaLimits
from common.rate_limiter import ArtworkJobRateThrottle
from audio.serializers_artwork import (
    ArtworkSerializer,
    MusicMetadataSerializer,
    ArtistInfoSerializer,
    AudioWithArtworkSerializer,
)
from audio.tasks_artwork import (
    fetch_metadata_for_audio,
    fetch_artwork_for_audio,
    fetch_artist_info,
    fetch_artist_artwork,
    request_artwork_download,
    embed_artwork_in_audio,
    update_id3_tags_from_metadata,
)

DOWNLOAD_PENDING_MESSAGE = 'Another artwork download is in progress. Please wait for it to finish.'

# For every action here that hands work to the shared workers.
queues_a_job = partial(action, detail=True, methods=['post'], throttle_classes=[ArtworkJobRateThrottle])


class FetchedRecordViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """For rows a background fetch makes, one per track or channel: read, edit, delete, never create"""


class ArtworkViewSet(viewsets.ModelViewSet):
    """ViewSet for managing artwork"""
    
    queryset = Artwork.objects.all()
    serializer_class = ArtworkSerializer
    permission_classes = [IsAuthenticated]
    
    def get_queryset(self):
        # Multi-tenant isolation: only artwork attached to the user's own audio or
        # channels. Artwork.audio / Artwork.channel are both nullable, so match either.
        queryset = super().get_queryset().filter(
            Q(audio__owner=self.request.user) | Q(channel__owner=self.request.user)
        )

        # Filter by audio
        audio_id = self.request.query_params.get('audio_id')
        if audio_id:
            queryset = queryset.filter(audio_id=audio_id)

        # Filter by channel
        channel_id = self.request.query_params.get('channel_id')
        if channel_id:
            queryset = queryset.filter(channel_id=channel_id)

        # Filter by type
        artwork_type = self.request.query_params.get('type')
        if artwork_type:
            queryset = queryset.filter(artwork_type=artwork_type)

        # Filter by source
        source = self.request.query_params.get('source')
        if source:
            queryset = queryset.filter(source=source)

        # NOTE: Artwork's timestamp field is `fetched_date` (there is no `created_at`);
        # ordering by a non-existent field raised FieldError and 500'd this endpoint.
        return queryset.order_by('-priority', '-fetched_date')
    
    @queues_a_job(permission_classes=[IsAuthenticated, WithinQuotaLimits])
    def download(self, request, pk=None):
        """Download artwork from URL"""
        artwork = self.get_object()
        if request_artwork_download(artwork.id, request.user.id) != artwork.id:
            return Response({'error': DOWNLOAD_PENDING_MESSAGE}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        return Response({
            'message': 'Artwork download queued',
            'artwork_id': artwork.id
        })
    
    @action(detail=True, methods=['post'])
    def set_primary(self, request, pk=None):
        """Set artwork as primary"""
        artwork = self.get_object()
        
        # Unset other primary artworks
        if artwork.audio:
            Artwork.objects.filter(
                audio=artwork.audio,
                artwork_type=artwork.artwork_type
            ).update(is_primary=False)
        elif artwork.channel:
            Artwork.objects.filter(
                channel=artwork.channel,
                artwork_type=artwork.artwork_type
            ).update(is_primary=False)
        
        artwork.is_primary = True
        artwork.save()
        
        return Response({
            'message': 'Artwork set as primary',
            'artwork_id': artwork.id
        })


class MusicMetadataViewSet(FetchedRecordViewSet):
    """ViewSet for managing music metadata"""
    
    queryset = MusicMetadata.objects.all()
    serializer_class = MusicMetadataSerializer
    permission_classes = [IsAuthenticated]
    
    def get_queryset(self):
        # Multi-tenant isolation: only metadata for the user's own audio.
        queryset = super().get_queryset().filter(audio__owner=self.request.user)

        # Filter by audio
        audio_id = self.request.query_params.get('audio_id')
        if audio_id:
            queryset = queryset.filter(audio_id=audio_id)

        return queryset
    
    @queues_a_job()
    def fetch_from_lastfm(self, request, pk=None):
        """Fetch metadata from Last.fm"""
        metadata = self.get_object()
        fetch_metadata_for_audio.delay(metadata.audio.id)
        return Response({
            'message': 'Metadata fetch queued',
            'audio_id': metadata.audio.id
        })
    
    @queues_a_job()
    def update_id3_tags(self, request, pk=None):
        """Update ID3 tags in audio file"""
        metadata = self.get_object()
        update_id3_tags_from_metadata.delay(metadata.audio.id)
        return Response({
            'message': 'ID3 tags update queued',
            'audio_id': metadata.audio.id
        })


class ArtistInfoViewSet(FetchedRecordViewSet):
    """ViewSet for managing artist information"""
    
    queryset = ArtistInfo.objects.all()
    serializer_class = ArtistInfoSerializer
    permission_classes = [IsAuthenticated]
    
    def get_queryset(self):
        # Multi-tenant isolation: only artist info for the user's own channels.
        queryset = super().get_queryset().filter(channel__owner=self.request.user)

        # Filter by channel
        channel_id = self.request.query_params.get('channel_id')
        if channel_id:
            queryset = queryset.filter(channel_id=channel_id)

        return queryset
    
    @queues_a_job()
    def fetch_from_lastfm(self, request, pk=None):
        """Fetch artist info from Last.fm"""
        artist_info = self.get_object()
        fetch_artist_info.delay(artist_info.channel.id)
        return Response({
            'message': 'Artist info fetch queued',
            'channel_id': artist_info.channel.id
        })


class AudioArtworkViewSet(viewsets.ViewSet):
    """ViewSet for audio artwork operations"""
    
    permission_classes = [IsAuthenticated]
    
    def retrieve(self, request, pk=None):
        """Get audio with all artwork"""
        audio = get_object_or_404(Audio, pk=pk, owner=request.user)
        
        artwork = Artwork.objects.filter(audio=audio).order_by('-priority')
        try:
            metadata = MusicMetadata.objects.get(audio=audio)
        except MusicMetadata.DoesNotExist:
            metadata = None
        
        data = {
            'audio_id': audio.id,
            'audio_title': audio.title,
            'artist': audio.artist or audio.channel_name,
            'artwork': ArtworkSerializer(artwork, many=True).data,
            'metadata': MusicMetadataSerializer(metadata).data if metadata else None,
        }
        
        return Response(data)
    
    @queues_a_job()
    def fetch_artwork(self, request, pk=None):
        """Fetch artwork for audio"""
        audio = get_object_or_404(Audio, pk=pk, owner=request.user)
        fetch_artwork_for_audio.delay(audio.id)
        return Response({
            'message': 'Artwork fetch queued',
            'audio_id': audio.id
        })
    
    @queues_a_job()
    def fetch_metadata(self, request, pk=None):
        """Fetch metadata for audio"""
        audio = get_object_or_404(Audio, pk=pk, owner=request.user)
        fetch_metadata_for_audio.delay(audio.id)
        return Response({
            'message': 'Metadata fetch queued',
            'audio_id': audio.id
        })
    
    @queues_a_job()
    def embed_artwork(self, request, pk=None):
        """Embed artwork in audio file"""
        audio = get_object_or_404(Audio, pk=pk, owner=request.user)
        artwork_id = request.data.get('artwork_id')
        
        if 'artwork_id' not in request.data:
            embed_artwork_in_audio.delay(audio.id)
            return Response({
                'message': 'Artwork embed queued',
                'audio_id': audio.id
            })
        
        artwork = get_object_or_404(Artwork.embeddable_in(audio), pk=artwork_id)
        try:
            load_artwork_image(artwork)
        except InvalidArtworkImage:
            return Response(
                {'error': 'Artwork has no usable image'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        embed_artwork_in_audio.delay(audio.id, artwork.id)
        return Response({
            'message': 'Artwork embed queued',
            'audio_id': audio.id
        })


class ChannelArtworkViewSet(viewsets.ViewSet):
    """ViewSet for channel artwork operations"""
    
    permission_classes = [IsAuthenticated]
    
    def retrieve(self, request, pk=None):
        """Get channel with all artwork"""
        # Scope to the requesting user's own channels (multi-tenant isolation).
        # Fixing the missing Channel import makes this endpoint reachable, so it must
        # not expose another tenant's channel by numeric pk (BOLA — see report Step 5).
        channel = get_object_or_404(Channel, pk=pk, owner=request.user)
        
        artwork = Artwork.objects.filter(channel=channel).order_by('-priority')
        try:
            artist_info = ArtistInfo.objects.get(channel=channel)
        except ArtistInfo.DoesNotExist:
            artist_info = None
        
        data = {
            'channel_id': channel.id,
            'channel_name': channel.channel_name,
            'artwork': ArtworkSerializer(artwork, many=True).data,
            'artist_info': ArtistInfoSerializer(artist_info).data if artist_info else None,
        }
        
        return Response(data)
    
    @queues_a_job()
    def fetch_artwork(self, request, pk=None):
        """Fetch artwork for channel"""
        channel = get_object_or_404(Channel, pk=pk, owner=request.user)
        fetch_artist_artwork.delay(channel.id)
        return Response({
            'message': 'Artist artwork fetch queued',
            'channel_id': channel.id
        })
    
    @queues_a_job()
    def fetch_info(self, request, pk=None):
        """Fetch artist info for channel"""
        channel = get_object_or_404(Channel, pk=pk, owner=request.user)
        fetch_artist_info.delay(channel.id)
        return Response({
            'message': 'Artist info fetch queued',
            'channel_id': channel.id
        })
