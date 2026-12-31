"""Channel API views"""

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.response import Response
from audio.artwork_archive import CHANNEL
from audio.views import audio_list_page, compact_audio, kept_artwork_response
from channel.models import Channel, REENABLED_SUBSCRIPTION_STATE
from channel.serializers import ChannelSerializer, ChannelSyncDepthSerializer
from download.claims import cancel_unfinished_downloads
from common.pagination import paginated_response
from common.search import matching, search_term
from common.subscription_requests import open_request
from common.views import ApiBaseView, AuthenticatedOwnerAccess


CHANNEL_SEARCH_FIELDS = ('channel_name',)
# A subscription the sync switched off still holds a slot and needs its owner, so it stays listed.
LISTED_SUBSCRIPTIONS = Q(subscribed=True) | Q(auto_disabled=True)


class ChannelListView(ApiBaseView):
    """Channel list endpoint"""
    permission_classes = [AuthenticatedOwnerAccess]

    def get(self, request):
        """Get channel list"""
        channels = self.filter_owned(Channel.objects.filter(LISTED_SUBSCRIPTIONS)).order_by('channel_name', 'pk')
        channels = matching(channels, search_term(request), CHANNEL_SEARCH_FIELDS)
        return paginated_response(request, channels, ChannelSerializer)

    def post(self, request):
        """Subscribe to channel - TubeArchivist pattern with Celery task"""
        from channel.serializers import ChannelSubscribeSerializer
        import logging
        import os
        logger = logging.getLogger(__name__)
        
        # Debug logging only if explicitly enabled
        if os.environ.get('DEBUG_LOGGING', '').lower() == 'true':
            logger.debug(f"Channel subscribe - User: {request.user}")
        
        # Check channel quota
        if not request.user.can_add_channel:
            logger.error(f"User exceeded channel limit: {request.user.max_channels}")
            return Response(
                {'error': f'Channel limit reached. Maximum {request.user.max_channels} channels allowed.'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        # Validate URL
        url_serializer = ChannelSubscribeSerializer(data=request.data)
        url_serializer.is_valid(raise_exception=True)
        reference = url_serializer.validated_data['url']
        
        # Trigger async Celery task (TubeArchivist pattern)
        from task.tasks import subscribe_to_channel
        request_id = open_request(request.user.id)
        task = subscribe_to_channel.delay(request.user.id, reference, request_id)
        
        return Response(
            {
                'message': 'Channel subscription task started',
                'task_id': str(task.id),
                'request_id': request_id,
            },
            status=status.HTTP_202_ACCEPTED
        )


class ChannelDetailView(ApiBaseView):
    """Channel detail endpoint"""
    permission_classes = [AuthenticatedOwnerAccess]

    def get(self, request, channel_id):
        """An explicit page selects the v2 embed. Legacy players queue the entire v1 array."""
        from audio.models import Audio
        from audio.serializers import AudioSerializer, CompactAudioSerializer

        channel = get_object_or_404(Channel, channel_id=channel_id, owner=request.user)
        tracks = Audio.objects.filter(owner=request.user, channel_id=channel.channel_id)
        data = ChannelSerializer(channel).data
        if 'page' in request.query_params:
            page = audio_list_page(request, tracks, compact=True).data
            # "Go to channel" can point well beyond the first page. Resolve
            # that one track separately so it never moves the queue boundary.
            highlight = request.query_params.get('highlight')
            if highlight and highlight.isprintable() and page['page'] == 1 and page['next'] and not any(
                row['youtube_id'] == highlight for row in page['data']
            ):
                target = compact_audio(tracks).filter(youtube_id=highlight).first()
                if target:
                    data['highlighted_audio'] = CompactAudioSerializer(target).data
            return Response({
                **data, 'audio_version': 2, 'audio_files': page['data'], 'audio_count': page['count'],
                'page': page['page'], 'page_size': page['page_size'], 'next': page['next'],
            })

        files = AudioSerializer(tracks.order_by('-published_date', 'pk'), many=True).data
        return Response({**data, 'audio_version': 1, 'audio_files': files, 'audio_count': len(files)})

    def patch(self, request, channel_id):
        """Update per-channel sync settings (currently the sync depth)."""
        channel = get_object_or_404(Channel, channel_id=channel_id, owner=request.user)
        serializer = ChannelSyncDepthSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        channel.sync_depth = serializer.validated_data['sync_depth']
        channel.save(update_fields=['sync_depth'])
        return Response(ChannelSerializer(channel).data)

    def delete(self, request, channel_id):
        """Unsubscribe: stops syncing and cancels unfinished work; its tracks stay in the library"""
        with transaction.atomic():
            channel = get_object_or_404(
                Channel.objects.select_for_update(), channel_id=channel_id, owner=request.user,
            )
            cancel_unfinished_downloads(request.user, source_channel_id=channel.channel_id)
            channel.delete()
        
        return Response({
            'message': 'Unsubscribed from channel. Its tracks were kept.'
        }, status=status.HTTP_200_OK)


class ChannelArtworkView(ApiBaseView):
    """A channel's picture, served from this server"""
    permission_classes = [AuthenticatedOwnerAccess]

    def get(self, request, channel_id):
        channel = get_object_or_404(Channel, channel_id=channel_id, owner=request.user)
        return kept_artwork_response(CHANNEL, channel)


class ChannelSyncView(ApiBaseView):
    """Trigger an immediate sync (deep backfill) for a single channel."""
    permission_classes = [AuthenticatedOwnerAccess]

    def post(self, request, channel_id):
        """Queue a sync for the channel using its stored sync_depth."""
        channel = get_object_or_404(Channel, channel_id=channel_id, owner=request.user)

        if channel.sync_status == 'syncing':
            return Response(
                {'message': 'Channel is already syncing'},
                status=status.HTTP_409_CONFLICT
            )

        from task.tasks import download_channel_task
        task = download_channel_task.delay(channel.id)
        return Response(
            {'message': 'Channel sync started', 'task_id': str(task.id)},
            status=status.HTTP_202_ACCEPTED
        )


class ChannelResumeView(ApiBaseView):
    """Put an auto-disabled subscription back to work when its owner asks, and sync it once."""
    permission_classes = [AuthenticatedOwnerAccess]

    def post(self, request, channel_id):
        with transaction.atomic():
            channel = get_object_or_404(
                Channel.objects.select_for_update(), channel_id=channel_id, owner=request.user,
            )
            if not channel.auto_disabled:
                return Response(
                    {'message': 'Channel is not auto-disabled'},
                    status=status.HTTP_409_CONFLICT
                )
            Channel.objects.filter(pk=channel.pk).update(**REENABLED_SUBSCRIPTION_STATE)

        from task.tasks import download_channel_task, notify_initial_sync
        task = notify_initial_sync(download_channel_task, channel)
        if task is None:
            return Response({
                'message': 'Channel subscription resumed. Initial sync deferred until periodic sync.',
                'sync_deferred': True, 'task_id': None,
            }, status=status.HTTP_202_ACCEPTED)
        return Response(
            {'message': 'Channel subscription resumed', 'task_id': str(task.id)},
            status=status.HTTP_202_ACCEPTED
        )
