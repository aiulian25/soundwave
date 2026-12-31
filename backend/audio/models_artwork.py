"""Models for artwork and metadata"""
from functools import partial

from django.db import connection, models, transaction
from django.db.models import Q
from django.db.models.signals import post_delete
from django.dispatch import receiver

from audio.artwork_images import delete_artwork_file
from audio.models import Audio
from channel.models import Channel


class Artwork(models.Model):
    """Store artwork/cover art for audio and channels"""
    
    ARTWORK_TYPE_CHOICES = [
        ('audio_thumbnail', 'Audio Thumbnail'),
        ('audio_cover', 'Audio Cover Art'),
        ('album_cover', 'Album Cover'),
        ('artist_image', 'Artist Image'),
        ('artist_banner', 'Artist Banner'),
        ('artist_logo', 'Artist Logo'),
        ('playlist_cover', 'Playlist Cover'),
        ('channel_thumbnail', 'Channel Thumbnail'),
    ]
    
    SOURCE_CHOICES = [
        ('youtube', 'YouTube'),
        ('lastfm', 'Last.fm'),
        ('fanart', 'Fanart.tv'),
        ('manual', 'Manual Upload'),
        ('cover_link', 'Cover art link'),
    ]
    
    # Related objects. An image belongs to one of them, and through it to an account.
    SUBJECT_FIELDS = ('audio', 'channel', 'playlist')
    audio = models.ForeignKey(
        Audio,
        on_delete=models.CASCADE,
        related_name='artworks',
        null=True,
        blank=True
    )
    channel = models.ForeignKey(
        Channel,
        on_delete=models.CASCADE,
        related_name='artworks',
        null=True,
        blank=True
    )
    
    playlist = models.ForeignKey(
        'playlist.Playlist',
        on_delete=models.CASCADE,
        related_name='artworks',
        null=True,
        blank=True
    )
    
    # Artwork details
    artwork_type = models.CharField(max_length=50, choices=ARTWORK_TYPE_CHOICES)
    source = models.CharField(max_length=50, choices=SOURCE_CHOICES)
    url = models.URLField(max_length=1000)
    local_path = models.CharField(max_length=500, blank=True, default='')
    
    # Image metadata
    width = models.IntegerField(null=True, blank=True)
    height = models.IntegerField(null=True, blank=True)
    file_size = models.IntegerField(null=True, blank=True, help_text="Size in bytes")
    
    # Priority for display (higher = preferred)
    priority = models.IntegerField(default=0)
    
    # Metadata
    fetched_date = models.DateTimeField(auto_now_add=True)
    is_primary = models.BooleanField(default=False)
    
    class Meta:
        ordering = ['-priority', '-fetched_date']
        indexes = [
            models.Index(fields=['audio', 'artwork_type']),
            models.Index(fields=['channel', 'artwork_type']),
            models.Index(fields=['playlist', 'artwork_type']),
            models.Index(fields=['is_primary']),
        ]
    
    @property
    def owner_id(self):
        subject = self.audio or self.channel or self.playlist
        return subject.owner_id if subject else None

    @classmethod
    def embeddable_in(cls, audio):
        """Artwork of this track, or of its owner's subscription to the track's channel."""
        return cls.objects.filter(
            Q(audio=audio)
            | Q(audio__isnull=True, channel__owner_id=audio.owner_id, channel__channel_id=audio.channel_id)
        )
    
    def __str__(self):
        if self.audio:
            return f"{self.artwork_type} for {self.audio.title} ({self.source})"
        elif self.channel:
            return f"{self.artwork_type} for {self.channel.channel_name} ({self.source})"
        elif self.playlist:
            return f"{self.artwork_type} for {self.playlist.title} ({self.source})"
        return f"{self.artwork_type} ({self.source})"


def lock_artwork_publication():
    """Inside atomic(), guard promotion through commit, even under an outer transaction."""
    with connection.cursor() as cursor:
        if connection.vendor == 'postgresql':
            # Two-key namespace is separate from the single-key disk reservation lock.
            cursor.execute('SELECT pg_advisory_xact_lock(%s, %s)', [0x5357, 77])
        elif connection.vendor == 'sqlite':
            # Reserve the single writer before promoting or unlinking, without changing rows.
            table = connection.ops.quote_name(Artwork._meta.db_table)
            cursor.execute(f'UPDATE {table} SET local_path = local_path WHERE 0')


@transaction.atomic
def remove_image_nothing_keeps(local_path):
    """Returns True if bytes were removed. Two rows may point at one file, so the last one decides."""
    lock_artwork_publication()
    if Artwork.objects.filter(local_path=local_path).exists():
        return False
    return delete_artwork_file(local_path)


@receiver(post_delete, sender=Artwork)
def remove_kept_image(sender, instance, **kwargs):
    """Rows go when their track, playlist, channel or user goes; the image must follow.

    After commit, because a rolled-back deletion restores the row but could never restore bytes.
    """
    if instance.local_path:
        transaction.on_commit(partial(remove_image_nothing_keeps, instance.local_path))


class MusicMetadata(models.Model):
    """Extended music metadata from Last.fm and other sources"""
    
    audio = models.OneToOneField(
        Audio,
        on_delete=models.CASCADE,
        related_name='music_metadata',
        primary_key=True
    )
    
    # Album information
    album_name = models.CharField(max_length=500, blank=True, default='')
    album_artist = models.CharField(max_length=500, blank=True, default='')
    release_year = models.IntegerField(null=True, blank=True)
    
    # Track information
    track_number = models.IntegerField(null=True, blank=True)
    disc_number = models.IntegerField(null=True, blank=True)
    
    # Additional metadata
    genre = models.CharField(max_length=200, blank=True, default='')
    tags = models.JSONField(default=list, blank=True)  # List of tags
    
    # Last.fm specific
    lastfm_url = models.URLField(max_length=500, blank=True, default='')
    lastfm_mbid = models.CharField(max_length=100, blank=True, default='', help_text="MusicBrainz ID")
    play_count = models.IntegerField(default=0, help_text="Global play count from Last.fm")
    listeners = models.IntegerField(default=0, help_text="Unique listeners from Last.fm")
    
    # Fanart.tv IDs
    fanart_artist_id = models.CharField(max_length=100, blank=True, default='')
    fanart_album_id = models.CharField(max_length=100, blank=True, default='')
    
    # Metadata status
    metadata_fetched = models.BooleanField(default=False)
    last_updated = models.DateTimeField(auto_now=True)
    
    class Meta:
        verbose_name_plural = "Music Metadata"
    
    def __str__(self):
        return f"Metadata for {self.audio.title}"


class ArtistInfo(models.Model):
    """Store artist/channel information from Last.fm and Fanart.tv"""
    
    channel = models.OneToOneField(
        Channel,
        on_delete=models.CASCADE,
        related_name='artist_info',
        primary_key=True
    )
    
    # Basic info
    bio = models.TextField(blank=True, default='')
    bio_summary = models.TextField(blank=True, default='')
    
    # Links
    lastfm_url = models.URLField(max_length=500, blank=True, default='')
    lastfm_mbid = models.CharField(max_length=100, blank=True, default='')
    
    # Stats
    lastfm_listeners = models.IntegerField(default=0)
    lastfm_playcount = models.IntegerField(default=0)
    
    # Tags/Genres
    tags = models.JSONField(default=list, blank=True)
    
    # Fanart.tv ID
    fanart_id = models.CharField(max_length=100, blank=True, default='')
    
    # Social links from Last.fm
    similar_artists = models.JSONField(default=list, blank=True)
    
    # Status
    metadata_fetched = models.BooleanField(default=False)
    last_updated = models.DateTimeField(auto_now=True)
    
    class Meta:
        verbose_name_plural = "Artist Info"
    
    def __str__(self):
        return f"Info for {self.channel.channel_name}"
