"""User models"""

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
import json
import secrets
import hashlib


BYTES_PER_GB = 1024 ** 3


class AccountManager(BaseUserManager):
    """Custom user manager"""

    def create_user(self, username, email, password=None):
        """Create regular user"""
        if not email:
            raise ValueError('Users must have an email address')
        if not username:
            raise ValueError('Users must have a username')

        user = self.model(
            email=self.normalize_email(email),
            username=username,
        )
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, username, email, password):
        """Create superuser"""
        user = self.create_user(
            email=self.normalize_email(email),
            password=password,
            username=username,
        )
        user.is_admin = True
        user.is_staff = True
        user.is_superuser = True
        user.save(using=self._db)
        return user


class Account(AbstractUser):
    """Custom user model"""
    email = models.EmailField(verbose_name="email", max_length=60, unique=True)
    # Address awaiting email confirmation before it replaces `email` (APP-10).
    pending_email = models.EmailField(max_length=60, blank=True, null=True)
    pending_email_sent_at = models.DateTimeField(blank=True, null=True)
    username = models.CharField(max_length=30, unique=True)
    date_joined = models.DateTimeField(verbose_name='date joined', auto_now_add=True)
    # Pre-0019 saves are unreliable as evidence of sign-in. Keep only for rollback.
    legacy_last_login = models.DateTimeField(null=True, editable=False)
    is_admin = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    is_superuser = models.BooleanField(default=False)
    
    # 2FA fields
    two_factor_enabled = models.BooleanField(default=False)
    # Stores the Fernet-encrypted TOTP secret (APP-03); wider than the raw base32
    # secret to hold the ciphertext. Backup codes are stored hashed (one-way).
    two_factor_secret = models.CharField(max_length=255, blank=True, null=True)
    backup_codes = models.JSONField(default=list, blank=True)

    # Force a password change on next login (set for the bootstrap admin so the
    # weak default password from SW_PASSWORD cannot remain in use). See APP-01.
    password_change_required = models.BooleanField(
        default=False,
        help_text="Require the user to set a new password before using the app",
    )
    
    # User isolation and resource limits
    storage_quota_gb = models.IntegerField(default=50, help_text="Storage quota in GB")
    storage_used_gb = models.FloatField(default=0.0, help_text="Storage used in GB")
    max_channels = models.IntegerField(default=50, help_text="Maximum channels allowed")
    max_playlists = models.IntegerField(default=100, help_text="Maximum playlists allowed")
    
    # User metadata
    user_notes = models.TextField(blank=True, help_text="Admin notes about this user")
    created_by = models.ForeignKey(
        'self', 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True, 
        related_name='created_users',
        help_text="Admin who created this user"
    )
    avatar = models.CharField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Path to user avatar image or preset avatar number (1-5)"
    )

    USERNAME_FIELD = 'username'
    REQUIRED_FIELDS = ['email']

    objects = AccountManager()

    def __str__(self):
        return self.username
    
    @property
    def storage_percent_used(self):
        """Calculate storage usage percentage"""
        if self.storage_quota_gb == 0:
            return 0
        return (self.storage_used_gb / self.storage_quota_gb) * 100
    
    @property
    def can_add_channel(self):
        """Check if user can add more channels"""
        from channel.models import Channel
        current_count = Channel.objects.filter(owner=self).count()
        return current_count < self.max_channels
    
    @property
    def can_add_playlist(self):
        """Check if user can add more playlists"""
        from playlist.models import Playlist
        current_count = Playlist.objects.filter(owner=self).count()
        return current_count < self.max_playlists
    
    @property
    def has_unlimited_storage(self):
        return self.is_admin or self.is_superuser

    @property
    def storage_quota_bytes(self):
        return self.storage_quota_gb * BYTES_PER_GB

    def stored_bytes(self):
        """Bytes of finished media, from the rows themselves so no counter can drift."""
        from audio.models import Audio
        from audio.models_artwork import Artwork
        from audio.models_local import LocalAudio, LocalAudioPlaylist
        from django.db.models import Sum

        audio_bytes = Audio.objects.filter(owner=self).aggregate(total=Sum('file_size'))['total'] or 0
        local = LocalAudio.objects.filter(owner=self).aggregate(files=Sum('file_size'), covers=Sum('cover_art_size'))
        playlist_cover_bytes = LocalAudioPlaylist.objects.filter(owner=self).aggregate(
            total=Sum('cover_image_size')
        )['total'] or 0
        artwork_bytes = sum(
            Artwork.objects.filter(**{f'{subject}__owner': self}).aggregate(total=Sum('file_size'))['total'] or 0
            for subject in Artwork.SUBJECT_FIELDS
        )
        return audio_bytes + (local['files'] or 0) + (local['covers'] or 0) + playlist_cover_bytes + artwork_bytes

    def storage_used_bytes(self):
        """What counts against the quota: finished media plus downloads in progress."""
        from download.models import DownloadQueue
        from django.db.models import Sum

        reserved = DownloadQueue.objects.filter(owner=self, status='downloading').aggregate(
            total=Sum('reserved_bytes')
        )['total'] or 0
        return self.stored_bytes() + reserved

    def calculate_storage_usage(self):
        """Calculate and update actual storage usage from all of this account's media"""
        # Convert bytes to GB
        self.storage_used_gb = round(self.stored_bytes() / BYTES_PER_GB, 2)
        self.save(update_fields=['storage_used_gb'])
        return self.storage_used_gb


class UserYouTubeAccount(models.Model):
    """User's YouTube account credentials and settings"""
    user = models.ForeignKey(Account, on_delete=models.CASCADE, related_name='youtube_accounts')
    account_name = models.CharField(max_length=200, help_text="Friendly name for this YouTube account")
    
    # YouTube authentication (for future OAuth integration)
    youtube_channel_id = models.CharField(max_length=50, blank=True)
    youtube_channel_name = models.CharField(max_length=200, blank=True)
    
    # Account status
    is_active = models.BooleanField(default=True)
    last_verified = models.DateTimeField(null=True, blank=True)
    created_date = models.DateTimeField(auto_now_add=True)
    
    # Download preferences
    auto_download = models.BooleanField(default=True, help_text="Automatically download new videos")
    download_quality = models.CharField(
        max_length=20, 
        default='medium',
        choices=[('low', 'Low'), ('medium', 'Medium'), ('high', 'High'), ('ultra', 'Ultra')]
    )
    
    class Meta:
        ordering = ['-created_date']
        unique_together = ('user', 'account_name')
    
    def __str__(self):
        return f"{self.user.username} - {self.account_name}"


# The interface keeps small preferences here and the display order of playlists and channels,
# which for a very large library is tens of kilobytes. The limit leaves that ample room and
# stops the field being used as free storage, which is not counted against any quota.
EXTRA_SETTINGS_MAX_BYTES = 512 * 1024


def extra_settings_fit(extra_settings):
    """Whether these extra settings are an object small enough to keep."""
    if not isinstance(extra_settings, dict):
        return False
    return len(json.dumps(extra_settings).encode()) <= EXTRA_SETTINGS_MAX_BYTES


class UserConfig(models.Model):
    """User configuration and preferences"""
    user = models.OneToOneField(Account, on_delete=models.CASCADE, related_name='config')
    
    # UI Preferences
    theme = models.CharField(max_length=50, default='dark', help_text="UI theme preference")
    
    # Player Settings
    volume = models.IntegerField(default=80, help_text="Player volume (0-100)")
    repeat_mode = models.CharField(
        max_length=20,
        default='none',
        choices=[('none', 'None'), ('one', 'Repeat One'), ('all', 'Repeat All')],
        help_text="Player repeat mode"
    )
    shuffle_enabled = models.BooleanField(default=False, help_text="Shuffle mode enabled")
    
    # Smart Shuffle Settings
    smart_shuffle_enabled = models.BooleanField(default=True, help_text="Smart shuffle mode - avoids recently played songs")
    smart_shuffle_history_size = models.IntegerField(default=10, help_text="Number of recent songs to avoid in smart shuffle (5-50)")
    
    # Visualizer Settings
    visualizer_theme = models.CharField(max_length=50, default='radial-metallic', help_text="Audio visualizer theme")
    visualizer_enabled = models.BooleanField(default=True, help_text="Enable audio visualizer")
    visualizer_glow = models.BooleanField(default=True, help_text="Enable glow effect on visualizer")
    
    # Seek Settings
    seek_duration = models.IntegerField(default=3, help_text="Seek duration in seconds (3, 5, or 10)")
    
    # Audio Quality
    audio_quality = models.CharField(
        max_length=20,
        default='original',
        choices=[('original', 'Original'), ('low', 'Low'), ('medium', 'Medium'), ('high', 'High'), ('best', 'Best')],
        help_text="Download quality; 'original' keeps the source audio without converting it"
    )
    
    # Display Settings
    # No list reads this: page sizes are fixed (common/pagination.py). It is kept, and still accepted
    # by the settings endpoint and the backup, so older clients and older backups keep working.
    items_per_page = models.IntegerField(default=50, help_text="Items per page in lists")
    
    # Prefetch/Caching Settings
    playback_sync_enabled = models.BooleanField(
        default=True,
        help_text="Share playback position and queue across devices"
    )
    prefetch_enabled = models.BooleanField(default=True, help_text="Enable automatic prefetching of upcoming tracks")
    
    # Additional settings stored as JSON
    extra_settings = models.JSONField(default=dict, blank=True, help_text="Additional user settings")
    
    # Metadata
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        verbose_name = 'User Configuration'
        verbose_name_plural = 'User Configurations'
    
    def __str__(self):
        return f"Config for {self.user.username}"
    
    def get_setting(self, key, default=None):
        """Get a setting from extra_settings"""
        return self.extra_settings.get(key, default)
    
    def set_setting(self, key, value):
        """Set a setting in extra_settings"""
        self.extra_settings[key] = value
        self.save(update_fields=['extra_settings', 'updated_at'])


class APIKey(models.Model):
    """API Key model for widget/external API access (TubeArchivist-style)"""
    
    user = models.ForeignKey(
        Account,
        on_delete=models.CASCADE,
        related_name='api_keys',
        help_text="User who owns this API key"
    )
    name = models.CharField(max_length=100, help_text="Friendly name for this API key")
    
    # Key hashed for security - we only show the key once when created
    key_hash = models.CharField(max_length=64, unique=True, db_index=True)
    key_prefix = models.CharField(max_length=8, help_text="First 8 chars of the key for identification")
    
    # Permissions
    PERMISSION_CHOICES = [
        ('read', 'Read Only'),
        ('write', 'Read & Write'),
        ('admin', 'Full Admin'),
    ]
    permission = models.CharField(
        max_length=20, choices=PERMISSION_CHOICES, default='read',
        help_text="Compatibility label only. Grants no additional access.",
    )
    
    # Scopes - what data this key can access
    scope_stats = models.BooleanField(default=True, help_text="Read widget statistics and dashboard counters.")
    scope_audio = models.BooleanField(default=False, help_text="Read artwork for the key owner's tracks only.")
    scope_channels = models.BooleanField(default=False, help_text="Reserved for compatibility. Grants no access.")
    scope_playlists = models.BooleanField(default=False, help_text="Reserved for compatibility. Grants no access.")
    scope_downloads = models.BooleanField(default=False, help_text="Reserved for compatibility. Grants no access.")
    
    # Status
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True, help_text="Optional expiry date")
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = 'API Key'
        verbose_name_plural = 'API Keys'
    
    def __str__(self):
        return f"{self.user.username} - {self.name} ({self.key_prefix}...)"
    
    @classmethod
    def generate_key(cls):
        """Generate a new random API key"""
        return secrets.token_hex(20)  # 40 character hex string
    
    @classmethod
    def hash_key(cls, key):
        """Hash an API key for storage"""
        return hashlib.sha256(key.encode()).hexdigest()
    
    @classmethod
    def create_for_user(cls, user, name='Widget API Key', permission='read'):
        """Create a new API key for a user and return the raw key (only shown once)"""
        raw_key = cls.generate_key()
        api_key = cls.objects.create(
            user=user,
            name=name,
            key_hash=cls.hash_key(raw_key),
            key_prefix=raw_key[:8],
            permission=permission,
        )
        # Return both the model and the raw key (only available at creation time)
        return api_key, raw_key
    
    @classmethod
    def validate_key(cls, raw_key):
        """Validate an API key and return the APIKey object if valid"""
        if not raw_key:
            return None
        key_hash = cls.hash_key(raw_key)
        try:
            api_key = cls.objects.select_related('user').get(
                key_hash=key_hash,
                is_active=True,
                user__is_active=True
            )
            # Check expiry
            from django.utils import timezone
            if api_key.expires_at and api_key.expires_at < timezone.now():
                return None
            # Update last_used
            api_key.last_used = timezone.now()
            api_key.save(update_fields=['last_used'])
            return api_key
        except cls.DoesNotExist:
            return None


class Passkey(models.Model):
    """WebAuthn credential that signs its owner in without a password"""

    NAME_MAX_LENGTH = 100
    # WebAuthn allows credential ids up to 1023 bytes, which is 1364 characters of base64url.
    CREDENTIAL_ID_MAX_LENGTH = 1364

    user = models.ForeignKey(Account, on_delete=models.CASCADE, related_name='passkeys')
    name = models.CharField(max_length=NAME_MAX_LENGTH)
    # Authenticators only offer a passkey on the hostname it was made for.
    rp_id = models.CharField(max_length=253, db_index=True)
    credential_id = models.CharField(max_length=CREDENTIAL_ID_MAX_LENGTH, unique=True)
    public_key = models.TextField()
    sign_count = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.user.username} - {self.name}"
