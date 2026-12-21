"""Download API views"""

from django.db.models import Count
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from download.broker_room import download_message_room
from download.claims import QueueLimitReached, queue_requested_downloads, requeue_for_manual_retry
from download.cookie_health import cookie_health
from download.models import DownloadQueue
from download.serializers import DownloadQueueSerializer, AddToDownloadSerializer
from common.permissions import WithinQuotaLimits
from common.views import ApiBaseView, AuthenticatedOwnerAccess

# The most rows one response carries, whatever the filter. The activity centre polls
# filter=all every few seconds and never renders 'ignored' tombstones, so it leaves them out.
ACTIVITY_FEED_LIMIT = 200
OFFSET_PARAMETER = 'offset'
NEWEST_FIRST = ('-added_date', '-id')
QUEUE_ORDER = (*DownloadQueue._meta.ordering, 'id')


class DownloadListView(ApiBaseView):
    """Download queue list endpoint"""
    permission_classes = [AuthenticatedOwnerAccess, WithinQuotaLimits]

    def get(self, request):
        """Get download queue, at most ACTIVITY_FEED_LIMIT rows at a time.

        filter=<status> narrows by status; filter=all covers every status but 'ignored'.
        `next_offset` is the `offset` that continues the list, or null at its end.
        """
        status_filter = request.query_params.get('filter', 'pending')
        offset = serializers.IntegerField(min_value=0).run_validation(request.query_params.get(OFFSET_PARAMETER, 0))
        queryset = DownloadQueue.objects.filter(owner=request.user)
        if status_filter and status_filter != 'all':
            queryset = queryset.filter(status=status_filter).order_by(*QUEUE_ORDER)
        else:
            queryset = queryset.exclude(status='ignored').order_by(*NEWEST_FIRST)

        # One row more than a page holds says whether another page follows, without a count.
        rows = list(queryset[offset:offset + ACTIVITY_FEED_LIMIT + 1])
        has_more = len(rows) > ACTIVITY_FEED_LIMIT
        serializer = DownloadQueueSerializer(rows[:ACTIVITY_FEED_LIMIT], many=True)
        next_offset = offset + ACTIVITY_FEED_LIMIT if has_more else None
        return Response({'data': serializer.data, 'next_offset': next_offset})

    def post(self, request):
        """Add to download queue and optionally auto-start downloads"""
        serializer = AddToDownloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        auto_start = serializer.validated_data.get('auto_start', False)

        try:
            rows, rows_to_start = queue_requested_downloads(
                request.user, serializer.validated_data['urls'], auto_start,
            )
        except QueueLimitReached as refusal:
            raise PermissionDenied(str(refusal)) from refusal

        from task.tasks import download_audio_task
        for row in rows_to_start[:download_message_room()]:
            download_audio_task.delay(row.id)

        response_serializer = DownloadQueueSerializer(rows, many=True)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)

    def delete(self, request):
        """Clear download queue. Removing a row also cancels any worker running it."""
        status_filter = request.query_params.get('filter', 'pending')
        queryset = DownloadQueue.objects.filter(owner=request.user)
        if status_filter != 'all':
            queryset = queryset.filter(status=status_filter)
        queryset.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class RetryFailedView(ApiBaseView):
    """Retry failed downloads"""
    
    def post(self, request):
        """Retry all failed downloads or a specific one"""
        download_id = request.data.get('id')
        
        if download_id:
            # Retry specific download
            try:
                download = DownloadQueue.objects.get(
                    id=download_id,
                    owner=request.user,
                    status='failed'
                )
                requeue_for_manual_retry(download)

                from task.tasks import download_audio_task
                download_audio_task.delay(download.id)

                return Response({
                    'detail': 'Download queued for retry',
                    'id': download.id
                })
            except DownloadQueue.DoesNotExist:
                return Response(
                    {'error': 'Download not found or not failed'},
                    status=status.HTTP_404_NOT_FOUND
                )
        else:
            # Retry all failed downloads
            failed = DownloadQueue.objects.filter(
                owner=request.user,
                status='failed'
            )
            
            from task.tasks import download_audio_task

            message_room = download_message_room()
            count = 0
            for download in failed:
                requeue_for_manual_retry(download)
                if count < message_room:
                    download_audio_task.delay(download.id)
                count += 1
            
            return Response({
                'detail': f'Queued {count} downloads for retry',
                'count': count
            })


class IgnoreFailedView(ApiBaseView):
    """Dismiss failed downloads so they stop nagging in the activity center.

    Marks them 'ignored' — a permanent tombstone, not a delete. The queue is keyed on
    (owner, url) via get_or_create, so an ignored row also stops a later re-sync from
    re-queuing the same dead video (removed / private / ToS-struck). Never touches the
    downloaded audio: a track grabbed before YouTube removed the source stays put.
    """

    def post(self, request):
        """Ignore all failed downloads, or a specific one by id."""
        download_id = request.data.get('id')

        if download_id:
            try:
                download = DownloadQueue.objects.get(
                    id=download_id,
                    owner=request.user,
                    status='failed',
                )
            except DownloadQueue.DoesNotExist:
                return Response(
                    {'error': 'Download not found or not failed'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            download.status = 'ignored'
            download.save(update_fields=['status'])
            return Response({'detail': 'Download dismissed', 'id': download.id})

        count = DownloadQueue.objects.filter(
            owner=request.user,
            status='failed',
        ).update(status='ignored')
        return Response({'detail': f'Dismissed {count} downloads', 'count': count})


class CookieHealthView(ApiBaseView):
    """Whether downloads can still sign in to YouTube; says nothing else about anyone's downloads"""

    def get(self, request):
        return Response({'state': cookie_health()})


class DownloadStatusView(ApiBaseView):
    """Get comprehensive download status"""
    
    def get(self, request):
        """Get status counts and recent activity"""
        user = request.user
        
        # Get counts by status
        status_counts = DownloadQueue.objects.filter(
            owner=user
        ).values('status').annotate(count=Count('id'))
        
        counts = {item['status']: item['count'] for item in status_counts}
        
        # Get recent activity
        recent = DownloadQueue.objects.filter(
            owner=user
        ).order_by('-added_date')[:10]
        
        serializer = DownloadQueueSerializer(recent, many=True)
        
        return Response({
            'counts': {
                'pending': counts.get('pending', 0),
                'downloading': counts.get('downloading', 0),
                'completed': counts.get('completed', 0),
                'failed': counts.get('failed', 0),
            },
            'total': sum(counts.values()),
            'recent': serializer.data,
        })
