"""Channel models"""

from django.db import models
from django.contrib.auth import get_user_model

User = get_user_model()


ARTWORK_PATH_TEMPLATE = '/api/channel/{channel_id}/artwork/'

# What an auto-disabled subscription returns to when it is put back to work.
REENABLED_SUBSCRIPTION_STATE = {
    'subscribed': True,
    'auto_download': True,
    'active': True,
    'auto_disabled': False,
    'auto_disabled_reason': '',
    'consecutive_sync_failures': 0,
    'consecutive_invalid_failures': 0,
    'sync_status': 'pending',
    'error_message': '',
}


class Channel(models.Model):
    """YouTube channel model"""
    # User isolation
    owner = models.ForeignKey(
        User, 
        on_delete=models.CASCADE, 
        related_name='channels',
        help_text="User who owns this channel subscription"
    )
    youtube_account = models.ForeignKey(
        'user.UserYouTubeAccount',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='channels',
        help_text="YouTube account used to subscribe to this channel"
    )
    
    channel_id = models.CharField(max_length=50, db_index=True)
    channel_name = models.CharField(max_length=200)
    channel_description = models.TextField(blank=True)
    channel_thumbnail = models.URLField(max_length=500, blank=True)
    subscribed = models.BooleanField(default=True)
    subscriber_count = models.IntegerField(default=0)
    video_count = models.IntegerField(default=0)
    last_refreshed = models.DateTimeField(auto_now=True)
    created_date = models.DateTimeField(auto_now_add=True)
    
    # Status tracking
    active = models.BooleanField(default=True, help_text="Channel is active and available")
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
    consecutive_sync_failures = models.PositiveIntegerField(
        default=0,
        help_text="Consecutive sync failures for this subscription"
    )
    # Historical failure counts mix provider outages with invalid-channel reports.
    consecutive_invalid_failures = models.PositiveIntegerField(default=0, editable=False)
    last_failed_sync = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Last time a sync attempt failed"
    )
    auto_disabled = models.BooleanField(
        default=False,
        help_text="Auto-disabled because repeated invalid channel errors were detected"
    )
    auto_disabled_reason = models.TextField(
        blank=True,
        help_text="Reason why this subscription was auto-disabled"
    )
    downloaded_count = models.IntegerField(default=0, help_text="Downloaded videos count")
    # Only a complete scan at the selected depth can establish these counts.
    window_depth = models.PositiveIntegerField(null=True, editable=False)
    window_total = models.PositiveIntegerField(null=True, editable=False)
    window_available = models.PositiveIntegerField(null=True, editable=False)
    refresh_token = models.UUIDField(null=True, editable=False)
    
    # Download settings per channel
    auto_download = models.BooleanField(default=True, help_text="Auto-download new videos from this channel")
    download_quality = models.CharField(
        max_length=20,
        default='auto',
        choices=[
            ('auto', 'Auto'), ('original', 'Original'), ('low', 'Low'), ('medium', 'Medium'), ('high', 'High'),
            ('ultra', 'Ultra'),
        ]
    )
    sync_depth = models.IntegerField(
        default=50,
        help_text="Number of most-recent videos to scan per sync (0 = entire channel history)"
    )

    class Meta:
        ordering = ['channel_name']
        unique_together = ('owner', 'channel_id')  # Each user can subscribe once per channel
        indexes = [
            models.Index(fields=['owner', 'channel_id']),
            models.Index(fields=['owner', 'subscribed']),
        ]

    @property
    def artwork_url(self):
        """Where clients load the picture: always this server, never the host `channel_thumbnail` names."""
        return ARTWORK_PATH_TEMPLATE.format(channel_id=self.channel_id) if self.channel_thumbnail else ''

    def __str__(self):
        return f"{self.owner.username} - {self.channel_name}"
