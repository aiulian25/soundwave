"""Playlist serializers"""

from django.db.models import Count, Q
from rest_framework import serializers
from audio.serializers import AudioSerializer
from download.models import DownloadQueue, outstanding_counts
from playlist.identifiers import routable_playlist_id
from playlist.models import SAME_OWNER, Playlist, PlaylistItem
import re


class PlaylistSubscribeSerializer(serializers.Serializer):
    """Playlist subscription from URL"""
    url = serializers.URLField(required=True, help_text="YouTube playlist URL")

    def validate_url(self, value):
        """Extract playlist ID from URL"""
        # Match YouTube playlist URL patterns
        patterns = [
            r'[?&]list=([a-zA-Z0-9_-]+)',
            r'playlist\?list=([a-zA-Z0-9_-]+)',
        ]
        
        for pattern in patterns:
            match = re.search(pattern, value)
            if match and routable_playlist_id(match.group(1)):
                return match.group(1)
        
        # If it's just a playlist ID
        if routable_playlist_id(value) and len(value) >= 13 and value.startswith(('PL', 'UU', 'LL', 'RD')):
            return value
            
        raise serializers.ValidationError("Invalid YouTube playlist URL")


class PlaylistSerializer(serializers.ModelSerializer):
    """Playlist serializer"""
    item_count = serializers.IntegerField(read_only=True)
    remote_total = serializers.IntegerField(read_only=True)
    local_available = serializers.IntegerField(source='downloaded_count', read_only=True)
    progress_percent = serializers.IntegerField(read_only=True)
    status_display = serializers.CharField(source='get_sync_status_display', read_only=True)

    class Meta:
        model = Playlist
        exclude = ['remote_video_ids', 'refresh_token', 'listing_token']
        read_only_fields = ['owner', 'created_date', 'last_updated', 'last_refresh', 'remote_unavailable_count']

    def to_representation(self, instance):
        # A cached total may include another library's contribution until a recount.
        owned = SAME_OWNER & Q(audio__owner_id=instance.owner_id)
        counts = instance.items.aggregate(
            total=Count('pk'), owned=Count('pk', filter=owned),
            available=Count('pk', filter=owned & Q(file_available=True)),
        )
        consistent = counts['total'] == counts['owned']
        downloaded = instance.downloaded_count if consistent else counts['available']
        total = instance.item_count if consistent or instance.syncs_with_youtube else counts['owned']
        obtainable = total - instance.remote_unavailable_count
        queue_rows = DownloadQueue.objects.filter(owner_id=instance.owner_id, youtube_id__in=instance.remote_video_ids)
        return {
            **super().to_representation(instance),
            'item_count': counts['owned'],
            'downloaded_count': downloaded,
            'local_available': downloaded,
            'progress_percent': min(100, int((downloaded / obtainable) * 100)) if obtainable > 0 else 0,
            'thumbnail_url': instance.artwork_url,
            **outstanding_counts(queue_rows),
        }


class PlaylistTrackSerializer(serializers.ModelSerializer):
    """One row of a playlist as its page shows it: the place in the list and the track itself"""
    audio = AudioSerializer(read_only=True)
    file_available = serializers.BooleanField(source='audio.downloaded', read_only=True)

    class Meta:
        model = PlaylistItem
        fields = ['id', 'position', 'added_date', 'audio', 'file_available']


class PlaylistItemSerializer(serializers.ModelSerializer):
    """Playlist item serializer"""

    class Meta:
        model = PlaylistItem
        exclude = ['file_available']
        read_only_fields = ['added_date']
