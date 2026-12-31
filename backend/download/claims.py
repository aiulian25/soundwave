"""Who may work on a queued download, and for how long.

A worker owns a row only while it holds the row's current claim token. Deleting a row, or
a lease that expired, takes that away, so a stale worker can never publish or overwrite.
"""

import logging
import math
import threading
import uuid
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import Q, TextField, Value
from django.db.models.functions import Concat
from django.utils import timezone

from audio.storage_service import lock_storage_owner
from common.youtube_urls import YOUTUBE_WATCH_HOSTS
from download.models import DownloadQueue

logger = logging.getLogger(__name__)

# Long enough to survive a few missed heartbeats, short enough that a crash recovers soon.
LEASE_DURATION = timedelta(minutes=5)
HEARTBEAT_INTERVAL_SECONDS = 60
# Rows claimed before leases existed have none; give their old worker the old allowance.
LEGACY_STUCK_AGE = timedelta(minutes=30)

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
        reserved_bytes=0,  # An earlier attempt's estimate must never count against this claim.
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
        reserved_bytes=0,
        lease_expires_at=None,
    )
    return failed > 0


def locked_claim(queue_id, token):
    """Lock the owner, then the still-current claim for publication inside a transaction."""
    if token is None:
        return None
    claim = _held_claim(queue_id, token)
    owner_id = claim.values_list('owner_id', flat=True).first()
    if owner_id is None:
        return None
    owner = lock_storage_owner(owner_id)
    if owner is None:
        return None

    # The claim could have changed while we waited for another download to finish.
    row = claim.filter(owner_id=owner.pk).select_for_update().first()
    if row is not None:
        row.owner = owner
    return row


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


def dispatch_download_after_commit(queue_id):
    from task.tasks import download_audio_task

    transaction.on_commit(partial(download_audio_task.delay, queue_id))


def _retry_failed(queue_item, **changes):
    """The row may have been dismissed, claimed or deleted since the caller read it."""
    return DownloadQueue.objects.filter(
        pk=queue_item.pk, owner_id=queue_item.owner_id, status='failed',
    ).update(status='pending', auto_start=True, **changes) == 1


def requeue_if_failed(queue_item):
    """A download requested from a track's page now belongs to that request."""
    return queue_item.status == 'failed' and _retry_failed(queue_item, source_channel_id=None, source_playlist_id='')


def requeue_for_manual_retry(queue_item):
    """The owner asked for this failed download to be tried again, with a fresh retry budget."""
    return _retry_failed(
        queue_item, retry_count=0,
        error_message=Concat(Value('Manual retry: '), 'error_message', output_field=TextField()),
    )


def _track_is_in_library(queue_item):
    from audio.models import Audio  # audio's storage layer imports this app's models

    downloaded = Audio.objects.filter(owner_id=queue_item.owner_id, youtube_id=queue_item.youtube_id)
    track = downloaded.only('file_path').first() if queue_item.youtube_id else None
    return track is not None and track.downloaded


def requeue_for_explicit_request(queue_item):
    """Start an admitted, locked row. The caller has checked any completed restart.

    A pending row may be parked or already waiting for a worker. Mark the former
    as wanted so the periodic sweep can recover it if dispatch fails.
    """
    if queue_item.status == 'downloading':
        return False
    if queue_item.status == 'pending':
        dispatch = not queue_item.auto_start
        if dispatch or queue_item.source_channel_id or queue_item.source_playlist_id:
            queue_item.auto_start = True
            queue_item.source_channel_id = None
            queue_item.source_playlist_id = ''
            queue_item.save(update_fields=['auto_start', 'source_channel_id', 'source_playlist_id'])
        return dispatch
    queue_item.error_message = ''
    queue_item.retry_count = 0
    queue_item.completed_date = None
    queue_item.source_channel_id = None
    queue_item.source_playlist_id = ''
    _make_pending_to_start(queue_item, changed_fields=[
        'error_message', 'retry_count', 'completed_date', 'source_channel_id', 'source_playlist_id',
    ])
    return True


COMPLETED_STATUS = 'completed'


class QueueLimitReached(Exception):
    """The owner already holds as many unfinished queue rows as one account may."""


def queue_room(account):
    """How many more unfinished rows the account may hold."""
    # Accounts without a storage limit are the operators; they are not limited here either.
    if account.has_unlimited_storage:
        return math.inf
    # Failed and dismissed rows persist as well, so only completed downloads are left out.
    unfinished_count = DownloadQueue.objects.filter(owner=account).exclude(status=COMPLETED_STATUS).count()
    return max(0, settings.MAX_UNFINISHED_DOWNLOADS_PER_USER - unfinished_count)


def lock_queue_room(owner):
    """The room a subscription sync may fill, held for it until its transaction ends.

    Call before locking the subscription or any queue row: requests and workers lock the
    account first too.
    """
    account = lock_storage_owner(owner.pk)
    return queue_room(account) if account else 0


def require_queue_room(account, rows):
    """Check a plan of unfinished rows, using None for new jobs.

    Writers lock the destination account first and hold it through the writes.
    A preview can use the same check without reserving any space.
    """
    needed = sum(row is None or row.owner_id != account.pk or row.status == COMPLETED_STATUS for row in rows)
    if not needed:
        return  # Existing unfinished work can still progress even above a lowered limit.
    available = queue_room(account)
    if needed > available:
        slots = 'slot' if needed == 1 else 'slots'
        raise QueueLimitReached(
            f'Your download queue is full. You need {needed} additional {slots} and have {available} available '
            f'under the limit of {settings.MAX_UNFINISHED_DOWNLOADS_PER_USER}. '
            'Clear some or let them finish first.'
        )


def queue_requested_downloads(owner, urls, auto_start):
    """Admit the entire batch once, preserving input order and repeated links in the response."""
    canonical_urls = [canonical_download_url(url) for url in urls]
    unique_urls = dict.fromkeys(canonical_urls)
    rows_to_start = []
    with transaction.atomic():
        account = type(owner).objects.select_for_update(no_key=True).get(pk=owner.pk)
        # A worker can claim a pending row independently of the account lock.
        existing = DownloadQueue.objects.select_for_update().filter(owner=account, url__in=unique_urls)
        rows = {row.url: row for row in existing}
        keep_completed = {
            url for url, row in rows.items() if row.status == COMPLETED_STATUS
            and (not auto_start or _track_is_in_library(row))
        }
        require_queue_room(account, (rows.get(url) for url in unique_urls if url not in keep_completed))
        for url in unique_urls:
            if url in keep_completed:
                continue
            created = url not in rows
            if created:
                rows[url] = DownloadQueue.objects.create(owner=account, url=url, auto_start=auto_start)
            if auto_start and (created or requeue_for_explicit_request(rows[url])):
                rows_to_start.append(rows[url])
    return [rows[url] for url in canonical_urls], rows_to_start


def _locked_track_rows(account, youtube_id):
    """Include manual links without a video ID as well as older spellings of the URL."""
    url = f'https://www.youtube.com/watch?v={youtube_id}'
    return list(DownloadQueue.objects.select_for_update().filter(owner=account).filter(
        Q(youtube_id=youtube_id) | Q(url=url),
    ).order_by('pk'))


def queue_track_download(account, audio):
    """Request a fileless track under its account lock. Only resubmitting a link revives a dismissal."""
    rows = _locked_track_rows(account, audio.youtube_id)
    for row in rows:
        if row.status == 'pending' and row.auto_start:
            return row, requeue_for_explicit_request(row)
        if row.status in ('ignored', 'downloading'):
            return row, False
    row = rows[0] if rows else None
    require_queue_room(account, [row])
    if row is None:
        return DownloadQueue.objects.create(
            owner=account, url=f'https://www.youtube.com/watch?v={audio.youtube_id}',
            youtube_id=audio.youtube_id, title=audio.title, channel_name=audio.channel_name, auto_start=True,
        ), True
    if row.status == 'failed':
        return row, requeue_if_failed(row)
    return row, requeue_for_explicit_request(row)


def keep_deleted_track_away(owner, youtube_id):
    """Reserve the ignored records before deleting the track under the same account lock."""
    rows = _locked_track_rows(owner, youtube_id)
    require_queue_room(owner, rows or [None])
    if rows:
        DownloadQueue.objects.filter(owner=owner, pk__in=[row.pk for row in rows]).update(
            youtube_id=youtube_id, status='ignored', error_message='', claim_token=None, lease_expires_at=None,
        )
    else:
        DownloadQueue.objects.create(
            owner=owner, url=f'https://www.youtube.com/watch?v={youtube_id}',
            youtube_id=youtube_id, status='ignored',
        )


def cancel_unfinished_downloads(owner, *, source_playlist_id=None, source_channel_id=None):
    """Removing a subscription cancels work it started; deleting the row is what cancels it.

    Finished tracks and `ignored` tombstones are left alone.
    """
    if bool(source_playlist_id) == bool(source_channel_id):
        raise ValueError('Cancellation requires exactly one nonempty subscription ID.')
    rows = DownloadQueue.objects.filter(owner=owner, status__in=UNFINISHED_STATUSES)
    if source_channel_id:
        return rows.filter(source_channel_id=source_channel_id).delete()[0]
    return rows.filter(source_playlist_id=source_playlist_id).delete()[0]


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
