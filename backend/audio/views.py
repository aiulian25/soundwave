"""Audio API views"""

import json
import logging
import subprocess
from urllib.parse import urlparse

from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.response import Response
from rest_framework.views import APIView
from audio.models import Audio, AudioProgress
from audio.serializers import (
    AudioListSerializer,
    AudioSerializer,
    AudioProgressUpdateSerializer,
    EXPORT_OPTIONS_ERROR,
    ExportOptionsSerializer,
    PlayerSerializer,
    RatingSerializer,
)
from common.search import matching, search_term
from common.pagination import paginated_response
from common.authentication import APIKeyAuthentication
from common.streaming import make_media_ticket, resolve_media_ticket
from common.views import ApiBaseView, AuthenticatedOwnerAccess
from playlist.models_smart import forget_counts_of_playlists_using
from playlist.smart_rules import RATING_FIELD


logger = logging.getLogger(__name__)

# Allowed artwork hosts and schemes for SSRF protection.
ALLOWED_ARTWORK_HOST_SCHEMES = {
    'i.ytimg.com': {'https'},
    'i3.ytimg.com': {'https'},
    'i9.ytimg.com': {'https'},
    'img.youtube.com': {'https'},
    'yt3.ggpht.com': {'https'},
    'yt3.googleusercontent.com': {'https'},
    'coverartarchive.org': {'https', 'http'},
    'assets.fanart.tv': {'https'},
    'lastfm.freetls.fastly.net': {'https'},
}

ARTWORK_CACHE_MAX_AGE_SECONDS = 86400
ARTWORK_TICKET_PREFIX = 'artwork:'


def artwork_ticket_path(youtube_id):
    """Ticket scope for a track's artwork.

    Namespaced so a media ticket issued for a stream path cannot be replayed against
    the artwork endpoint (and vice versa), and so the issuing and resolving sides
    cannot drift apart.
    """
    return f'{ARTWORK_TICKET_PREFIX}{youtube_id}'


def is_safe_artwork_url(url: str) -> bool:
    """Validate URL is from a trusted source to prevent SSRF attacks"""
    if not url:
        return False

    try:
        parsed = urlparse(url)
    except Exception:
        return False

    if not parsed.scheme or not parsed.hostname:
        return False

    allowed_schemes = ALLOWED_ARTWORK_HOST_SCHEMES.get(parsed.hostname.lower())
    if not allowed_schemes:
        return False

    return parsed.scheme.lower() in allowed_schemes


def kept_artwork_response(owner_field, subject):
    """This server's copy of an item's artwork, or 404 while a worker has still to fetch it.

    Only reads what is kept, so a slow or unreachable host cannot hold a web thread.
    """
    from audio.artwork_archive import request_archive, stored_artwork
    from audio.artwork_images import InvalidArtworkImage, load_artwork_image

    request_archive(owner_field, subject)
    artwork = stored_artwork(owner_field, subject)
    if artwork is None:
        return Response({'error': 'No artwork available'}, status=status.HTTP_404_NOT_FOUND)

    try:
        image_data, mime_type = load_artwork_image(artwork)
    except InvalidArtworkImage:
        logger.warning("[Artwork] Stored artwork %s for %s %s is unreadable", artwork.id, owner_field, subject.id)
        return Response({'error': 'No artwork available'}, status=status.HTTP_404_NOT_FOUND)

    response = HttpResponse(image_data, content_type=mime_type)
    # `private`: the response is owner-scoped, so a shared cache must never hand one
    # user's artwork to another.
    response['Cache-Control'] = f'private, max-age={ARTWORK_CACHE_MAX_AGE_SECONDS}'
    return response


AUDIO_SEARCH_FIELDS = ('title', 'artist', 'channel_name')


class AudioListView(ApiBaseView):
    """Audio list endpoint
    GET: returns list of audio files
    """

    def get(self, request):
        """Get audio list"""
        # Get query parameters
        channel_id = request.query_params.get('channel')
        playlist_id = request.query_params.get('playlist')
        favorites = request.query_params.get('favorites')

        if 'status' in request.query_params:
            return Response(
                {'error': 'Filtering by status is not supported'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Base queryset - scoped to the requesting user (APP-04 centralized)
        queryset = self.filter_owned(Audio.objects.all())

        # Apply filters
        if channel_id:
            queryset = queryset.filter(channel_id=channel_id)
        if playlist_id:
            queryset = queryset.filter(
                playlist_items__playlist__playlist_id=playlist_id,
                playlist_items__playlist__owner=request.user,
            )
        if favorites == 'true':
            queryset = queryset.filter(is_favorite=True)

        queryset = matching(queryset, search_term(request), AUDIO_SEARCH_FIELDS)

        # pk breaks ties: tracks can share a published date.
        return paginated_response(request, queryset.order_by('-published_date', 'pk'), AudioSerializer)


class AudioDetailView(ApiBaseView):
    """Audio detail endpoint
    GET: returns single audio file details
    POST: trigger actions (download)
    DELETE: delete audio file
    """
    permission_classes = [AuthenticatedOwnerAccess]

    def get(self, request, youtube_id):
        """Get audio details"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        serializer = AudioSerializer(audio)
        return Response(serializer.data)
    
    def post(self, request, youtube_id):
        """Trigger actions on audio"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        action = request.data.get('action')
        
        if action == 'download':
            # Check if already downloaded
            if audio.file_path:
                return Response(
                    {'detail': 'Audio already downloaded', 'status': 'already_downloaded'},
                    status=status.HTTP_200_OK
                )
            
            # Add to download queue
            from download.claims import requeue_if_failed
            from download.models import DownloadQueue
            from task.tasks import download_audio_task
            
            # Create download queue item
            queue_item, created = DownloadQueue.objects.get_or_create(
                owner=request.user,
                url=f'https://www.youtube.com/watch?v={youtube_id}',
                defaults={
                    'youtube_id': youtube_id,
                    'title': audio.title,
                    'channel_name': audio.channel_name,
                    'auto_start': True,
                }
            )
            
            # Trigger download task
            if created or queue_item.status == 'failed':
                requeue_if_failed(queue_item)
                download_audio_task.delay(queue_item.id)
                return Response(
                    {'detail': 'Download started', 'status': 'downloading'},
                    status=status.HTTP_202_ACCEPTED
                )
            else:
                return Response(
                    {'detail': 'Download already in progress', 'status': queue_item.status},
                    status=status.HTTP_200_OK
                )
        
        elif action == 'toggle_favorite':
            # Toggle favorite status
            audio.is_favorite = not audio.is_favorite
            audio.save()
            return Response({
                'message': 'Favorite status updated',
                'is_favorite': audio.is_favorite
            })

        elif action == 'set_rating':
            return self._set_rating(request, audio)
        
        return Response(
            {'detail': 'Invalid action'},
            status=status.HTTP_400_BAD_REQUEST
        )

    def _set_rating(self, request, audio):
        submitted = RatingSerializer(data=request.data)
        submitted.is_valid(raise_exception=True)
        audio.rating = submitted.validated_data['rating']
        audio.save(update_fields=['rating'])
        forget_counts_of_playlists_using(request.user, RATING_FIELD)
        return Response({'rating': audio.rating})

    def delete(self, request, youtube_id):
        """Delete the track and its file, and keep subscriptions from downloading it again"""
        from download.claims import keep_deleted_track_away

        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        with transaction.atomic():
            audio.delete()
            keep_deleted_track_away(request.user, youtube_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AudioPlayerView(ApiBaseView):
    """Audio player endpoint
    GET: returns audio player data with stream URL
    """

    def get(self, request, youtube_id):
        """Get player data"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)

        # Trigger lyrics fetch if not already fetched (async, non-blocking)
        try:
            if not hasattr(audio, 'lyrics') or not audio.lyrics.fetch_attempted:
                from audio.tasks_lyrics import fetch_lyrics_for_audio
                fetch_lyrics_for_audio.delay(audio.pk, audio.owner_id)
        except Exception as e:
            logger.warning("[Player GET] Lyrics fetch task trigger failed for %s: %s", youtube_id, e)

        # Get user progress
        progress = None
        try:
            progress = AudioProgress.objects.get(user=request.user, audio=audio)
        except AudioProgress.DoesNotExist:
            pass

        # Build stream URL with proper encoding for special characters.
        # Browser playback uses the authenticated session cookie on same-origin requests,
        # so there is no need to embed the DRF token in the URL.
        from urllib.parse import quote
        # Encode the file path, preserving forward slashes
        encoded_path = '/'.join(quote(part, safe='') for part in audio.file_path.split('/'))

        stream_url = f"/media/{encoded_path}"
        # APP-05: also offer a short-lived signed URL for clients that cannot use the
        # session cookie (cross-origin / non-browser). The SPA keeps using stream_url.
        stream_ticket_url = f"/media/{encoded_path}?t={make_media_ticket(request.user, audio.file_path)}"
        artwork_ticket = make_media_ticket(request.user, artwork_ticket_path(audio.youtube_id))
        artwork_ticket_url = f"/api/audio/{audio.youtube_id}/artwork/?t={artwork_ticket}"

        data = {
            'audio': AudioSerializer(audio).data,
            'stream_url': stream_url,
            'stream_ticket_url': stream_ticket_url,
            'artwork_ticket_url': artwork_ticket_url,
        }
        if progress:
            data['progress'] = {
                'position': progress.position,
                'completed': progress.completed
            }

        return Response(data)


class AudioProgressView(ApiBaseView):
    """Audio progress endpoint
    POST: update playback progress
    """

    def post(self, request, youtube_id):
        """Update audio progress"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)

        serializer = AudioProgressUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        progress, created = AudioProgress.objects.get_or_create(
            user=request.user,
            audio=audio,
            defaults={
                'position': serializer.validated_data['position'],
                'completed': serializer.validated_data.get('completed', False)
            }
        )

        if not created:
            progress.position = serializer.validated_data['position']
            progress.completed = serializer.validated_data.get('completed', False)
            progress.save()

        return Response({
            'position': progress.position,
            'completed': progress.completed
        })


class AudioDownloadView(ApiBaseView):
    """Audio file download endpoint
    GET: download audio file to user's device
    """
    # Accept any content type to bypass DRF content negotiation for file downloads
    # This prevents 406 errors when clients request audio/* content types
    from rest_framework.renderers import BaseRenderer
    
    class PassthroughRenderer(BaseRenderer):
        """Renderer that passes through any content type"""
        media_type = '*/*'
        format = ''
        
        def render(self, data, accepted_media_type=None, renderer_context=None):
            return data
    
    renderer_classes = [PassthroughRenderer]

    def get(self, request, youtube_id):
        """Download audio file with security checks"""
        from django.http import FileResponse, Http404
        import os
        from django.conf import settings
        from pathlib import Path
        
        # Security: Verify ownership
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        if not audio.file_path:
            raise Http404("Audio file not available")
        
        # Security: Prevent path traversal attacks
        file_path = audio.file_path
        if '..' in file_path or file_path.startswith('/') or '\\' in file_path:
            raise Http404("Invalid file path")
        
        # Build and resolve full path
        full_path = Path(settings.MEDIA_ROOT) / file_path
        
        # Security: Verify the resolved path is within MEDIA_ROOT
        try:
            full_path = full_path.resolve()
            media_root = Path(settings.MEDIA_ROOT).resolve()
            full_path.relative_to(media_root)
        except (ValueError, OSError):
            raise Http404("Access denied")
        
        # Verify file exists and is a file (not directory)
        if not full_path.exists() or not full_path.is_file():
            raise Http404("Audio file not found on disk")
        
        # Get file extension and determine content type
        _, ext = os.path.splitext(str(full_path))
        content_type = 'audio/mpeg'  # Default
        if ext.lower() in ['.m4a', '.mp4']:
            content_type = 'audio/mp4'
        elif ext.lower() == '.opus':
            content_type = 'audio/opus'
        elif ext.lower() == '.webm':
            content_type = 'audio/webm'
        
        # Create safe filename for download
        safe_title = "".join(c for c in audio.title if c.isalnum() or c in (' ', '-', '_')).strip()
        if not safe_title:
            safe_title = f"audio_{youtube_id}"
        filename = f"{safe_title}{ext}"
        
        # Serve file with proper headers
        response = FileResponse(
            open(full_path, 'rb'),
            content_type=content_type,
            as_attachment=True,
            filename=filename
        )
        
        return response


class AudioExportView(ApiBaseView):
    """Export audio file with format conversion and full metadata embedding
    GET: Get export options for the track
    POST: Export audio with specified format and options
    """
    from rest_framework.renderers import BaseRenderer
    
    class PassthroughRenderer(BaseRenderer):
        """Renderer that passes through any content type"""
        media_type = '*/*'
        format = ''
        
        def render(self, data, accepted_media_type=None, renderer_context=None):
            # Options and errors are JSON; only the file itself passes through as bytes.
            if isinstance(data, (dict, list)):
                return json.dumps(data, cls=DjangoJSONEncoder).encode()
            return data
    
    renderer_classes = [PassthroughRenderer]
    
    def get(self, request, youtube_id):
        """Get export options for a track"""
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        if not audio.file_path:
            return Response(
                {'error': 'Audio file not available'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        # Check for lyrics
        has_lyrics = False
        has_synced_lyrics = False
        try:
            from audio.models_lyrics import Lyrics
            lyrics = Lyrics.objects.get(audio=audio)
            has_lyrics = bool(lyrics.plain_lyrics or lyrics.synced_lyrics)
            has_synced_lyrics = bool(lyrics.synced_lyrics)
            logger.info(
                "[Export GET] Found lyrics for %s: has_lyrics=%s, has_synced=%s, source=%s",
                youtube_id,
                has_lyrics,
                has_synced_lyrics,
                lyrics.source,
            )
        except Lyrics.DoesNotExist:
            logger.info("[Export GET] No lyrics found for %s", youtube_id)
        except Exception as e:
            logger.warning("[Export GET] Error checking lyrics for %s: %s", youtube_id, e)
        
        # Check for artwork
        has_artwork = bool(audio.cover_art_url or audio.thumbnail_url)
        artwork_sources = []
        if audio.cover_art_url:
            artwork_sources.append({'type': 'cover_art', 'url': audio.cover_art_url, 'label': 'Album Cover'})
        if audio.thumbnail_url:
            artwork_sources.append({'type': 'thumbnail', 'url': audio.thumbnail_url, 'label': 'YouTube Thumbnail'})
        
        # Check for uploaded artwork
        try:
            from audio.models_artwork import Artwork
            artworks = Artwork.objects.filter(audio=audio).order_by('-priority')
            for art in artworks:
                artwork_sources.append({
                    'type': art.artwork_type,
                    'url': art.url,
                    'label': f'{art.get_artwork_type_display()} ({art.source})',
                    'priority': art.priority,
                })
        except Exception as e:
            logger.warning("[Export GET] Error loading uploaded artwork for %s: %s", youtube_id, e)
        
        return Response({
            'youtube_id': youtube_id,
            'title': audio.title,
            'artist': audio.artist or audio.channel_name,
            'album': audio.album or '',
            'current_format': audio.audio_format,
            'available_formats': ['mp3', 'flac'],
            'has_lyrics': has_lyrics,
            'has_synced_lyrics': has_synced_lyrics,
            'has_artwork': has_artwork,
            'artwork_sources': artwork_sources,
            'metadata': {
                'title': audio.title,
                'artist': audio.artist or audio.channel_name,
                'album': audio.album,
                'year': audio.year,
                'genre': audio.genre,
                'track_number': audio.track_number,
            }
        })
    
    def post(self, request, youtube_id):
        """Export audio with specified format and embedded metadata"""
        from django.conf import settings
        from pathlib import Path
        from audio.export import AudioConversionError, ExportSourceUnavailable, export_track_to_file
        from audio.export_limits import (
            ExportRefused,
            ScratchFileResponse,
            estimated_export_bytes,
            new_scratch_dir,
            refuse_if_no_room,
            refuse_if_over_cap,
            release_slot,
            remove_scratch_dir,
            take_sync_slot,
        )
        
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        if not audio.file_path:
            return Response(
                {'error': 'Audio file not available'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        options = ExportOptionsSerializer(data=request.data)
        if not options.is_valid():
            return Response({'error': EXPORT_OPTIONS_ERROR}, status=status.HTTP_400_BAD_REQUEST)
        target_format = options.validated_data['format']
        quality = options.validated_data['quality']
        
        # Build source path
        source_path = Path(settings.MEDIA_ROOT) / audio.file_path
        if not source_path.exists():
            return Response(
                {'error': 'Source audio file not found'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        try:
            refuse_if_no_room(estimated_export_bytes([audio], target_format, quality))
            slot = take_sync_slot()
        except ExportRefused as refused:
            return Response({'error': refused.message}, status=refused.status)

        # Convert + embed metadata into scratch (shared export core), then stream it from disk.
        scratch = new_scratch_dir()

        def tidy_up():
            remove_scratch_dir(scratch)
            release_slot(slot)

        try:
            exported = export_track_to_file(
                audio,
                target_format,
                quality,
                scratch,
                embed_lyrics=options.validated_data['embed_lyrics'],
                embed_artwork=options.validated_data['embed_artwork'],
                artwork_url=options.validated_data['artwork_url'],
            )
        except ExportSourceUnavailable:
            tidy_up()
            return Response({'error': 'Source audio file not found'}, status=status.HTTP_404_NOT_FOUND)
        except (AudioConversionError, subprocess.TimeoutExpired):
            tidy_up()
            return Response({'error': 'Audio conversion failed'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception:
            tidy_up()
            raise

        try:
            refuse_if_over_cap(exported.path.stat().st_size)
        except ExportRefused as refused:
            tidy_up()
            return Response({'error': refused.message}, status=refused.status)

        response = ScratchFileResponse(
            open(exported.path, 'rb'),
            as_attachment=True,
            filename=exported.path.name,
            content_type='audio/mpeg' if target_format == 'mp3' else 'audio/flac',
            cleanup=tidy_up,
        )
        if exported.warnings:
            response['X-Export-Warnings'] = ','.join(exported.warnings)
        return response


class MetadataSearchView(ApiBaseView):
    """Search for metadata from online sources
    GET: search for metadata matches
    """

    def get(self, request, youtube_id):
        """Search metadata for an audio track"""
        from audio.metadata_fetcher import metadata_fetcher
        from dataclasses import asdict
        
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        # Get optional search parameters
        title = request.query_params.get('title', audio.title)
        artist = request.query_params.get('artist', audio.artist or audio.channel_name)
        
        # Search MusicBrainz
        results = metadata_fetcher.search_musicbrainz(
            title=title,
            artist=artist,
            channel_name=audio.channel_name
        )
        
        return Response({
            'results': [asdict(r) for r in results],
            'current': {
                'title': audio.title,
                'artist': audio.artist,
                'album': audio.album,
                'year': audio.year,
                'genre': audio.genre,
                'cover_art_url': audio.cover_art_url,
                'musicbrainz_id': audio.musicbrainz_id,
                'metadata_source': audio.metadata_source,
            }
        })


class MetadataApplyView(ApiBaseView):
    """Apply metadata from search result or manual input
    POST: apply metadata to audio track
    """

    def post(self, request, youtube_id):
        """Apply metadata to audio track"""
        from django.utils import timezone
        from audio.metadata_fetcher import metadata_fetcher
        from audio.storage_service import ensure_private_file
        from audio.tag_writer import write_metadata_to_file
        
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        data = request.data
        musicbrainz_id = data.get('musicbrainz_id')
        
        # If MusicBrainz ID provided, fetch full details
        if musicbrainz_id:
            result = metadata_fetcher.get_recording_details(musicbrainz_id)
            if result:
                audio.artist = result.artist or audio.artist
                audio.album = result.album or audio.album
                audio.year = result.year or audio.year
                audio.genre = result.genre or audio.genre
                audio.track_number = result.track_number or audio.track_number
                audio.cover_art_url = result.cover_art_url or audio.cover_art_url
                audio.musicbrainz_id = musicbrainz_id
                audio.metadata_source = 'musicbrainz'
                audio.metadata_updated = timezone.now()
                audio.save()
                
                # Write tags to the actual audio file
                if audio.file_path and ensure_private_file(audio):
                    write_metadata_to_file(
                        file_path=audio.file_path,
                        title=audio.title,
                        artist=audio.artist,
                        album=audio.album,
                        year=audio.year,
                        genre=audio.genre,
                        track_number=audio.track_number,
                        cover_art_url=audio.cover_art_url,
                    )
                
                return Response({
                    'message': 'Metadata applied from MusicBrainz',
                    'audio': AudioSerializer(audio).data
                })
            else:
                return Response(
                    {'error': 'Could not fetch details from MusicBrainz'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        
        # Manual metadata application
        if 'artist' in data:
            audio.artist = data['artist']
        if 'album' in data:
            audio.album = data['album']
        if 'year' in data:
            audio.year = data.get('year')
        if 'genre' in data:
            audio.genre = data['genre']
        if 'track_number' in data:
            audio.track_number = data.get('track_number')
        if 'cover_art_url' in data:
            audio.cover_art_url = data['cover_art_url']
        
        audio.metadata_source = data.get('source', 'manual')
        audio.metadata_updated = timezone.now()
        audio.save()
        
        # Write tags to the actual audio file
        if audio.file_path and ensure_private_file(audio):
            write_metadata_to_file(
                file_path=audio.file_path,
                title=audio.title,
                artist=audio.artist,
                album=audio.album,
                year=audio.year,
                genre=audio.genre,
                track_number=audio.track_number,
                cover_art_url=audio.cover_art_url,
            )
        
        return Response({
            'message': 'Metadata updated',
            'audio': AudioSerializer(audio).data
        })


class MetadataAutoFetchView(ApiBaseView):
    """Auto-fetch best matching metadata
    POST: automatically fetch and apply best metadata match
    """

    def post(self, request, youtube_id):
        """Auto-fetch metadata for an audio track"""
        from django.utils import timezone
        from audio.metadata_fetcher import metadata_fetcher
        from audio.storage_service import ensure_private_file
        from audio.tag_writer import write_metadata_to_file
        
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        # Search MusicBrainz
        results = metadata_fetcher.search_musicbrainz(
            title=audio.title,
            artist=audio.artist or audio.channel_name,
            channel_name=audio.channel_name
        )
        
        if not results:
            return Response({
                'message': 'No metadata found',
                'audio': AudioSerializer(audio).data
            })
        
        # Take the best match (highest confidence)
        best_match = results[0]
        
        # Only apply if confidence is reasonable
        if best_match.confidence < 0.5:
            return Response({
                'message': 'No confident match found',
                'best_match': {
                    'title': best_match.title,
                    'artist': best_match.artist,
                    'confidence': best_match.confidence
                },
                'audio': AudioSerializer(audio).data
            })
        
        # Get full details if we have a MusicBrainz ID
        if best_match.musicbrainz_id:
            result = metadata_fetcher.get_recording_details(best_match.musicbrainz_id)
            if result:
                best_match = result
        
        # Apply metadata
        audio.artist = best_match.artist or audio.artist
        audio.album = best_match.album or audio.album
        audio.year = best_match.year or audio.year
        audio.genre = best_match.genre or audio.genre
        audio.track_number = best_match.track_number or audio.track_number
        audio.cover_art_url = best_match.cover_art_url or audio.cover_art_url
        audio.musicbrainz_id = best_match.musicbrainz_id or audio.musicbrainz_id
        audio.metadata_source = 'musicbrainz'
        audio.metadata_updated = timezone.now()
        audio.save()
        
        # Write tags to the actual audio file
        if audio.file_path and ensure_private_file(audio):
            write_metadata_to_file(
                file_path=audio.file_path,
                title=audio.title,
                artist=audio.artist,
                album=audio.album,
                year=audio.year,
                genre=audio.genre,
                track_number=audio.track_number,
                cover_art_url=audio.cover_art_url,
            )
        
        return Response({
            'message': 'Metadata applied',
            'confidence': best_match.confidence,
            'audio': AudioSerializer(audio).data
        })


class ArtworkProxyView(APIView):
    """A track's artwork, served from this server for lists, the player and the Media Session API.

    The image is fetched once, by a worker, from where the track's links point and kept on disk;
    after that it never depends on, or tells, the original host. This view only reads what is
    kept, so a slow or unreachable host cannot hold a web thread. Authorization: a session, an API key, or a
    short-lived path-bound media ticket (`?t=`) for clients that send no cookie (OS lock screen,
    media controls, external widgets). The lookup is owner-scoped, so this endpoint cannot be
    used to probe which tracks an instance holds.
    """

    authentication_classes = [APIKeyAuthentication, SessionAuthentication]
    permission_classes = []

    def _authorized_user(self, request, youtube_id):
        """Resolve the user allowed to read this artwork, or None."""
        ticket_user, _ = resolve_media_ticket(
            artwork_ticket_path(youtube_id), request.query_params.get('t', '')
        )
        if ticket_user is not None:
            return ticket_user

        request_user = getattr(request, 'user', None)
        if request_user is not None and request_user.is_authenticated:
            return request_user

        return None

    def get(self, request, youtube_id):
        """This server's copy of a track's artwork. A worker fetches what is not kept yet."""
        from audio.artwork_archive import TRACK

        user = self._authorized_user(request, youtube_id)
        if user is None:
            return Response({'error': 'Authentication required'}, status=status.HTTP_401_UNAUTHORIZED)

        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=user)
        return kept_artwork_response(TRACK, audio)
