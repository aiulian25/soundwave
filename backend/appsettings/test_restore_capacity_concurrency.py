"""FIX-030. A restore shares the last destination slot with other account writers."""

import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from unittest import mock, skipUnless

from django.db import connection, transaction
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from audio.models import Audio
from channel.models import Channel
from common.subscription_requests import CREATED, LIMIT_REACHED
from download.models import DownloadQueue
from playlist.models import Playlist
from task.tasks import _subscribe_to_channel
from user.models import Account, UserConfig


@skipUnless(connection.vendor == 'postgresql', 'Requires concurrent PostgreSQL transactions')
class RestoreCapacityRaceTests(TransactionTestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('transfer', 'transfer@example.test')
        self.owner.max_channels = self.owner.max_playlists = 1
        self.owner.save(update_fields=['max_channels', 'max_playlists'])
        self.sync = self.enterContext(mock.patch('task.tasks.download_channel_task.delay'))
        self.dispatch = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))
        self.enterContext(mock.patch('download.broker_room.download_message_room', return_value=10))

    def restore(self, **sections):
        client = APIClient()
        client.force_authenticate(self.owner)
        data = {'schema_version': 1, 'app': 'soundwave', **sections}
        return client.post('/api/appsettings/restore/', data, format='json')

    def subscribe(self):
        channel_id = 'UC' + 's' * 22
        metadata = {
            'channel_id': channel_id, 'channel_name': 'Subscription', 'channel_description': '',
            'channel_thumbnail': '', 'subscriber_count': 0, 'video_count': 0,
        }
        with mock.patch('common.src.youtube_metadata.get_channel_metadata', return_value=metadata):
            return _subscribe_to_channel(self.owner.pk, channel_id)[0]

    def compete(self, first, waiting):
        """Release the first writer only once PostgreSQL confirms that the second is waiting."""
        pids = Queue()

        def submit():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.put(cursor.fetchone()[0])
                return waiting()
            finally:
                connection.close()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                first()
                pending = pool.submit(submit)
                pid = pids.get(timeout=5)
                deadline = time.monotonic() + 5
                while True:
                    cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [pid])
                    if cursor.fetchone()[0]:
                        break
                    if pending.done() or time.monotonic() >= deadline:
                        self.fail('The second writer did not wait for the destination account')
                    time.sleep(0.01)
            return pending.result(timeout=5)

    def second_import(self):
        return self.restore(
            playlists=[{'playlist_id': 'PL_second'}], channels=[{'channel_id': 'UC_second'}],
            user_config={'volume': 45}, audio=[{'youtube_id': 'second'}],
        )

    def assert_refused(self, response, resource):
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn(resource, response.json()['error'].lower())
        self.assertFalse(UserConfig.objects.exists())
        self.assertFalse(Audio.objects.exists())
        self.assertFalse(DownloadQueue.objects.exists())
        self.dispatch.assert_not_called()

    def test_two_restores_share_the_last_playlist_slot(self):
        def first():
            response = self.restore(playlists=[{'playlist_id': 'PL_first'}])
            self.assertEqual(response.status_code, 200, response.content)

        self.assert_refused(self.compete(first, self.second_import), 'playlist')
        self.assertEqual(Playlist.objects.get().playlist_id, 'PL_first')
        self.assertFalse(Channel.objects.exists())

    def test_restore_rechecks_after_a_worker_subscribes(self):
        def first():
            self.assertEqual(self.subscribe(), CREATED)

        self.assert_refused(self.compete(first, self.second_import), 'channel')
        self.assertFalse(Playlist.objects.exists())
        self.sync.assert_called_once_with(Channel.objects.get().pk)

    def test_worker_rechecks_after_a_restore(self):
        def first():
            response = self.restore(channels=[{'channel_id': 'UC_first'}])
            self.assertEqual(response.status_code, 200, response.content)

        self.assertEqual(self.compete(first, self.subscribe), LIMIT_REACHED)
        self.assertEqual(Channel.objects.get().channel_id, 'UC_first')
        self.sync.assert_not_called()
