"""FIX-029. Different writers must take turns spending the last queue slot."""

import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from unittest import mock, skipUnless
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from channel.models import Channel
from download.models import DownloadQueue
from task.tasks import _apply_channel_listing, read_remote_snapshot
from user.models import Account, UserConfig


RESTORE = '/api/appsettings/restore/'


@skipUnless(connection.vendor == 'postgresql', 'Requires concurrent PostgreSQL transactions')
@override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=1)
class QueueAdmissionRaceTests(TransactionTestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('admission', 'admission@example.test')
        self.jobs = DownloadQueue.objects.filter(owner=self.owner).exclude(status='completed')
        self.dispatch = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))
        redis = self.enterContext(mock.patch('download.broker_room.Redis.from_url'))
        redis.return_value.llen.return_value = 0
        self.enterContext(mock.patch('download.serializers.check_public_http_url', return_value=(True, None)))

    def post(self, path, data):
        client = APIClient()
        client.force_authenticate(self.owner)
        return client.post(path, data, format='json')

    def restore_first(self):
        response = self.post(RESTORE, {'app': 'soundwave', 'schema_version': 1, 'audio': [{'youtube_id': 'winner'}]})
        self.assertEqual(response.status_code, 200, response.content)

    def compete(self, first, path, data, accepted_status):
        """Observe the second connection waiting before committing the first, then retry after drain."""
        pids = Queue()

        def submit():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.put(cursor.fetchone()[0])
                return self.post(path, data)
            finally:
                connection.close()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                first()
                winner = self.jobs.get()
                pending = pool.submit(submit)
                pid = pids.get(timeout=5)
                deadline = time.monotonic() + 5
                while True:
                    cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [pid])
                    if cursor.fetchone()[0]:
                        break
                    if pending.done() or time.monotonic() >= deadline:
                        self.fail('The other queue writer did not wait for this account')
                    time.sleep(0.01)
            response = pending.result(timeout=5)

        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn('queue is full', response.json()['error' if path == RESTORE else 'detail'])
        self.assertEqual(self.jobs.get(), winner)
        self.dispatch.assert_called_once_with(winner.pk)
        if path == RESTORE:
            self.assertFalse(Audio.objects.filter(owner=self.owner, youtube_id='second').exists())
            self.assertFalse(UserConfig.objects.filter(user=self.owner).exists())

        # The same request must spend exactly one slot when it becomes available.
        self.dispatch.reset_mock()
        DownloadQueue.objects.filter(pk=winner.pk).update(status='completed')
        response = self.post(path, data)
        self.assertEqual(response.status_code, accepted_status, response.content)
        self.dispatch.assert_called_once_with(self.jobs.get().pk)

    def test_two_imports_cannot_both_spend_the_last_slot(self):
        data = {'app': 'soundwave', 'schema_version': 1, 'audio': [{'youtube_id': 'second'}],
                'user_config': {'theme': 'green'}}
        self.compete(self.restore_first, RESTORE, data, 200)

    def test_fileless_track_waits_for_import(self):
        Audio.objects.create(
            owner=self.owner, youtube_id='second', title='Second', channel_id='UC', channel_name='Channel',
            duration=60, file_path='', file_size=0, published_date=timezone.now(),
        )
        self.compete(self.restore_first, '/api/audio/second/', {'action': 'download'}, 202)

    def test_completed_link_restart_waits_for_subscription(self):
        row = DownloadQueue.objects.create(
            owner=self.owner, url='https://www.youtube.com/watch?v=second', youtube_id='second', status='completed',
        )
        channel = Channel.objects.create(
            owner=self.owner, channel_id='UC', channel_name='Channel', refresh_token=uuid4(),
        )
        listing = read_remote_snapshot({'entries': [{'id': 'winner', 'title': 'First'}], 'playlist_count': 1})
        self.compete(lambda: _apply_channel_listing(channel, listing), '/api/download/',
                     {'urls': [row.url], 'auto_start': True}, 201)
        self.assertEqual(self.jobs.get(), row)
