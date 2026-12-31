"""Celery tasks for artwork and metadata management"""
from celery import shared_task
from celery.utils.log import get_task_logger
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from functools import partial
import os

from audio.models import Audio
from audio.models_artwork import Artwork, MusicMetadata, ArtistInfo, lock_artwork_publication, remove_image_nothing_keeps
from audio.artwork_images import (
    InvalidArtworkImage,
    MAX_ARTWORK_BYTES,
    decoded_mime_type,
    load_artwork_image,
    write_artwork_file,
)
from common.safe_http import FetchRefused, fetch_public_url
from channel.models import Channel
from audio.lastfm_client import LastFMClient
from audio.fanart_client import FanartClient
from audio.id3_service import ID3TagService
from audio.storage_service import (
    IngestionRefused,
    lock_storage_owner,
    publish_tagged_copy,
    refuse_if_added_bytes_exceed_quota,
)
from audio.artwork_archive import EXTENSION_BY_MIME_TYPE, THUMBNAIL_TYPE, archive_artwork, archive_track_artwork

logger = get_task_logger(__name__)

ARTWORK_FETCH_DEADLINE_SECONDS = 20
# The fetch checks its deadline between reads of the body, so a server that sends its headers a
# byte at a time outlasts it. These end the task itself.
ARTWORK_TASK_SOFT_LIMIT_SECONDS = 30
ARTWORK_TASK_LIMIT_SECONDS = 40
# An account has one requested download waiting or running at a time. The entry expires on its
# own in case the task is lost before it can clear it.
PENDING_DOWNLOAD_KEY = 'artwork_download_pending:{account_id}'
PENDING_DOWNLOAD_EXPIRY_SECONDS = 10 * 60
# A lookup that found nothing is tried again only after this long, so misses cannot fill every
# batch and keep tracks that were never tried waiting.
ENRICHMENT_RETRY_AFTER = timedelta(days=7)


def lastfm_is_configured():
    """Without both values the client has no network, and every lookup would look like a miss."""
    return bool(settings.LASTFM_API_KEY and settings.LASTFM_API_SECRET)


def _record_miss(record):
    """Saving stamps `last_updated`, which is when the batch counts the wait before another try."""
    record.save()


def _due_for_enrichment(subjects, record_name, record_model, limit):
    """Subjects never looked up, then those whose last miss is old enough, oldest miss first.

    A record with a Last.fm address was filled in before the flag was kept; it is marked as
    fetched here once, so it is neither reported as missing nor looked up again.
    """
    record_model.objects.filter(metadata_fetched=False).exclude(lastfm_url='').update(metadata_fetched=True)

    never_tried = list(subjects.filter(**{f'{record_name}__isnull': True}).order_by('pk')[:limit])
    old_misses = subjects.filter(**{
        f'{record_name}__metadata_fetched': False,
        f'{record_name}__last_updated__lt': timezone.now() - ENRICHMENT_RETRY_AFTER,
    }).order_by(f'{record_name}__last_updated')
    return never_tried + list(old_misses[:limit - len(never_tried)])


@shared_task(bind=True, max_retries=3)
def fetch_metadata_for_audio(self, audio_id: int):
    """
    Fetch metadata for audio from Last.fm
    
    Args:
        audio_id: Audio ID
    """
    if not lastfm_is_configured():
        return
    try:
        audio = Audio.objects.get(id=audio_id)
        client = LastFMClient()
        
        # Extract artist and title from audio
        artist = audio.channel_name or 'Unknown Artist'
        title = audio.title
        
        # Search Last.fm
        track_info = client.search_track(artist, title)
        metadata, created = MusicMetadata.objects.get_or_create(audio=audio)

        if not track_info:
            logger.warning(f"No track info found on Last.fm for: {artist} - {title}")
            _record_miss(metadata)
            return
        
        # Update metadata fields
        if 'album' in track_info:
            metadata.album_name = track_info['album']
        if 'tags' in track_info and track_info['tags']:
            metadata.genre = track_info['tags'][0] if track_info['tags'] else None
            metadata.tags = track_info['tags']
        
        metadata.lastfm_url = track_info.get('url', '')
        metadata.lastfm_mbid = track_info.get('mbid', '')
        # Fanart.tv finds an artist by the artist's MusicBrainz ID. A match that lacks one
        # leaves an ID already known in place.
        if track_info.get('artist_mbid'):
            metadata.fanart_artist_id = track_info['artist_mbid']
        metadata.play_count = track_info.get('playcount', 0)
        metadata.listeners = track_info.get('listeners', 0)
        metadata.metadata_fetched = True
        
        metadata.save()
        
        logger.info(f"Updated metadata for audio {audio_id}")
        
        # Also fetch artwork
        fetch_artwork_for_audio.delay(audio_id)
        
    except Audio.DoesNotExist:
        logger.error(f"Audio {audio_id} not found")
    except Exception as e:
        logger.error(f"Error fetching metadata for audio {audio_id}: {e}")
        raise self.retry(exc=e, countdown=300)


@shared_task(bind=True, max_retries=3)
def fetch_artwork_for_audio(self, audio_id: int):
    """
    Fetch artwork for audio from Last.fm and Fanart.tv
    
    Args:
        audio_id: Audio ID
    """
    try:
        audio = Audio.objects.get(id=audio_id)
        
        # Try Last.fm first
        lastfm_client = LastFMClient()
        artist = audio.channel_name or 'Unknown Artist'
        title = audio.title
        
        track_info = lastfm_client.search_track(artist, title)
        
        if track_info and 'images' in track_info:
            # Save album cover from Last.fm
            for img in track_info['images']:
                if img['size'] in ['large', 'extralarge', 'mega']:
                    # Check if artwork already exists
                    if not Artwork.objects.filter(
                        audio=audio,
                        source='lastfm',
                        artwork_type='audio_cover'
                    ).exists():
                        artwork = Artwork.objects.create(
                            audio=audio,
                            artwork_type='audio_cover',
                            source='lastfm',
                            url=img['url'],
                            priority=20
                        )
                        
                        # Download and save locally
                        download_artwork.delay(artwork.id)
                        
                        logger.info(f"Created Last.fm artwork for audio {audio_id}")
                    break
        
        # Try Fanart.tv if the artist's MusicBrainz ID is known. The track's own ID
        # (lastfm_mbid) names a recording and must not stand in for it.
        try:
            metadata = MusicMetadata.objects.get(audio=audio)
            if metadata.fanart_artist_id:
                fanart_client = FanartClient()
                artist_images = fanart_client.get_artist_images(metadata.fanart_artist_id)
                
                if artist_images:
                    # Save artist thumbnail
                    if artist_images['thumbnails']:
                        img = artist_images['thumbnails'][0]
                        if not Artwork.objects.filter(
                            audio=audio,
                            source='fanart',
                            artwork_type='audio_cover'
                        ).exists():
                            artwork = Artwork.objects.create(
                                audio=audio,
                                artwork_type='audio_cover',
                                source='fanart',
                                url=img['url'],
                                priority=30
                            )
                            download_artwork.delay(artwork.id)
                            logger.info(f"Created Fanart.tv artwork for audio {audio_id}")
        except MusicMetadata.DoesNotExist:
            pass
        
        # Keep the YouTube thumbnail too, as the fallback
        archive_track_artwork(audio)
        
    except Audio.DoesNotExist:
        logger.error(f"Audio {audio_id} not found")
    except Exception as e:
        logger.error(f"Error fetching artwork for audio {audio_id}: {e}")
        raise self.retry(exc=e, countdown=300)


@shared_task(bind=True, max_retries=3)
def fetch_artist_info(self, channel_id: int):
    """
    Fetch artist information from Last.fm
    
    Args:
        channel_id: Channel ID
    """
    if not lastfm_is_configured():
        return
    try:
        channel = Channel.objects.get(id=channel_id)
        client = LastFMClient()
        
        artist_name = channel.channel_name
        artist_info = client.get_artist_info(artist_name)
        info, created = ArtistInfo.objects.get_or_create(channel=channel)

        if not artist_info:
            logger.warning(f"No artist info found on Last.fm for: {artist_name}")
            _record_miss(info)
            return
        
        info.bio = artist_info.get('bio', '')
        info.bio_summary = artist_info.get('bio_summary', '')
        info.lastfm_url = artist_info.get('url', '')
        info.lastfm_mbid = artist_info.get('mbid', '')
        info.lastfm_listeners = artist_info.get('listeners', 0)
        info.lastfm_playcount = artist_info.get('playcount', 0)
        info.tags = artist_info.get('tags', [])
        info.similar_artists = artist_info.get('similar_artists', [])
        info.metadata_fetched = True
        
        info.save()
        
        logger.info(f"Updated artist info for channel {channel_id}")
        
        # Also fetch artist artwork
        fetch_artist_artwork.delay(channel_id)
        
    except Channel.DoesNotExist:
        logger.error(f"Channel {channel_id} not found")
    except Exception as e:
        logger.error(f"Error fetching artist info for channel {channel_id}: {e}")
        raise self.retry(exc=e, countdown=300)


@shared_task(bind=True, max_retries=3)
def fetch_artist_artwork(self, channel_id: int):
    """
    Fetch artist artwork from Last.fm and Fanart.tv
    
    Args:
        channel_id: Channel ID
    """
    try:
        channel = Channel.objects.get(id=channel_id)
        
        # Try Last.fm first
        lastfm_client = LastFMClient()
        artist_name = channel.channel_name
        artist_info = lastfm_client.get_artist_info(artist_name)
        
        if artist_info and 'images' in artist_info:
            # Save artist image from Last.fm
            for img in artist_info['images']:
                if img['size'] in ['large', 'extralarge', 'mega']:
                    if not Artwork.objects.filter(
                        channel=channel,
                        source='lastfm',
                        artwork_type='artist_image'
                    ).exists():
                        artwork = Artwork.objects.create(
                            channel=channel,
                            artwork_type='artist_image',
                            source='lastfm',
                            url=img['url'],
                            priority=20
                        )
                        download_artwork.delay(artwork.id)
                        logger.info(f"Created Last.fm artist image for channel {channel_id}")
                    break
        
        # Try Fanart.tv if we have MusicBrainz ID
        try:
            info = ArtistInfo.objects.get(channel=channel)
            if info.lastfm_mbid:
                fanart_client = FanartClient()
                artist_images = fanart_client.get_artist_images(info.lastfm_mbid)
                
                if artist_images:
                    # Save artist thumbnail
                    if artist_images['thumbnails'] and not Artwork.objects.filter(
                        channel=channel,
                        source='fanart',
                        artwork_type='artist_image'
                    ).exists():
                        img = artist_images['thumbnails'][0]
                        artwork = Artwork.objects.create(
                            channel=channel,
                            artwork_type='artist_image',
                            source='fanart',
                            url=img['url'],
                            priority=30
                        )
                        download_artwork.delay(artwork.id)
                    
                    # Save artist banner
                    if artist_images['banners'] and not Artwork.objects.filter(
                        channel=channel,
                        source='fanart',
                        artwork_type='artist_banner'
                    ).exists():
                        img = artist_images['banners'][0]
                        artwork = Artwork.objects.create(
                            channel=channel,
                            artwork_type='artist_banner',
                            source='fanart',
                            url=img['url'],
                            priority=30
                        )
                        download_artwork.delay(artwork.id)
                    
                    # Save artist logo
                    if (artist_images['logos_hd'] or artist_images['logos']) and not Artwork.objects.filter(
                        channel=channel,
                        source='fanart',
                        artwork_type='artist_logo'
                    ).exists():
                        img = artist_images['logos_hd'][0] if artist_images['logos_hd'] else artist_images['logos'][0]
                        artwork = Artwork.objects.create(
                            channel=channel,
                            artwork_type='artist_logo',
                            source='fanart',
                            url=img['url'],
                            priority=30
                        )
                        download_artwork.delay(artwork.id)
                    
                    logger.info(f"Created Fanart.tv artwork for channel {channel_id}")
        except ArtistInfo.DoesNotExist:
            pass
        
        # Use YouTube thumbnail as fallback
        if channel.channel_thumbnail and not Artwork.objects.filter(channel=channel, source='youtube').exists():
            artwork = Artwork.objects.create(
                channel=channel,
                artwork_type='artist_image',
                source='youtube',
                url=channel.channel_thumbnail,
                priority=10
            )
            download_artwork.delay(artwork.id)
            logger.info(f"Created YouTube thumbnail for channel {channel_id}")
        
    except Channel.DoesNotExist:
        logger.error(f"Channel {channel_id} not found")
    except Exception as e:
        logger.error(f"Error fetching artist artwork for channel {channel_id}: {e}")
        raise self.retry(exc=e, countdown=300)


def request_artwork_download(artwork_id, account_id):
    """Queue a download someone asked for, unless their account has one pending already.

    Returns the id of the artwork whose download is pending: this one, whether it was queued now
    or before, or the other one that has to finish first. None if that finished just now.
    """
    pending_key = PENDING_DOWNLOAD_KEY.format(account_id=account_id)
    if not cache.add(pending_key, artwork_id, PENDING_DOWNLOAD_EXPIRY_SECONDS):
        return cache.get(pending_key)
    try:
        download_artwork.delay(artwork_id, requested_by=account_id)
    except Exception:
        cache.delete(pending_key)
        raise
    return artwork_id


def _clear_pending_download(artwork_id, account_id):
    pending_key = PENDING_DOWNLOAD_KEY.format(account_id=account_id)
    # The entry may have expired and been taken by a later request.
    if cache.get(pending_key) == artwork_id:
        cache.delete(pending_key)


def _keep_downloaded_image(artwork, image_data, extension):
    """Write the image as this row's own file if it fits its owner's quota.

    One file per row, so deleting any row frees exactly the bytes it was counted for.
    """
    with transaction.atomic():
        lock_artwork_publication()
        account = lock_storage_owner(artwork.owner_id)
        # Raises if the row was deleted during the fetch, before anything is written.
        kept = Artwork.objects.select_for_update().get(pk=artwork.pk)
        if kept.owner_id != artwork.owner_id or kept.url != artwork.url:
            raise IngestionRefused('Artwork changed during download.')
        if account is not None:
            refuse_if_added_bytes_exceed_quota(account, len(image_data) - (kept.file_size or 0))
        replaced_path = kept.local_path
        kept.local_path = write_artwork_file(f'artwork_{kept.pk}.{extension}', image_data)
        kept.file_size = len(image_data)
        kept.save(update_fields=['local_path', 'file_size'])
        if replaced_path and replaced_path != kept.local_path:
            transaction.on_commit(partial(remove_image_nothing_keeps, replaced_path))


def _download_artwork(artwork_id):
    artwork = Artwork.objects.get(id=artwork_id)

    if not artwork.url:
        logger.warning(f"No URL for artwork {artwork_id}")
        return

    # Artwork.url can be user-supplied through ArtworkViewSet, so the fetch is bounded and
    # every hop validated, and only a decoded image ever reaches the disk.
    try:
        fetched = fetch_public_url(artwork.url, MAX_ARTWORK_BYTES, ARTWORK_FETCH_DEADLINE_SECONDS)
        extension = EXTENSION_BY_MIME_TYPE[decoded_mime_type(fetched.content)]
        _keep_downloaded_image(artwork, fetched.content, extension)
    except (FetchRefused, InvalidArtworkImage, IngestionRefused) as refusal:
        logger.warning("Refused artwork fetch for artwork %s: %s", artwork_id, refusal)
        return

    logger.info(f"Downloaded artwork {artwork_id}")

    # If it's audio cover, embed in file
    if artwork.audio and artwork.artwork_type in ['audio_cover', 'audio_thumbnail']:
        embed_artwork_in_audio.delay(artwork.audio.id, artwork_id)


@shared_task(
    bind=True, max_retries=3,
    soft_time_limit=ARTWORK_TASK_SOFT_LIMIT_SECONDS, time_limit=ARTWORK_TASK_LIMIT_SECONDS,
)
def download_artwork(self, artwork_id: int, requested_by: int = None):
    """
    Download artwork from URL and save locally
    
    Args:
        artwork_id: Artwork ID
        requested_by: Account that asked for it, or None when a background fetch did. A request
            is not retried, since whoever made it can ask again.
    """
    try:
        _download_artwork(artwork_id)
    except Artwork.DoesNotExist:
        logger.error(f"Artwork {artwork_id} not found")
    except Exception as e:
        logger.error(f"Error downloading artwork {artwork_id}: {e}")
        if requested_by is None:
            raise self.retry(exc=e, countdown=300)
    finally:
        if requested_by is not None:
            _clear_pending_download(artwork_id, requested_by)


@shared_task(bind=True)
def embed_artwork_in_audio(self, audio_id: int, artwork_id: int = None):
    """
    Embed artwork in audio file using ID3 tags
    
    Args:
        audio_id: Audio ID
        artwork_id: Optional specific artwork ID to embed (uses best if not provided)
    """
    try:
        audio = Audio.objects.get(id=audio_id)
        
        if not audio.file_path:
            logger.warning(f"No media file for audio {audio_id}")
            return
        
        if artwork_id is not None:
            artwork = Artwork.embeddable_in(audio).filter(id=artwork_id).first()
            if not artwork or not artwork.local_path:
                return
            try:
                image_data, mime_type = load_artwork_image(artwork)
            except InvalidArtworkImage:
                return
        else:
            from audio.artwork_archive import TRACK, usable_artwork

            selected = usable_artwork(TRACK, audio)
            if not selected:
                return
            artwork, image_data, mime_type = selected

        service = ID3TagService()
        if publish_tagged_copy(audio, lambda path: service.embed_cover_art(path, image_data, mime_type), artwork=artwork):
            logger.info(f"Embedded artwork in audio {audio_id}")
        else:
            logger.warning(f"Did not publish embedded artwork for audio {audio_id}")
    except IngestionRefused:
        logger.info("No quota for embedded artwork on audio %s", audio_id)
    except Audio.DoesNotExist:
        logger.error(f"Audio {audio_id} not found")
    except Exception as e:
        logger.error(f"Error embedding artwork for audio {audio_id}: {e}")


@shared_task(name='audio.auto_fetch_artwork_batch')
def auto_fetch_artwork_batch(limit: int = 50):
    """
    Look up Last.fm metadata for tracks that have none yet; a match also fetches its artwork.

    Selection goes by the metadata record alone. Every download keeps a thumbnail, so going
    by artwork would leave almost every track out. The name is the scheduled task's name.

    Args:
        limit: Maximum number of audio to process
    """
    if not lastfm_is_configured():
        return

    due = _due_for_enrichment(Audio.objects.all(), 'music_metadata', MusicMetadata, limit)
    for audio in due:
        fetch_metadata_for_audio.delay(audio.id)

    logger.info(f"Queued metadata fetch for {len(due)} audio tracks")


@shared_task(name='audio.auto_fetch_artist_info_batch')
def auto_fetch_artist_info_batch(limit: int = 20):
    """
    Auto-fetch artist info for channels without info
    
    Args:
        limit: Maximum number of channels to process
    """
    if not lastfm_is_configured():
        return

    due = _due_for_enrichment(Channel.objects.all(), 'artist_info', ArtistInfo, limit)
    for channel in due:
        fetch_artist_info.delay(channel.id)

    logger.info(f"Queued artist info fetch for {len(due)} channels")


@shared_task
def update_id3_tags_from_metadata(audio_id: int):
    """
    Update ID3 tags in audio file from metadata
    
    Args:
        audio_id: Audio ID
    """
    try:
        audio = Audio.objects.get(id=audio_id)
        
        if not audio.file_path:
            logger.warning(f"No media file for audio {audio_id}")
            return
        
        # Prepare tags
        tags = {
            'title': audio.title,
            'artist': audio.channel_name or 'Unknown Artist',
        }
        
        # Add metadata if available
        try:
            metadata = MusicMetadata.objects.get(audio=audio)
            if metadata.album_name:
                tags['album'] = metadata.album_name
            if metadata.album_artist:
                tags['album_artist'] = metadata.album_artist
            if metadata.release_year:
                tags['year'] = str(metadata.release_year)
            if metadata.genre:
                tags['genre'] = metadata.genre
            if metadata.track_number:
                tags['track_number'] = metadata.track_number
            if metadata.disc_number:
                tags['disc_number'] = metadata.disc_number
        except MusicMetadata.DoesNotExist:
            pass
        
        # Write tags
        def write(path):
            if audio.metadata_updated:
                from audio.tag_writer import write_metadata_to_file
                return write_metadata_to_file(
                    path, title=audio.title, artist=audio.artist, album=audio.album, year=audio.year,
                    genre=audio.genre, track_number=audio.track_number,
                )
            return ID3TagService().write_tags(path, tags)

        success = publish_tagged_copy(audio, write)
        
        if success:
            logger.info(f"Updated ID3 tags for audio {audio_id}")
        else:
            logger.error(f"Failed to update ID3 tags for audio {audio_id}")
        
    except Audio.DoesNotExist:
        logger.error(f"Audio {audio_id} not found")
    except Exception as e:
        logger.error(f"Error updating ID3 tags for audio {audio_id}: {e}")


# Small, spaced batches: this only reads images YouTube already serves to every viewer, but it
# should never look like a crawler.
ARCHIVE_BATCH_SIZE = 100
ARCHIVE_PAUSE_SECONDS = 1


@shared_task(name='audio.archive_artwork')
def archive_artwork_task(owner_field: str, subject_id: int):
    """Keep one track's, playlist's or channel's artwork: a page asked and found an untried link."""
    subject_model = Artwork._meta.get_field(owner_field).related_model
    subject = subject_model.objects.filter(pk=subject_id).first()
    if subject is not None:
        archive_artwork(owner_field, subject)


@shared_task(name='audio.archive_missing_artwork')
def archive_missing_artwork(limit: int = ARCHIVE_BATCH_SIZE):
    """Keep the artwork of downloaded tracks that have not had theirs kept yet."""
    import time

    waiting = (
        Audio.objects.exclude(file_path='')
        .exclude(thumbnail_url='')
        .exclude(artworks__artwork_type=THUMBNAIL_TYPE)
        .order_by('-downloaded_date')[:limit]
    )
    kept = 0
    for audio in waiting:
        if archive_track_artwork(audio) is not None:
            kept += 1
        time.sleep(ARCHIVE_PAUSE_SECONDS)
    return f'Kept artwork for {kept} of {len(waiting)} tracks'
