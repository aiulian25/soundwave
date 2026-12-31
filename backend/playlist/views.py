"""Playlist API views"""

import logging
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.db import connection, transaction
from django.db.models import Count, F, Max, Q
from rest_framework import status
from rest_framework.response import Response
from playlist.identifiers import routable_playlist_id
from playlist.models import Playlist, PlaylistItem
from playlist.serializers import PlaylistSerializer, PlaylistItemSerializer, PlaylistTrackSerializer
from common.pagination import paginated_response
from common.search import matching, search_term
from common.subscription_requests import open_request
from common.views import ApiBaseView, AuthenticatedOwnerAccess
from audio.artwork_archive import PLAYLIST
from audio.models import Audio
from audio.export_limits import MAX_EXPORT_TRACKS
from audio.views import kept_artwork_response
from download.claims import cancel_unfinished_downloads

logger = logging.getLogger(__name__)


PLAYLIST_SEARCH_FIELDS = ('title', 'channel_name')
# This list has no pages, so a search bounds it instead.
PLAYLIST_SEARCH_LIMIT = 50


# What `include_items=true` on the playlist itself still returns. Items are paged at
# `<playlist>/items/`; this keeps an app that was loaded before that change from showing nothing.
LEGACY_INCLUDED_ITEMS_LIMIT = 100


REMOTE_ACTIONS = ('download', 'force_recheck')
NOT_A_YOUTUBE_PLAYLIST_MESSAGE = 'This playlist was made here, so there is nothing at YouTube to sync it with.'


class PlaylistListView(ApiBaseView):
    """Playlist list endpoint"""
    permission_classes = [AuthenticatedOwnerAccess]

    def get(self, request):
        """Get playlist list"""
        playlists = self.filter_owned(Playlist.objects.all())
        term = search_term(request)
        if term:
            playlists = matching(playlists, term, PLAYLIST_SEARCH_FIELDS)[:PLAYLIST_SEARCH_LIMIT]
        serializer = PlaylistSerializer(playlists, many=True)
        return Response({'data': serializer.data})

    def post(self, request):
        """Subscribe to playlist - TubeArchivist pattern with Celery task"""
        from playlist.serializers import PlaylistSubscribeSerializer
        import uuid
        
        if not isinstance(request.data, dict):
            return Response({'error': 'Expected a playlist object.'}, status=status.HTTP_400_BAD_REQUEST)

        # Custom writes check the quota under lock after ID validation.
        if 'url' in request.data and not request.user.can_add_playlist:
            return Response(
                {'error': f'Playlist limit reached. Maximum {request.user.max_playlists} playlists allowed.'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        # Check if it's a URL subscription
        if 'url' in request.data:
            url_serializer = PlaylistSubscribeSerializer(data=request.data)
            url_serializer.is_valid(raise_exception=True)
            playlist_url = request.data['url']
            
            # Trigger async Celery task (TubeArchivist pattern)
            from task.tasks import subscribe_to_playlist
            request_id = open_request(request.user.id)
            task = subscribe_to_playlist.delay(request.user.id, playlist_url, request_id)
            
            return Response(
                {
                    'message': 'Playlist subscription task started',
                    'task_id': str(task.id),
                    'request_id': request_id,
                },
                status=status.HTTP_202_ACCEPTED
            )
        
        allowed = {'playlist_id', 'title', 'name', 'description', 'playlist_type'}
        if set(request.data) - allowed or request.data.get('playlist_type', 'custom') != 'custom':
            return Response({'error': 'Invalid custom playlist fields.'}, status=status.HTTP_400_BAD_REQUEST)
        key = request.data.get('playlist_id', f'custom-{uuid.uuid4().hex[:12]}')
        if not routable_playlist_id(key):
            return Response({'playlist_id': ['Invalid or reserved playlist ID.']}, status=status.HTTP_400_BAD_REQUEST)
        serializer = PlaylistSerializer(data={
            'title': request.data.get('title', request.data.get('name')),
            'description': request.data.get('description', ''),
            'playlist_type': 'custom',
            'playlist_id': key,
        })
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            if connection.vendor == 'sqlite':
                # Acquire the writer lock before checking uniqueness and quota.
                type(request.user).objects.filter(pk=request.user.pk).update(max_playlists=F('max_playlists'))
            account = type(request.user).objects.select_for_update().get(pk=request.user.pk)
            if Playlist.objects.filter(owner=account, playlist_id=key).exists():
                return Response({'error': 'Playlist ID already exists.'}, status=status.HTTP_409_CONFLICT)
            if not account.can_add_playlist:
                return Response(
                    {'error': f'Playlist limit reached. Maximum {account.max_playlists} playlists allowed.'},
                    status=status.HTTP_403_FORBIDDEN
                )
            serializer.save(owner=request.user)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class PlaylistDetailView(ApiBaseView):
    """Playlist detail endpoint"""
    permission_classes = [AuthenticatedOwnerAccess]

    def get(self, request, playlist_id):
        """Get playlist details with items"""
        playlist = get_object_or_404(Playlist, playlist_id=playlist_id, owner=request.user)
        
        # Check if items are requested
        include_items = request.query_params.get('include_items', 'false').lower() == 'true'
        
        serializer = PlaylistSerializer(playlist)
        response_data = serializer.data
        
        if include_items:
            # Only an app version loaded before items were paged still asks for this.
            first_items = playlist.ordered_items()[:LEGACY_INCLUDED_ITEMS_LIMIT]
            response_data['items'] = PlaylistTrackSerializer(first_items, many=True).data
        
        return Response(response_data)

    def post(self, request, playlist_id):
        """Trigger actions on playlist (e.g., download, force_recheck)"""
        playlist = get_object_or_404(Playlist, playlist_id=playlist_id, owner=request.user)
        action = request.data.get('action')

        if action in REMOTE_ACTIONS and not playlist.syncs_with_youtube:
            return Response({'detail': NOT_A_YOUTUBE_PLAYLIST_MESSAGE}, status=status.HTTP_409_CONFLICT)

        # What the playlist looked like when the request was accepted. Whoever asked compares a
        # later read with this to tell this run's result from the one before it.
        accepted_state = {
            'sync_status': playlist.sync_status,
            'error_message': playlist.error_message,
            'last_refresh': PlaylistSerializer(playlist).data['last_refresh'],
        }

        if action == 'download':
            from task.tasks import download_playlist_task
            download_playlist_task.delay(playlist.id)
            return Response({'detail': 'Download task started', **accepted_state}, status=status.HTTP_202_ACCEPTED)
        
        if action == 'force_recheck':
            from task.tasks import download_playlist_task
            download_playlist_task.delay(playlist.id, force=True)
            return Response({'detail': 'Force recheck task started', **accepted_state}, status=status.HTTP_202_ACCEPTED)
        
        return Response({'detail': 'Invalid action'}, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, playlist_id):
        """Delete the playlist and its memberships and cancel unfinished work; its tracks stay in the library"""
        with transaction.atomic():
            playlist = get_object_or_404(
                Playlist.objects.select_for_update(), playlist_id=playlist_id, owner=request.user,
            )
            playlist_title = playlist.title
            cancel_unfinished_downloads(request.user, source_playlist_id=playlist.playlist_id)
            playlist.delete()

        return Response({
            'message': f'Playlist "{playlist_title}" deleted successfully. Its tracks were kept.'
        }, status=status.HTTP_200_OK)


class PlaylistArtworkView(ApiBaseView):
    """A playlist's cover, served from this server"""
    permission_classes = [AuthenticatedOwnerAccess]

    def get(self, request, playlist_id):
        playlist = get_object_or_404(Playlist, playlist_id=playlist_id, owner=request.user)
        return kept_artwork_response(PLAYLIST, playlist)


class PlaylistItemsView(ApiBaseView):
    """Manage items in a playlist"""
    
    def get(self, request, playlist_id):
        """One page of the playlist's tracks, in playlist order"""
        playlist = get_object_or_404(Playlist, playlist_id=playlist_id, owner=request.user)
        return paginated_response(request, playlist.ordered_items(), PlaylistTrackSerializer)
    
    @transaction.atomic
    def post(self, request, playlist_id):
        """Add a track to a playlist"""
        try:
            playlist = get_object_or_404(Playlist.objects.select_for_update(), playlist_id=playlist_id, owner=request.user)
            
            youtube_id = request.data.get('youtube_id')
            if not youtube_id:
                return Response({'error': 'youtube_id is required'}, status=status.HTTP_400_BAD_REQUEST)
            
            # Get the audio track
            audio = get_object_or_404(Audio.objects.select_for_update(), youtube_id=youtube_id, owner=request.user)
            
            # Check if already in playlist
            if PlaylistItem.objects.filter(playlist=playlist, audio=audio).exists():
                return Response({'error': 'Track already in playlist'}, status=status.HTTP_400_BAD_REQUEST)
            
            # Get next position
            max_position = playlist.owned_items().aggregate(Max('position'))['position__max']
            next_position = (max_position or 0) + 1
            
            # Add to playlist
            item = PlaylistItem.objects.create(
                playlist=playlist,
                audio=audio,
                position=next_position
            )
            
            playlist.refresh_member(item, created=True)
            
            from audio.serializers import AudioSerializer
            return Response({
                'id': item.id,
                'position': item.position,
                'added_date': item.added_date,
                'audio': AudioSerializer(item.audio).data
            }, status=status.HTTP_201_CREATED)
        except Http404:
            raise
        except Exception as e:
            transaction.set_rollback(True)
            logger.exception(f"Error adding track to playlist {playlist_id}: {str(e)}")
            return Response({'error': 'Failed to add track to playlist'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    
    def delete(self, request, playlist_id):
        """Remove a track from a playlist"""
        playlist = get_object_or_404(Playlist, playlist_id=playlist_id, owner=request.user)
        
        youtube_id = request.data.get('youtube_id')
        if not youtube_id:
            return Response({'error': 'youtube_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        # Get the audio track
        audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
        
        # Remove from playlist
        deleted, _ = PlaylistItem.objects.filter(playlist=playlist, audio=audio).delete()
        
        if deleted == 0:
            return Response({'error': 'Track not in playlist'}, status=status.HTTP_404_NOT_FOUND)
        
        return Response(status=status.HTTP_204_NO_CONTENT)


class TrackPlaylistsView(ApiBaseView):
    """Find which playlists contain a specific track"""
    
    def get(self, request, youtube_id):
        """Get all playlists that contain a specific track"""
        try:
            # Get the audio track
            audio = get_object_or_404(Audio, youtube_id=youtube_id, owner=request.user)
            
            # Find all playlists containing this track
            playlist_items = PlaylistItem.objects.filter(
                audio=audio,
                playlist__owner=request.user
            ).select_related('playlist').annotate(
                owned_count=Count('playlist__items', filter=Q(playlist__items__audio__owner=request.user)),
            ).order_by('position', 'id')
            
            playlists = []
            for item in playlist_items:
                playlists.append({
                    'id': item.playlist.id,
                    'playlist_id': item.playlist.playlist_id,
                    'title': item.playlist.title,
                    'playlist_type': item.playlist.playlist_type,
                    'thumbnail_url': item.playlist.artwork_url,
                    'item_count': item.playlist.item_count if item.playlist.syncs_with_youtube else item.owned_count,
                    'position': item.position,
                })
            
            return Response({'data': playlists})
        except Http404:
            raise
        except Exception as e:
            logger.exception(f"Error finding playlists for track {youtube_id}: {str(e)}")
            return Response({'error': 'Failed to find playlists for track'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# One in-flight export per user at a time (best-effort cache lock); the timeout is a
# safety release in case a worker dies mid-export.
_EXPORT_LOCK_TIMEOUT_SECONDS = 900

_ZIP_CONTENT_TYPE = 'application/zip'
_OMITTED_COUNT_HEADER = 'X-Export-Omitted'
_WARNED_COUNT_HEADER = 'X-Export-Warned'


class PlaylistExportView(ApiBaseView):
    """Export all downloaded tracks in a playlist as a single ZIP (F13)."""
    permission_classes = [AuthenticatedOwnerAccess]

    def post(self, request, playlist_id):
        """Convert each downloaded track to the requested format and stream a ZIP."""
        from django.conf import settings
        from audio.export import exportable_playlist_tracks, sanitize_export_filename, write_playlist_zip
        from contextlib import ExitStack
        from audio.export_limits import (
            ExportRefused,
            stream_export,
            storage_failure,
            check_playlist_budget,
            start_export,
            release_slot,
            reserve,
        )
        from audio.models_export import ACTIVE_STATUSES, ExportJob
        from audio.serializers import EXPORT_OPTIONS_ERROR, ExportOptionsSerializer
        from audio.tasks import build_playlist_export

        playlist = get_object_or_404(Playlist, playlist_id=playlist_id, owner=request.user)

        options = ExportOptionsSerializer(data=request.data)
        if not options.is_valid():
            return Response({'error': EXPORT_OPTIONS_ERROR}, status=status.HTTP_400_BAD_REQUEST)
        target_format = options.validated_data['format']

        exportable = exportable_playlist_tracks(playlist, MAX_EXPORT_TRACKS)

        if not exportable:
            return Response(
                {'error': 'Playlist has no downloaded tracks to export'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if len(exportable) > MAX_EXPORT_TRACKS:
            return Response(
                {'error': f'Playlist too large to export (limit is {MAX_EXPORT_TRACKS} tracks).'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            estimated_bytes = check_playlist_budget(exportable, options.validated_data)
        except ExportRefused as refused:
            return Response({'error': refused.message}, status=refused.status)

        busy_message = 'An export is already in progress. Please wait for it to finish.'

        def refused_or_queued():
            """The response when this export does not run in this request, or None when it does."""
            if ExportJob.objects.filter(owner=request.user, status__in=ACTIVE_STATUSES).exists():
                return Response({'error': busy_message}, status=status.HTTP_429_TOO_MANY_REQUESTS)
            if estimated_bytes <= settings.EXPORT_SYNC_MAX_BYTES:
                return None
            job = ExportJob.objects.create(
                owner=request.user,
                playlist=playlist,
                options=options.validated_data,
                tracks_total=len(exportable),
            )
            transaction.on_commit(lambda: build_playlist_export.delay(str(job.pk)))
            return Response({'job_id': str(job.pk), 'status': job.status}, status=status.HTTP_202_ACCEPTED)

        # One export per account at a time. The lock is taken before the check for an active
        # job, so two requests cannot both pass it. A queued job blocks the next request by
        # its own row, so the lock is released as soon as that exists; a synchronous export
        # has no row and holds the lock until it has finished.
        lock_key = f'playlist_export_lock:{request.user.id}'
        try:
            with ExitStack() as stack:
                lease = reserve(lock_key, _EXPORT_LOCK_TIMEOUT_SECONDS)
                if not lease:
                    return Response({'error': busy_message}, status=status.HTTP_429_TOO_MANY_REQUESTS)
                stack.callback(release_slot, lease)
                early_response = refused_or_queued()
                if early_response is not None:
                    return early_response

                scratch = start_export(stack)
                outcome = write_playlist_zip(
                    exportable, options.validated_data, scratch,
                    sanitize_export_filename(playlist.title, playlist.playlist_id),
                )
                if outcome.exported_count == 0:
                    return Response(
                        {'error': 'No tracks could be exported'},
                        status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    )
                return stream_export(stack, outcome.path, _ZIP_CONTENT_TYPE, {
                    _OMITTED_COUNT_HEADER: str(len(outcome.omitted)),
                    _WARNED_COUNT_HEADER: str(len(outcome.warnings)),
                })
        except ExportRefused as refused:
            return Response({'error': refused.message}, status=refused.status)
        except OSError as error:
            failure = storage_failure(error)
            return Response({'error': failure.message}, status=failure.status)
