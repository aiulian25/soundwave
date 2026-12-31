"""Playlist models"""

from itertools import islice

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver

from audio.models import Audio
from audio.storage_service import media_file_present

User = get_user_model()


ARTWORK_PATH_TEMPLATE = '/api/playlist/{playlist_id}/artwork/'
COUNT_BATCH_SIZE = 500


CUSTOM_PLAYLIST_TYPE = 'custom'
SAME_OWNER = models.Q(audio__owner_id=models.F('playlist__owner_id'))


class Playlist(models.Model):
    """Playlist model"""
    PLAYLIST_TYPE_CHOICES = [
        ('youtube', 'YouTube Playlist'),
        (CUSTOM_PLAYLIST_TYPE, 'Custom Playlist'),
    ]

    # User isolation
    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='playlists',
        help_text="User who owns this playlist"
    )
    
    playlist_id = models.CharField(max_length=100, db_index=True)
    title = models.CharField(max_length=500)
    description = models.TextField(blank=True)
    playlist_type = models.CharField(max_length=20, choices=PLAYLIST_TYPE_CHOICES, default='youtube')
    channel_id = models.CharField(max_length=50, blank=True)
    channel_name = models.CharField(max_length=200, blank=True)
    subscribed = models.BooleanField(default=False)
    thumbnail_url = models.URLField(max_length=500, blank=True)
    created_date = models.DateTimeField(auto_now_add=True)
    last_updated = models.DateTimeField(auto_now=True)
    
    # Status tracking (inspired by TubeArchivist)
    active = models.BooleanField(default=True, help_text="Playlist is active and available")
    last_refresh = models.DateTimeField(null=True, blank=True, help_text="Last time playlist metadata was refreshed")
    # A new scan supersedes the worker, but only a committed scan replaces the linkage cache.
    refresh_token = models.UUIDField(null=True, editable=False)
    listing_token = models.UUIDField(null=True, editable=False)
    sync_status = models.CharField(
        max_length=20,
        choices=[
            ('pending', 'Pending'),
            ('syncing', 'Syncing'),
            ('success', 'Success'),
            ('failed', 'Failed'),
            ('stale', 'Stale'),
        ],
        default='pending',
        help_text="Current sync status"
    )
    error_message = models.TextField(blank=True, help_text="Last error message if sync failed")
    item_count = models.IntegerField(
        default=0,
        help_text="YouTube: tracks in the last complete scan. Custom: tracks added",
    )
    downloaded_count = models.IntegerField(default=0, help_text="Member tracks whose file is on disk")
    remote_video_ids = models.JSONField(
        default=list,
        blank=True,
        help_text="Video ids of the last complete YouTube scan, in playlist order",
    )
    remote_unavailable_count = models.IntegerField(
        default=0,
        help_text="Deleted or private entries of the last complete scan with no local copy",
    )
    
    # Download settings
    auto_download = models.BooleanField(default=False, help_text="Auto-download new items in this playlist")

    class Meta:
        ordering = ['-created_date']
        unique_together = ('owner', 'playlist_id')  # Each user can subscribe once per playlist
        indexes = [
            models.Index(fields=['owner', 'playlist_id']),
            models.Index(fields=['owner', 'subscribed']),
        ]

    @property
    def artwork_url(self):
        """Where clients load the cover: always this server, never the host `thumbnail_url` names."""
        return ARTWORK_PATH_TEMPLATE.format(playlist_id=self.playlist_id) if self.thumbnail_url else ''

    @property
    def syncs_with_youtube(self):
        """A playlist made here has no list at YouTube to sync with or recheck against."""
        return self.playlist_type != CUSTOM_PLAYLIST_TYPE

    def __str__(self):
        return f"{self.owner.username} - {self.title}"

    @property
    def remote_total(self):
        """Tracks YouTube lists for this playlist; custom playlists have no remote side."""
        if self.playlist_type == 'custom':
            return None
        return self.item_count

    def owned_items(self):
        """Keep the unfiltered relation available for backup validation and diagnostics."""
        return self.items.filter(SAME_OWNER)

    def ordered_items(self):
        """Use the same stable order for pages, inline items and exports."""
        # The playlist may have changed hands since the caller checked its owner.
        return self.owned_items().filter(audio__owner_id=self.owner_id).select_related('audio').order_by('position', 'id')

    def _local_counts(self, *, record):
        """Verify the whole list, including swaps that leave the aggregate unchanged."""
        rows = self.owned_items().order_by('pk').values_list('pk', 'file_available', 'audio__file_path')
        members = rows.iterator(chunk_size=COUNT_BATCH_SIZE)
        total = downloaded = 0
        while batch := list(islice(members, COUNT_BATCH_SIZE)):
            total += len(batch)
            changed = {True: [], False: []}
            for pk, previous, path in batch:
                available = media_file_present(path)
                downloaded += available
                if record and previous != available:
                    changed[available].append(pk)
            for available, ids in changed.items():
                if ids:
                    self.items.filter(pk__in=ids).update(file_available=available)
        counts = {'downloaded_count': downloaded}
        if self.playlist_type == 'custom':
            counts['item_count'] = total
        return counts

    @transaction.atomic
    def refresh_local_counts(self):
        counts = self._local_counts(record=True)
        for field, value in counts.items():
            setattr(self, field, value)
        self.save(update_fields=counts)

    def _adjust_local_counts(self, downloaded, members):
        fields = []
        if downloaded:
            self.downloaded_count += downloaded
            fields.append('downloaded_count')
        if members and self.playlist_type == 'custom':
            self.item_count += members
            fields.append('item_count')
        if fields:
            self.save(update_fields=fields)

    def refresh_member(self, item, *, created):
        """Apply one file transition while the caller holds the playlist row lock."""
        # Older memberships have no known contribution. Establish a baseline
        # once, without assuming a nonempty path was counted by the last scan.
        unverified = self.owned_items().filter(file_available__isnull=True)
        if created:
            unverified = unverified.exclude(pk=item.pk)
        if unverified.exists():
            self.refresh_local_counts()
            return

        # Publication can repair the path while a delivery waits for the lock.
        path = self.owned_items().filter(pk=item.pk, audio_id=item.audio_id).values_list(
            'audio__file_path', flat=True,
        ).first()
        if path is None:
            return
        available = media_file_present(path)
        if item.file_available == available:
            return
        previous = bool(item.file_available)
        item.file_available = available
        item.save(update_fields=['file_available'])
        self._adjust_local_counts(downloaded=int(available) - int(previous), members=int(created))

    def detach_for_snapshot(self, video_ids):
        """The locked sync recounts all remaining members in the same transaction."""
        obsolete = self.owned_items().exclude(audio__youtube_id__in=video_ids)
        # Django passes this specific queryset as the deletion signal's origin.
        # Skip per-item adjustments only for this batch, never for concurrent edits.
        obsolete.playlist_recount_pending = True
        detached, _ = obsolete.delete()
        return detached

    @classmethod
    def recount(cls, pk, owner_id, *, apply=True):
        """Return whether the local counts differ. Serialize writers before checking the files."""
        rows = cls.objects.filter(pk=pk, owner_id=owner_id).only('playlist_type', 'downloaded_count', 'item_count')
        with transaction.atomic():
            playlist = rows.select_for_update().first() if apply else rows.first()
            if playlist is None:
                return False
            counts = playlist._local_counts(record=apply)
            if all(getattr(playlist, field) == value for field, value in counts.items()):
                return False
            if apply:
                rows.update(**counts)
            return True


class PlaylistItem(models.Model):
    """Playlist item (audio file in playlist)"""
    playlist = models.ForeignKey(Playlist, on_delete=models.CASCADE, related_name='items')
    audio = models.ForeignKey(Audio, on_delete=models.CASCADE, related_name='playlist_items')
    position = models.IntegerField(default=0)
    # The contribution included in this playlist's downloaded_count. NULL means unverified.
    file_available = models.BooleanField(null=True, editable=False)
    added_date = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('playlist', 'audio')
        ordering = ['position']
        indexes = [
            models.Index(fields=['playlist'], condition=models.Q(file_available__isnull=True),
                         name='playlist_unverified_members'),
        ]

    def clean(self):
        super().clean()
        if self.playlist_id and self.audio_id and self.playlist.owner_id != self.audio.owner_id:
            raise ValidationError({'audio': 'Choose a track owned by the playlist owner.'})

    def __str__(self):
        return f"{self.playlist.title} - {self.audio.title}"


@receiver(pre_delete, sender=PlaylistItem)
def remove_member_contribution(sender, instance, origin, **kwargs):
    """Withdraw a membership's recorded contribution, including on Audio deletion."""
    if getattr(origin, 'model', type(origin)) in (Playlist, User):
        return  # The playlist itself is being deleted.
    if getattr(origin, 'playlist_recount_pending', False):
        return

    # Django collects rows before deleting them. A file may have been repaired
    # since collection, so read the contribution again under the worker's lock.
    playlist = Playlist.objects.select_for_update().only(
        'playlist_type', 'item_count', 'downloaded_count',
    ).filter(pk=instance.playlist_id).first()
    if playlist is None:
        return
    # All pre_delete notifications precede the first SQL deletion. Establish
    # the baseline before the first subtraction, even if only a later row is new.
    if playlist.owned_items().filter(file_available__isnull=True).exists():
        playlist.refresh_local_counts()
    available = playlist.owned_items().filter(pk=instance.pk).values_list('file_available', flat=True).first()
    if available is not None:
        playlist._adjust_local_counts(downloaded=-int(available), members=-1)
    else:
        # A legacy mismatch may or may not have been counted. Wait until all
        # rows in this deletion batch are gone so a recount cannot undo a subtraction.
        instance._recount_after_delete = playlist


@receiver(post_delete, sender=PlaylistItem)
def recount_after_mismatch_removal(sender, instance, **kwargs):
    playlist = getattr(instance, '_recount_after_delete', None)
    if playlist is not None:
        playlist.refresh_local_counts()
