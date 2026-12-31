"""Views for local audio files"""

from rest_framework import serializers, viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.exceptions import PermissionDenied
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.db.models import Count, F, Prefetch, Q, Sum, Value
from django.db.models.functions import Coalesce, Greatest

from audio.models_local import (
    InvalidItemOrder,
    LocalAudio,
    LocalAudioPlaylist,
    LocalAudioPlaylistItem,
    remove_local_files_after_commit,
)
from audio.serializers_local import (
    BYTES_PER_MB,
    items_in_order,
    owned_upload_ids,
    owned_items,
    LocalAudioSerializer,
    LocalAudioUploadSerializer,
    LocalAudioPlaylistSerializer,
    LocalAudioPlaylistItemSerializer,
)
from audio.views import toggle_favorite_response
from common.pagination import PAGE_SIZE, paginated_response
from common.permissions import IsOwnerOrAdmin

BYTES_PER_GB = 1024 ** 3
QUOTA_EXCEEDED_MESSAGE = 'Storage quota of {quota_gb} GB would be exceeded'
# (upload field, column holding its size in bytes)
TRACK_COVER_FIELDS = ('cover_art', 'cover_art_size')
PLAYLIST_COVER_FIELDS = ('cover_image', 'cover_image_size')
ITEM_ORDER_REQUIRED_MESSAGE = 'item_order is required (array of item IDs)'
ITEM_ORDER_INCOMPLETE_MESSAGE = 'item_order must list every item in this playlist exactly once'


def _upload_bytes(upload):
    return upload.size if upload else 0


def _cover_on_record(instance, cover_fields):
    """`(path, size)` of the cover stored now, or `(None, 0)`.

    Read again, so a concurrent replacement is never judged from a stale copy.
    """
    if instance is None:
        return None, 0
    cover_field, cover_size_field = cover_fields
    instance.refresh_from_db(fields=cover_fields)
    cover = getattr(instance, cover_field)
    return (cover.path if cover else None), getattr(instance, cover_size_field)


def _remove_replaced_cover(replaced_path, instance, cover_field):
    if replaced_path is None:
        return
    current_cover = getattr(instance, cover_field)
    # An upload can be given the name of a cover whose file had gone missing: that file is the new cover.
    if current_cover and current_cover.path == replaced_path:
        return
    remove_local_files_after_commit([replaced_path])


def _adjust_usage_counter(owner_pk, changed_bytes):
    # Let the database do the arithmetic: a concurrent upload cannot clobber the counter, and
    # no other field on the account row is rewritten. Greatest(..., 0) keeps an already
    # under-counted total from going negative.
    get_user_model().objects.filter(pk=owner_pk).update(
        storage_used_gb=Greatest(F('storage_used_gb') + changed_bytes / BYTES_PER_GB, Value(0.0))
    )


@transaction.atomic
def _delete_within_quota(instance, *size_fields):
    # Match the cover replacement lock order before reading paths or sizes.
    owner_pk = instance.owner_id
    get_object_or_404(get_user_model().objects.select_for_update(), pk=owner_pk)
    current = get_object_or_404(
        type(instance).objects.select_for_update(), pk=instance.pk, owner_id=owner_pk,
    )
    released_bytes = sum(getattr(current, field) for field in size_fields)
    current.delete()
    _adjust_usage_counter(owner_pk, -released_bytes)


def _save_within_quota(serializer, owner_pk, cover_fields, audio_bytes=0, **fields):
    """Save through the serializer only if the bytes it adds fit the owner's quota.

    New audio and a new cover count in full; a cover that replaces another counts for the
    difference, and the replaced file is removed once the change has committed. Nothing is
    written for a refused upload.
    """
    cover_field, cover_size_field = cover_fields
    uploads = serializer.validated_data
    cover_changes = cover_field in uploads
    if not cover_changes and not audio_bytes:
        return serializer.save(**fields)

    cover_bytes = _upload_bytes(uploads.get(cover_field))
    if cover_changes:
        fields[cover_size_field] = cover_bytes

    with transaction.atomic():
        # Re-read the row under a lock so two concurrent uploads cannot both observe the same
        # usage and both pass the check. select_for_update is a no-op on SQLite (no
        # SELECT ... FOR UPDATE), which serializes writers anyway.
        account = get_user_model().objects.select_for_update().get(pk=owner_pk)
        replaced_path, replaced_bytes = None, 0
        if cover_changes:
            replaced_path, replaced_bytes = _cover_on_record(serializer.instance, cover_fields)
        added_bytes = audio_bytes + cover_bytes - replaced_bytes
        would_exceed = added_bytes > 0 and account.storage_used_bytes() + added_bytes > account.storage_quota_bytes
        if would_exceed and not account.has_unlimited_storage:
            raise PermissionDenied(QUOTA_EXCEEDED_MESSAGE.format(quota_gb=account.storage_quota_gb))

        instance = serializer.save(**fields)
        _adjust_usage_counter(owner_pk, added_bytes)
        _remove_replaced_cover(replaced_path, instance, cover_field)
    return instance


class LocalAudioViewSet(viewsets.ModelViewSet):
    """ViewSet for managing local audio files"""
    permission_classes = [IsAuthenticated, IsOwnerOrAdmin]
    parser_classes = [MultiPartParser, FormParser]
    
    def get_serializer_class(self):
        if self.action == 'create':
            return LocalAudioUploadSerializer
        return LocalAudioSerializer
    
    def get_queryset(self):
        """Filter by user"""
        queryset = LocalAudio.objects.all()
        
        # Regular users see only their files
        if not (self.request.user.is_admin or self.request.user.is_superuser):
            queryset = queryset.filter(owner=self.request.user)
        
        # Search filter
        search = self.request.query_params.get('search')
        if search:
            queryset = queryset.filter(
                Q(title__icontains=search) |
                Q(artist__icontains=search) |
                Q(album__icontains=search) |
                Q(genre__icontains=search)
            )
        
        # Filter by artist
        artist = self.request.query_params.get('artist')
        if artist:
            queryset = queryset.filter(artist__icontains=artist)
        
        # Filter by album
        album = self.request.query_params.get('album')
        if album:
            queryset = queryset.filter(album__icontains=album)
        
        # Filter by genre
        genre = self.request.query_params.get('genre')
        if genre:
            queryset = queryset.filter(genre__icontains=genre)
        
        # Filter by favorites
        favorites = self.request.query_params.get('favorites')
        if favorites == 'true':
            queryset = queryset.filter(is_favorite=True)
        
        # Filter by tags
        tags = self.request.query_params.get('tags')
        if tags:
            tag_list = tags.split(',')
            for tag in tag_list:
                queryset = queryset.filter(tags__contains=[tag.strip()])
        
        return queryset.order_by('-uploaded_date')
    
    def perform_create(self, serializer):
        """Set owner on creation, enforcing the storage quota atomically."""
        user = self.request.user
        audio_bytes = serializer.validated_data['file'].size
        _save_within_quota(serializer, user.pk, TRACK_COVER_FIELDS, audio_bytes=audio_bytes, owner=user)

    def perform_update(self, serializer):
        """A replaced cover counts against the owner's quota like any other upload."""
        try:
            _save_within_quota(serializer, serializer.instance.owner_id, TRACK_COVER_FIELDS)
        except LocalAudio.DoesNotExist as exc:
            # The cover quota check also reloads the track before saving it.
            raise Http404 from exc

    def perform_destroy(self, instance):
        """Release the owner's quota when a local file is removed."""
        _delete_within_quota(instance, 'file_size', 'cover_art_size')
    
    @action(detail=True, methods=['post'])
    def play(self, request, pk=None):
        """Increment play count"""
        audio = self.get_object()
        now = timezone.now()
        updated = LocalAudio.objects.filter(pk=audio.pk, owner_id=audio.owner_id).update(
            play_count=F('play_count') + 1,
            last_played=Greatest(Coalesce('last_played', now), now),
        )
        if not updated:
            raise Http404
        return Response({'message': 'Play count updated'})
    
    @action(detail=True, methods=['post'])
    def toggle_favorite(self, request, pk=None):
        """Toggle favorite status"""
        return toggle_favorite_response(self.get_object())
    
    @action(detail=False, methods=['get'])
    def artists(self, request):
        """Get list of artists"""
        queryset = self.get_queryset()
        artists = queryset.values_list('artist', flat=True).distinct().order_by('artist')
        artists = [a for a in artists if a]  # Remove empty strings
        
        return Response(artists)
    
    @action(detail=False, methods=['get'])
    def albums(self, request):
        """Get list of albums"""
        queryset = self.get_queryset()
        albums = queryset.values('album', 'artist').distinct().order_by('album')
        albums = [a for a in albums if a['album']]  # Remove empty albums
        
        return Response(albums)
    
    @action(detail=False, methods=['get'])
    def genres(self, request):
        """Get list of genres"""
        queryset = self.get_queryset()
        genres = queryset.values_list('genre', flat=True).distinct().order_by('genre')
        genres = [g for g in genres if g]  # Remove empty strings
        
        return Response(genres)
    
    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Get statistics"""
        queryset = self.get_queryset()
        totals = queryset.aggregate(duration=Sum('duration'), size=Sum('file_size'))

        stats = {
            'total_files': queryset.count(),
            'total_artists': queryset.values('artist').distinct().count(),
            'total_albums': queryset.values('album').distinct().count(),
            'total_duration': totals['duration'] or 0,
            'total_size_mb': (totals['size'] or 0) / BYTES_PER_MB,
            'favorites': queryset.filter(is_favorite=True).count(),
        }
        
        return Response(stats)


# The actions whose response is the playlist itself, with its first page of items.
ACTIONS_RETURNING_PLAYLISTS = ('list', 'retrieve', 'update', 'partial_update')


class LocalAudioPlaylistViewSet(viewsets.ModelViewSet):
    """ViewSet for managing local audio playlists"""
    permission_classes = [IsAuthenticated, IsOwnerOrAdmin]
    serializer_class = LocalAudioPlaylistSerializer
    
    def get_queryset(self):
        """Filter by user"""
        queryset = LocalAudioPlaylist.objects.order_by('-created_date')

        admin = self.request.user.is_admin or self.request.user.is_superuser
        if not admin:
            queryset = queryset.filter(owner=self.request.user)

        if self.action not in ACTIONS_RETURNING_PLAYLISTS:
            return queryset

        # Each playlist comes with its first page of items and a count of them all; a long
        # playlist's other items are never loaded here.
        if admin:
            visible = Q(audio__owner_id=F('playlist__owner_id'))
            counted = Q(items__audio__owner_id=F('owner_id'))
        else:
            visible = owned_items(self.request.user.pk)
            counted = Q(items__audio_id__in=owned_upload_ids(self.request.user.pk))
        first_items = LocalAudioPlaylistItem.objects.filter(visible).prefetch_related('audio').order_by(
            'position', 'id',
        )[:PAGE_SIZE]
        return queryset.annotate(items_total=Count('items', filter=counted)).prefetch_related(
            Prefetch('items', queryset=first_items, to_attr='first_items')
        )
    
    def perform_create(self, serializer):
        """Set owner on creation; a cover image counts against the storage quota."""
        user = self.request.user
        _save_within_quota(serializer, user.pk, PLAYLIST_COVER_FIELDS, owner=user)

    def perform_update(self, serializer):
        """A replaced cover counts against the owner's quota like any other upload."""
        try:
            _save_within_quota(serializer, serializer.instance.owner_id, PLAYLIST_COVER_FIELDS)
        except LocalAudioPlaylist.DoesNotExist as exc:
            raise Http404 from exc

    def perform_destroy(self, instance):
        """Release the cover's share of the owner's quota with the playlist."""
        _delete_within_quota(instance, 'cover_image_size')
    
    @action(detail=True, methods=['get'])
    def items(self, request, pk=None):
        """The playlist's items, a page at a time"""
        playlist = self.get_object()

        def serialize_page(page, many):
            # Select visible membership IDs before joining the wider audio rows.
            items = LocalAudioPlaylistItem.objects.filter(pk__in=page.values('pk')).select_related(
                'audio',
            ).order_by('position', 'id')[:PAGE_SIZE]
            return LocalAudioPlaylistItemSerializer(items, many=many, context={'request': request})

        return paginated_response(request, items_in_order(playlist), serialize_page)

    @action(detail=True, methods=['post'])
    def add_item(self, request, pk=None):
        """Add audio to playlist"""
        playlist = self.get_object()
        audio_id = request.data.get('audio_id')
        
        if not audio_id:
            return Response(
                {'error': 'audio_id is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            audio = LocalAudio.objects.get(id=audio_id, owner_id=playlist.owner_id)
        except LocalAudio.DoesNotExist:
            return Response(
                {'error': 'Audio not found'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        item, created = playlist.append_item(audio)

        if not created:
            return Response(
                {'error': 'Audio already in playlist'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        serializer = LocalAudioPlaylistItemSerializer(item, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    
    @action(detail=True, methods=['post'])
    def remove_item(self, request, pk=None):
        """Remove audio from playlist"""
        playlist = self.get_object()
        audio_id = request.data.get('audio_id')
        
        if not audio_id:
            return Response(
                {'error': 'audio_id is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            item = LocalAudioPlaylistItem.objects.get(
                playlist=playlist,
                audio_id=audio_id, audio__owner_id=playlist.owner_id,
            )
            item.delete()
            return Response({'message': 'Item removed from playlist'})
        except LocalAudioPlaylistItem.DoesNotExist:
            return Response(
                {'error': 'Item not found in playlist'},
                status=status.HTTP_404_NOT_FOUND
            )
    
    @action(detail=True, methods=['post'])
    def reorder(self, request, pk=None):
        """Reorder playlist items"""
        playlist = self.get_object()
        item_ids_field = serializers.ListField(child=serializers.IntegerField(), allow_empty=False)
        try:
            item_order = item_ids_field.run_validation(request.data.get('item_order'))
        except serializers.ValidationError:
            return Response({'error': ITEM_ORDER_REQUIRED_MESSAGE}, status=status.HTTP_400_BAD_REQUEST)

        try:
            playlist.reorder_items(item_order)
        except InvalidItemOrder:
            return Response({'error': ITEM_ORDER_INCOMPLETE_MESSAGE}, status=status.HTTP_400_BAD_REQUEST)

        return Response({'message': 'Playlist reordered'})
