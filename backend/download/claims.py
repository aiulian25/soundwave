"""Who may work on a queued download, and for how long.

A worker owns a row only while it holds the row's current claim token. Deleting a row, or
a lease that expired, takes that away, so a stale worker can never publish or overwrite.
"""

import logging
import threading
import uuid
from contextlib import contextmanager
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from download.models import DownloadQueue

logger = logging.getLogger(__name__)

# Long enough to survive a few missed heartbeats, short enough that a crash recovers soon.
LEASE_DURATION = timedelta(minutes=5)
HEARTBEAT_INTERVAL_SECONDS = 60
# Rows claimed before leases existed have none; give their old worker the old allowance.
LEGACY_STUCK_AGE = timedelta(minutes=30)

YOUTUBE_WATCH_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'}
YOUTUBE_SHORT_HOST = 'youtu.be'
YOUTUBE_SHORTS_PREFIX = '/shorts/'
YOUTUBE_COLLECTION_PREFIXES = ('/playlist', '/channel/', '/c/', '/user/', '/@')
UNFINISHED_STATUSES = ('pending', 'downloading', 'failed')


def canonical_download_url(url):
    """One spelling per YouTube video, so the same video cannot be queued twice."""
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    video_id = ''
    if host == YOUTUBE_SHORT_HOST:
        video_id = parsed.path.strip('/')
    elif host in YOUTUBE_WATCH_HOSTS and parsed.path.startswith(YOUTUBE_SHORTS_PREFIX):
        video_id = parsed.path[len(YOUTUBE_SHORTS_PREFIX):].strip('/')
    elif host in YOUTUBE_WATCH_HOSTS and parsed.path.rstrip('/') == '/watch':
        video_id = parse_qs(parsed.query).get('v', [''])[0]
    return f'https://www.youtube.com/watch?v={video_id}' if video_id else url


def is_youtube_collection_url(url):
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    return host in YOUTUBE_WATCH_HOSTS and parsed.path.startswith(YOUTUBE_COLLECTION_PREFIXES)


def claim_download(queue_id):
    """Atomically take a pending row; returns its token, or None for any duplicate delivery."""
    token = uuid.uuid4()
    now = timezone.now()
    claimed = DownloadQueue.objects.filter(pk=queue_id, status='pending').update(
        status='downloading',
        claim_token=token,
        lease_expires_at=now + LEASE_DURATION,
        started_date=now,
    )
    return token if claimed else None


def _held_claim(queue_id, token):
    return DownloadQueue.objects.filter(pk=queue_id, claim_token=token, status='downloading')


def renew_claim(queue_id, token):
    renewed = _held_claim(queue_id, token).update(lease_expires_at=timezone.now() + LEASE_DURATION)
    return renewed > 0


def fail_claim(queue_id, token, error_message):
    """Returns False when the claim is gone, so a stale worker's failure overwrites nothing."""
    failed = _held_claim(queue_id, token).update(
        status='failed',
        error_message=error_message,
        claim_token=None,
        lease_expires_at=None,
    )
    return failed > 0


def locked_claim(queue_id, token):
    """The row, locked, if this worker may still publish. Call inside a transaction."""
    return _held_claim(queue_id, token).select_for_update().first()


def expired_claims():
    now = timezone.now()
    return DownloadQueue.objects.filter(status='downloading').filter(
        Q(lease_expires_at__lt=now)
        | Q(lease_expires_at__isnull=True, started_date__lt=now - LEGACY_STUCK_AGE)
    )


def _make_pending_to_start(queue_item, changed_fields=()):
    """Pending, and marked as wanted.

    Every caller dispatches the download next. `auto_start` is what lets
    resume_pending_downloads start the row later if that dispatch is lost.
    """
    queue_item.status = 'pending'
    queue_item.auto_start = True
    queue_item.save(update_fields=['status', 'auto_start', *changed_fields])


def requeue_if_failed(queue_item):
    """A failed row needs to be pending again before a new delivery may claim it."""
    if queue_item.status != 'failed':
        return
    _make_pending_to_start(queue_item)


def requeue_for_manual_retry(queue_item):
    """The owner asked for this failed download to be tried again, with a fresh retry budget."""
    queue_item.error_message = f'Manual retry: {queue_item.error_message or ""}'
    queue_item.retry_count = 0
    _make_pending_to_start(queue_item, changed_fields=['error_message', 'retry_count'])


IN_PROGRESS_STATUSES = ('pending', 'downloading')


def _track_is_in_library(queue_item):
    from audio.models import Audio  # audio's storage layer imports this app's models

    downloaded = Audio.objects.filter(owner_id=queue_item.owner_id, youtube_id=queue_item.youtube_id)
    return bool(queue_item.youtube_id) and downloaded.exclude(file_path='').exists()


def requeue_for_explicit_request(queue_item):
    """The owner asked for this link again. Returns True if the row was made pending.

    A failed or dismissed row, or a finished one whose track has since gone, would otherwise
    stay as it is and the request would silently do nothing.
    """
    if queue_item.status in IN_PROGRESS_STATUSES:
        return False
    if queue_item.status == 'completed' and _track_is_in_library(queue_item):
        return False
    queue_item.error_message = ''
    queue_item.retry_count = 0
    queue_item.completed_date = None
    _make_pending_to_start(queue_item, changed_fields=['error_message', 'retry_count', 'completed_date'])
    return True


COMPLETED_STATUS = 'completed'


class QueueLimitReached(Exception):
    """The owner already holds as many unfinished queue rows as one account may."""


def _refuse_if_queue_would_overflow(account, canonical_urls):
    # Accounts without a storage limit are the operators; they are not limited here either.
    if account.has_unlimited_storage:
        return
    queued = DownloadQueue.objects.filter(owner=account)
    already_queued = set(queued.filter(url__in=canonical_urls).values_list('url', flat=True))
    new_row_count = len(set(canonical_urls) - already_queued)
    if new_row_count == 0:
        return
    # Failed and dismissed rows persist as well, so only completed downloads are left out.
    unfinished_count = queued.exclude(status=COMPLETED_STATUS).count()
    limit = settings.MAX_UNFINISHED_DOWNLOADS_PER_USER
    if unfinished_count + new_row_count > limit:
        raise QueueLimitReached(
            f'Your download queue is full ({limit} unfinished downloads). Clear some or let them finish first.'
        )


def queue_requested_downloads(owner, urls, auto_start):
    """Queue each link once for this owner. Returns `(rows, rows_to_start)`, one row per link given.

    Raises QueueLimitReached, having queued nothing, when the new rows would take the owner
    past the limit. Starting the returned rows is left to the caller, after this has committed.
    """
    canonical_urls = [canonical_download_url(url) for url in urls]
    rows = []
    rows_to_start = []
    with transaction.atomic():
        # The lock serialises one owner's requests, so concurrent ones cannot overshoot together.
        account = type(owner).objects.select_for_update().get(pk=owner.pk)
        _refuse_if_queue_would_overflow(account, canonical_urls)
        for url in canonical_urls:
            row, created = DownloadQueue.objects.get_or_create(
                owner=owner, url=url, defaults={'auto_start': auto_start},
            )
            rows.append(row)
            # Start a new row, or one that is stuck in a state that would never produce the track
            if auto_start and (created or requeue_for_explicit_request(row)):
                rows_to_start.append(row)
    return rows, rows_to_start


def keep_deleted_track_away(owner, youtube_id):
    """The owner deleted this track: leave a tombstone so no sync downloads it again.

    Without one, a sync finds a finished row with no track, or no row at all, and fetches it.
    Adding the link again or a forced recheck still brings it back. Clearing the claim stops a
    download of it that is running.
    """
    rows = DownloadQueue.objects.filter(owner=owner, youtube_id=youtube_id)
    if rows.exists():
        rows.update(status='ignored', error_message='', claim_token=None, lease_expires_at=None)
        return
    DownloadQueue.objects.update_or_create(
        owner=owner,
        url=f'https://www.youtube.com/watch?v={youtube_id}',
        defaults={'youtube_id': youtube_id, 'status': 'ignored'},
    )


def cancel_unfinished_downloads(owner, **source):
    """Removing a subscription cancels work it started; deleting the row is what cancels it.

    Finished tracks and `ignored` tombstones are left alone.
    """
    return DownloadQueue.objects.filter(owner=owner, status__in=UNFINISHED_STATUSES, **source).delete()[0]


@contextmanager
def keep_claim_alive(queue_id, token):
    """Renew the lease from a thread, so slow work outlives it and a dead worker does not.

    Yields an event that is set once the claim is gone, for the worker to stop early.
    """
    stopping = threading.Event()
    claim_lost = threading.Event()

    def heartbeat():
        try:
            while not stopping.wait(HEARTBEAT_INTERVAL_SECONDS):
                try:
                    if not renew_claim(queue_id, token):
                        claim_lost.set()
                        return
                except DatabaseError:
                    # A database blip is not a lost claim; publication re-checks anyway.
                    logger.warning('Could not renew the lease on download %s', queue_id, exc_info=True)
        finally:
            connection.close()

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        yield claim_lost
    finally:
        stopping.set()
        thread.join()
