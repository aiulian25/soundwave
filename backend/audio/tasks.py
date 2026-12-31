"""Background playlist exports and their cleanup."""

import errno
import logging
from datetime import timedelta

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from audio.export import exportable_playlist_tracks, write_playlist_zip
from audio.export_limits import (
    JOB_SLOT,
    MAX_EXPORT_TRACKS,
    ExportRefused,
    check_playlist_budget,
    cleanup_job_after_commit,
    new_scratch_dir,
    release_slot,
    remove_scratch_dir,
    removable_orphan_dirs,
    slot_taken,
    take_slot,
)
from audio.models_export import (
    STATUS_CANCELED,
    STATUS_EXPIRED,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_READY,
    STATUS_RUNNING,
    ExportJob,
)

logger = logging.getLogger(__name__)

SLOT_RETRY_SECONDS = 30
JOB_SLOT_LIFETIME_SECONDS = settings.EXPORT_JOB_SOFT_LIMIT_SECONDS + 120
RESULT_LIFETIME = timedelta(hours=1)
# Running this long is well past the task's own hard limit, so only a killed worker leaves a job so.
ABANDONED_AFTER = timedelta(hours=2)
# Queued this long with the export slot free means its task was lost: a live one starts within
# SLOT_RETRY_SECONDS of the slot freeing. The sweeper sends it again.
QUEUED_RESEND_AFTER = timedelta(minutes=30)
# A job that has not started after this long is given up, so it cannot hold the owner's one
# active export forever.
QUEUED_GIVE_UP_AFTER = timedelta(hours=24)
NO_SPACE_MESSAGE = 'The server ran out of space during this export.'
TOO_LONG_MESSAGE = 'This export took too long.'
NOTHING_EXPORTED_MESSAGE = 'No tracks could be exported.'
FAILED_MESSAGE = 'This export failed.'
WAITED_TOO_LONG_MESSAGE = 'This export waited too long to start.'


def _finish(job_id, **fields):
    """Only an export still running can finish; a cancel that arrived first stands."""
    return ExportJob.objects.filter(pk=job_id, status=STATUS_RUNNING).update(**fields) == 1


def _fail(job, work_dir, message):
    _finish(job.pk, status=STATUS_FAILED, error_message=message)
    # A concurrent cancel may have won. Either way, the writer has stopped.
    cleanup_job_after_commit(job.pk, work_dir)


def _run_export(job):
    work_dir = None
    try:
        work_dir = new_scratch_dir()
        try:
            registered = ExportJob.objects.filter(pk=job.pk, status=STATUS_RUNNING).update(scratch_dir=str(work_dir))
        except Exception:
            remove_scratch_dir(work_dir)
            raise
        if not registered:
            remove_scratch_dir(work_dir)
            return
        if job.playlist.owner_id != job.owner_id:
            _fail(job, work_dir, NOTHING_EXPORTED_MESSAGE)
            return
        tracks = exportable_playlist_tracks(job.playlist, MAX_EXPORT_TRACKS)
        if not tracks:
            _fail(job, work_dir, NOTHING_EXPORTED_MESSAGE)
            return
        if len(tracks) > MAX_EXPORT_TRACKS:
            _fail(job, work_dir, f'Playlist exceeds the limit of {MAX_EXPORT_TRACKS} tracks.')
            return
        check_playlist_budget(tracks, job.options)
        if not ExportJob.objects.filter(pk=job.pk, status=STATUS_RUNNING).update(
            tracks_total=len(tracks), tracks_done=0,
        ):
            cleanup_job_after_commit(job.pk, work_dir)
            return

        def still_wanted():
            return ExportJob.objects.filter(pk=job.pk, status=STATUS_RUNNING).exists()

        def report_progress(tracks_done):
            ExportJob.objects.filter(pk=job.pk).update(tracks_done=tracks_done)

        outcome = write_playlist_zip(
            tracks, job.options, work_dir, job.playlist.title or job.playlist.playlist_id,
            still_wanted=still_wanted, report_progress=report_progress,
        )
        file_bytes = outcome.path.stat().st_size if outcome.exported_count else 0
    except ExportRefused as refusal:
        _fail(job, work_dir, refusal.message)
        return
    except SoftTimeLimitExceeded:
        _fail(job, work_dir, TOO_LONG_MESSAGE)
        return
    except OSError as error:
        logger.warning('[ExportJob] %s failed: %s', job.pk, error)
        _fail(job, work_dir, NO_SPACE_MESSAGE if error.errno == errno.ENOSPC else FAILED_MESSAGE)
        return
    except Exception:
        logger.exception('[ExportJob] %s failed', job.pk)
        _fail(job, work_dir, FAILED_MESSAGE)
        raise

    if outcome.exported_count == 0:
        _fail(job, work_dir, NOTHING_EXPORTED_MESSAGE)
        return

    finished = _finish(
        job.pk,
        status=STATUS_READY,
        file_name=outcome.path.name,
        file_bytes=file_bytes,
        summary={'omitted': outcome.omitted, 'warnings': outcome.warnings},
        expires_at=timezone.now() + RESULT_LIFETIME,
    )
    if not finished:
        cleanup_job_after_commit(job.pk, work_dir)


@shared_task(
    bind=True,
    name='audio.build_playlist_export',
    soft_time_limit=settings.EXPORT_JOB_SOFT_LIMIT_SECONDS,
    time_limit=settings.EXPORT_JOB_SOFT_LIMIT_SECONDS + 60,
)
def build_playlist_export(self, job_id):
    """Runs one export at a time, so background downloads always keep a worker."""
    slot = take_slot(JOB_SLOT, 1, JOB_SLOT_LIFETIME_SECONDS)
    if slot is None:
        if ExportJob.objects.filter(pk=job_id, status=STATUS_QUEUED).exists():
            self.apply_async(args=[job_id], countdown=SLOT_RETRY_SECONDS)
        return

    try:
        claimed = ExportJob.objects.filter(pk=job_id, status=STATUS_QUEUED).update(
            status=STATUS_RUNNING, started_at=timezone.now(),
        )
        if claimed:
            _run_export(ExportJob.objects.select_related('playlist').get(pk=job_id))
    finally:
        release_slot(slot)


def _resend_lost_queued_jobs(now):
    """A queued job waiting behind a running export is fine; with the slot free, its task was lost."""
    if slot_taken(JOB_SLOT, 1):
        return []
    lost = list(ExportJob.objects.filter(
        status=STATUS_QUEUED, created_at__lte=now - QUEUED_RESEND_AFTER, created_at__gt=now - QUEUED_GIVE_UP_AFTER,
    ))
    for job in lost:
        build_playlist_export.delay(str(job.pk))
    return lost


@shared_task(name='audio.sweep_export_scratch')
def sweep_export_scratch():
    """Frees finished exports past their expiry, jobs a dead worker left, and stray folders.

    A running job is judged by when it started; a queued one only by how long it has waited,
    and it is sent again, not failed, while there is still time for it to start.
    """
    now = timezone.now()

    expired = ExportJob.objects.filter(status=STATUS_READY, expires_at__lte=now).update(status=STATUS_EXPIRED)
    abandoned = ExportJob.objects.filter(status=STATUS_RUNNING, started_at__lte=now - ABANDONED_AFTER).update(
        status=STATUS_FAILED, error_message=FAILED_MESSAGE,
    )
    never_started = ExportJob.objects.filter(status=STATUS_QUEUED, created_at__lte=now - QUEUED_GIVE_UP_AFTER).update(
        status=STATUS_FAILED, error_message=WAITED_TOO_LONG_MESSAGE,
    )

    # Only published results have an expiry. A canceled conversion may still
    # be writing, so allow its full worker lease, regardless of time in queue.
    cutoff = now - timedelta(seconds=JOB_SLOT_LIFETIME_SECONDS)
    safe_to_discard = Q(expires_at__isnull=False) | Q(started_at__lte=cutoff) | Q(
        started_at__isnull=True, created_at__lte=cutoff,
    )
    pending = ExportJob.objects.exclude(scratch_dir='').filter(
        Q(status__in=(STATUS_EXPIRED, STATUS_FAILED)) | (Q(status=STATUS_CANCELED) & safe_to_discard)
    )
    for job_id in pending.values_list('pk', flat=True):
        cleanup_job_after_commit(job_id)

    resent = _resend_lost_queued_jobs(now)

    known_dirs = set(ExportJob.objects.exclude(scratch_dir='').values_list('scratch_dir', flat=True))
    for orphan in removable_orphan_dirs(known_dirs):
        # A worker may have recorded ownership since the initial snapshot.
        if not ExportJob.objects.filter(scratch_dir=str(orphan)).exists():
            remove_scratch_dir(orphan, orphan=True)

    return (f'{expired} expired, {abandoned} abandoned, '
            f'{never_started} never started, {len(resent)} resent')


