"""What keeps exports from exhausting the machine: size, space, concurrency and scratch.

Work goes in a dedicated folder on the cache volume rather than /tmp, which is a small tmpfs
in production, and nothing here ever touches source media.
"""

import errno
import logging
from contextlib import ExitStack
from threading import Lock
from uuid import uuid4
import shutil
import time
from pathlib import Path

from django.conf import settings
from django.core.cache import cache, caches
from django.core.cache.backends.redis import RedisCache
from django.db import transaction
from django.http import FileResponse

from audio.models_export import STATUS_CANCELED, STATUS_EXPIRED, STATUS_FAILED, ExportJob
from common.scratch import EXPORT, create_workspace, discard_workspace, managed_workspaces
from config.settings import validate_scratch_roots

logger = logging.getLogger(__name__)

# Worst case for uncompressed-equivalent CD audio, which FLAC stays below on real material.
_FLAC_BYTES_PER_SECOND = 176_400
_MP3_BYTES_PER_SECOND = {'high': 40_000, 'medium': 24_000, 'low': 16_000}
_WORST_MP3_BYTES_PER_SECOND = _MP3_BYTES_PER_SECOND['high']

MAX_EXPORT_TRACKS = 50
SYNC_SLOT = 'sync'
JOB_SLOT = 'job'
_SLOT_KEY = 'export_slot:{group}:{index}'
_ORPHAN_SCRATCH_AGE_SECONDS = 6 * 60 * 60
TOO_LARGE_MESSAGE = 'This export is too large. Choose fewer tracks or a smaller format.'


class ExportRefused(Exception):
    """The export must not start. `status` is the HTTP answer and `message` says why."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _track_estimate(audio, target_format, quality):
    source_is_target = (audio.file_path or '').lower().endswith(f'.{target_format}')
    if source_is_target and (quality == 'original' or target_format == 'flac'):
        return audio.file_size or 0
    if target_format == 'flac':
        return audio.duration * _FLAC_BYTES_PER_SECOND
    return audio.duration * _MP3_BYTES_PER_SECOND.get(quality, _WORST_MP3_BYTES_PER_SECOND)


def estimated_export_bytes(tracks, target_format, quality):
    return sum(_track_estimate(audio, target_format, quality) for audio in tracks)


def scratch_root():
    # A previously safe mount can be replaced while a worker is alive.
    validate_scratch_roots(
        settings.EXPORT_SCRATCH_DIR, settings.FILE_UPLOAD_TEMP_DIR, settings.MEDIA_ROOT, settings.DATA_DIR,
    )
    root = Path(settings.EXPORT_SCRATCH_DIR)
    root.mkdir(parents=True, exist_ok=True)
    return root


def check_playlist_budget(tracks, options):
    sizes = [_track_estimate(track, options['format'], options['quality']) for track in tracks]
    estimated = sum(sizes)
    # The last converted file can still be on disk while its ZIP entry is written.
    refuse_if_no_room(estimated, temporary_bytes=max(sizes, default=0))
    return estimated


def refuse_if_no_room(estimated_bytes, *, temporary_bytes=0):
    """Admission from an estimate; refuse_if_over_cap holds the real output to the same cap."""
    if estimated_bytes > settings.EXPORT_MAX_BYTES:
        raise ExportRefused(413, TOO_LARGE_MESSAGE)
    free_bytes = shutil.disk_usage(scratch_root()).free
    if free_bytes < estimated_bytes + temporary_bytes + settings.EXPORT_MIN_FREE_BYTES:
        raise ExportRefused(507, 'There is not enough free space for this export right now.')


def refuse_if_over_cap(actual_bytes):
    """The finished file, converted and with tags and artwork embedded, must fit the cap too."""
    if actual_bytes > settings.EXPORT_MAX_BYTES:
        raise ExportRefused(413, TOO_LARGE_MESSAGE)


def new_scratch_dir():
    return create_workspace(scratch_root(), EXPORT)


def remove_scratch_dir(path, *, orphan=False):
    """Return True only when the directory is gone. Never remove source media."""
    try:
        root = scratch_root()
    except (OSError, ValueError) as error:
        logger.warning('[Export] Skipping scratch cleanup: %s', error)
        return False
    cutoff = time.time() - _ORPHAN_SCRATCH_AGE_SECONDS if orphan else None
    return discard_workspace(root, Path(path), EXPORT, older_than=cutoff)


def cleanup_job_after_commit(job_id, worker_dir=None):
    """Once the writer has stopped, serialize cleanup with other callbacks and sweeps."""
    def cleanup():
        with transaction.atomic():
            job = ExportJob.objects.select_for_update().only('status', 'scratch_dir').filter(pk=job_id).first()
            if job is None:
                # The playlist or account may have disappeared during conversion.
                if worker_dir:
                    remove_scratch_dir(worker_dir)
                return
            if job.status not in (STATUS_CANCELED, STATUS_EXPIRED, STATUS_FAILED) or not job.scratch_dir:
                return
            if worker_dir and str(worker_dir) != job.scratch_dir:
                return
            # Ownership is ambiguous if a second job still references this workspace.
            if ExportJob.objects.exclude(pk=job_id).filter(scratch_dir=job.scratch_dir).exists():
                return
            if remove_scratch_dir(job.scratch_dir):
                ExportJob.objects.filter(pk=job_id, scratch_dir=job.scratch_dir).update(scratch_dir='')

    transaction.on_commit(cleanup)


_lease_lock = Lock()
_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


def reserve(key, lifetime_seconds):
    token = uuid4().hex
    with _lease_lock:
        if cache.add(key, token, timeout=lifetime_seconds):
            return key, token
    return None


def release_slot(lease):
    key, token = lease
    backend = caches['default']
    if isinstance(backend, RedisCache):
        client = backend._cache
        physical = backend.make_and_validate_key(key)
        client.get_client(physical, write=True).eval(_RELEASE, 1, physical, client._serializer.dumps(token))
    else:
        # The local-memory test backend shares this lock with reserve().
        with _lease_lock:
            if backend.get(key) == token:
                backend.delete(key)


def take_slot(group, capacity, lifetime_seconds):
    """A lease to hand back to release_slot, or None when every slot is taken. Slots expire, so a
    killed process cannot hold one forever."""
    for index in range(capacity):
        key = _SLOT_KEY.format(group=group, index=index)
        lease = reserve(key, lifetime_seconds)
        if lease:
            return lease
    return None


def slot_taken(group, capacity):
    """Whether any of the group's slots is held right now."""
    return any(cache.get(_SLOT_KEY.format(group=group, index=index)) is not None for index in range(capacity))


def take_sync_slot():
    key = take_slot(SYNC_SLOT, settings.EXPORT_MAX_SYNC, settings.EXPORT_SLOT_LIFETIME_SECONDS)
    if key is None:
        raise ExportRefused(429, 'The server is busy with other exports. Please try again shortly.')
    return key


def start_export(stack):
    stack.callback(release_slot, take_sync_slot())
    scratch = new_scratch_dir()
    stack.callback(remove_scratch_dir, scratch)
    return scratch


def stream_export(stack, path, content_type, headers):
    stream = stack.enter_context(open(path, 'rb'))
    resources = ExitStack()
    response = ScratchFileResponse(
        stream, as_attachment=True, filename=path.name, content_type=content_type,
        headers=headers, cleanup=resources.close,
    )
    # Transfer file, scratch and leases only once all response setup has succeeded.
    resources.enter_context(stack.pop_all())
    return response


def storage_failure(error):
    if error.errno == errno.ENOSPC:
        return ExportRefused(507, 'The server ran out of space during this export.')
    return ExportRefused(500, 'Could not prepare the export file.')


class ScratchFileResponse(FileResponse):
    """Streams a file from disk and tidies up afterwards.

    The server closes a response whether the download finished or the client went away, so
    this is the one moment that is both safe and certain to happen.
    """

    def __init__(self, *args, cleanup, **kwargs):
        super().__init__(*args, **kwargs)
        self._cleanup = cleanup

    def close(self):
        try:
            super().close()
        finally:
            cleanup, self._cleanup = self._cleanup, None
            if cleanup:
                cleanup()


def removable_orphan_dirs(known_dirs, now=None):
    """Scratch folders no job claims that are too old to belong to a running request."""
    cutoff = (time.time() if now is None else now) - _ORPHAN_SCRATCH_AGE_SECONDS
    claimed = {Path(path) for path in known_dirs}
    try:
        return [
            path for path in managed_workspaces(scratch_root(), EXPORT, older_than=cutoff)
            if path not in claimed
        ]
    except (OSError, ValueError) as error:
        logger.warning('[Export] Skipping scratch sweep: %s', error)
        return []
