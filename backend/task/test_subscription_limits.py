"""Subscriptions stay within the account's queue limit, and no backlog fills the message broker.

Run: python manage.py test task.test_subscription_limits --settings=config.settings_test
"""
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock, skipUnless
from uuid import uuid4

from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from redis import ConnectionError as RedisConnectionError
from rest_framework.test import APIClient

from channel.models import Channel
from download.broker_room import MAX_WAITING_DOWNLOAD_MESSAGES, download_message_room
from download.models import DownloadQueue
from playlist.models import Playlist
from task.tasks import (
    _apply_channel_listing,
    download_channel_task,
    download_playlist_task,
    read_remote_snapshot,
    resume_pending_downloads,
)
from user.models import Account

QUEUE_LIMIT = 5
MESSAGE_LIMIT = 3
DOWNLOAD_DELAY = 'task.tasks.download_audio_task.delay'


def listing_of(count, prefix='SUB'):
    entries = [{'id': f'{prefix}_{number:06d}', 'title': f'Track {number}'} for number in range(count)]
    return {'entries': entries, 'playlist_count': count}


class StandInBroker:
    """Holds the messages sent, as Redis does until a worker takes them."""

    def __init__(self):
        self.messages = []

    def llen(self, _queue_name):
        return len(self.messages)

    def close(self):
        pass


@override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=QUEUE_LIMIT)
class SubscriptionLimitTestCase(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('limit_u', 'limit_u@test.local', 'Limitpw_2026!')
        self.channel = Channel.objects.create(
            owner=self.owner, channel_id='UC_limit', channel_name='Limit', sync_depth=0,
        )
        self.playlist = Playlist.objects.create(owner=self.owner, playlist_id='PL_limit', title='Limit')
        self.broker = StandInBroker()
        for active_patch in (
            mock.patch(DOWNLOAD_DELAY, side_effect=self.broker.messages.append),
            mock.patch('download.broker_room.Redis.from_url', return_value=self.broker),
        ):
            active_patch.start()
            self.addCleanup(active_patch.stop)

    def sync(self, task, subscription, listing, **options):
        with mock.patch('task.tasks.youtube_session') as session, self.captureOnCommitCallbacks(execute=True):
            session.return_value.__enter__.return_value.extract_info.return_value = listing
            return task(subscription.pk, **options)

    def both_syncs(self):
        return ((download_channel_task, self.channel), (download_playlist_task, self.playlist))

    def rows(self, **filters):
        return DownloadQueue.objects.filter(owner=self.owner, **filters)

    def queue(self, count, prefix='OWN', owner=None, **fields):
        return [
            DownloadQueue.objects.create(
                owner=owner or self.owner, youtube_id=f'{prefix}_{number}',
                url=f'https://www.youtube.com/watch?v={prefix}_{number}', **{'auto_start': True, **fields},
            )
            for number in range(count)
        ]


class QueueLimitTests(SubscriptionLimitTestCase):
    def test_a_sync_queues_what_fits_and_a_later_one_continues(self):
        listing = listing_of(QUEUE_LIMIT + 3)
        for task, subscription in self.both_syncs():
            with self.subTest(task.__name__):
                self.rows().delete()

                result = self.sync(task, subscription, listing)
                self.assertEqual(self.rows().count(), QUEUE_LIMIT)
                self.assertIn('3 waiting for room', result)

                self.assertIn('3 waiting for room', self.sync(task, subscription, listing))
                self.assertEqual(self.rows().count(), QUEUE_LIMIT)

                # As rows go, exactly that much more is queued.
                self.rows(youtube_id__in=['SUB_000003', 'SUB_000004']).delete()
                self.assertIn('2 new audio(s) queued', self.sync(task, subscription, listing))
                self.assertEqual(self.rows().count(), QUEUE_LIMIT)

    def test_every_unfinished_row_leaves_less_room(self):
        for task, subscription in self.both_syncs():
            with self.subTest(task.__name__):
                self.rows().delete()
                for status in ('pending', 'failed', 'ignored'):
                    self.queue(1, prefix=status, status=status)

                self.sync(task, subscription, listing_of(10))

                self.assertEqual(self.rows().count(), QUEUE_LIMIT)

    def test_a_link_cannot_be_added_once_subscriptions_filled_the_queue(self):
        self.sync(download_playlist_task, self.playlist, listing_of(QUEUE_LIMIT))
        client = APIClient()
        client.force_authenticate(self.owner)

        with mock.patch('download.serializers.check_public_http_url', return_value=(True, None)):
            response = client.post(
                '/api/download/', {'urls': ['https://www.youtube.com/watch?v=ONE_MORE_001']}, format='json',
            )

        self.assertEqual(response.status_code, 403)

    def test_an_account_without_a_storage_limit_is_not_limited(self):
        Account.objects.filter(pk=self.owner.pk).update(is_admin=True)
        for task, subscription in self.both_syncs():
            with self.subTest(task.__name__):
                self.rows().delete()
                self.sync(task, subscription, listing_of(QUEUE_LIMIT + 3))
                self.assertEqual(self.rows().count(), QUEUE_LIMIT + 3)

    def test_fetching_a_missing_track_again_needs_room_too(self):
        self.queue(1, prefix='GONE', status='completed')
        self.queue(QUEUE_LIMIT)
        listing = {'entries': [{'id': 'GONE_0', 'title': 'Gone'}], 'playlist_count': 1}

        self.assertIn('1 waiting for room', self.sync(download_playlist_task, self.playlist, listing))
        self.assertEqual(self.rows(status='completed').count(), 1)

        self.rows(youtube_id='OWN_0').delete()
        self.sync(download_playlist_task, self.playlist, listing)
        self.assertEqual(self.rows(youtube_id='GONE_0').get().status, 'pending')


@override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=1000)
@mock.patch('download.broker_room.MAX_WAITING_DOWNLOAD_MESSAGES', MESSAGE_LIMIT)
class BrokerMessageTests(SubscriptionLimitTestCase):
    def test_a_long_listing_sends_a_few_messages_and_the_sweep_sends_the_rest(self):
        for task, subscription in self.both_syncs():
            with self.subTest(task.__name__):
                self.rows().delete()
                self.broker.messages.clear()

                self.sync(task, subscription, listing_of(8))
                self.assertEqual(self.rows(status='pending').count(), 8)
                self.assertEqual(len(self.broker.messages), MESSAGE_LIMIT)

                started = set()
                while self.broker.messages:
                    started.update(self.broker.messages)
                    self.rows(pk__in=self.broker.messages).update(status='downloading')
                    self.broker.messages.clear()
                    resume_pending_downloads()
                    self.assertLessEqual(len(self.broker.messages), MESSAGE_LIMIT)
                self.assertEqual(started, set(self.rows().values_list('pk', flat=True)))

    def test_syncing_again_does_not_send_waiting_rows_again(self):
        listing = listing_of(2)
        for _ in range(4):
            self.sync(download_playlist_task, self.playlist, listing)
        self.assertEqual(len(self.broker.messages), 2)

    def test_subscribing_and_unsubscribing_over_and_over_does_not_pile_up_messages(self):
        for _ in range(4):
            for task, subscription in self.both_syncs():
                self.sync(task, subscription, listing_of(8))
                self.rows().delete()
        self.assertEqual(len(self.broker.messages), MESSAGE_LIMIT)

    def test_a_row_queued_without_being_started_is_started_by_the_subscription(self):
        [parked] = self.queue(1, prefix='PARKED', auto_start=False)
        listing = {'entries': [{'id': 'PARKED_0', 'title': 'Parked'}], 'playlist_count': 1}

        for _ in range(2):
            self.sync(download_playlist_task, self.playlist, listing)

        parked.refresh_from_db()
        self.assertTrue(parked.auto_start)
        self.assertEqual(self.broker.messages, [parked.pk])

    def test_adding_links_and_retrying_all_respect_the_same_limit(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        links = [f'https://www.youtube.com/watch?v=LINK_{number:06d}' for number in range(6)]

        with mock.patch('download.serializers.check_public_http_url', return_value=(True, None)):
            added = client.post('/api/download/', {'urls': links, 'auto_start': True}, format='json')
        self.assertEqual((added.status_code, len(added.json())), (201, 6))
        self.assertEqual(len(self.broker.messages), MESSAGE_LIMIT)

        self.broker.messages.clear()
        self.rows().update(status='failed')
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(client.post('/api/download/retry/', {}, format='json').json()['count'], 6)
        self.assertEqual(self.rows(status='pending', auto_start=True).count(), 6)
        self.assertEqual(len(self.broker.messages), MESSAGE_LIMIT)

    def test_the_sweep_gives_each_account_a_turn(self):
        self.queue(20, prefix='BACKLOG')
        stranger = Account.objects.create_user('limit_s', 'limit_s@test.local', 'Limitpw_2026!')
        [theirs] = self.queue(1, prefix='LATER', owner=stranger)
        DownloadQueue.objects.filter(owner=self.owner).update(added_date=timezone.now() - timedelta(days=1))

        resume_pending_downloads()

        self.assertEqual(len(self.broker.messages), MESSAGE_LIMIT)
        self.assertIn(theirs.pk, self.broker.messages)


class MessageRoomTests(TestCase):
    def test_room_is_what_the_waiting_messages_leave(self):
        limit = MAX_WAITING_DOWNLOAD_MESSAGES
        for waiting, room in ((0, limit), (40, limit - 40), (10_000, 0)):
            with self.subTest(waiting), mock.patch('download.broker_room.Redis.from_url') as connect:
                connect.return_value.llen.return_value = waiting
                self.assertEqual(download_message_room(), room)

    def test_a_broker_that_cannot_be_read_does_not_stop_work_being_sent(self):
        with mock.patch('download.broker_room.Redis.from_url') as connect:
            connect.return_value.llen.side_effect = RedisConnectionError('synthetic')
            self.assertEqual(download_message_room(), MAX_WAITING_DOWNLOAD_MESSAGES)


@skipUnless(connection.vendor == 'postgresql', 'Row locking cannot be established on SQLite')
class ConcurrentSyncTests(TransactionTestCase):
    @override_settings(MAX_UNFINISHED_DOWNLOADS_PER_USER=QUEUE_LIMIT)
    def test_two_syncs_at_once_share_one_limit(self):
        owner = Account.objects.create_user('limit_race', 'limit_race@test.local', 'Limitpw_2026!')
        channels = [
            Channel.objects.create(owner=owner, channel_id=f'UC_{name}', channel_name=name, refresh_token=uuid4())
            for name in ('A', 'B')
        ]
        # Reached after the room is known. Without turns both would have counted the same rows.
        both_know_their_room = threading.Barrier(2, timeout=2)

        def wait_for_the_other(_owner):
            try:
                both_know_their_room.wait()
            except threading.BrokenBarrierError:
                pass
            return set()

        def sync(channel):
            try:
                _apply_channel_listing(channel, read_remote_snapshot(listing_of(4, prefix=channel.channel_name)))
            finally:
                connection.close()

        with mock.patch('task.tasks.get_permanently_unavailable_ids', side_effect=wait_for_the_other), \
                mock.patch(DOWNLOAD_DELAY), ThreadPoolExecutor(2) as pool:
            list(pool.map(sync, channels))

        self.assertEqual(DownloadQueue.objects.filter(owner=owner).count(), QUEUE_LIMIT)
