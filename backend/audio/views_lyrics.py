"""Views for lyrics management"""
import re
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import MethodNotAllowed
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import MultiPartParser, FormParser
from django.shortcuts import get_object_or_404
from django.db import transaction
from django.db.models import Count, Q
from common.media_files import available_media_path
from django.http import Http404, HttpResponse

from audio.models import Audio
from audio.models_lyrics import Lyrics, LyricsCache
from audio.serializers_lyrics import (
    LANGUAGE_MAX_LENGTH,
    LyricsSerializer,
    LyricsUpdateSerializer,
    LyricsSuggestionSerializer,
    LyricsTimingSerializer,
    LyricsFetchSerializer,
    LyricsCacheSerializer,
    LRCUploadSerializer,
    LyricsBatchSerializer,
    LyricsMissingFetchSerializer,
    LyricsCacheCleanupSerializer,
)
from audio.lrc import normalize_lrc_line_endings, offset_tag_line, parse_lrc, text_without_timing
from audio.lyrics_timing import InvalidLyricsTiming, LyricsChanged, save_lyrics_timing
from audio.lyrics_service import fetch_outcome, locked_lyrics, LyricsService, LRCLIBClient, clean_title_for_lyrics, LRC_TIMESTAMP_PATTERN
from audio.tasks_lyrics import (
    cleanup_lyrics_cache,
    fetch_lyrics_batch,
    fetch_lyrics_for_audio,
    fetch_missing_lyrics_for_owner,
    prepare_lyrics_batch,
)
from common.views import AdminOnly, ApiBaseView


def parse_lrc_content(lrc_content: str) -> tuple[str, str, str]:
    """
    Parse LRC file content and extract synced lyrics, plain lyrics, and metadata.
    
    Returns:
        tuple: (synced_lyrics, plain_lyrics, language)
    """
    lrc_content = normalize_lrc_line_endings(lrc_content)
    lines = lrc_content.strip().split('\n')
    synced_lines = []
    metadata = {}
    
    for line in lines:
        line = line.strip()
        if not line:
            continue
        
        # Check for metadata tags [key:value]
        meta_match = re.match(r'\[([a-z]{2,}):(.+)\]', line, re.IGNORECASE)
        if meta_match and not re.match(r'\[\d+:\d{2}', line):
            key = meta_match.group(1).lower()
            value = meta_match.group(2).strip()
            metadata[key] = value
            continue
        
        # Check for timestamp lines [mm:ss.xx]text
        timestamp_match = re.match(rf'({LRC_TIMESTAMP_PATTERN})(.*)$', line)
        if timestamp_match:
            synced_lines.append(line)
    
    # The offset tag is kept with the timed lines because it changes what their times mean.
    offset_line = offset_tag_line(lrc_content)
    synced_lyrics = '\n'.join([offset_line, *synced_lines] if offset_line else synced_lines)
    
    # Generate plain lyrics by stripping timestamps
    plain_lines = []
    for line in synced_lines:
        text = re.sub(LRC_TIMESTAMP_PATTERN, '', line).strip()
        if text:
            plain_lines.append(text)
    plain_lyrics = '\n'.join(plain_lines)
    
    # Extract language from metadata if available
    language = metadata.get('la', metadata.get('lang', metadata.get('language', '')))
    
    return synced_lyrics, plain_lyrics, language


@transaction.atomic
def _save_user_lyrics(audio, changes, source, filename=''):
    lyrics = locked_lyrics(audio.pk, audio.owner_id, create=True)
    if lyrics is None:
        raise Http404
    if 'synced_lyrics' in changes:
        lyrics.original_synced_lyrics = ''
    for field, value in changes.items():
        setattr(lyrics, field, value)
    lyrics.source = source
    lyrics.uploaded_filename = filename
    lyrics.fetch_attempted = True
    lyrics.last_error = ''
    lyrics.save()
    return lyrics


class LyricsUploadView(ApiBaseView):
    """View for uploading LRC files"""
    
    parser_classes = [MultiPartParser, FormParser]
    
    def post(self, request, youtube_id):
        """Upload an LRC file for a track"""
        # Filter by owner to ensure user can only upload to their own tracks
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        # Validate uploaded file
        serializer = LRCUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        lrc_file = serializer.validated_data['lrc_file']
        
        content = lrc_file.read().decode('utf-8')
        synced, plain, language = parse_lrc_content(content)
        try:
            events = parse_lrc(synced)
        except ValueError:
            events = []
        if not events or '\x00' in content or len(language) > LANGUAGE_MAX_LENGTH:
            return Response({'lrc_file': ['Invalid timed text or language.']}, status=status.HTTP_400_BAD_REQUEST)

        lyrics = _save_user_lyrics(audio, {
            'synced_lyrics': synced, 'plain_lyrics': plain, 'language': language, 'is_instrumental': False,
        }, 'upload', lrc_file.name[:255])
        return Response(LyricsSerializer(lyrics).data)


class LyricsDownloadView(ApiBaseView):
    """Separate view for downloading lyrics as files"""
    
    def get(self, request, youtube_id):
        """Download lyrics as .lrc or .txt file"""
        import re
        
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        try:
            lyrics = Lyrics.objects.get(audio=audio)
        except Lyrics.DoesNotExist:
            return Response(
                {'error': 'No lyrics found for this track'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        # Get format from query params - use 'type' instead of 'format' to avoid DRF content negotiation conflict
        format_type = request.query_params.get('type', 'auto') if hasattr(request, 'query_params') else request.GET.get('type', 'auto')
        
        # Clean filename
        safe_title = re.sub(r'[^\w\s\-]', '', audio.title)[:100].strip()
        safe_artist = re.sub(r'[^\w\s\-]', '', audio.channel_name)[:50].strip()
        base_filename = f"{safe_artist} - {safe_title}" if safe_artist else safe_title
        
        if format_type == 'lrc' or (format_type == 'auto' and lyrics.synced_lyrics):
            # Download as LRC
            if not lyrics.synced_lyrics:
                return Response(
                    {'error': 'No synced lyrics available for LRC format'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            # Add metadata header to LRC
            lrc_content = f"[ti:{audio.title}]\n"
            lrc_content += f"[ar:{audio.channel_name}]\n"
            if lyrics.language:
                lrc_content += f"[la:{lyrics.language}]\n"
            lrc_content += f"[by:SoundWave]\n"
            lrc_content += f"\n{lyrics.synced_lyrics}"
            
            response = HttpResponse(lrc_content, content_type='text/plain; charset=utf-8')
            response['Content-Disposition'] = f'attachment; filename="{base_filename}.lrc"'
            return response
        else:
            # Download as TXT
            if not lyrics.plain_lyrics and not lyrics.synced_lyrics:
                return Response(
                    {'error': 'No lyrics available'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            # Use plain lyrics or strip timestamps from synced
            if lyrics.plain_lyrics:
                txt_content = lyrics.plain_lyrics
            else:
                # Strip timestamps from synced lyrics
                txt_content = text_without_timing(lyrics.synced_lyrics)
                txt_content = '\n'.join(line.strip() for line in txt_content.split('\n') if line.strip())
            
            # Add header
            header = f"{audio.title}\n{audio.channel_name}\n{'=' * 40}\n\n"
            txt_content = header + txt_content
            
            response = HttpResponse(txt_content, content_type='text/plain; charset=utf-8')
            response['Content-Disposition'] = f'attachment; filename="{base_filename}.txt"'
            return response


class LyricsViewSet(viewsets.ModelViewSet):
    """ViewSet for managing lyrics"""
    
    permission_classes = [IsAuthenticated]
    serializer_class = LyricsSerializer
    lookup_field = 'audio__youtube_id'
    lookup_url_kwarg = 'youtube_id'
    
    def get_queryset(self):
        """Get lyrics queryset — scoped to the requesting user (multi-tenant isolation).

        Backs DRF's default actions (e.g. list). The custom handlers below use their
        own owner-scoped Audio lookups; scoping here keeps every default/future action
        tenant-safe as well (report Step 4 recommendation).
        """
        return Lyrics.objects.filter(audio__owner=self.request.user).select_related('audio')
    
    def create(self, request, *args, **kwargs):
        """A lyrics row belongs to one track, so it is made through `<youtube_id>/lyrics/`."""
        raise MethodNotAllowed(request.method)
    
    def retrieve(self, request, youtube_id=None):
        """Get lyrics for a specific audio track"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        # Get or create lyrics entry
        lyrics, created = Lyrics.objects.get_or_create(audio=audio)
        
        # If no lyrics and not attempted, trigger fetch
        if not lyrics.fetch_attempted:
            # Trigger async fetch
            fetch_lyrics_for_audio.delay(audio.pk, audio.owner_id)
            
        serializer = self.get_serializer(lyrics)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def fetch(self, request, youtube_id=None):
        """Manually fetch lyrics for an audio track"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        # Validate request data
        fetch_serializer = LyricsFetchSerializer(data=request.data)
        fetch_serializer.is_valid(raise_exception=True)
        
        force = fetch_serializer.validated_data.get('force', False)
        
        # Fetch lyrics synchronously
        service = LyricsService()
        lyrics = service.fetch_and_store_lyrics(audio, force=force)
        if lyrics is None:
            return Response({'error': 'No lyrics found for this track'}, status=status.HTTP_404_NOT_FOUND)
        
        serializer = self.get_serializer(lyrics)
        return Response(serializer.data, headers={'X-Lyrics-Outcome': fetch_outcome(lyrics)})
    
    def update(self, request, *args, **kwargs):
        # DRF partial_update delegates here too. Keep both router spellings.
        return self.update_lyrics(request, youtube_id=kwargs['youtube_id'])

    @action(detail=True, methods=['put', 'patch'])
    def update_lyrics(self, request, youtube_id=None):
        """Manually update lyrics for an audio track."""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        edit = LyricsUpdateSerializer(data=request.data, partial=request.method == 'PATCH')
        edit.is_valid(raise_exception=True)
        lyrics = _save_user_lyrics(audio, edit.validated_data, 'manual')
        return Response(self.get_serializer(lyrics).data)

    @action(detail=True, methods=['post'])
    def timing(self, request, youtube_id=None):
        """Save new timing for existing lyrics; an edit of an older revision is refused"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        timing_serializer = LyricsTimingSerializer(data=request.data)
        timing_serializer.is_valid(raise_exception=True)
        
        try:
            lyrics = save_lyrics_timing(audio, **timing_serializer.validated_data)
        except InvalidLyricsTiming as error:
            return Response({'error': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        except LyricsChanged as conflict:
            return Response(
                {'error': str(conflict), 'current': self.get_serializer(conflict.current).data},
                status=status.HTTP_409_CONFLICT,
            )
        
        return Response(self.get_serializer(lyrics).data)
    
    @action(detail=True, methods=['get'])
    def suggestions(self, request, youtube_id=None):
        """Get lyrics suggestions from LRCLIB for an audio track"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        # Get query from params or use cleaned title
        query = request.query_params.get('q', '')
        
        if not query:
            # Use cleaned title for search
            clean_track, clean_artist = clean_title_for_lyrics(audio.title, audio.channel_name)
            query = clean_track
            artist = clean_artist
        else:
            artist = request.query_params.get('artist', audio.channel_name)
        
        # Search for suggestions
        client = LRCLIBClient()
        suggestions = client.search_lyrics_suggestions(query, artist)
        
        return Response({
            'query': query,
            'artist': artist,
            'audio_title': audio.title,
            'audio_duration': round(audio.duration),
            'suggestions': suggestions,
            'count': len(suggestions),
        })
    
    @action(detail=True, methods=['post'])
    def apply_suggestion(self, request, youtube_id=None):
        """Apply a selected lyrics suggestion to an audio track"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        suggestion_serializer = LyricsSuggestionSerializer(data=request.data)
        suggestion_serializer.is_valid(raise_exception=True)
        suggestion = suggestion_serializer.validated_data
        
        lyrics = _save_user_lyrics(audio, {
            'synced_lyrics': suggestion['synced_lyrics'],
            'plain_lyrics': suggestion['plain_lyrics'],
            'is_instrumental': suggestion['instrumental'],
            'language': suggestion['language'],
        }, suggestion_serializer.source_label())
        return Response(self.get_serializer(lyrics).data)

    @action(detail=True, methods=['delete'])
    def delete_lyrics(self, request, youtube_id=None):
        """Delete lyrics for an audio track"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        try:
            lyrics = Lyrics.objects.get(audio=audio)
            lyrics.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except Lyrics.DoesNotExist:
            return Response(
                {'message': 'No lyrics found for this track'},
                status=status.HTTP_404_NOT_FOUND
            )
    
    @action(detail=False, methods=['post'])
    def fetch_batch(self, request):
        """Fetch lyrics for multiple audio tracks"""
        batch_serializer = LyricsBatchSerializer(data=request.data)
        batch_serializer.is_valid(raise_exception=True)
        
        # Only the requester's tracks go further; a foreign id looks like an unknown one.
        owned_tracks = prepare_lyrics_batch(Audio.objects.filter(
            owner=request.user,
            youtube_id__in=batch_serializer.validated_data['youtube_ids'],
        ))
        audio_ids = [audio_id for audio_id, _ in owned_tracks]
        youtube_ids = [youtube_id for _, youtube_id in owned_tracks]
        
        # Trigger async batch fetch
        fetch_lyrics_batch.delay(audio_ids, request.user.pk)
        
        return Response({
            'message': f'Fetching lyrics for {len(youtube_ids)} tracks',
            'youtube_ids': youtube_ids,
        })
    
    @action(detail=False, methods=['post'])
    def fetch_all_missing(self, request):
        """Fetch lyrics for the requester's audio without lyrics"""
        limit_serializer = LyricsMissingFetchSerializer(data=request.data)
        limit_serializer.is_valid(raise_exception=True)
        limit = limit_serializer.validated_data['limit']
        
        # Trigger async task
        result = fetch_missing_lyrics_for_owner.delay(request.user.pk, limit=limit)
        
        return Response({
            'message': f'Fetching lyrics for up to {limit} tracks without lyrics',
            'task_id': result.id,
        })
    
    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Get lyrics statistics"""
        # Project flags instead of transferring complete lyric texts for every track.
        tracks = Audio.objects.filter(owner=request.user).exclude(file_path='').order_by().values_list(
            'file_path', 'lyrics__fetch_attempted', Q(lyrics__synced_lyrics__gt=''),
            Q(lyrics__plain_lyrics__gt=''), 'lyrics__is_instrumental',
        )
        total_audio = total_lyrics = with_synced = with_plain = instrumental = failed = covered = 0
        for path, attempted, synced, plain, music_only in tracks.iterator():
            if available_media_path(path) is None:
                continue
            total_audio += 1
            total_lyrics += bool(attempted)
            with_synced += bool(synced)
            with_plain += bool(plain)
            instrumental += bool(music_only)
            if synced or plain or music_only:
                covered += 1
            elif attempted:
                failed += 1

        return Response({
            'total_audio': total_audio,
            'total_lyrics_attempted': total_lyrics,
            'with_synced_lyrics': with_synced,
            'with_plain_lyrics': with_plain,
            'instrumental': instrumental,
            'failed': failed,
            'coverage_percentage': round(covered / total_audio * 100, 1) if total_audio > 0 else 0,
        })


class LyricsCacheViewSet(viewsets.ReadOnlyModelViewSet):
    """The shared lyrics cache. It holds every user's lookups, so only an admin may read it"""
    
    permission_classes = [AdminOnly]
    serializer_class = LyricsCacheSerializer
    queryset = LyricsCache.objects.all()
    
    @action(detail=False, methods=['post'])
    def cleanup(self, request):
        """Clean up old cache entries; the cache is shared, so this is instance maintenance"""
        cleanup_serializer = LyricsCacheCleanupSerializer(data=request.data)
        cleanup_serializer.is_valid(raise_exception=True)
        days_old = cleanup_serializer.validated_data['days_old']
        
        result = cleanup_lyrics_cache.delay(days_old=days_old)
        
        return Response({
            'message': f'Cleaning up cache entries older than {days_old} days',
            'task_id': result.id,
        })
    
    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Get cache statistics"""
        synced = ~Q(synced_lyrics='')
        plain = ~Q(plain_lyrics='')
        usable = Q(not_found=False) & (synced | plain | Q(is_instrumental=True))
        counts = LyricsCache.objects.aggregate(
            total_entries=Count('pk'),
            not_found_entries=Count('pk', filter=Q(not_found=True)),
            with_synced_lyrics=Count('pk', filter=synced),
            with_plain_lyrics=Count('pk', filter=plain),
            positive=Count('pk', filter=usable),
        )
        total = counts['total_entries']
        positive = counts.pop('positive')
        percentage = round(positive / total * 100, 1) if total else 0
        return Response({**counts, 'content_percentage': percentage, 'hit_rate': percentage})
