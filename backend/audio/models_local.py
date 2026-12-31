"""Models for user-uploaded local audio files"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.contrib.auth import get_user_model
import logging
import os

User = get_user_model()
logger = logging.getLogger(__name__)


def remove_local_files(paths):
    """Remove these files; one already gone is not an error, so this is safe to run again.

    Returns `(removed_count, errors)`, each error naming the file by its place in the media folder.
    """
    removed_count = 0
    errors = []
    for path in paths:
        try:
            os.remove(path)
            removed_count += 1
        except FileNotFoundError:
            continue
        except OSError as error:
            errors.append(f'Could not delete {os.path.relpath(path, settings.MEDIA_ROOT)}: {error.strerror}')
    return removed_count, errors


def _remove_logging_failure(paths):
    _removed_count, errors = remove_local_files(paths)
    for error in errors:
        logger.warning(error)


def remove_local_files_after_commit(paths):
    """A rolled-back transaction can restore a row but never its bytes, so those go last."""
    transaction.on_commit(lambda: _remove_logging_failure(paths))


class LocalAudio(models.Model):
    """User-uploaded local audio files"""
    
    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='local_audio_files',
        help_text="User who uploaded this file"
    )
    
    # File info
    title = models.CharField(max_length=500)
    artist = models.CharField(max_length=200, blank=True)
    album = models.CharField(max_length=200, blank=True)
    year = models.IntegerField(null=True, blank=True)
    genre = models.CharField(max_length=100, blank=True)
    track_number = models.IntegerField(null=True, blank=True)
    
    # File details
    file = models.FileField(upload_to='local_audio/%Y/%m/', max_length=500)
    file_size = models.BigIntegerField(help_text="File size in bytes")
    duration = models.IntegerField(null=True, blank=True, help_text="Duration in seconds")
    
    # Audio properties
    audio_format = models.CharField(max_length=20, blank=True)  # mp3, flac, m4a, etc.
    bitrate = models.IntegerField(null=True, blank=True, help_text="Bitrate in kbps")
    sample_rate = models.IntegerField(null=True, blank=True, help_text="Sample rate in Hz")
    channels = models.IntegerField(null=True, blank=True, help_text="Number of audio channels")
    
    # Cover art
    cover_art = models.ImageField(upload_to='local_audio_covers/%Y/%m/', null=True, blank=True)
    cover_art_size = models.BigIntegerField(default=0, help_text="Cover art size in bytes")
    
    # Metadata
    original_filename = models.CharField(max_length=500)
    uploaded_date = models.DateTimeField(auto_now_add=True)
    modified_date = models.DateTimeField(auto_now=True)
    
    # Playback tracking
    play_count = models.IntegerField(default=0)
    last_played = models.DateTimeField(null=True, blank=True)
    
    # Tags and organization
    tags = models.JSONField(default=list, blank=True, help_text="User-defined tags")
    notes = models.TextField(blank=True, help_text="User notes about this file")
    
    # Favorites
    is_favorite = models.BooleanField(default=False)
    
    class Meta:
        ordering = ['-uploaded_date']
        indexes = [
            models.Index(fields=['owner', '-uploaded_date']),
            models.Index(fields=['owner', 'is_favorite']),
            models.Index(fields=['owner', 'artist']),
            models.Index(fields=['owner', 'album']),
        ]
    
    def __str__(self):
        return f"{self.owner.username} - {self.title}"
    
    @property
    def file_size_mb(self):
        """Get file size in MB"""
        return self.file_size / (1024 * 1024)
    
    @property
    def duration_formatted(self):
        """Get formatted duration (MM:SS)"""
        if not self.duration:
            return "00:00"
        minutes = self.duration // 60
        seconds = self.duration % 60
        return f"{minutes:02d}:{seconds:02d}"
    
    def stored_file_paths(self):
        """Where this upload's audio and cover art are on disk."""
        return [field.path for field in (self.file, self.cover_art) if field]

    def delete(self, *args, **kwargs):
        paths = self.stored_file_paths()
        result = super().delete(*args, **kwargs)
        remove_local_files_after_commit(paths)
        return result


class InvalidItemOrder(ValueError):
    """The order given is not every item of the playlist, each exactly once."""


class LocalAudioPlaylist(models.Model):
    """Playlists for local audio files"""
    
    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='local_playlists'
    )
    
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    
    # Playlist image
    cover_image = models.ImageField(upload_to='local_playlist_covers/', null=True, blank=True)
    cover_image_size = models.BigIntegerField(default=0, help_text="Cover image size in bytes")
    
    # Timestamps
    created_date = models.DateTimeField(auto_now_add=True)
    modified_date = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['-created_date']
        indexes = [
            models.Index(fields=['owner', '-created_date']),
        ]
    
    def __str__(self):
        return f"{self.owner.username} - {self.title}"

    def stored_file_paths(self):
        """Where this playlist's cover image is on disk."""
        return [self.cover_image.path] if self.cover_image else []

    def append_item(self, audio):
        """Add the track after the last item. Returns `(item, created)`; a track already here is left as it is."""
        with transaction.atomic():
            # Locked, so two appends cannot both read the same last position.
            locked = LocalAudioPlaylist.objects.select_for_update().get(pk=self.pk)
            if not LocalAudio.objects.select_for_update().filter(pk=audio.pk, owner_id=locked.owner_id).exists():
                raise ValidationError('Track must belong to the playlist owner.')
            last_position = self.items.aggregate(last=models.Max('position'))['last']
            next_position = 0 if last_position is None else last_position + 1
            return LocalAudioPlaylistItem.objects.get_or_create(
                playlist=self, audio=audio, defaults={'position': next_position},
            )

    def reorder_items(self, item_ids):
        """Put the items in the order of `item_ids`, or raise InvalidItemOrder and change nothing."""
        with transaction.atomic():
            # Locked, so items cannot be added or removed between the check and the write.
            LocalAudioPlaylist.objects.select_for_update().get(pk=self.pk)
            items_by_id = {item.pk: item for item in self.items.filter(audio__owner_id=models.F("playlist__owner_id"))}
            lists_each_item_once = len(item_ids) == len(items_by_id) and set(item_ids) == set(items_by_id)
            if not lists_each_item_once:
                raise InvalidItemOrder
            for position, item_id in enumerate(item_ids):
                items_by_id[item_id].position = position
            LocalAudioPlaylistItem.objects.bulk_update(items_by_id.values(), ['position'])

    def delete(self, *args, **kwargs):
        paths = self.stored_file_paths()
        result = super().delete(*args, **kwargs)
        remove_local_files_after_commit(paths)
        return result


class LocalAudioPlaylistItem(models.Model):
    """Items in local audio playlist"""
    
    playlist = models.ForeignKey(
        LocalAudioPlaylist,
        on_delete=models.CASCADE,
        related_name='items'
    )
    audio = models.ForeignKey(
        LocalAudio,
        on_delete=models.CASCADE,
        related_name='playlist_items'
    )
    position = models.IntegerField(default=0)
    added_date = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['position']
        unique_together = ('playlist', 'audio')
    
    def clean(self):
        super().clean()
        owners = LocalAudioPlaylist.objects.filter(pk=self.playlist_id).values('owner_id')
        if not LocalAudio.objects.filter(pk=self.audio_id, owner_id__in=owners).exists():
            raise ValidationError({'audio': 'Track must belong to the playlist owner.'})

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.playlist.title} - {self.audio.title}"
