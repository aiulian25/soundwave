"""Channel serializers"""

from django.core.validators import URLValidator
from rest_framework import serializers
from channel.models import Channel
from common.youtube_urls import parse_channel_reference
from download.models import DownloadQueue, outstanding_counts


# Allowed per-channel sync depths (0 = entire channel history). The allow-list bounds
# how many videos a single sync can request, preventing an oversized YouTube fetch.
ALLOWED_SYNC_DEPTHS = (0, 25, 50, 100, 200)


class ChannelSubscribeSerializer(serializers.Serializer):
    """Channel subscription from a URL or stable channel ID."""
    url = serializers.CharField(max_length=URLValidator.max_length, help_text="YouTube channel URL or ID")

    def validate_url(self, value):
        try:
            return parse_channel_reference(value)
        except ValueError as exc:
            raise serializers.ValidationError("Invalid YouTube channel URL or ID") from exc


class ChannelSyncDepthSerializer(serializers.Serializer):
    """Validate a per-channel sync-depth update (0 = all history)."""
    sync_depth = serializers.IntegerField(min_value=0)

    def validate_sync_depth(self, value):
        if value not in ALLOWED_SYNC_DEPTHS:
            raise serializers.ValidationError(
                f"sync_depth must be one of {ALLOWED_SYNC_DEPTHS}"
            )
        return value


class ChannelSerializer(serializers.ModelSerializer):
    """Channel serializer"""
    status_display = serializers.CharField(source='get_sync_status_display', read_only=True)
    remote_total = serializers.IntegerField(source='video_count', read_only=True)
    local_available = serializers.IntegerField(source='downloaded_count', read_only=True)
    progress_percent = serializers.SerializerMethodField()

    class Meta:
        model = Channel
        exclude = ['window_depth', 'refresh_token', 'consecutive_invalid_failures']
        read_only_fields = ['created_date', 'last_refreshed']
    
    def get_progress_percent(self, obj):
        """Share of the last complete window with a local file at scan time."""
        if obj.window_depth != obj.sync_depth or not obj.window_total:
            return 0
        return obj.window_available * 100 // obj.window_total

    def to_representation(self, instance):
        queue_rows = DownloadQueue.objects.filter(owner_id=instance.owner_id, source_channel_id=instance.channel_id)
        data = super().to_representation(instance)
        if instance.window_depth != instance.sync_depth:
            # Keep progress_percent numeric for older clients. Null counts mean
            # the newly selected depth hasn't been verified yet.
            data.update(window_available=None, window_total=None)
        return {
            **data,
            'channel_thumbnail': instance.artwork_url,
            **outstanding_counts(queue_rows),
        }


class ChannelListSerializer(serializers.Serializer):
    """Channel list response"""
    data = ChannelSerializer(many=True)
    paginate = serializers.BooleanField(default=True)
