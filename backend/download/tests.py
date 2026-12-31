"""F15 — activity center backend surface.

The activity center reuses the existing download endpoints: the queue list (now with
filter=all for one-request grouping) and the per-item retry. These tests lock in the
filter=all extension, owner-scoping, error_message exposure, and the retry flip.

Run: python manage.py test download --settings=config.settings_test
"""
import threading
import wave
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from unittest import mock, skipUnless

import yt_dlp

from django.db import DatabaseError, IntegrityError, OperationalError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from kombu.exceptions import OperationalError as BrokerError
from rest_framework.test import APIClient

from audio.storage_service import absolute_media_path
from audio.models import Audio
from channel.models import Channel
from playlist.models import Playlist
from task.tasks import (
    MAX_AUTO_RETRIES,
    _publish_download,
    download_audio_task,
    download_playlist_task,
    reset_stuck_downloads,
    resume_pending_downloads,
    retry_failed_downloads,
)
from user.models import Account
from common.ytdlp_session import INTERNAL_ADDRESS_MESSAGE
from download.claims import canonical_download_url, claim_download, keep_claim_alive, queue_requested_downloads, renew_claim
from download.cookie_health import (
    COOKIES_FILE_ACCESS_MARKER,
    COOKIES_FILE_NOT_ACCESSIBLE,
    COOKIES_NEED_REFRESH,
    COOKIES_REFRESH_MARKER,
    COOKIES_UNKNOWN,
    COOKIES_WORKING,
    cookie_health,
)
from download.models import DownloadQueue
from download.serializers import MAX_URLS_PER_REQUEST
from download.views import ACTIVITY_FEED_LIMIT


def _queue(owner, url, status='pending', **extra):
    return DownloadQueue.objects.create(owner=owner, url=url, status=status, **extra)


class DownloadListFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_dl', 'alice_dl@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob_dl', 'bob_dl@test.local', 'Bobpw_2026!')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def test_filter_all_returns_every_status(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=a', status='pending')
        _queue(self.alice, 'https://www.youtube.com/watch?v=b', status='downloading')
        _queue(self.alice, 'https://www.youtube.com/watch?v=c', status='failed', error_message='boom')
        _queue(self.alice, 'https://www.youtube.com/watch?v=d', status='completed')
        resp = self.client.get('/api/download/?filter=all')
        self.assertEqual(resp.status_code, 200)
        statuses = sorted(row['status'] for row in resp.json()['data'])
        self.assertEqual(statuses, ['completed', 'downloading', 'failed', 'pending'])

    def test_default_filter_is_pending(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=a', status='pending')
        _queue(self.alice, 'https://www.youtube.com/watch?v=b', status='failed')
        resp = self.client.get('/api/download/')
        self.assertEqual(resp.status_code, 200)
        rows = resp.json()['data']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['status'], 'pending')

    def test_filter_all_is_owner_scoped(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=a', status='pending')
        _queue(self.bob, 'https://www.youtube.com/watch?v=z', status='pending')
        resp = self.client.get('/api/download/?filter=all')
        urls = [row['url'] for row in resp.json()['data']]
        self.assertEqual(urls, ['https://www.youtube.com/watch?v=a'])

    def test_failed_row_exposes_error_message(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=c', status='failed', error_message='ffmpeg failed')
        resp = self.client.get('/api/download/?filter=failed')
        rows = resp.json()['data']
        self.assertEqual(rows[0]['error_message'], 'ffmpeg failed')


class RetryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_rt', 'alice_rt@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob_rt', 'bob_rt@test.local', 'Bobpw_2026!')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def test_retry_flips_failed_to_pending_and_redispatches(self):
        item = _queue(self.alice, 'https://www.youtube.com/watch?v=x', status='failed', error_message='boom')
        with mock.patch('task.tasks.download_audio_task.delay') as fake_delay, \
                self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post('/api/download/retry/', {'id': item.id}, format='json')
        self.assertEqual(resp.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, 'pending')
        fake_delay.assert_called_once_with(item.id)

    def test_retry_cross_owner_is_404(self):
        item = _queue(self.bob, 'https://www.youtube.com/watch?v=z', status='failed')
        with mock.patch('task.tasks.download_audio_task.delay') as fake_delay, \
                self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post('/api/download/retry/', {'id': item.id}, format='json')
        self.assertEqual(resp.status_code, 404)
        fake_delay.assert_not_called()
        item.refresh_from_db()
        self.assertEqual(item.status, 'failed')  # unchanged


class LostDispatchRecoveryTests(TransactionTestCase):
    """AUD-08: a download someone asked to start is started later if its dispatch was lost."""

    RETRY_URL = '/api/download/retry/'
    LINKS = [f'https://www.youtube.com/watch?v=LOST_YT_{number:04d}' for number in range(3)]
    # The sweep leaves a row alone until its last attempt started more than ten minutes ago.
    PAST_THE_SWEEPS_WAIT = timedelta(minutes=11)

    def setUp(self):
        self.alice = Account.objects.create_user('alice_lost', 'alice_lost@test.local', 'Alicepw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)
        self.client.raise_request_exception = False

    def failed_row(self, url, **extra):
        """A row queued without auto-start that failed some time ago."""
        started = timezone.now() - timedelta(hours=1)
        return _queue(self.alice, url, status='failed', auto_start=False, started_date=started, **extra)

    def post_while_the_broker_is_down(self, path, body, working_dispatches=0):
        outcomes = [None] * working_dispatches + [BrokerError('synthetic broker outage')]
        with mock.patch('task.tasks.download_audio_task.delay', side_effect=outcomes), \
                mock.patch('download.serializers.check_public_http_url', return_value=(True, None)):
            return self.client.post(path, body, format='json')

    def resumed_ids(self, sweep_runs_at=None):
        """The rows the periodic sweep starts once the broker is back."""
        with mock.patch('task.tasks.download_audio_task.delay') as delay, \
                mock.patch('django.utils.timezone.now', return_value=sweep_runs_at or timezone.now()):
            resume_pending_downloads()
        return sorted(call.args[0] for call in delay.call_args_list)

    def statuses(self):
        return dict(DownloadQueue.objects.filter(owner=self.alice).values_list('id', 'status'))

    def test_a_retry_whose_dispatch_is_lost_is_started_by_the_sweep(self):
        row = self.failed_row(self.LINKS[0])

        response = self.post_while_the_broker_is_down(self.RETRY_URL, {'id': row.id})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.statuses(), {row.id: 'pending'})
        self.assertEqual(self.resumed_ids(), [row.id])

    def test_a_bulk_retry_cut_short_leaves_every_row_startable_or_retryable(self):
        rows = [self.failed_row(link) for link in self.LINKS]

        response = self.post_while_the_broker_is_down(self.RETRY_URL, {}, working_dispatches=1)

        self.assertEqual(response.status_code, 500)
        statuses = self.statuses()
        made_pending = sorted(row.id for row in rows if statuses[row.id] == 'pending')
        self.assertEqual(len(made_pending), 2)
        self.assertEqual(self.resumed_ids(), made_pending)
        self.assertEqual(sorted(statuses.values()), ['failed', 'pending', 'pending'])

    def test_a_retry_lost_right_after_the_failure_is_started_once_the_sweeps_wait_is_over(self):
        row = _queue(self.alice, self.LINKS[0], status='failed', auto_start=False, started_date=timezone.now())

        self.post_while_the_broker_is_down(self.RETRY_URL, {'id': row.id})

        self.assertEqual(self.resumed_ids(), [])
        self.assertEqual(self.resumed_ids(sweep_runs_at=timezone.now() + self.PAST_THE_SWEEPS_WAIT), [row.id])

    def test_rows_a_cut_short_bulk_retry_left_failed_are_retried_once_the_broker_is_back(self):
        rows = [self.failed_row(link) for link in self.LINKS]
        self.post_while_the_broker_is_down(self.RETRY_URL, {}, working_dispatches=1)
        started_by_the_sweep = self.resumed_ids()

        with mock.patch('task.tasks.download_audio_task.delay') as delay:
            response = self.client.post(self.RETRY_URL, {}, format='json')

        retried = [call.args[0] for call in delay.call_args_list]
        self.assertEqual(response.json()['count'], 1)
        self.assertEqual(sorted(started_by_the_sweep + retried), sorted(row.id for row in rows))
        self.assertEqual(set(self.statuses().values()), {'pending'})

    def test_a_link_added_again_whose_dispatch_is_lost_is_started_by_the_sweep(self):
        row = self.failed_row(self.LINKS[0])

        response = self.post_while_the_broker_is_down('/api/download/', {'urls': [self.LINKS[0]], 'auto_start': True})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.resumed_ids(), [row.id])

    def test_sweep_recovers_only_the_parked_link_explicitly_started_during_an_outage(self):
        wanted, parked = [_queue(self.alice, url, auto_start=False) for url in self.LINKS[:2]]
        response = self.post_while_the_broker_is_down('/api/download/', {'urls': [wanted.url], 'auto_start': True})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.resumed_ids(), [wanted.pk])
        self.assertIsNotNone(claim_download(wanted.pk))
        self.assertIsNone(claim_download(wanted.pk))
        self.assertEqual(self.resumed_ids(), [])
        parked.refresh_from_db()
        self.assertFalse(parked.auto_start)

    def test_a_track_download_whose_dispatch_is_lost_is_started_by_the_sweep(self):
        youtube_id = 'LOST_YT_0000'
        Audio.objects.create(
            owner=self.alice, youtube_id=youtube_id, title='T', channel_id='UC', channel_name='C', duration=1,
            file_path='', file_size=0, published_date=timezone.now(),
        )
        row = self.failed_row(self.LINKS[0], youtube_id=youtube_id)

        response = self.post_while_the_broker_is_down(f'/api/audio/{youtube_id}/', {'action': 'download'})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.resumed_ids(), [row.id])

    def test_activity_retry_retains_playlist_ownership(self):
        row = self.failed_row(self.LINKS[0], source_playlist_id='PL_retry')
        with mock.patch('task.tasks.download_audio_task.delay'):
            response = self.client.post(self.RETRY_URL, {'id': row.id}, format='json')
        self.assertEqual(response.status_code, 200)
        row.refresh_from_db()
        self.assertEqual(row.source_playlist_id, 'PL_retry')

    def test_a_successful_retry_keeps_its_response_and_resets_the_retry_budget(self):
        row = self.failed_row(self.LINKS[0], error_message='boom', retry_count=2, source_channel_id='UC_retry')

        with mock.patch('task.tasks.download_audio_task.delay') as delay:
            response = self.client.post(self.RETRY_URL, {'id': row.id}, format='json')

        self.assertEqual(response.json(), {'detail': 'Download queued for retry', 'id': row.id})
        delay.assert_called_once_with(row.id)
        row.refresh_from_db()
        self.assertEqual((row.status, row.retry_count, row.error_message), ('pending', 0, 'Manual retry: boom'))
        self.assertEqual(row.source_channel_id, 'UC_retry')

    def test_a_row_queued_without_auto_start_and_never_retried_is_not_started(self):
        _queue(self.alice, self.LINKS[0], status='pending', auto_start=False)

        self.assertEqual(self.resumed_ids(), [])


class IgnoreTests(TestCase):
    """Dismissing a permanently-dead download flips it to 'ignored' (stops the nagging)."""

    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_ig', 'alice_ig@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob_ig', 'bob_ig@test.local', 'Bobpw_2026!')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def test_ignore_flips_failed_to_ignored(self):
        item = _queue(self.alice, 'https://www.youtube.com/watch?v=x', status='failed', error_message='removed')
        resp = self.client.post('/api/download/ignore/', {'id': item.id}, format='json')
        self.assertEqual(resp.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, 'ignored')

    def test_ignore_all_dismisses_only_failed(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=a', status='failed')
        _queue(self.alice, 'https://www.youtube.com/watch?v=b', status='failed')
        keep = _queue(self.alice, 'https://www.youtube.com/watch?v=c', status='pending')
        resp = self.client.post('/api/download/ignore/', {}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['count'], 2)
        self.assertEqual(DownloadQueue.objects.filter(owner=self.alice, status='ignored').count(), 2)
        keep.refresh_from_db()
        self.assertEqual(keep.status, 'pending')  # non-failed untouched

    def test_ignore_cross_owner_is_404(self):
        item = _queue(self.bob, 'https://www.youtube.com/watch?v=z', status='failed')
        resp = self.client.post('/api/download/ignore/', {'id': item.id}, format='json')
        self.assertEqual(resp.status_code, 404)
        item.refresh_from_db()
        self.assertEqual(item.status, 'failed')  # unchanged


class ActivityFeedShapeTests(TestCase):
    """CODE_REVIEW_REPORT Step 16 — dismissed rows are tombstones, not activity."""

    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_feed', 'alice_feed@test.local', 'Alicepw_2026!')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def test_filter_all_omits_ignored_rows(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=keep', status='failed')
        _queue(self.alice, 'https://www.youtube.com/watch?v=gone', status='ignored')
        resp = self.client.get('/api/download/?filter=all')
        statuses = [row['status'] for row in resp.json()['data']]
        self.assertEqual(statuses, ['failed'])

    def test_ignored_rows_remain_addressable_by_explicit_filter(self):
        # Excluding them from the feed must not make them unqueryable — the row still exists
        # and 'ignored' is a real status a client may ask for.
        _queue(self.alice, 'https://www.youtube.com/watch?v=gone', status='ignored')
        resp = self.client.get('/api/download/?filter=ignored')
        self.assertEqual(len(resp.json()['data']), 1)

    def test_feed_is_newest_first(self):
        older = _queue(self.alice, 'https://www.youtube.com/watch?v=old', status='completed')
        newer = _queue(self.alice, 'https://www.youtube.com/watch?v=new', status='completed')
        resp = self.client.get('/api/download/?filter=all')
        ids = [row['id'] for row in resp.json()['data']]
        self.assertEqual(ids, [newer.id, older.id])


class ClearQueueTests(TestCase):
    """CODE_REVIEW_REPORT Step 15 — DELETE honours the same filter the list does."""

    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_clear', 'alice_clear@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob_clear', 'bob_clear@test.local', 'Bobpw_2026!')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def test_delete_all_clears_every_status(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=a', status='pending')
        _queue(self.alice, 'https://www.youtube.com/watch?v=b', status='failed')
        _queue(self.alice, 'https://www.youtube.com/watch?v=c', status='completed')

        resp = self.client.delete('/api/download/?filter=all')

        self.assertEqual(resp.status_code, 204)
        self.assertEqual(DownloadQueue.objects.filter(owner=self.alice).count(), 0)

    def test_delete_defaults_to_pending_only(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=a', status='pending')
        _queue(self.alice, 'https://www.youtube.com/watch?v=b', status='failed')

        resp = self.client.delete('/api/download/')

        self.assertEqual(resp.status_code, 204)
        remaining = list(DownloadQueue.objects.filter(owner=self.alice).values_list('status', flat=True))
        self.assertEqual(remaining, ['failed'])

    def test_delete_of_one_status_leaves_the_others(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=a', status='pending')
        _queue(self.alice, 'https://www.youtube.com/watch?v=b', status='failed')

        resp = self.client.delete('/api/download/?filter=failed')

        self.assertEqual(resp.status_code, 204)
        remaining = list(DownloadQueue.objects.filter(owner=self.alice).values_list('status', flat=True))
        self.assertEqual(remaining, ['pending'])

    def test_delete_all_never_touches_another_owner(self):
        _queue(self.alice, 'https://www.youtube.com/watch?v=a', status='pending')
        _queue(self.bob, 'https://www.youtube.com/watch?v=z', status='pending')

        self.client.delete('/api/download/?filter=all')

        self.assertEqual(DownloadQueue.objects.filter(owner=self.bob).count(), 1)


class CompletedHistoryRetentionTests(TestCase):
    """Finished downloads are kept until their owner clears them: no task expires them."""

    LONG_AGO = timedelta(days=400)
    RETIRED_TASK = 'task.tasks.cleanup_task'

    @classmethod
    def setUpTestData(cls):
        cls.owner = Account.objects.create_user('keeper_queue', 'keeper_queue@test.local', 'Keeperpw_2026!')

    def old_completed_row(self):
        return _queue(
            self.owner, 'https://www.youtube.com/watch?v=old', status='completed',
            completed_date=timezone.now() - self.LONG_AGO,
        )

    def test_no_registered_or_scheduled_task_expires_download_history(self):
        from config.celery import app

        app.loader.import_default_modules()
        scheduled = {entry['task'] for entry in app.conf.beat_schedule.values()}
        queue_cleaners = {name for name in set(app.tasks) | scheduled if 'cleanup_task' in name}

        self.assertNotIn(self.RETIRED_TASK, app.tasks)
        self.assertEqual(queue_cleaners, set())

    def test_an_old_completed_download_survives_the_queue_s_own_periodic_work(self):
        from task.tasks import reset_stuck_downloads, resume_pending_downloads, retry_failed_downloads

        row = self.old_completed_row()

        with mock.patch('task.tasks.download_audio_task.delay'):
            for periodic_task in (reset_stuck_downloads, retry_failed_downloads, resume_pending_downloads):
                periodic_task()

        self.assertTrue(DownloadQueue.objects.filter(pk=row.pk).exists())

    def test_the_owner_can_still_clear_completed_history_by_hand(self):
        row = self.old_completed_row()
        waiting = _queue(self.owner, 'https://www.youtube.com/watch?v=new', status='pending')
        client = APIClient()
        client.force_authenticate(user=self.owner)

        response = client.delete('/api/download/?filter=completed')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(DownloadQueue.objects.filter(pk=row.pk).exists())
        self.assertTrue(DownloadQueue.objects.filter(pk=waiting.pk).exists())


WATCH_URL = 'https://www.youtube.com/watch?v=CLAIM_YT_001'
YOUTUBE_ID = 'CLAIM_YT_001'
RELATIVE_FILE_PATH = 'Channel/Claimed-CLAIM_YT_001.wav'


ROWS_PAST_ONE_PAGE = ACTIVITY_FEED_LIMIT + 1
QUEUE_LIMIT_FOR_TESTS = 3
QUEUE_LIMIT_PAST_ONE_PAGE = ACTIVITY_FEED_LIMIT + 50


def _queue_many(owner, count, status='pending'):
    DownloadQueue.objects.bulk_create(
        DownloadQueue(owner=owner, url=f'https://www.youtube.com/watch?v={status}{number}', status=status)
        for number in range(count)
    )


class QueueListLimitTests(TestCase):
    """AUD-04: no filter returns more than one page, and each response says how to continue."""

    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_page', 'alice_page@test.local', 'Alicepw_2026!')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def page(self, **params):
        return self.client.get('/api/download/', params).json()

    def test_the_default_list_is_capped_and_can_be_continued(self):
        _queue_many(self.alice, ROWS_PAST_ONE_PAGE)

        first = self.page()
        second = self.page(offset=first['next_offset'])

        self.assertEqual(len(first['data']), ACTIVITY_FEED_LIMIT)
        self.assertEqual(first['next_offset'], ACTIVITY_FEED_LIMIT)
        self.assertEqual(len(second['data']), 1)
        self.assertIsNone(second['next_offset'])
        seen_ids = {row['id'] for row in first['data'] + second['data']}
        self.assertEqual(len(seen_ids), ROWS_PAST_ONE_PAGE)

    def test_work_older_than_a_full_page_is_still_counted_and_listed_by_status(self):
        _queue_many(self.alice, 1, status='pending')
        _queue_many(self.alice, 1, status='failed')
        _queue_many(self.alice, ACTIVITY_FEED_LIMIT, status='completed')

        newest = self.page(filter='all')
        counts = self.client.get('/api/download/status/').json()['counts']

        self.assertEqual({row['status'] for row in newest['data']}, {'completed'})
        self.assertEqual(newest['next_offset'], ACTIVITY_FEED_LIMIT)
        self.assertEqual((counts['pending'], counts['failed']), (1, 1))
        for status_filter in ('pending', 'failed'):
            listed = self.page(filter=status_filter)
            self.assertEqual([row['status'] for row in listed['data']], [status_filter])
            self.assertIsNone(listed['next_offset'])

    def test_every_filter_is_capped(self):
        seeded_status_by_filter = {'failed': 'failed', 'completed': 'completed', 'ignored': 'ignored', 'all': 'failed'}
        for status_filter, seeded_status in seeded_status_by_filter.items():
            with self.subTest(status_filter):
                DownloadQueue.objects.all().delete()
                _queue_many(self.alice, ROWS_PAST_ONE_PAGE, status=seeded_status)

                listed = self.page(filter=status_filter)

                self.assertEqual(len(listed['data']), ACTIVITY_FEED_LIMIT)
                self.assertEqual(listed['next_offset'], ACTIVITY_FEED_LIMIT)

    def test_a_list_that_fits_one_page_has_nothing_to_continue(self):
        _queue_many(self.alice, 2)

        listed = self.page()

        self.assertEqual(len(listed['data']), 2)
        self.assertIsNone(listed['next_offset'])

    def test_an_invalid_offset_is_refused(self):
        for offset in ('-1', 'later'):
            with self.subTest(offset):
                response = self.client.get('/api/download/', {'offset': offset})
                self.assertEqual(response.status_code, 400)


@override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=QUEUE_LIMIT_FOR_TESTS)
class QueueRowLimitTests(TestCase):
    """AUD-04: one account cannot add links without end."""

    NEW_LINKS = [f'https://www.youtube.com/watch?v=NEW_YT_{number:04d}' for number in range(QUEUE_LIMIT_FOR_TESTS)]

    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_cap', 'alice_cap@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob_cap', 'bob_cap@test.local', 'Bobpw_2026!')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def add(self, urls):
        with mock.patch('task.tasks.download_audio_task.delay') as delay, \
                mock.patch('download.serializers.check_public_http_url', return_value=(True, None)):
            response = self.client.post('/api/download/', {'urls': urls, 'auto_start': True}, format='json')
        return response, delay

    def queued_count(self):
        return DownloadQueue.objects.filter(owner=self.alice).count()

    def test_a_request_that_would_overflow_queues_and_starts_nothing(self):
        _queue_many(self.alice, QUEUE_LIMIT_FOR_TESTS - 1)

        response, delay = self.add(self.NEW_LINKS[:2])

        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn('queue is full', response.json()['detail'])
        self.assertEqual(self.queued_count(), QUEUE_LIMIT_FOR_TESTS - 1)
        delay.assert_not_called()

    def test_a_request_that_exactly_fits_is_queued_and_started(self):
        _queue_many(self.alice, QUEUE_LIMIT_FOR_TESTS - 1)

        response, delay = self.add(self.NEW_LINKS[:1])

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.queued_count(), QUEUE_LIMIT_FOR_TESTS)
        delay.assert_called_once()

    def test_failed_and_dismissed_rows_count_towards_the_limit(self):
        for status in ('pending', 'failed', 'ignored'):
            _queue_many(self.alice, 1, status=status)

        response, _delay = self.add(self.NEW_LINKS[:1])

        self.assertEqual(response.status_code, 403, response.content)

    def test_completed_rows_do_not_count(self):
        _queue_many(self.alice, QUEUE_LIMIT_FOR_TESTS, status='completed')

        response, _delay = self.add(self.NEW_LINKS)

        self.assertEqual(response.status_code, 201, response.content)

    def test_a_link_already_queued_can_be_added_again_at_the_limit(self):
        _queue_many(self.alice, QUEUE_LIMIT_FOR_TESTS - 1)
        _queue(self.alice, self.NEW_LINKS[0], status='failed')

        response, delay = self.add(self.NEW_LINKS[:1])

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.queued_count(), QUEUE_LIMIT_FOR_TESTS)
        delay.assert_called_once()

    def test_spellings_of_one_video_count_as_one_new_row(self):
        _queue_many(self.alice, QUEUE_LIMIT_FOR_TESTS - 1)
        spellings = ['https://www.youtube.com/watch?v=SAME_YT_001', 'https://youtu.be/SAME_YT_001']

        response, _delay = self.add(spellings)

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.queued_count(), QUEUE_LIMIT_FOR_TESTS)

    def test_another_accounts_rows_do_not_count(self):
        _queue_many(self.bob, QUEUE_LIMIT_FOR_TESTS)

        response, _delay = self.add(self.NEW_LINKS)

        self.assertEqual(response.status_code, 201, response.content)

    def test_an_account_without_a_storage_limit_is_not_limited(self):
        Account.objects.filter(pk=self.alice.pk).update(is_admin=True)
        _queue_many(self.alice, QUEUE_LIMIT_FOR_TESTS)

        response, _delay = self.add(self.NEW_LINKS[:1])

        self.assertEqual(response.status_code, 201, response.content)


@override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=QUEUE_LIMIT_PAST_ONE_PAGE)
class QueueBoundsScenarioTests(TestCase):
    """Audit regression test 8: one account fills its queue past a page, through the API."""

    LINKS = [f'https://www.youtube.com/watch?v=BOUND{number:06d}' for number in range(QUEUE_LIMIT_PAST_ONE_PAGE)]
    ONE_LINK_MORE = 'https://www.youtube.com/watch?v=BOUND_EXTRA'

    def setUp(self):
        self.alice = Account.objects.create_user('alice_bounds', 'alice_bounds@test.local', 'Alicepw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)
        for start in range(0, len(self.LINKS), MAX_URLS_PER_REQUEST):
            response, _delay = self.add(self.LINKS[start:start + MAX_URLS_PER_REQUEST])
            self.assertEqual(response.status_code, 201, response.content)

    def add(self, urls):
        with mock.patch('task.tasks.download_audio_task.delay') as delay, \
                mock.patch('download.serializers.check_public_http_url', return_value=(True, None)):
            response = self.client.post('/api/download/', {'urls': urls, 'auto_start': True}, format='json')
        return response, delay

    def page(self, **params):
        return self.client.get('/api/download/', params).json()

    def queued_links(self):
        return list(DownloadQueue.objects.filter(owner=self.alice).order_by('id').values_list('url', flat=True))

    def test_the_default_list_comes_in_pages_that_continue_in_queue_order(self):
        first = self.page()
        second = self.page(offset=first['next_offset'])

        self.assertEqual(len(first['data']), ACTIVITY_FEED_LIMIT)
        self.assertEqual(first['next_offset'], ACTIVITY_FEED_LIMIT)
        self.assertIsNone(second['next_offset'])
        self.assertEqual([row['url'] for row in first['data'] + second['data']], self.LINKS)

    def test_links_past_the_limit_are_refused_and_queue_and_start_nothing(self):
        requests_past_the_limit = {
            'one new link': [self.ONE_LINK_MORE],
            'a new link beside one already queued': [self.LINKS[0], self.ONE_LINK_MORE],
        }
        for description, urls in requests_past_the_limit.items():
            with self.subTest(description):
                response, delay = self.add(urls)

                self.assertEqual(response.status_code, 403, response.content)
                self.assertEqual(self.queued_links(), self.LINKS)
                delay.assert_not_called()


class FakeYoutubeDL:
    """Stands in for a finished download; `during_download` lets a test act mid-flight."""

    extractions = []
    during_download = staticmethod(lambda: None)
    fail_with = None

    def __init__(self, options):
        self.options = options
        self.params = options

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def extract_info(self, url, download=False):
        FakeYoutubeDL.extractions.append(url)
        return {'id': YOUTUBE_ID, 'title': 'Claimed', 'channel': 'Channel'}

    def process_ie_result(self, info, download=True):
        FakeYoutubeDL.during_download()
        for hook in self.options.get('progress_hooks', []):
            hook({})
        if FakeYoutubeDL.fail_with:
            raise FakeYoutubeDL.fail_with
        path = Path(self.options['outtmpl'] % {'id': info['id'], 'ext': 'wav'})
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), 'wb') as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(8000)
            output.writeframes(bytes(1600))
        return {**info, 'requested_downloads': [{'filepath': str(path)}]}


class WorkerTestMixin:
    """Everything outbound is replaced; the task body and database work run for real."""

    def setUp(self):
        super().setUp()
        FakeYoutubeDL.extractions = []
        FakeYoutubeDL.during_download = staticmethod(lambda: None)
        FakeYoutubeDL.fail_with = None
        for active_patch in (
            mock.patch('task.tasks.yt_dlp.YoutubeDL', FakeYoutubeDL),
            mock.patch('common.url_security.check_public_http_url', return_value=(True, None)),
            mock.patch('audio.storage_service.shutil.disk_usage', return_value=mock.Mock(free=10 ** 12)),
            mock.patch('task.tasks._resolve_download_quality', return_value='opus'),
            mock.patch('task.tasks._postprocessor_for_quality', return_value={}),
            mock.patch('task.tasks.link_audio_to_playlists.delay'),
            mock.patch('task.tasks.measure_loudness_task.delay'),
            mock.patch('task.tasks.extract_features_task.delay'),
        ):
            active_patch.start()
            self.addCleanup(active_patch.stop)

    def queue_row(self, owner, **fields):
        fields.setdefault('url', WATCH_URL)
        fields.setdefault('youtube_id', YOUTUBE_ID)
        return DownloadQueue.objects.create(owner=owner, **fields)


class DownloadClaimTests(WorkerTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = Account.objects.create_user('claim_u', 'claim_u@test.local', 'Claimpw_2026!')

    def test_duplicate_delivery_downloads_and_publishes_once(self):
        row = self.queue_row(self.owner)
        download_audio_task(row.pk)
        download_audio_task(row.pk)
        self.assertEqual(len(FakeYoutubeDL.extractions), 1)
        self.assertEqual(Audio.objects.filter(owner=self.owner).count(), 1)
        row.refresh_from_db()
        self.assertEqual(row.status, 'completed')
        self.assertIsNone(row.claim_token)

    def test_only_pending_rows_can_be_claimed(self):
        for status_value in ('completed', 'failed', 'ignored', 'downloading'):
            with self.subTest(status_value):
                row = self.queue_row(self.owner, url=f'{WATCH_URL}-{status_value}', status=status_value)
                self.assertIsNone(claim_download(row.pk))
                row.refresh_from_db()
                self.assertEqual(row.status, status_value)

    def test_missing_row_is_a_no_op(self):
        self.assertIsNone(download_audio_task(999999))
        self.assertEqual(FakeYoutubeDL.extractions, [])

    def test_clearing_the_queue_during_a_download_prevents_publication(self):
        row = self.queue_row(self.owner)
        FakeYoutubeDL.during_download = staticmethod(lambda: DownloadQueue.objects.filter(pk=row.pk).delete())
        download_audio_task(row.pk)
        self.assertFalse(Audio.objects.exists())
        self.assertFalse(DownloadQueue.objects.filter(pk=row.pk).exists())

    def test_lost_lease_prevents_publication_and_stale_saves(self):
        row = self.queue_row(self.owner)
        new_owner_token = uuid.uuid4()

        def another_worker_takes_over():
            DownloadQueue.objects.filter(pk=row.pk).update(claim_token=new_owner_token)

        FakeYoutubeDL.during_download = staticmethod(another_worker_takes_over)
        download_audio_task(row.pk)
        self.assertFalse(Audio.objects.exists())
        row.refresh_from_db()
        self.assertEqual(row.status, 'downloading')
        self.assertEqual(row.claim_token, new_owner_token)

    def test_owner_deleted_during_a_download_never_reappears(self):
        row = self.queue_row(self.owner)
        owner_id = self.owner.pk
        FakeYoutubeDL.during_download = staticmethod(lambda: Account.objects.filter(pk=owner_id).delete())
        download_audio_task(row.pk)
        self.assertFalse(Audio.objects.filter(owner_id=owner_id).exists())
        self.assertFalse(Account.objects.filter(pk=owner_id).exists())
        self.assertFalse(DownloadQueue.objects.filter(pk=row.pk).exists())

    def test_failure_is_recorded_and_raised_while_the_claim_is_held(self):
        row = self.queue_row(self.owner)
        FakeYoutubeDL.fail_with = RuntimeError('synthetic failure')
        with self.assertRaises(RuntimeError):
            download_audio_task(row.pk)
        row.refresh_from_db()
        self.assertEqual(row.status, 'failed')
        self.assertIn('synthetic failure', row.error_message)
        self.assertIsNone(row.claim_token)

    def test_a_connection_refused_as_internal_is_recorded_as_a_blocked_url_and_not_raised(self):
        row = self.queue_row(self.owner)
        FakeYoutubeDL.fail_with = yt_dlp.utils.DownloadError(
            f'ERROR: [Mediasite] abc: Unable to download webpage: {INTERNAL_ADDRESS_MESSAGE}'
        )

        download_audio_task(row.pk)

        row.refresh_from_db()
        self.assertEqual((row.status, row.error_message), ('failed', f'[blocked_url] {INTERNAL_ADDRESS_MESSAGE}'))
        self.assertIsNone(row.claim_token)

    def test_failure_after_losing_the_claim_overwrites_nothing(self):
        row = self.queue_row(self.owner)

        def user_dismisses_it():
            DownloadQueue.objects.filter(pk=row.pk).update(status='ignored', claim_token=None)

        FakeYoutubeDL.during_download = staticmethod(user_dismisses_it)
        FakeYoutubeDL.fail_with = RuntimeError('synthetic failure')
        download_audio_task(row.pk)
        row.refresh_from_db()
        self.assertEqual(row.status, 'ignored')
        self.assertEqual(row.error_message, '')

    def test_redownload_keeps_the_existing_audio_row(self):
        audio = Audio.objects.create(
            owner=self.owner, youtube_id=YOUTUBE_ID, title='Old', channel_id='UC', channel_name='C',
            duration=1, file_path='old/path.m4a', file_size=1, published_date=timezone.now(),
        )
        download_audio_task(self.queue_row(self.owner).pk)
        audio.refresh_from_db()
        self.assertEqual(Path(audio.file_path).name, f'{YOUTUBE_ID}.wav')
        self.assertTrue(absolute_media_path(audio.file_path).is_file())
        self.assertEqual(Audio.objects.filter(owner=self.owner).count(), 1)

    def test_lost_claim_stops_a_running_download(self):
        row = self.queue_row(self.owner)
        FakeYoutubeDL.during_download = staticmethod(lambda: DownloadQueue.objects.filter(pk=row.pk).delete())

        @contextmanager
        def already_lost(_queue_id, _token):
            claim_lost = threading.Event()
            claim_lost.set()
            yield claim_lost

        with mock.patch('task.tasks.keep_claim_alive', already_lost), \
                mock.patch('task.tasks._publish_download') as publish:
            download_audio_task(row.pk)
        publish.assert_not_called()


class PublicationFailureTests(WorkerTestMixin, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.root))
        self.owner = Account.objects.create_user('publisher', 'publisher@example.test')
        self.row = self.queue_row(self.owner, auto_start=True)

    def files(self):
        return [path for path in self.root.rglob('*') if path.is_file()]

    def test_null_date_uses_missing_date_fallback(self):
        with mock.patch.object(FakeYoutubeDL, 'extract_info', return_value={'id': YOUTUBE_ID, 'upload_date': None}):
            download_audio_task(self.row.pk)
        audio = Audio.objects.get()
        self.assertEqual(audio.published_date.date().isoformat(), '2023-01-01')
        self.assertEqual(self.files(), [self.root / audio.file_path])

    def test_failed_commit_leaves_no_media_or_reservation(self):
        commit = connection.commit

        def fail_publication():
            if Audio.objects.exists():
                self.assertTrue(any(p.suffix == '.wav' for p in self.files()))
                raise OperationalError('synthetic publication commit failure')
            commit()

        with mock.patch.object(connection, 'commit', side_effect=fail_publication), \
                self.assertRaisesRegex(OperationalError, 'synthetic publication'):
            download_audio_task(self.row.pk)
        self.row.refresh_from_db()
        self.assertEqual((self.row.status, self.row.reserved_bytes), ('failed', 0))
        self.assertFalse(Audio.objects.exists())
        self.assertEqual(self.files(), [])

    def test_rollback_keeps_the_prior_file_even_for_the_same_format(self):
        prior = Path(f'users/{self.owner.pk}/{YOUTUBE_ID}.wav')
        (self.root / prior).parent.mkdir(parents=True)
        (self.root / prior).write_bytes(b'original')
        audio = Audio.objects.create(
            owner=self.owner, youtube_id=YOUTUBE_ID, title='Original', duration=1,
            file_path=str(prior), file_size=8, published_date=timezone.now(),
        )
        with mock.patch.object(DownloadQueue, 'save', side_effect=RuntimeError('rollback')), \
                self.assertRaisesRegex(RuntimeError, 'rollback'):
            download_audio_task(self.row.pk)
        audio.refresh_from_db()
        self.assertEqual(audio.file_path, str(prior))
        self.assertEqual((self.root / prior).read_bytes(), b'original')
        self.assertEqual(self.files(), [self.root / prior])

    def test_cancelled_attempt_removes_its_partial_files(self):
        def cancel(ydl, info, download):
            path = Path(ydl.options['outtmpl'] % {'id': info['id'], 'ext': 'wav'})
            path.parent.mkdir(parents=True, exist_ok=True)
            path.with_suffix('.part').write_bytes(b'partial')
            self.row.delete()
            raise RuntimeError('cancelled')

        with mock.patch.object(FakeYoutubeDL, 'process_ie_result', cancel):
            download_audio_task(self.row.pk)
        self.assertFalse(DownloadQueue.objects.exists())
        self.assertFalse(Audio.objects.exists())
        self.assertEqual(self.files(), [])

    def test_old_worker_finishing_after_successor_cannot_replace_its_bytes(self):
        def takeover():
            FakeYoutubeDL.during_download = staticmethod(lambda: None)
            DownloadQueue.objects.filter(pk=self.row.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
            reset_stuck_downloads()
            download_audio_task(self.row.pk)
            winner = self.root / Audio.objects.get().file_path
            with winner.open('ab') as output:
                output.write(b'successor')

        FakeYoutubeDL.during_download = staticmethod(takeover)
        download_audio_task(self.row.pk)
        winner = self.root / Audio.objects.get().file_path
        self.assertTrue(winner.read_bytes().endswith(b'successor'))
        self.assertEqual(self.files(), [winner])


class LeaseTests(WorkerTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = Account.objects.create_user('lease_u', 'lease_u@test.local', 'Leasepw_2026!')

    def running_row(self, **fields):
        return self.queue_row(self.owner, status='downloading', claim_token=uuid.uuid4(), **fields)

    def expired_download(self, suffix, *, age=2, attempts=0):
        row = self.queue_row(self.owner, url=WATCH_URL + suffix, auto_start=True, retry_count=attempts)
        added = timezone.now() - timedelta(days=age)
        DownloadQueue.objects.filter(pk=row.pk).update(added_date=added)
        token = claim_download(row.pk)
        self.assertIsNotNone(token)
        DownloadQueue.objects.filter(pk=row.pk).update(
            started_date=timezone.now() - timedelta(minutes=6),
            lease_expires_at=timezone.now() - timedelta(seconds=1), reserved_bytes=512,
        )
        row.refresh_from_db()
        return row

    def test_old_and_fresh_interruptions_use_one_retry_and_wait_for_broker_room(self):
        old = self.expired_download('')
        fresh = self.expired_download('-fresh', age=0)
        with mock.patch('task.tasks.download_audio_task.delay') as send:
            with mock.patch('task.tasks.download_message_room', return_value=0):
                for _ in range(2):
                    reset_stuck_downloads()
                    retry_failed_downloads()
                    resume_pending_downloads()
            for row in (old, fresh):
                added, token = row.added_date, row.claim_token
                row.refresh_from_db()
                self.assertEqual((row.status, row.retry_count, row.added_date), ('pending', 1, added))
                self.assertEqual((row.claim_token, row.lease_expires_at, row.reserved_bytes), (None, None, 0))
                self.assertFalse(renew_claim(row.pk, token))
            send.assert_not_called()
            with mock.patch('task.tasks.download_message_room', return_value=2):
                resume_pending_downloads()
            self.assertCountEqual(send.call_args_list, [mock.call(old.pk), mock.call(fresh.pk)])
        download_audio_task(old.pk)
        download_audio_task(old.pk)
        old.refresh_from_db()
        self.assertEqual(old.status, 'completed')
        self.assertEqual(len(FakeYoutubeDL.extractions), 1)
        self.assertEqual(Audio.objects.filter(owner=self.owner).count(), 1)

    def test_final_interruption_keeps_budget_and_unwanted_work_stays_idle(self):
        row = self.expired_download('', attempts=MAX_AUTO_RETRIES - 1)
        parked = self.queue_row(self.owner, url=WATCH_URL + '-off', auto_start=False)
        cancelled = self.expired_download('-cancel').pk
        DownloadQueue.objects.filter(pk=cancelled).delete()
        failed = self.queue_row(self.owner, url=WATCH_URL + '-failed', status='failed', auto_start=True)
        DownloadQueue.objects.filter(pk=failed.pk).update(added_date=row.added_date)
        with mock.patch('task.tasks.download_audio_task.delay') as send, \
                mock.patch('task.tasks.download_message_room', return_value=10):
            reset_stuck_downloads()
            retry_failed_downloads()
            resume_pending_downloads()
            send.assert_called_once_with(row.pk)
            self.assertIsNotNone(claim_download(row.pk))
            DownloadQueue.objects.filter(pk=row.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
            reset_stuck_downloads()
            retry_failed_downloads()
            resume_pending_downloads()
            send.assert_called_once_with(row.pk)
        row.refresh_from_db()
        self.assertEqual((row.status, row.retry_count, row.claim_token), ('failed', MAX_AUTO_RETRIES, None))
        self.assertFalse(DownloadQueue.objects.filter(pk=cancelled).exists())
        parked.refresh_from_db()
        failed.refresh_from_db()
        self.assertEqual((parked.status, parked.auto_start, failed.status), ('pending', False, 'failed'))

    def test_active_work_older_than_thirty_minutes_is_left_alone(self):
        row = self.running_row(
            started_date=timezone.now() - timedelta(hours=3),
            lease_expires_at=timezone.now() + timedelta(minutes=4),
        )
        reset_stuck_downloads()
        row.refresh_from_db()
        self.assertEqual(row.status, 'downloading')

    def test_a_crashed_worker_is_recovered_exactly_once(self):
        row = self.running_row(
            started_date=timezone.now() - timedelta(minutes=6),
            lease_expires_at=timezone.now() - timedelta(minutes=1),
        )
        reset_stuck_downloads()
        row.refresh_from_db()
        self.assertEqual(row.status, 'failed')
        self.assertIsNone(row.claim_token)

        with mock.patch('task.tasks.download_audio_task.delay') as delay:
            retry_failed_downloads()
        delay.assert_called_once_with(row.pk)

        download_audio_task(row.pk)
        download_audio_task(row.pk)
        self.assertEqual(len(FakeYoutubeDL.extractions), 1)

    def test_rows_claimed_before_leases_existed_are_still_recovered(self):
        stale = self.queue_row(self.owner, status='downloading', started_date=timezone.now() - timedelta(hours=1))
        recent = self.queue_row(
            self.owner, url=f'{WATCH_URL}-recent', status='downloading', started_date=timezone.now()
        )
        reset_stuck_downloads()
        stale.refresh_from_db()
        recent.refresh_from_db()
        self.assertEqual(stale.status, 'failed')
        self.assertEqual(recent.status, 'downloading')

    def test_renewal_extends_only_a_held_claim(self):
        row = self.queue_row(self.owner)
        token = claim_download(row.pk)
        DownloadQueue.objects.filter(pk=row.pk).update(lease_expires_at=timezone.now())
        self.assertTrue(renew_claim(row.pk, token))
        row.refresh_from_db()
        self.assertGreater(row.lease_expires_at, timezone.now() + timedelta(minutes=4))
        self.assertFalse(renew_claim(row.pk, uuid.uuid4()))

    def test_heartbeat_reports_a_lost_claim(self):
        with mock.patch('download.claims.HEARTBEAT_INTERVAL_SECONDS', 0.01), \
                mock.patch('download.claims.renew_claim', return_value=False):
            with keep_claim_alive(1, uuid.uuid4()) as claim_lost:
                self.assertTrue(claim_lost.wait(2))

    def test_heartbeat_survives_a_database_blip(self):
        with mock.patch('download.claims.HEARTBEAT_INTERVAL_SECONDS', 0.01), \
                mock.patch('download.claims.renew_claim', side_effect=DatabaseError('synthetic')) as renew:
            with keep_claim_alive(1, uuid.uuid4()) as claim_lost:
                deadline = time.monotonic() + 5
                while renew.call_count < 2 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertGreaterEqual(renew.call_count, 2)
                self.assertFalse(claim_lost.is_set())


class QueueIdentityTests(WorkerTestMixin, TestCase):
    URL_SPELLINGS = (
        'https://www.youtube.com/watch?v=CLAIM_YT_001',
        'https://youtube.com/watch?v=CLAIM_YT_001&list=PL123&index=4',
        'https://m.youtube.com/watch?t=30&v=CLAIM_YT_001',
        'https://music.youtube.com/watch?v=CLAIM_YT_001',
        'https://youtu.be/CLAIM_YT_001?si=abc',
        'https://www.youtube.com/shorts/CLAIM_YT_001',
    )

    def setUp(self):
        super().setUp()
        self.owner = Account.objects.create_user('ident_u', 'ident_u@test.local', 'Identpw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    @mock.patch('download.serializers.check_public_http_url', return_value=(True, None))
    @mock.patch('task.tasks.download_audio_task.delay')
    def test_canonical_length_checked_for_each_link_before_admission(self, delay, check):
        exact = 'https://example.test/'.ljust(500, 'a')
        expanded = 'https://youtu.be/' + 'b' * (501 - len('https://www.youtube.com/watch?v='))
        self.assertLess(len(expanded), 500)
        self.assertEqual(len(canonical_download_url(expanded)), 501)
        self.client.raise_request_exception = False
        with self.captureOnCommitCallbacks(execute=True):
            refused = self.client.post('/api/download/', {
                'urls': [exact, exact + 'c', expanded], 'auto_start': True,
            }, format='json')
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(set(refused.json()['urls']), {'1', '2'})
        self.assertFalse(DownloadQueue.objects.filter(owner=self.owner).exists())
        delay.assert_not_called()

        long_watch = WATCH_URL + '&list=' + 'd' * 501
        accepted = self.client.post('/api/download/', {'urls': [exact, long_watch]}, format='json')
        self.assertEqual(accepted.status_code, 201)
        self.assertCountEqual(DownloadQueue.objects.filter(owner=self.owner).values_list('url', flat=True),
                              [exact, WATCH_URL])
        check.assert_any_call(long_watch)

    def test_spellings_of_one_video_share_a_key(self):
        self.assertEqual({canonical_download_url(url) for url in self.URL_SPELLINGS}, {WATCH_URL})

    def test_other_urls_are_left_as_they_are(self):
        for url in ('https://www.youtube.com/playlist?list=PL123', 'https://example.test/watch?v=abc'):
            with self.subTest(url):
                self.assertEqual(canonical_download_url(url), url)

    def test_submitting_one_video_many_ways_creates_one_row_and_one_download(self):
        with mock.patch('task.tasks.download_audio_task.delay') as delay, \
                mock.patch('download.serializers.check_public_http_url', return_value=(True, None)):
            response = self.client.post(
                '/api/download/', {'urls': list(self.URL_SPELLINGS), 'auto_start': True}, format='json'
            )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(DownloadQueue.objects.filter(owner=self.owner).count(), 1)
        delay.assert_called_once()

    def _add_again(self):
        with mock.patch('task.tasks.download_audio_task.delay') as delay, \
                mock.patch('download.serializers.check_public_http_url', return_value=(True, None)):
            response = self.client.post('/api/download/', {'urls': [WATCH_URL], 'auto_start': True}, format='json')
        return response, delay

    def _track(self, file_path):
        return Audio.objects.create(
            owner=self.owner, youtube_id=YOUTUBE_ID, title='T', channel_id='UC', channel_name='C',
            duration=1, file_path=file_path, file_size=1, published_date=timezone.now(),
        )

    def test_explicit_request_survives_source_playlist_removal(self):
        for via in ('link', 'track'):
            for status, wanted in [('failed', True), ('pending', False), ('pending', True)]:
                with self.subTest(via=via, status=status, wanted=wanted):
                    DownloadQueue.objects.filter(owner=self.owner).delete()
                    Playlist.objects.create(owner=self.owner, playlist_id='PL_old', title='Old')
                    row = self.queue_row(self.owner, status=status, auto_start=wanted, source_playlist_id='PL_old')
                    other = self.queue_row(self.owner, url=WATCH_URL + '-other', status='pending',
                                           source_playlist_id='PL_old', youtube_id='other')
                    if via == 'track':
                        audio = Audio.objects.filter(owner=self.owner, youtube_id=YOUTUBE_ID).first() or self._track('')
                        response, delay = self._redownload_through_audio_view(audio)
                    else:
                        response, delay = self._add_again()
                    self.assertIn(response.status_code, (200, 201, 202))
                    self.assertEqual(delay.call_count, int(status == 'failed' or not wanted))
                    self.assertEqual(self.client.delete('/api/playlist/PL_old/').status_code, 200)
                    self.assertFalse(DownloadQueue.objects.filter(pk=other.pk).exists())
                    self.assertTrue(DownloadQueue.objects.filter(pk=row.pk, status='pending', auto_start=True,
                                                                source_playlist_id='', source_channel_id=None).exists())

    def test_adding_a_link_again_restarts_a_row_that_would_never_produce_the_track(self):
        """Pasting a link is the owner asking for the track; a stale row must not swallow that (SW-109)."""
        stale_rows = {
            'failed': {'status': 'failed', 'error_message': 'Sign in to confirm', 'retry_count': 3},
            'dismissed': {'status': 'ignored'},
            'finished but the track is gone': {'status': 'completed', 'completed_date': timezone.now()},
        }
        for label, fields in stale_rows.items():
            with self.subTest(label):
                DownloadQueue.objects.filter(owner=self.owner).delete()
                row = self.queue_row(self.owner, source_channel_id='UC_old', **fields)

                response, delay = self._add_again()

                row.refresh_from_db()
                self.assertEqual(response.status_code, 201, response.content)
                self.assertEqual((row.status, row.error_message, row.retry_count), ('pending', '', 0))
                self.assertIsNone(row.source_channel_id)
                delay.assert_called_once_with(row.pk)

    def test_adding_a_track_that_is_in_the_library_starts_nothing(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root))
        path = f'users/{self.owner.pk}/kept.opus'
        media = root / path
        media.parent.mkdir(parents=True)
        media.write_bytes(b'x')
        self._track(path)
        row = self.queue_row(self.owner, status='completed')

        response, delay = self._add_again()

        self.assertEqual(response.json()[0]['status'], 'completed')
        delay.assert_not_called()
        row.refresh_from_db()
        self.assertEqual(row.status, 'completed')

        # A stale database path must allow a new download once the file disappears.
        media.unlink()
        response, delay = self._add_again()
        self.assertEqual(response.json()[0]['status'], 'pending')
        delay.assert_called_once_with(row.pk)
        row.refresh_from_db()
        self.assertEqual(row.status, 'pending')

    def test_only_the_first_explicit_start_dispatches_a_parked_link(self):
        other = Account.objects.create_user('other_listener', 'other_listener@example.test')
        self.queue_row(other, auto_start=False)
        with mock.patch('task.tasks.download_audio_task.delay') as delay, \
                mock.patch('download.serializers.check_public_http_url', return_value=(True, None)):
            def submit(urls, start):
                response = self.client.post('/api/download/', {'urls': urls, 'auto_start': start}, format='json')
                self.assertEqual(response.status_code, 201, response.content)
                return [(row['id'], row['status'], row['auto_start']) for row in response.json()]

            parked = submit([self.URL_SPELLINGS[-1]], False)
            row = DownloadQueue.objects.get(owner=self.owner, url=WATCH_URL)
            self.assertEqual(parked, [(row.pk, 'pending', False)])
            self.assertEqual(submit([WATCH_URL], False), parked)
            delay.assert_not_called()

            queued = [(row.pk, 'pending', True)]
            self.assertEqual(submit(list(self.URL_SPELLINGS), True), queued * len(self.URL_SPELLINGS))
            delay.assert_called_once_with(row.pk)
            self.assertEqual(submit([WATCH_URL], True), queued)
            self.assertEqual(submit([WATCH_URL], False), queued)
            delay.assert_called_once_with(row.pk)
        self.assertTrue(DownloadQueue.objects.get(owner=self.owner).auto_start)
        self.assertFalse(DownloadQueue.objects.get(owner=other).auto_start)

    def test_an_already_wanted_pending_link_starts_nothing(self):
        self.queue_row(self.owner, status='pending', auto_start=True)
        response, delay = self._add_again()
        self.assertEqual(response.json()[0]['status'], 'pending')
        delay.assert_not_called()

    def test_an_explicit_start_preserves_a_running_claim_even_if_auto_start_is_false(self):
        row = self.queue_row(self.owner, auto_start=False)
        token = claim_download(row.pk)
        self.assertIsNotNone(token)
        response, delay = self._add_again()
        self.assertEqual(response.json()[0]['status'], 'downloading')
        delay.assert_not_called()
        row.refresh_from_db()
        self.assertEqual((row.status, row.claim_token, row.auto_start), ('downloading', token, False))

    def test_database_refuses_a_duplicate(self):
        self.queue_row(self.owner)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.queue_row(self.owner)

    def test_two_owners_can_queue_the_same_video(self):
        other = Account.objects.create_user('ident_v', 'ident_v@test.local', 'Identpw_2026!')
        self.queue_row(self.owner)
        self.queue_row(other)
        self.assertEqual(DownloadQueue.objects.count(), 2)

    def test_internal_fields_stay_out_of_the_api(self):
        row = self.queue_row(self.owner, claim_token=uuid.uuid4(), status='downloading')
        data = self.client.get('/api/download/', {'filter': 'all'}).json()['data'][0]
        self.assertEqual(data['id'], row.pk)
        self.assertFalse({'claim_token', 'lease_expires_at', 'source_playlist_id', 'source_channel_id'} & set(data))

    def _redownload_through_audio_view(self, audio):
        with mock.patch('task.tasks.download_audio_task.delay') as delay, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f'/api/audio/{audio.youtube_id}/', {'action': 'download'}, format='json')
        return response, delay

    def test_redownloading_a_failed_track_requeues_it_so_it_can_be_claimed(self):
        audio = Audio.objects.create(
            owner=self.owner, youtube_id=YOUTUBE_ID, title='T', channel_id='UC', channel_name='C',
            duration=1, file_path='', file_size=0, published_date=timezone.now(),
        )
        row = self.queue_row(self.owner, status='failed', source_channel_id='UC_old')
        response, delay = self._redownload_through_audio_view(audio)
        self.assertEqual(response.status_code, 202, response.content)
        delay.assert_called_once_with(row.pk)
        row.refresh_from_db()
        self.assertIsNone(row.source_channel_id)
        self.assertIsNotNone(claim_download(row.pk))

    def test_a_row_submitted_with_no_youtube_id_is_found_not_duplicated(self):
        audio = Audio.objects.create(
            owner=self.owner, youtube_id=YOUTUBE_ID, title='T', channel_id='UC', channel_name='C',
            duration=1, file_path='', file_size=0, published_date=timezone.now(),
        )
        self.queue_row(self.owner, youtube_id='')
        response, _ = self._redownload_through_audio_view(audio)
        self.assertLess(response.status_code, 500, response.content)
        self.assertEqual(DownloadQueue.objects.filter(owner=self.owner).count(), 1)


class SubscriptionRemovalTests(WorkerTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = Account.objects.create_user('subs_u', 'subs_u@test.local', 'Subspw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def rows_by_status(self, **source):
        return {
            status_value: self.queue_row(self.owner, url=f'{WATCH_URL}-{status_value}', status=status_value, **source)
            for status_value in ('pending', 'downloading', 'failed', 'completed', 'ignored')
        }

    def assert_only_finished_and_tombstones_remain(self, rows):
        remaining = set(DownloadQueue.objects.filter(pk__in=[row.pk for row in rows.values()]).values_list('status', flat=True))
        self.assertEqual(remaining, {'completed', 'ignored'})

    def test_unsubscribing_cancels_work_it_started(self):
        Channel.objects.create(owner=self.owner, channel_id='UC_subs', channel_name='Subscribed Channel')
        rows = self.rows_by_status(channel_name='Original name', source_channel_id='UC_subs')
        unrelated = self.queue_row(self.owner, url=f'{WATCH_URL}-other', channel_name='Subscribed Channel')
        self.assertEqual(self.client.delete('/api/channel/UC_subs/').status_code, 200)
        self.assert_only_finished_and_tombstones_remain(rows)
        self.assertTrue(DownloadQueue.objects.filter(pk=unrelated.pk).exists())

    def test_deleting_a_playlist_cancels_work_it_started(self):
        Playlist.objects.create(owner=self.owner, playlist_id='PL_subs', title='Subscribed')
        rows = self.rows_by_status(source_playlist_id='PL_subs')
        manual = self.queue_row(self.owner, url=f'{WATCH_URL}-manual')
        self.assertEqual(self.client.delete('/api/playlist/PL_subs/').status_code, 200)
        self.assert_only_finished_and_tombstones_remain(rows)
        self.assertTrue(DownloadQueue.objects.filter(pk=manual.pk).exists())

    def test_cancelling_does_not_reach_another_owner(self):
        other = Account.objects.create_user('subs_v', 'subs_v@test.local', 'Subspw_2026!')
        theirs = self.queue_row(other, channel_name='Subscribed Channel', source_channel_id='UC_subs')
        Channel.objects.create(owner=self.owner, channel_id='UC_subs', channel_name='Subscribed Channel')
        self.client.delete('/api/channel/UC_subs/')
        self.assertTrue(DownloadQueue.objects.filter(pk=theirs.pk).exists())


class PlaylistSyncTombstoneTests(WorkerTestMixin, TestCase):
    class EntriesYDL(FakeYoutubeDL):
        def extract_info(self, url, download=False):
            return {'entries': [{'id': YOUTUBE_ID, 'title': 'Listed'}]}

    def setUp(self):
        super().setUp()
        self.owner = Account.objects.create_user('tomb_u', 'tomb_u@test.local', 'Tombpw_2026!')
        self.playlist = Playlist.objects.create(owner=self.owner, playlist_id='PL_tomb', title='T')

    def sync(self, force=False):
        with mock.patch('task.tasks.yt_dlp.YoutubeDL', self.EntriesYDL), \
                mock.patch('task.tasks.download_audio_task.delay') as delay, \
                self.captureOnCommitCallbacks(execute=True):
            download_playlist_task(self.playlist.pk, force=force)
        return delay

    def test_sync_leaves_a_dismissed_download_dismissed(self):
        row = self.queue_row(self.owner, status='ignored')
        self.sync().assert_not_called()
        row.refresh_from_db()
        self.assertEqual(row.status, 'ignored')

    def test_explicit_force_recheck_brings_it_back(self):
        row = self.queue_row(self.owner, status='ignored', source_channel_id='UC_old')
        self.sync(force=True).assert_called_once_with(row.pk)
        row.refresh_from_db()
        self.assertEqual(row.status, 'pending')
        self.assertEqual((row.source_playlist_id, row.source_channel_id), ('PL_tomb', None))

    def test_playlist_repair_does_not_inherit_a_completed_channel_source(self):
        row = self.queue_row(self.owner, status='completed', source_channel_id='UC_old')
        self.sync().assert_called_once_with(row.pk)
        row.refresh_from_db()
        self.assertEqual((row.source_playlist_id, row.source_channel_id), ('PL_tomb', None))

    def test_sync_leaves_active_work_alone_however_old(self):
        row = self.queue_row(
            self.owner,
            status='downloading',
            claim_token=uuid.uuid4(),
            started_date=timezone.now() - timedelta(hours=3),
            lease_expires_at=timezone.now() + timedelta(minutes=4),
        )
        self.sync().assert_not_called()
        row.refresh_from_db()
        self.assertEqual(row.status, 'downloading')

    def _delete_downloaded_track(self):
        Audio.objects.create(
            owner=self.owner, youtube_id=YOUTUBE_ID, title='Listed', channel_id='UC', channel_name='C',
            duration=1, file_path='users/x/listed.opus', file_size=1, published_date=timezone.now(),
        )
        client = APIClient()
        client.force_authenticate(self.owner)
        return client.delete(f'/api/audio/{YOUTUBE_ID}/')

    def test_a_track_the_owner_deleted_does_not_come_back_at_the_next_sync(self):
        """Deleting used to be undone: sync saw a finished row with no track and fetched it again (SW-110)."""
        row = self.queue_row(self.owner, status='completed', source_playlist_id='PL_tomb')

        response = self._delete_downloaded_track()
        started = self.sync()

        self.assertEqual(response.status_code, 204)
        started.assert_not_called()
        row.refresh_from_db()
        self.assertEqual(row.status, 'ignored')
        self.assertFalse(Audio.objects.filter(owner=self.owner, youtube_id=YOUTUBE_ID).exists())

    def test_a_deleted_track_stays_away_even_when_its_queue_row_was_cleared(self):
        self._delete_downloaded_track()

        self.sync().assert_not_called()

        self.assertEqual(
            list(DownloadQueue.objects.filter(owner=self.owner).values_list('url', 'youtube_id', 'status')),
            [(WATCH_URL, YOUTUBE_ID, 'ignored')],
        )

    def test_deleting_a_track_stops_a_download_of_it_that_is_running(self):
        row = self.queue_row(self.owner, status='downloading', claim_token=uuid.uuid4())

        self._delete_downloaded_track()

        row.refresh_from_db()
        self.assertEqual((row.status, row.claim_token), ('ignored', None))

    def test_another_owners_copy_of_the_same_video_is_untouched(self):
        other = Account.objects.create_user('tomb_v', 'tomb_v@test.local', 'Tombpw_2026!')
        theirs = self.queue_row(other, status='completed')

        self._delete_downloaded_track()

        theirs.refresh_from_db()
        self.assertEqual(theirs.status, 'completed')

    def test_new_rows_record_the_playlist_that_queued_them(self):
        self.sync()
        self.assertEqual(DownloadQueue.objects.get(youtube_id=YOUTUBE_ID).source_playlist_id, 'PL_tomb')

    def test_syncing_a_deleted_playlist_is_a_no_op(self):
        playlist_id = self.playlist.pk
        self.playlist.delete()
        self.assertIn('no longer exists', download_playlist_task(playlist_id))


class QueueIdentityMigrationTests(TransactionTestCase):
    before = [('download', '0002_downloadqueue_retry_count')]
    # The whole app: the assertions below read rows through the current model.
    after = [('download', '0005_queue_channel_source')]

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_duplicates_merge_conservatively(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.before)
        apps = executor.loader.project_state(self.before).apps
        OldQueue = apps.get_model('download', 'DownloadQueue')
        owner = Account.objects.create_user('mig_u', 'mig_u@test.local', 'Migpw_2026!')
        other = Account.objects.create_user('mig_v', 'mig_v@test.local', 'Migpw_2026!')

        def old_row(url, status, row_owner=owner, youtube_id=''):
            return OldQueue.objects.create(owner_id=row_owner.pk, url=url, status=status, youtube_id=youtube_id)

        old_row('https://youtu.be/AAA', 'failed', youtube_id='AAA')
        kept_completed = old_row('https://www.youtube.com/watch?v=AAA&list=PL', 'completed')
        old_row('https://youtube.com/watch?v=AAA', 'pending')
        kept_ignored = old_row('https://www.youtube.com/watch?v=BBB', 'ignored')
        old_row('https://youtu.be/BBB', 'failed')
        untouched_other_owner = old_row('https://youtu.be/AAA', 'pending', row_owner=other)
        untouched_playlist = old_row('https://www.youtube.com/playlist?list=PL', 'pending')

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(self.after)

        rows = {row.pk: row for row in DownloadQueue.objects.all()}
        self.assertEqual(
            set(rows), {kept_completed.pk, kept_ignored.pk, untouched_other_owner.pk, untouched_playlist.pk}
        )
        self.assertEqual(rows[kept_completed.pk].url, 'https://www.youtube.com/watch?v=AAA')
        self.assertEqual(rows[kept_completed.pk].youtube_id, 'AAA')
        self.assertEqual(rows[kept_ignored.pk].status, 'ignored')
        self.assertEqual(rows[untouched_other_owner.pk].url, 'https://www.youtube.com/watch?v=AAA')
        self.assertEqual(rows[untouched_playlist.pk].url, 'https://www.youtube.com/playlist?list=PL')

    def test_only_unambiguous_legacy_channel_work_gets_a_source(self):
        before = [('download', '0004_downloadqueue_reserved_bytes')]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        OldQueue = executor.loader.project_state(before).apps.get_model('download', 'DownloadQueue')
        owner = Account.objects.create_user('legacy', 'legacy@example.invalid')
        other = Account.objects.create_user('other', 'other@example.invalid')
        channel = Channel.objects.create(owner=owner, channel_id='UC_one', channel_name='Solo')
        Channel.objects.create(owner=other, channel_id='UC_other', channel_name='Solo')
        Channel.objects.create(owner=other, channel_id='UC_foreign', channel_name='Foreign')
        for key in ('UC_A', 'UC_B'):
            Channel.objects.create(owner=owner, channel_id=key, channel_name='Music')

        def enqueue(video, account=owner, label='Solo', url=None, auto_start=True, **fields):
            return OldQueue.objects.create(
                owner_id=account.pk, youtube_id=video, title=video, channel_name=label,
                url=url or f'https://www.youtube.com/watch?v={video}', auto_start=auto_start, **fields,
            )

        # A restore and a manual track download can stamp the same name as a sync.
        Audio.objects.create(
            owner=owner, youtube_id='restored', title='restored', channel_id='UC_one', channel_name='Solo',
            duration=10, published_date=timezone.now(), file_path='', file_size=0,
        )
        attributed = enqueue('new')
        other_job = enqueue('restored', account=other)
        enqueue('restored')
        enqueue('ambiguous', label='Music')
        enqueue('foreign', label='Foreign')
        enqueue('manual', auto_start=False)
        enqueue('playlist', source_playlist_id='PL_list')
        enqueue('mismatch', url='https://www.youtube.com/watch?v=different')
        enqueue('done', status='completed')
        enqueue('dismissed', status='ignored')
        early = enqueue('before_subscription')
        OldQueue.objects.filter(pk=early.pk).update(added_date=channel.created_date - timedelta(days=1))
        expected = dict.fromkeys(OldQueue.objects.values_list('pk', flat=True))
        expected[attributed.pk] = 'UC_one'
        expected[other_job.pk] = 'UC_other'

        MigrationExecutor(connection).migrate(self.after)
        # An old writer can still enqueue during the rolling upgrade.
        expected[enqueue('old_writer').pk] = None
        self.assertEqual(dict(DownloadQueue.objects.values_list('pk', 'source_channel_id')), expected)


@skipUnless(connection.vendor == 'postgresql', 'Row locking cannot be established on SQLite')
class PostgresConcurrencyTests(WorkerTestMixin, TransactionTestCase):
    THREADS = 8

    def setUp(self):
        super().setUp()
        self.owner = Account.objects.create_user('race_u', 'race_u@test.local', 'Racepw_2026!')

    def run_together(self, work):
        start = threading.Barrier(self.THREADS)

        def worker():
            try:
                start.wait()
                return work()
            finally:
                connection.close()

        with ThreadPoolExecutor(self.THREADS) as pool:
            return list(pool.map(lambda _: worker(), range(self.THREADS)))

    def test_exactly_one_worker_wins_a_claim(self):
        row = self.queue_row(self.owner)
        tokens = self.run_together(lambda: claim_download(row.pk))
        self.assertEqual(len([token for token in tokens if token]), 1)

    def test_simultaneous_deliveries_publish_once(self):
        row = self.queue_row(self.owner)
        self.run_together(lambda: download_audio_task(row.pk))
        self.assertEqual(len(FakeYoutubeDL.extractions), 1)
        self.assertEqual(Audio.objects.filter(owner=self.owner).count(), 1)

    def test_simultaneous_submits_create_one_row(self):
        self.run_together(lambda: DownloadQueue.objects.get_or_create(owner=self.owner, url=WATCH_URL))
        self.assertEqual(DownloadQueue.objects.filter(owner=self.owner).count(), 1)

    def test_simultaneous_starts_of_a_parked_link_dispatch_once(self):
        self.THREADS = 2
        row = self.queue_row(self.owner, auto_start=False)

        def start():
            rows, dispatch = queue_requested_downloads(self.owner, [WATCH_URL], auto_start=True)
            self.assertEqual([(r.pk, r.auto_start) for r in rows], [(row.pk, True)])
            return [r.pk for r in dispatch]

        self.assertCountEqual(self.run_together(start), [[row.pk], []])
        self.assertTrue(DownloadQueue.objects.get(owner=self.owner).auto_start)
        tokens = self.run_together(lambda: claim_download(row.pk))
        self.assertEqual(sum(token is not None for token in tokens), 1)

    def test_publication_and_clearing_never_both_win(self):
        for attempt in range(10):
            video_url = f'{WATCH_URL}{attempt}'
            row = self.queue_row(self.owner, url=video_url)
            token = claim_download(row.pk)
            info = {'id': f'{YOUTUBE_ID}{attempt}', 'title': 'T', 'filesize': 1, 'channel': 'C'}
            with ThreadPoolExecutor(2) as pool:
                publishing = pool.submit(self._closing, _publish_download, row.pk, token, info, f'p/{attempt}.opus', 'opus', 1)
                clearing = pool.submit(self._closing, lambda: DownloadQueue.objects.filter(pk=row.pk).delete())
                published, _ = publishing.result(), clearing.result()
            self.assertEqual(Audio.objects.filter(youtube_id=info['id']).exists(), published)

    def test_row_cannot_be_cleared_while_it_is_being_published(self):
        row = self.queue_row(self.owner)
        token = claim_download(row.pk)
        info = {'id': YOUTUBE_ID, 'title': 'T', 'filesize': 1, 'channel': 'C'}
        real_get_or_create = Audio.objects.get_or_create
        clear_was_blocked = []

        def try_to_take_the_row():
            with transaction.atomic():
                DownloadQueue.objects.filter(pk=row.pk).select_for_update(nowait=True).first()

        def publishing(**kwargs):
            with ThreadPoolExecutor(1) as pool:
                attempt = pool.submit(self._closing, try_to_take_the_row)
                clear_was_blocked.append(isinstance(attempt.exception(), OperationalError))
            return real_get_or_create(**kwargs)

        with mock.patch('task.tasks.Audio.objects.get_or_create', side_effect=publishing):
            self.assertTrue(_publish_download(row.pk, token, info, RELATIVE_FILE_PATH, 'opus', 1))
        self.assertEqual(clear_was_blocked, [True])

    @staticmethod
    def _closing(work, *args):
        try:
            return work(*args)
        finally:
            connection.close()

    def test_heartbeat_renews_from_its_own_connection(self):
        row = self.queue_row(self.owner)
        token = claim_download(row.pk)
        DownloadQueue.objects.filter(pk=row.pk).update(lease_expires_at=timezone.now())
        with mock.patch('download.claims.HEARTBEAT_INTERVAL_SECONDS', 0.01):
            with keep_claim_alive(row.pk, token) as claim_lost:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    row.refresh_from_db()
                    if row.lease_expires_at > timezone.now() + timedelta(minutes=4):
                        break
                    time.sleep(0.01)
                self.assertFalse(claim_lost.is_set())
        self.assertGreater(row.lease_expires_at, timezone.now() + timedelta(minutes=4))

    def test_heartbeat_notices_a_cleared_row(self):
        row = self.queue_row(self.owner)
        token = claim_download(row.pk)
        with mock.patch('download.claims.HEARTBEAT_INTERVAL_SECONDS', 0.01):
            with keep_claim_alive(row.pk, token) as claim_lost:
                DownloadQueue.objects.filter(pk=row.pk).delete()
                self.assertTrue(claim_lost.wait(5))


class CookieHealthTests(TestCase):
    """Whether YouTube still accepts cookies.txt, read from what downloads did last (FEAT-102)."""

    HEALTH_URL = '/api/download/cookie-health/'
    SIGN_IN_ERROR = f'{COOKIES_REFRESH_MARKER} ERROR: Sign in to confirm you\'re not a bot'
    FILE_ERROR = f"{COOKIES_FILE_ACCESS_MARKER} [Errno 13] Permission denied: 'cookies.txt'"

    def setUp(self):
        self.owner = Account.objects.create_user('cookie_u', 'cookie_u@test.local', 'Cookiepw_2026!')
        self.now = timezone.now()
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def _row(self, minutes_ago, owner=None, **fields):
        happened = self.now - timedelta(minutes=minutes_ago)
        return DownloadQueue.objects.create(
            owner=owner or self.owner, url=f'{WATCH_URL}-{DownloadQueue.objects.count()}',
            started_date=happened, **fields,
        )

    def _failed(self, minutes_ago, error=None, **fields):
        return self._row(minutes_ago, status='failed', error_message=error or self.SIGN_IN_ERROR, **fields)

    def _finished(self, minutes_ago, **fields):
        return self._row(minutes_ago, status='completed', completed_date=self.now - timedelta(minutes=minutes_ago), **fields)

    def _state(self):
        return self.client.get(self.HEALTH_URL).json()['state']

    def test_nothing_downloaded_yet_is_not_known(self):
        self.assertEqual(cookie_health(), COOKIES_UNKNOWN)

    def test_a_sign_in_failure_means_new_cookies_are_needed(self):
        self._finished(minutes_ago=60)
        self._failed(minutes_ago=5)

        self.assertEqual(self._state(), COOKIES_NEED_REFRESH)

    def test_the_next_successful_download_clears_it(self):
        self._failed(minutes_ago=30)
        self._finished(minutes_ago=2)

        self.assertEqual(self._state(), COOKIES_WORKING)

    def test_a_file_the_server_cannot_open_is_told_apart(self):
        self._failed(minutes_ago=5, error=self.FILE_ERROR)

        self.assertEqual(self._state(), COOKIES_FILE_NOT_ACCESSIBLE)

    def test_the_newest_cookie_failure_decides_which_problem_is_shown(self):
        self._failed(minutes_ago=40, error=self.FILE_ERROR)
        self._failed(minutes_ago=5)

        self.assertEqual(self._state(), COOKIES_NEED_REFRESH)

    def test_failures_that_new_cookies_would_not_fix_say_nothing_about_them(self):
        self._failed(minutes_ago=5, error='ERROR: Video unavailable')

        self.assertEqual(self._state(), COOKIES_UNKNOWN)

    def test_a_retried_failure_keeps_its_marker_behind_the_retry_prefix(self):
        self._failed(minutes_ago=5, error=f'Retry attempt 2: {self.SIGN_IN_ERROR}')

        self.assertEqual(self._state(), COOKIES_NEED_REFRESH)

    def test_a_dismissed_failure_is_no_longer_reported(self):
        self._row(minutes_ago=5, status='ignored', error_message=self.SIGN_IN_ERROR)

        self.assertEqual(self._state(), COOKIES_UNKNOWN)

    def test_cookies_belong_to_the_server_so_any_accounts_downloads_count(self):
        other = Account.objects.create_user('cookie_v', 'cookie_v@test.local', 'Cookiepw_2026!')
        self._failed(minutes_ago=5, owner=other, title='Private to the other account')

        response = self.client.get(self.HEALTH_URL)

        self.assertEqual(response.json(), {'state': COOKIES_NEED_REFRESH})

    def test_it_is_not_shown_to_someone_who_is_not_signed_in(self):
        self.assertIn(APIClient().get(self.HEALTH_URL).status_code, (401, 403))
