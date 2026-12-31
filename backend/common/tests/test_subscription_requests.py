"""FIX-020: the owner of a subscription request can read back what became of it.

Run: python manage.py test common.tests.test_subscription_requests --settings=config.settings_test
"""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from channel.models import Channel
from common.subscription_requests import ALREADY_PRESENT, CREATED, FAILED, LIMIT_REACHED, PENDING, UNKNOWN
from playlist.models import Playlist
from task.tasks import subscribe_to_channel, subscribe_to_playlist
from user.models import Account

CHANNEL_ID = 'UC' + 'n' * 22
PLAYLIST_ID = 'PL_requested_list'
CHANNEL_METADATA = {
    'channel_id': CHANNEL_ID, 'channel_name': 'N', 'channel_description': '', 'channel_thumbnail': '',
    'subscriber_count': 0, 'video_count': 0,
}
PLAYLIST_METADATA = {
    'title': 'P', 'description': '', 'channel_name': 'C', 'channel_id': 'UC', 'thumbnail_url': '', 'item_count': 0,
}


class SubscriptionRequestTests(TestCase):
    PROVIDERS = {
        'channel': {
            'url': '/api/channel/', 'link': CHANNEL_ID, 'task': subscribe_to_channel,
            'enqueue': 'task.tasks.subscribe_to_channel.delay', 'limit': 'max_channels',
            'metadata': 'common.src.youtube_metadata.get_channel_metadata', 'found': CHANNEL_METADATA,
            'sync': 'task.tasks.download_channel_task.delay',
            'exists': lambda owner: Channel.objects.filter(owner=owner, channel_id=CHANNEL_ID).exists(),
        },
        'playlist': {
            'url': '/api/playlist/', 'link': f'https://www.youtube.com/playlist?list={PLAYLIST_ID}',
            'task': subscribe_to_playlist, 'enqueue': 'task.tasks.subscribe_to_playlist.delay',
            'limit': 'max_playlists', 'metadata': 'common.src.youtube_metadata.get_playlist_metadata',
            'found': PLAYLIST_METADATA, 'sync': 'task.tasks.download_playlist_task.delay',
            'exists': lambda owner: Playlist.objects.filter(owner=owner, playlist_id=PLAYLIST_ID).exists(),
        },
    }

    def setUp(self):
        cache.clear()
        self.owner = Account.objects.create_user('requester', 'requester@test.local', 'Requesterpw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def state(self, request_id, client=None):
        response = (client or self.client).get(f'/api/subscription-requests/{request_id}/')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['state']

    def request(self, provider):
        """Accept a request the way the API does; returns its id and the job the worker would run."""
        with mock.patch(provider['enqueue']) as enqueue:
            response = self.client.post(provider['url'], {'url': provider['link']}, format='json')
        self.assertEqual(response.status_code, 202, response.content)
        return response.json()['request_id'], lambda: provider['task'](*enqueue.call_args.args)

    def work(self, provider, job, found):
        with mock.patch(provider['metadata'], return_value=found), mock.patch(provider['sync']) as sync:
            job()
        return sync

    def test_a_request_is_pending_until_the_worker_creates_the_subscription(self):
        for name, provider in self.PROVIDERS.items():
            with self.subTest(name):
                request_id, job = self.request(provider)
                self.assertEqual(self.state(request_id), PENDING)
                self.assertFalse(provider['exists'](self.owner))

                sync = self.work(provider, job, provider['found'])

                self.assertEqual(self.state(request_id), CREATED)
                self.assertTrue(provider['exists'](self.owner))
                sync.assert_called_once()

    def test_initial_sync_failure_keeps_created_outcome_and_periodic_recovery(self):
        from kombu.exceptions import OperationalError
        from task.tasks import update_subscriptions_task

        with mock.patch('task.tasks.download_playlist_task.delay') as playlists, mock.patch(
            'task.tasks.download_channel_task.delay'
        ) as channels:
            for name, provider in self.PROVIDERS.items():
                with self.subTest(name):
                    request_id, job = self.request(provider)
                    with mock.patch(provider['metadata'], return_value=provider['found']), mock.patch(
                        provider['sync'], side_effect=OperationalError('offline')
                    ), self.assertLogs('task.tasks', level='WARNING'):
                        self.assertIn('deferred', job().lower())
                    self.assertEqual(self.state(request_id), CREATED)
                    self.assertTrue(provider['exists'](self.owner))
            update_subscriptions_task()
            playlists.assert_called_once_with(Playlist.objects.get(owner=self.owner).pk)
            channels.assert_called_once_with(Channel.objects.get(owner=self.owner).pk)

    def test_a_second_request_for_the_same_thing_is_reported_as_already_present(self):
        for name, provider in self.PROVIDERS.items():
            with self.subTest(name):
                _, first_job = self.request(provider)
                self.work(provider, first_job, provider['found'])
                request_id, second_job = self.request(provider)

                sync = self.work(provider, second_job, provider['found'])

                self.assertEqual(self.state(request_id), ALREADY_PRESENT)
                sync.assert_not_called()

    def test_a_limit_reached_while_the_request_waited_is_reported(self):
        for name, provider in self.PROVIDERS.items():
            with self.subTest(name):
                request_id, job = self.request(provider)
                Account.objects.filter(pk=self.owner.pk).update(**{provider['limit']: 0})

                self.work(provider, job, provider['found'])

                self.assertEqual(self.state(request_id), LIMIT_REACHED)
                self.assertFalse(provider['exists'](self.owner))

    def test_metadata_that_cannot_be_fetched_is_reported_as_a_failure(self):
        for name, provider in self.PROVIDERS.items():
            with self.subTest(name):
                request_id, job = self.request(provider)

                with self.assertRaises(ValueError):
                    self.work(provider, job, None)

                self.assertEqual(self.state(request_id), FAILED)
                self.assertFalse(provider['exists'](self.owner))

    def test_a_request_is_readable_by_its_owner_only(self):
        request_id, _ = self.request(self.PROVIDERS['channel'])
        stranger = APIClient()
        stranger.force_authenticate(Account.objects.create_user('other', 'other@test.local', 'Otherpw_2026!'))

        self.assertEqual(self.state(request_id, stranger), UNKNOWN)
        self.assertEqual(self.state('never-issued'), UNKNOWN)
        self.assertIn(APIClient().get(f'/api/subscription-requests/{request_id}/').status_code, (401, 403))

    def test_a_job_queued_without_a_request_id_still_runs(self):
        with mock.patch(self.PROVIDERS['channel']['metadata'], return_value=CHANNEL_METADATA), \
                mock.patch('task.tasks.download_channel_task.delay'):
            message = subscribe_to_channel(self.owner.pk, CHANNEL_ID)

        self.assertIn('Subscribed', message)
