"""Stats serializers"""

from rest_framework import serializers
from stats.models import ListeningHistory, Achievement


MAX_LISTEN_SECONDS = 24 * 60 * 60


class AudioStatsSerializer(serializers.Serializer):
    """Audio statistics"""
    total_count = serializers.IntegerField()
    total_duration = serializers.IntegerField(help_text="Total duration in seconds")
    total_size = serializers.IntegerField(help_text="Total size in bytes")
    total_plays = serializers.IntegerField()


class ChannelStatsSerializer(serializers.Serializer):
    """Channel statistics"""
    total_channels = serializers.IntegerField()
    subscribed_channels = serializers.IntegerField()


class DownloadStatsSerializer(serializers.Serializer):
    """Download statistics"""
    pending = serializers.IntegerField()
    completed = serializers.IntegerField()
    failed = serializers.IntegerField()


class MarkAchievementsSerializer(serializers.Serializer):
    ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=2**63 - 1), required=False,
    )
    all = serializers.BooleanField(required=False)

    def to_internal_value(self, data):
        # DRF normally accepts strings and numbers as booleans. Require explicit JSON.
        if not isinstance(data, dict) or set(data) not in ({'ids'}, {'all'}):
            raise serializers.ValidationError({'detail': 'Supply either ids or all, exclusively.'})
        if 'all' in data and data['all'] is not True:
            raise serializers.ValidationError({'all': 'Expected the boolean true.'})
        if 'ids' in data and (not isinstance(data['ids'], list) or any(type(pk) is not int for pk in data['ids'])):
            raise serializers.ValidationError({'ids': 'Expected a list of positive integer IDs.'})
        return super().to_internal_value(data)


class AchievementSerializer(serializers.ModelSerializer):
    """Achievement serializer"""
    name = serializers.SerializerMethodField()
    icon = serializers.SerializerMethodField()
    description = serializers.SerializerMethodField()
    
    class Meta:
        model = Achievement
        fields = ['id', 'achievement_type', 'name', 'icon', 'description', 'unlocked_at', 'context', 'seen']
    
    def get_name(self, obj):
        details = Achievement.get_achievement_details()
        return details.get(obj.achievement_type, {}).get('name', obj.achievement_type)
    
    def get_icon(self, obj):
        details = Achievement.get_achievement_details()
        return details.get(obj.achievement_type, {}).get('icon', '🏆')
    
    def get_description(self, obj):
        details = Achievement.get_achievement_details()
        return details.get(obj.achievement_type, {}).get('description', '')


class AchievementProgressSerializer(serializers.Serializer):
    """Achievement progress serializer"""
    type = serializers.CharField()
    name = serializers.CharField()
    icon = serializers.CharField()
    description = serializers.CharField()
    threshold = serializers.IntegerField()
    current = serializers.FloatField()
    progress = serializers.IntegerField()
    unlocked = serializers.BooleanField()


class ListeningEventSerializer(serializers.Serializer):
    """One play attempt reported by a client. Older clients send no identity or time."""
    youtube_id = serializers.CharField()
    duration_listened = serializers.IntegerField(min_value=0, max_value=MAX_LISTEN_SECONDS)
    completed = serializers.BooleanField(default=False)
    event_id = serializers.UUIDField(required=False)
    occurred_at = serializers.DateTimeField(required=False)


class ListeningHistorySerializer(serializers.ModelSerializer):
    """Listening history entry"""
    audio_id = serializers.IntegerField(source='audio.id')
    youtube_id = serializers.CharField(source='audio.youtube_id')
    thumbnail_url = serializers.CharField(source='audio.artwork_url', allow_blank=True)
    duration = serializers.IntegerField(source='audio.duration', read_only=True)
    is_favorite = serializers.BooleanField(source='audio.is_favorite', read_only=True)
    
    class Meta:
        model = ListeningHistory
        fields = [
            'id', 'audio_id', 'youtube_id', 'title', 'artist', 
            'channel_name', 'genre', 'thumbnail_url',
            'listened_at', 'duration_listened', 'completed', 'duration', 'is_favorite'
        ]


class TopArtistSerializer(serializers.Serializer):
    """Top artists statistics"""
    artist = serializers.CharField()
    play_count = serializers.IntegerField()
    total_duration = serializers.IntegerField(help_text="Total listening time in seconds")


class TopChannelSerializer(serializers.Serializer):
    """Top channels statistics"""
    channel_name = serializers.CharField()
    play_count = serializers.IntegerField()
    total_duration = serializers.IntegerField(help_text="Total listening time in seconds")


class TopTrackSerializer(serializers.Serializer):
    """Top tracks statistics"""
    title = serializers.CharField()
    artist = serializers.CharField()
    youtube_id = serializers.CharField()
    thumbnail_url = serializers.CharField(allow_blank=True)
    play_count = serializers.IntegerField()
    total_duration = serializers.IntegerField(help_text="Total listening time in seconds")


class ListeningTimeDistributionSerializer(serializers.Serializer):
    """Listening time by hour of day"""
    hour = serializers.IntegerField()
    play_count = serializers.IntegerField()
    total_duration = serializers.IntegerField()


class DailyListeningSerializer(serializers.Serializer):
    """Daily listening statistics"""
    date = serializers.DateField()
    play_count = serializers.IntegerField()
    total_duration = serializers.IntegerField()


class GenreDistributionSerializer(serializers.Serializer):
    """Genre distribution statistics"""
    genre = serializers.CharField()
    play_count = serializers.IntegerField()
    total_duration = serializers.IntegerField()


class ListeningInsightsSerializer(serializers.Serializer):
    """Complete listening insights/analytics"""
    # Summary stats
    total_listening_time = serializers.IntegerField(help_text="Total seconds listened")
    total_tracks_played = serializers.IntegerField()
    total_unique_tracks = serializers.IntegerField()
    total_unique_artists = serializers.IntegerField()
    avg_daily_listening = serializers.IntegerField(help_text="Average daily listening in seconds")
    favorite_hour = serializers.IntegerField(help_text="Most active hour (0-23)", allow_null=True)
    favorite_day = serializers.CharField(help_text="Most active day of week", allow_blank=True)
    longest_streak = serializers.IntegerField(help_text="Longest consecutive days streak")
    current_streak = serializers.IntegerField(help_text="Current consecutive days streak")
    
    # Detailed stats
    top_artists = TopArtistSerializer(many=True)
    top_channels = TopChannelSerializer(many=True)
    top_tracks = TopTrackSerializer(many=True)
    listening_by_hour = ListeningTimeDistributionSerializer(many=True)
    daily_listening = DailyListeningSerializer(many=True)
    genre_distribution = GenreDistributionSerializer(many=True)
    recent_history = ListeningHistorySerializer(many=True)


class YearlyWrappedSerializer(serializers.Serializer):
    """Yearly Wrapped summary - Spotify-style year in review"""
    year = serializers.IntegerField()
    
    # Top stats
    total_minutes_listened = serializers.IntegerField()
    total_tracks_played = serializers.IntegerField()
    total_unique_tracks = serializers.IntegerField()
    total_unique_artists = serializers.IntegerField()
    total_unique_channels = serializers.IntegerField()
    
    # Streaks
    longest_streak = serializers.IntegerField()
    total_listening_days = serializers.IntegerField()
    
    # Rankings
    top_artist = serializers.DictField(allow_null=True)
    top_channel = serializers.DictField(allow_null=True)
    top_track = serializers.DictField(allow_null=True)
    top_5_artists = TopArtistSerializer(many=True)
    top_5_tracks = TopTrackSerializer(many=True)
    
    # Fun facts
    listening_personality = serializers.CharField()
    peak_month = serializers.CharField()
    peak_day_of_week = serializers.CharField()
    peak_hour = serializers.IntegerField(allow_null=True)
    
    # Monthly breakdown
    monthly_minutes = serializers.ListField(child=serializers.DictField())
    
    # Achievements unlocked this year
    achievements_unlocked = serializers.IntegerField()


class ContinueListeningItemSerializer(serializers.Serializer):
    """Track with playback progress for Continue Listening section"""
    id = serializers.IntegerField()
    youtube_id = serializers.CharField()
    title = serializers.CharField()
    artist = serializers.CharField(allow_blank=True)
    channel_name = serializers.CharField()
    duration = serializers.IntegerField()
    thumbnail_url = serializers.CharField(allow_blank=True)
    position = serializers.IntegerField(help_text="Current position in seconds")
    time_left = serializers.IntegerField(help_text="Time remaining in seconds")
    progress_percent = serializers.FloatField(help_text="Progress percentage 0-100")
    last_played = serializers.DateTimeField()


class RecommendationItemSerializer(serializers.Serializer):
    """Track recommendation for Made For You section"""
    id = serializers.IntegerField()
    youtube_id = serializers.CharField()
    title = serializers.CharField()
    artist = serializers.CharField(allow_blank=True)
    channel_name = serializers.CharField()
    duration = serializers.IntegerField()
    thumbnail_url = serializers.CharField(allow_blank=True)
    tag = serializers.CharField(help_text="FOR_YOU, DISCOVER, OTHER, THROWBACK")
    reason = serializers.CharField(help_text="Why this is recommended")


class RecentlyPlayedItemSerializer(serializers.Serializer):
    """Recently played track"""
    id = serializers.IntegerField()
    youtube_id = serializers.CharField()
    title = serializers.CharField()
    artist = serializers.CharField(allow_blank=True)
    channel_name = serializers.CharField()
    duration = serializers.IntegerField()
    thumbnail_url = serializers.CharField(allow_blank=True)
    played_at = serializers.DateTimeField()


class RecentlyAddedItemSerializer(serializers.Serializer):
    """Recently added track"""
    id = serializers.IntegerField()
    youtube_id = serializers.CharField()
    title = serializers.CharField()
    artist = serializers.CharField(allow_blank=True)
    channel_name = serializers.CharField()
    duration = serializers.IntegerField()
    thumbnail_url = serializers.CharField(allow_blank=True)
    downloaded_date = serializers.DateTimeField()


class HomepageDataSerializer(serializers.Serializer):
    """Complete homepage data"""
    continue_listening = ContinueListeningItemSerializer(many=True)
    made_for_you = RecommendationItemSerializer(many=True)
    recently_played = RecentlyPlayedItemSerializer(many=True)
    recently_added = RecentlyAddedItemSerializer(many=True)


class WidgetStatsSerializer(serializers.Serializer):
    """
    Widget statistics for external dashboards (TubeArchivist-compatible format).
    Returns stats that can be consumed by homepage widgets like Homepage dashboard.
    """
    downloads = serializers.IntegerField(help_text="Total completed downloads")
    audio = serializers.IntegerField(help_text="Total audio files in library")
    channels = serializers.IntegerField(help_text="Total subscribed channels")
    playlists = serializers.IntegerField(help_text="Total playlists")
    
    # Extended stats (optional, not in TubeArchivist but useful)
    pending_downloads = serializers.IntegerField(required=False, help_text="Pending downloads in queue")
    total_duration = serializers.IntegerField(required=False, help_text="Total library duration in seconds")
    total_size_bytes = serializers.IntegerField(required=False, help_text="Total library size in bytes")
    storage_used_gb = serializers.FloatField(required=False, help_text="Storage used in GB")
