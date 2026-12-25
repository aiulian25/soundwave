"""Where each owner's media lives, and the only way bytes are removed or un-shared.

New downloads get a path no other owner can have. Older files may still be shared between
owners of the same video, so anything that removes or rewrites bytes must go through here.
"""

import filecmp
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Sum
from django.utils.text import get_valid_filename
from mutagen import File as MutagenFile
from mutagen import MutagenError

logger = logging.getLogger(__name__)

OWNER_MEDIA_DIRECTORY = 'users'
COPY_IN_PROGRESS_SUFFIX = '.copying'


def _audio_model():
    # audio.models imports this module for Audio.delete.
    from audio.models import Audio

    return Audio


def absolute_media_path(file_path):
    return Path(settings.MEDIA_ROOT) / file_path


def media_file_present(file_path):
    """A placeholder contributes nothing, and a stored path alone is not proof of a file."""
    return bool(file_path) and absolute_media_path(file_path).is_file()


def count_files_on_disk(tracks):
    """How many of these Audio rows have their file present, not merely a stored path."""
    stored_paths = tracks.exclude(file_path='').order_by().values_list('file_path', flat=True).iterator()
    return sum(media_file_present(path) for path in stored_paths)


def contained_media_path(file_path):
    """The resolved path, or None if a stored value points outside MEDIA_ROOT."""
    resolved = absolute_media_path(file_path).resolve()
    if resolved.is_relative_to(Path(settings.MEDIA_ROOT).resolve()):
        return resolved
    return None


def relative_media_path(absolute_path):
    return str(Path(absolute_path).relative_to(settings.MEDIA_ROOT))


def owner_download_template(owner_id):
    """yt-dlp output template; a literal % in MEDIA_ROOT must not read as a template field."""
    directory = Path(settings.MEDIA_ROOT) / OWNER_MEDIA_DIRECTORY / str(owner_id)
    return str(directory).replace('%', '%%') + '/%(id)s.%(ext)s'


def remove_if_unreferenced(file_path):
    """Returns True if bytes were removed. OSError propagates, for callers that report it."""
    if _audio_model().objects.filter(file_path=file_path).exists():
        return False
    path = contained_media_path(file_path)
    if path is None or not path.is_file():
        return False
    path.unlink()
    return True


def _remove_logging_failure(file_path):
    try:
        remove_if_unreferenced(file_path)
    except OSError as error:
        logger.warning("Could not delete audio file %s: %s", file_path, error)


def remove_after_commit(file_path):
    """A rolled-back transaction can restore a row but never the bytes, so those go last."""
    transaction.on_commit(lambda: _remove_logging_failure(file_path))


def _is_shared(audio):
    return _audio_model().objects.filter(file_path=audio.file_path).exclude(pk=audio.pk).exists()


def _private_path_for(audio, source):
    file_name = get_valid_filename(f'{audio.youtube_id}{source.suffix}')
    return Path(OWNER_MEDIA_DIRECTORY) / str(audio.owner_id) / file_name


def _copy_verified(source, target):
    in_progress = target.with_name(target.name + COPY_IN_PROGRESS_SUFFIX)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, in_progress)
    if not filecmp.cmp(source, in_progress, shallow=False):
        in_progress.unlink()
        raise OSError(f'Copy of {source} did not verify')
    os.replace(in_progress, target)


def ensure_private_file(audio):
    """Give this row bytes only it references, so they can safely be rewritten.

    The source is never moved or changed: another owner is still using it. Returns False,
    leaving the row as it was, when the bytes cannot be made private.
    """
    if not _is_shared(audio):
        return True

    source = contained_media_path(audio.file_path)
    if source is None or not source.is_file():
        logger.warning("Shared file for audio %s is missing or outside the media root", audio.pk)
        return False

    private_path = _private_path_for(audio, source)
    try:
        _copy_verified(source, absolute_media_path(private_path))
    except OSError as error:
        logger.warning("Could not make a private copy for audio %s: %s", audio.pk, error)
        return False

    # Only if nothing changed the row while copying; a concurrent winner's value stands.
    previous_path = audio.file_path
    new_path = str(private_path)
    _audio_model().objects.filter(pk=audio.pk, file_path=previous_path).update(file_path=new_path)
    audio.refresh_from_db(fields=['file_path'])
    return audio.file_path == new_path


class IngestionRefused(Exception):
    """A download stopped by policy; the message starts with a marker the interface translates."""


QUOTA_EXCEEDED_MARKER = '[quota_exceeded]'
DOWNLOAD_TOO_LARGE_MARKER = '[download_too_large]'
NOT_SINGLE_ITEM_MARKER = '[not_single_item]'
DISK_FULL_MARKER = '[disk_full]'
INVALID_OUTPUT_MARKER = '[invalid_output]'

MULTI_ENTRY_TYPES = {'playlist', 'multi_video'}
# First URL segments under /api/audio/; a track with one of these IDs could not be reached.
RESERVED_AUDIO_IDS = {'api', 'artists', 'list', 'local-audio', 'local-playlists', 'lyrics', 'lyrics-cache'}
# yt-dlp's codec for keeping the source audio as it is, only moved into its own container.
KEEP_SOURCE_CODEC = 'best'
# A source with no reported size is taken to be 320 kbps, above what YouTube's audio formats use.
ESTIMATED_SOURCE_BYTES_PER_SECOND = 40_000
ESTIMATE_FOR_UNKNOWN_DURATION_BYTES = 100 * 1024 * 1024
# Room above a reported size, and above a lossy encoder's target bitrate, which it can overshoot.
ESTIMATE_MARGIN = 1.5
BYTES_PER_KILOBIT = 1000 / 8
# yt-dlp reads a preferred quality up to this as a variable-bitrate level, not as kbps.
HIGHEST_QUALITY_LEVEL = 10
# Lossless output at its largest holds every decoded sample uncompressed. FFmpeg's FLAC encoder
# stores at most 24 bits a sample, and YouTube's audio decodes at up to 48 kHz. Frame headers
# add to that: 0.12% for white noise, measured with FFmpeg 7.1.
LOSSLESS_BYTES_PER_SAMPLE = 3
ASSUMED_SAMPLE_RATE = 48_000
ASSUMED_CHANNELS = 2
LOSSLESS_FRAME_OVERHEAD = 1.01
LOSSLESS_HEADER_ALLOWANCE_BYTES = 64 * 1024
# PostgreSQL advisory lock taken while a reservation reads the free space; any fixed number will do.
DISK_RESERVATION_LOCK_KEY = 0x5357_4449_534B


def refuse_unsuitable_source(info):
    """The worker publishes exactly one bounded track; anything else stops before bytes move."""
    if info.get('id') in RESERVED_AUDIO_IDS:
        raise IngestionRefused(f'{INVALID_OUTPUT_MARKER} This video has an ID the app cannot address.')
    if info.get('_type') in MULTI_ENTRY_TYPES:
        raise IngestionRefused(f'{NOT_SINGLE_ITEM_MARKER} This URL is a collection, not a single track.')
    if info.get('is_live'):
        raise IngestionRefused(f'{NOT_SINGLE_ITEM_MARKER} Live streams cannot be downloaded.')
    if (info.get('duration') or 0) > settings.MAX_DOWNLOAD_DURATION_SECONDS:
        raise IngestionRefused(f'{DOWNLOAD_TOO_LARGE_MARKER} This track is longer than the allowed duration.')


@dataclass(frozen=True)
class DownloadBudget:
    """What one download may hold on disk at once.

    The converter writes its output beside the source and removes the source only once it has
    finished, so both count. Each part is also the limit its writer is held to.
    """
    source_bytes: int
    output_bytes: int

    @property
    def reserved_bytes(self):
        return self.source_bytes + self.output_bytes


def _source_bytes(info):
    reported = info.get('filesize') or info.get('filesize_approx')
    if reported:
        return int(reported * ESTIMATE_MARGIN)
    duration = info.get('duration')
    if not duration:
        return ESTIMATE_FOR_UNKNOWN_DURATION_BYTES
    return int(duration * ESTIMATED_SOURCE_BYTES_PER_SECOND * ESTIMATE_MARGIN)


def _target_kbps(preferred_quality):
    kbps = float(preferred_quality or 0)
    return kbps if kbps > HIGHEST_QUALITY_LEVEL else None


def _output_bytes(info, source_bytes, preferred_codec, preferred_quality):
    if preferred_codec == KEEP_SOURCE_CODEC:
        return source_bytes
    duration = info.get('duration')
    if not duration:
        return ESTIMATE_FOR_UNKNOWN_DURATION_BYTES
    kbps = _target_kbps(preferred_quality)
    if kbps:
        return int(duration * kbps * BYTES_PER_KILOBIT * ESTIMATE_MARGIN)
    # No bitrate to go by, as for FLAC: the largest the samples can be.
    sample_rate = info.get('asr') or ASSUMED_SAMPLE_RATE
    channels = info.get('audio_channels') or ASSUMED_CHANNELS
    uncompressed_bytes = duration * sample_rate * channels * LOSSLESS_BYTES_PER_SAMPLE
    return int(uncompressed_bytes * LOSSLESS_FRAME_OVERHEAD) + LOSSLESS_HEADER_ALLOWANCE_BYTES


def download_budget(info, preferred_codec=None, preferred_quality=None):
    """The budget for downloading `info` and converting it as yt-dlp's audio extraction would."""
    largest_file = settings.MAX_DOWNLOAD_BYTES
    source_bytes = min(_source_bytes(info), largest_file)
    codec = preferred_codec or KEEP_SOURCE_CODEC
    output_bytes = min(_output_bytes(info, source_bytes, codec, preferred_quality), largest_file)
    return DownloadBudget(source_bytes, output_bytes)


def _quota_refusal(account):
    return IngestionRefused(f'{QUOTA_EXCEEDED_MARKER} Storage quota of {account.storage_quota_gb} GB is used up.')


def refuse_if_over_quota(owner):
    """Cheap check before any network work; reserve_download makes the binding decision."""
    if not owner.has_unlimited_storage and owner.storage_used_bytes() >= owner.storage_quota_bytes:
        raise _quota_refusal(owner)


def lock_storage_owner(owner_id):
    """Serialize reservations and publication before locking any queue row."""
    from user.models import Account

    # Allow a takeover to check its owner foreign key at commit while we wait for its row.
    return Account.objects.select_for_update(no_key=True).filter(pk=owner_id).first()


def _take_disk_reservation_lock():
    """Reservations for different owners read the same free space, so they take turns.

    SQLite has no such lock. It is not what production runs on, and there two owners'
    reservations at the same moment can still both count the same free space.
    """
    if connection.vendor != 'postgresql':
        return
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_advisory_xact_lock(%s)', [DISK_RESERVATION_LOCK_KEY])


def _reserved_by_other_downloads(queue_id):
    """Counted in full, also the part already written: free space has fallen by that part too."""
    from download.models import DownloadQueue

    others = DownloadQueue.objects.filter(status='downloading').exclude(pk=queue_id)
    return others.aggregate(total=Sum('reserved_bytes'))['total'] or 0


def reserve_download(queue_id, owner_id, reserved_bytes, *, claim_token):
    """Replace this claim's estimate. Return False for a lost claim and raise
    IngestionRefused if the current worker lacks space.
    """
    from download.models import DownloadQueue

    if claim_token is None:
        return False

    with transaction.atomic():
        account = lock_storage_owner(owner_id)
        if account is None:
            return False
        claim = DownloadQueue.objects.filter(
            pk=queue_id, owner_id=owner_id, status='downloading', claim_token=claim_token,
        )
        held = claim.select_for_update().values_list('reserved_bytes', flat=True).first()
        if held is None:
            return False

        _take_disk_reservation_lock()
        free_bytes = shutil.disk_usage(settings.MEDIA_ROOT).free - _reserved_by_other_downloads(queue_id)
        if free_bytes - reserved_bytes < settings.MIN_FREE_DISK_BYTES:
            raise IngestionRefused(f'{DISK_FULL_MARKER} Not enough free disk space for this download.')

        projected_usage = account.storage_used_bytes() - held + reserved_bytes
        if projected_usage > account.storage_quota_bytes and not account.has_unlimited_storage:
            raise _quota_refusal(account)
        return claim.update(reserved_bytes=reserved_bytes) > 0


def refuse_if_settling_exceeds_quota(account, queue_item, replaced_bytes, file_size):
    """Check actual bytes while the caller holds both the owner and claim locks."""
    used_by_everything_else = account.storage_used_bytes() - queue_item.reserved_bytes - replaced_bytes
    if used_by_everything_else + file_size > account.storage_quota_bytes and not account.has_unlimited_storage:
        raise _quota_refusal(account)


def refuse_if_added_bytes_exceed_quota(account, added_bytes):
    """Check bytes about to be written while the caller holds the owner's lock."""
    if added_bytes <= 0 or account.has_unlimited_storage:
        return
    if account.storage_used_bytes() + added_bytes > account.storage_quota_bytes:
        raise _quota_refusal(account)


def finished_download_path(info):
    """The relative path of the file yt-dlp reports having finished, not one inferred from a name."""
    requested = info.get('requested_downloads') or []
    finished_path = requested[-1].get('filepath') if requested else None
    if not finished_path:
        raise IngestionRefused(f'{INVALID_OUTPUT_MARKER} The download finished without an output file.')
    try:
        return relative_media_path(finished_path)
    except ValueError as error:
        raise IngestionRefused(f'{INVALID_OUTPUT_MARKER} The download finished outside the media folder.') from error


def validated_file_size(file_path, size_limit):
    """The file's real size, once it is proven to be finished audio within the limits.

    `size_limit` is where the converter stops writing. A file that reached it was cut short.
    """
    path = contained_media_path(file_path)
    if path is None or not path.is_file():
        raise IngestionRefused(f'{INVALID_OUTPUT_MARKER} The downloaded file is missing.')

    file_size = path.stat().st_size
    if file_size >= size_limit:
        raise IngestionRefused(f'{DOWNLOAD_TOO_LARGE_MARKER} The downloaded file is larger than allowed.')

    try:
        decoded = MutagenFile(path)
    except (MutagenError, OSError) as error:
        raise IngestionRefused(f'{INVALID_OUTPUT_MARKER} The downloaded file is not valid audio.') from error
    if decoded is None or not decoded.info.length:
        raise IngestionRefused(f'{INVALID_OUTPUT_MARKER} The downloaded file is not valid audio.')
    return file_size
