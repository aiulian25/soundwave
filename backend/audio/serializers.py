"""Audio serializers"""

from rest_framework import serializers
from audio.export import EXPORT_QUALITIES, SUPPORTED_EXPORT_FORMATS
from audio.models import HIGHEST_RATING, UNRATED, Audio, AudioProgress

EXPORT_OPTIONS_ERROR = 'Invalid export options. Formats: mp3, flac. Qualities: high, medium, low, original.'


class ExportOptionsSerializer(serializers.Serializer):
    """What one export was asked to produce."""
    format = serializers.CharField(default='mp3')
    quality = serializers.ChoiceField(choices=EXPORT_QUALITIES, default='high')
    embed_lyrics = serializers.BooleanField(default=True)
    embed_artwork = serializers.BooleanField(default=True)
    artwork_id = serializers.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    artwork_url = serializers.CharField(required=False, allow_blank=True, default='')

    def validate_format(self, value):
        normalized = value.lower()
        if normalized not in SUPPORTED_EXPORT_FORMATS:
            raise serializers.ValidationError(EXPORT_OPTIONS_ERROR)
        return normalized


class MetadataText(serializers.CharField):
    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail('invalid')
        return super().to_internal_value(data)


def metadata_text(field):
    return MetadataText(max_length=Audio._meta.get_field(field).max_length, allow_blank=True, trim_whitespace=False)


class MetadataEditSerializer(serializers.Serializer):
    """Partial edits must fit PostgreSQL even when the server runs SQLite."""
    artist = metadata_text('artist')
    album = metadata_text('album')
    genre = metadata_text('genre')
    musicbrainz_id = metadata_text('musicbrainz_id')
    source = metadata_text('metadata_source')
    cover_art_url = serializers.URLField(max_length=Audio._meta.get_field('cover_art_url').max_length, allow_blank=True)
    year = serializers.IntegerField(allow_null=True, min_value=-(2**31), max_value=2**31 - 1)
    track_number = serializers.IntegerField(allow_null=True, min_value=-(2**31), max_value=2**31 - 1)


class AudioSerializer(serializers.ModelSerializer):
    """Audio file serializer"""

    class Meta:
        model = Audio
        fields = [
            'id', 'youtube_id', 'title', 'description', 'channel_id',
            'channel_name', 'duration', 'file_path', 'file_size', 'downloaded',
            'thumbnail_url', 'published_date', 'downloaded_date',
            'view_count', 'like_count', 'audio_format', 'bitrate',
            'chapters', 'loudness_lufs',
            'play_count', 'last_played', 'is_favorite', 'rating',
            # Enhanced metadata fields
            'artist', 'album', 'year', 'genre', 'track_number',
            'cover_art_url', 'musicbrainz_id', 'metadata_source', 'metadata_updated'
        ]
        read_only_fields = ['id', 'downloaded_date', 'play_count', 'last_played', 'chapters', 'loudness_lufs', 'rating']

    def to_representation(self, instance):
        # Clients get this server's copy of the artwork; the stored links are where it came from.
        data = super().to_representation(instance)
        data['thumbnail_url'] = instance.artwork_url
        data['cover_art_url'] = instance.cover_artwork_url
        return data


class CompactAudioSerializer(AudioSerializer):
    """Keep queue and menu fields. The player fetches full details for the current track."""
    has_multiple_chapters = serializers.BooleanField(read_only=True)

    class Meta(AudioSerializer.Meta):
        fields = [
            field for field in AudioSerializer.Meta.fields if field not in ('description', 'chapters')
        ] + ['has_multiple_chapters']


class RatingSerializer(serializers.Serializer):
    """The stars a track is given; UNRATED takes the rating away."""
    rating = serializers.IntegerField(min_value=UNRATED, max_value=HIGHEST_RATING)


class AudioListSerializer(serializers.Serializer):
    """Audio list response"""
    data = AudioSerializer(many=True)
    paginate = serializers.BooleanField(default=True)


class AudioProgressSerializer(serializers.ModelSerializer):
    """Audio progress serializer"""

    class Meta:
        model = AudioProgress
        fields = ['id', 'audio', 'position', 'completed', 'last_updated']
        read_only_fields = ['id', 'last_updated']


class AudioProgressUpdateSerializer(serializers.Serializer):
    """Update audio progress"""
    position = serializers.IntegerField(min_value=0)
    completed = serializers.BooleanField(default=False)
    writer_id = serializers.UUIDField(default=None)
    play_number = serializers.IntegerField(min_value=1, max_value=2**31 - 1, default=None)
    sequence = serializers.IntegerField(min_value=1, max_value=2**31 - 1, default=None)

    def validate(self, attrs):
        order = (attrs['writer_id'], attrs['play_number'], attrs['sequence'])
        if any(order) and not all(order):
            raise serializers.ValidationError('Supply writer_id, play_number and sequence together.')
        return attrs


class AudioListQuerySerializer(serializers.Serializer):
    """Query parameters for audio list"""
    channel = serializers.CharField(required=False)
    playlist = serializers.CharField(required=False)
    status = serializers.ChoiceField(
        choices=['played', 'unplayed', 'continue'],
        required=False
    )
    sort = serializers.ChoiceField(
        choices=['published', 'downloaded', 'views', 'likes', 'duration'],
        default='published'
    )
    order = serializers.ChoiceField(
        choices=['asc', 'desc'],
        default='desc'
    )


class PlayerSerializer(serializers.Serializer):
    """Audio player data"""
    audio = AudioSerializer()
    progress = AudioProgressSerializer(required=False)
    stream_url = serializers.URLField()
