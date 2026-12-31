"""FIX-028. Exercise competing HTTP requests against real PostgreSQL row locks."""

import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from unittest import mock, skipUnless

from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from download.claims import claim_download
from download.models import DownloadQueue
from user.models import Account


RETRY = '/api/download/retry/'
IGNORE = '/api/download/ignore/'


@skipUnless(connection.vendor == 'postgresql', 'Requires concurrent PostgreSQL transactions')
class FailedDownloadRaceTests(TransactionTestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('queue_race', 'queue_race@test.invalid')
        self.row = DownloadQueue.objects.create(
            owner=self.owner, url='https://www.youtube.com/watch?v=first', youtube_id='first',
            status='failed', auto_start=True, error_message='interrupted', retry_count=2, source_channel_id='UC',
        )
        self.dispatch = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))
        self.enterContext(mock.patch('download.views.download_message_room', return_value=1))

    def post(self, url, data):
        client = APIClient()
        client.force_authenticate(self.owner)
        return client.post(url, data, format='json')

    def overlap(self, winner, waiting, body):
        """Hold the winning change until the second connection actually blocks on it."""
        pids = Queue()

        def send():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.put(cursor.fetchone()[0])
                return self.post(waiting, body)
            finally:
                connection.close()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                first = self.post(winner, {'id': self.row.pk})
                self.assertEqual(first.status_code, 200, first.content)
                if winner == RETRY:
                    self.assertIsNotNone(claim_download(self.row.pk))
                    DownloadQueue.objects.filter(pk=self.row.pk).update(reserved_bytes=1234)
                expected = DownloadQueue.objects.values().get(pk=self.row.pk)
                pending = pool.submit(send)
                worker = pids.get(timeout=5)
                deadline = time.monotonic() + 5
                while True:
                    cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [worker])
                    if cursor.fetchone()[0]:
                        break
                    if pending.done() or time.monotonic() >= deadline:
                        self.fail('The second request did not wait on the winning transaction')
                    time.sleep(0.01)
            response = pending.result(timeout=5)

        # Compare the entire row, including the claim, lease, quota reservation and source.
        self.assertEqual(DownloadQueue.objects.values().get(pk=self.row.pk), expected)
        return response

    def test_retry_cannot_revive_a_dismissal(self):
        response = self.overlap(IGNORE, RETRY, {'id': self.row.pk})
        self.assertEqual(response.status_code, 404)
        self.dispatch.assert_not_called()

    def test_dismissal_cannot_cancel_a_new_claim(self):
        response = self.overlap(RETRY, IGNORE, {'id': self.row.pk})
        self.assertEqual(response.status_code, 404)
        self.dispatch.assert_called_once_with(self.row.pk)

    def test_another_retry_cannot_reset_a_new_claim(self):
        response = self.overlap(RETRY, RETRY, {'id': self.row.pk})
        self.assertEqual(response.status_code, 404)
        self.dispatch.assert_called_once_with(self.row.pk)

    def test_bulk_retry_reserves_the_message_for_the_first_successful_transition(self):
        other = DownloadQueue.objects.create(owner=self.owner, url='https://example.test/second', status='failed')
        response = self.overlap(IGNORE, RETRY, {})
        self.assertEqual(response.json()['count'], 1)
        other.refresh_from_db()
        self.assertEqual((other.status, other.auto_start), ('pending', True))
        self.dispatch.assert_called_once_with(other.pk)

    def test_bulk_dismissal_skips_a_new_claim(self):
        response = self.overlap(RETRY, IGNORE, {})
        self.assertEqual(response.json()['count'], 0)
        self.dispatch.assert_called_once_with(self.row.pk)

    def test_track_retry_reports_the_new_claim_without_dispatching_again(self):
        Audio.objects.create(
            owner=self.owner, youtube_id=self.row.youtube_id, title='First', channel_id='UC', channel_name='Channel',
            duration=60, file_path='', file_size=0, published_date=timezone.now(),
        )
        response = self.overlap(RETRY, '/api/audio/first/', {'action': 'download'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'downloading')
        self.dispatch.assert_called_once_with(self.row.pk)
