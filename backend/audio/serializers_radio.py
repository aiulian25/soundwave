"""Serializers for Smart Radio / Auto-DJ"""

from rest_framework import serializers
from audio.models_radio import RadioSession, RadioTrackFeedback
from audio.models import Audio
from audio.radio_features import ENERGY_CURVES


class RadioSettingsSerializer(serializers.Serializer):
    variety_level = serializers.IntegerField(required=False, min_value=0, max_value=100)
    max_history_size = serializers.IntegerField(required=False, min_value=10, max_value=200)
    reset_learning = serializers.BooleanField(required=False)

    def validate_reset_learning(self, value):
        if 'reset_learning' in self.initial_data and not isinstance(self.initial_data['reset_learning'], bool):
            raise serializers.ValidationError('Expected a JSON boolean.')
        return value


class RadioSessionSerializer(serializers.ModelSerializer):
    """Serializer for radio session data"""
    
    seed_track = serializers.SerializerMethodField()
    tracks_played = serializers.IntegerField(source='selection_count', read_only=True)
    tracks_skipped = serializers.IntegerField(source='skip_count', read_only=True)
    
    class Meta:
        model = RadioSession
        fields = [
            'mode',
            'seed_youtube_id',
            'seed_channel_id',
            'seed_title',
            'seed_artist',
            'is_active',
            'current_youtube_id',
            'variety_level',
            'started_at',
            'updated_at',
            'seed_track',
            'tracks_played',
            'tracks_skipped',
        ]
        read_only_fields = ['started_at', 'updated_at', 'seed_track', 'tracks_played', 'tracks_skipped']
    
    def get_seed_track(self, obj):
        """Get details of the seed track"""
        if not obj.seed_youtube_id:
            return None
        try:
            audio = Audio.objects.get(youtube_id=obj.seed_youtube_id, owner=obj.user)
            return {
                'id': audio.id,
                'youtube_id': audio.youtube_id,
                'title': audio.title,
                'artist': audio.artist or audio.channel_name,
                'thumbnail_url': audio.artwork_url,
                'cover_art_url': audio.cover_artwork_url,
            }
        except Audio.DoesNotExist:
            return None


class StartRadioSerializer(serializers.Serializer):
    """Serializer for starting a new radio session"""
    
    mode = serializers.ChoiceField(
        choices=RadioSession.RADIO_MODE_CHOICES,
        default='track'
    )
    seed_youtube_id = serializers.CharField(max_length=50, required=False, allow_blank=True)
    seed_channel_id = serializers.CharField(max_length=50, required=False, allow_blank=True)
    variety_level = serializers.IntegerField(min_value=0, max_value=100, default=50)
    curve = serializers.ChoiceField(choices=ENERGY_CURVES, required=False, allow_blank=True)

    def validate(self, data):
        mode = data.get('mode', 'track')

        if mode == 'track' and not data.get('seed_youtube_id'):
            raise serializers.ValidationError({
                'seed_youtube_id': 'Required for track-based radio'
            })

        if mode == 'artist' and not data.get('seed_channel_id'):
            raise serializers.ValidationError({
                'seed_channel_id': 'Required for artist-based radio'
            })

        if mode == 'sonic' and not data.get('seed_youtube_id'):
            raise serializers.ValidationError({
                'seed_youtube_id': 'Required for sonic-similarity radio'
            })

        return data


SKIPPED_FEEDBACK = 'skipped'
POSITIVE_FEEDBACK_TYPES = [
    feedback_type for feedback_type, _label in RadioTrackFeedback.FEEDBACK_CHOICES if feedback_type != SKIPPED_FEEDBACK
]
DEFAULT_POSITIVE_FEEDBACK = 'played'
# The durations are stored in 32-bit integer columns.
LARGEST_STORED_SECONDS = 2 ** 31 - 1


class RadioSkipSerializer(serializers.Serializer):
    """Which track was skipped, and how far into it."""

    youtube_id = serializers.CharField(max_length=RadioTrackFeedback._meta.get_field('youtube_id').max_length)
    listen_duration = serializers.IntegerField(min_value=0, max_value=LARGEST_STORED_SECONDS, default=0)
    track_duration = serializers.IntegerField(min_value=0, max_value=LARGEST_STORED_SECONDS, default=0)


class RadioLikeSerializer(RadioSkipSerializer):
    """Positive feedback only: a skip is reported to its own endpoint, which learns the opposite."""

    feedback_type = serializers.ChoiceField(choices=POSITIVE_FEEDBACK_TYPES, default=DEFAULT_POSITIVE_FEEDBACK)


class RadioNextTrackResponseSerializer(serializers.Serializer):
    """Response serializer for the next track endpoint"""
    
    track = serializers.DictField()
    queue_position = serializers.IntegerField()
    total_played = serializers.IntegerField()
    radio_mode = serializers.CharField()
    seed_title = serializers.CharField()
    reason = serializers.CharField()  # Why this track was chosen
