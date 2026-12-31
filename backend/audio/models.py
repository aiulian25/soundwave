"""Audio models"""

import os
import logging
from django.db import models
from django.contrib.auth import get_user_model
from audio.storage_service import remove_after_commit
from common.media_files import available_media_path

User = get_user_model()
logger = logging.getLogger(__name__)


UNRATED = 0
HIGHEST_RATING = 5

# The canonical address; the same view is also reachable under /api/v1/.
ARTWORK_PATH_TEMPLATE = '/api/audio/{youtube_id}/artwork/'


def artwork_path(youtube_id):
    """Where clients load a track's artwork: always this server, never the host it came from."""
    return ARTWORK_PATH_TEMPLATE.format(youtube_id=youtube_id) if youtube_id else ''


class Audio(models.Model):
    """Audio file model"""
    # User isolation
    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='audio_files',
        help_text="User who owns this audio file"
    )
    
    youtube_id = models.CharField(max_length=50, db_index=True)
    title = models.CharField(max_length=500)
    description = models.TextField(blank=True)
    channel_id = models.CharField(max_length=50, db_index=True)
    channel_name = models.CharField(max_length=200)
    duration = models.IntegerField(help_text="Duration in seconds")
    file_path = models.CharField(max_length=500)
    file_size = models.BigIntegerField(help_text="File size in bytes")
    thumbnail_url = models.URLField(max_length=500, blank=True)
    published_date = models.DateTimeField()
    downloaded_date = models.DateTimeField(auto_now_add=True)
    view_count = models.BigIntegerField(default=0)
    like_count = models.BigIntegerField(default=0)
    audio_format = models.CharField(max_length=20, default='m4a')
    bitrate = models.IntegerField(null=True, blank=True, help_text="Bitrate in kbps")
    # Integrated loudness in LUFS (EBU R128), measured post-download for volume
    # normalization in the player (F9). Null until measured.
    loudness_lufs = models.FloatField(null=True, blank=True, help_text="Integrated loudness (LUFS)")
    # Chapter markers captured from yt-dlp at download: [{'title','start','end'}, ...] (F2)
    chapters = models.JSONField(default=list, blank=True, help_text="Chapter markers [{title,start,end}]")

    # Audio-feature analysis (F16), computed post-download by extract_features_task (librosa).
    # Null/empty until extracted; backfillable. Never user-supplied (derived from the file).
    bpm = models.FloatField(null=True, blank=True, help_text="Estimated tempo (beats/min)")
    music_key = models.CharField(max_length=8, blank=True, help_text="Estimated musical key, e.g. 'A'")
    energy = models.FloatField(null=True, blank=True, help_text="Normalized RMS energy 0..1")
    feature_backfill_attempts = models.PositiveSmallIntegerField(default=0, editable=False)
    feature_vector = models.JSONField(default=list, blank=True, help_text="Normalized 6-dim sonic feature vector")

    # Enhanced metadata (from external sources)
    artist = models.CharField(max_length=500, blank=True, help_text="Artist name from metadata lookup")
    album = models.CharField(max_length=500, blank=True, help_text="Album name")
    year = models.IntegerField(null=True, blank=True, help_text="Release year")
    genre = models.CharField(max_length=100, blank=True, help_text="Music genre")
    track_number = models.IntegerField(null=True, blank=True, help_text="Track number on album")
    cover_art_url = models.URLField(max_length=500, blank=True, help_text="Cover art from metadata source")
    musicbrainz_id = models.CharField(max_length=50, blank=True, help_text="MusicBrainz recording ID")
    metadata_source = models.CharField(max_length=50, blank=True, help_text="Source of enhanced metadata")
    metadata_updated = models.DateTimeField(null=True, blank=True, help_text="When metadata was last updated")
    
    # Playback tracking
    play_count = models.IntegerField(default=0)
    last_played = models.DateTimeField(null=True, blank=True)
    
    # Favorites
    is_favorite = models.BooleanField(default=False)

    # ponytail: unrated is stored as 0, so "rating less than 3" also matches unrated tracks,
    # as in most music libraries. Make the column nullable if those ever need telling apart.
    rating = models.PositiveSmallIntegerField(default=UNRATED, help_text="The owner's stars, 0 when not rated")
    
    class Meta:
        ordering = ['-published_date']
        unique_together = ('owner', 'youtube_id')  # Each user can have one copy of each video
        indexes = [
            models.Index(fields=['owner', 'youtube_id']),
            models.Index(fields=['owner', 'channel_id']),
            models.Index(fields=['owner', '-published_date']),
            models.Index(fields=['owner', 'is_favorite']),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(rating__lte=HIGHEST_RATING), name='audio_rating_at_most_five'),
        ]

    @property
    def artwork_url(self):
        return artwork_path(self.youtube_id)

    @property
    def cover_artwork_url(self):
        """The artwork address when this track has cover art, as `cover_art_url` signals to clients."""
        return self.artwork_url if self.cover_art_url else ''

    def __str__(self):
        return f"{self.owner.username} - {self.title}"
    
    @property
    def downloaded(self) -> bool:
        """Check if audio file is present on disk"""
        return available_media_path(self.file_path) is not None
    
    @property
    def has_lyrics(self):
        """Check if audio has lyrics"""
        return hasattr(self, 'lyrics') and self.lyrics.has_lyrics
    
    def delete(self, *args, **kwargs):
        """Override delete to remove the audio file once nothing references it"""
        file_path = self.file_path

        result = super().delete(*args, **kwargs)

        if file_path:
            remove_after_commit(file_path)
        return result


class AudioProgress(models.Model):
    """Track user progress on audio files"""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='audio_progress')
    audio = models.ForeignKey(Audio, on_delete=models.CASCADE, related_name='user_progress')
    position = models.IntegerField(default=0, help_text="Current position in seconds")
    completed = models.BooleanField(default=False)
    last_updated = models.DateTimeField(auto_now=True)
    # Older clients have no ordering information. Each player page starts its own counters.
    writer_id = models.UUIDField(null=True, editable=False)
    play_number = models.PositiveIntegerField(null=True, editable=False)
    sequence = models.PositiveIntegerField(null=True, editable=False)

    class Meta:
        unique_together = ('user', 'audio')
        indexes = [
            models.Index(fields=['user', 'audio']),
        ]

    def accepts_report(self, report):
        """Only a new play can reopen a completion from the same writer."""
        if self.writer_id is None or self.writer_id != report['writer_id']:
            return True
        if self.play_number != report['play_number']:
            return report['play_number'] > self.play_number
        # Position can move backwards on a seek, so compare send order instead.
        return not self.completed and report['sequence'] > self.sequence

    def __str__(self):
        return f"{self.user.username} - {self.audio.title}"
from audio.models_export import ExportJob  # noqa: E402,F401  (registers the model)
