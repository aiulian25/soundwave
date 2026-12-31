"""F6 — per-channel sync depth.

Covers the acceptance contract: download_channel_task caps the YouTube fetch at the
channel's sync_depth (0 = all history), and the new endpoints persist/trigger it with
owner-scoping and an allow-list on the accepted values.

Run: python manage.py test channel --settings=config.settings_test
"""
import tempfile
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from unittest import mock, skipUnless
from urllib.parse import quote
from uuid import uuid4

from django.apps import apps
from django.conf import settings
from django.db import OperationalError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio

from user.models import Account, UserConfig
from channel.models import Channel, REENABLED_SUBSCRIPTION_STATE
from channel.serializers import ChannelSerializer
from download.claims import cancel_unfinished_downloads
from download.models import DownloadQueue
from task.tasks import (
    INVALID_CHANNEL_FAILURE_THRESHOLD, _resolve_download_quality, download_channel_task,
    register_channel_sync_failure, retry_failed_downloads, subscribe_to_channel,
)


def _make_channel(owner, channel_id, name='Test Channel', **extra):
    return Channel.objects.create(owner=owner, channel_id=channel_id, channel_name=name, **extra)


class ChannelSubscriptionTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('listener', 'listener@example.invalid')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.enqueue = self.enterContext(mock.patch('task.tasks.subscribe_to_channel.delay'))
        self.download = self.enterContext(mock.patch('task.tasks.download_channel_task.delay'))
        session = self.enterContext(mock.patch('common.src.youtube_metadata.youtube_session'))
        self.extract = session.return_value.__enter__.return_value.extract_info

    def submit(self, url):
        self.enqueue.reset_mock()
        response = self.client.post('/api/channel/', {'url': url}, format='json')
        self.assertEqual(response.status_code, 202, response.data)
        self.enqueue.assert_called_once()
        return subscribe_to_channel(*self.enqueue.call_args.args, **self.enqueue.call_args.kwargs)

    def test_shared_prefix_handles_reach_distinct_channels(self):
        ids = {'@artist': 'UC' + 'a' * 22, '@artist.live': 'UC' + 'b' * 22}

        def metadata(url, download):
            self.assertFalse(download)
            name = url.removeprefix('https://www.youtube.com/')
            return {'channel_id': ids[name], 'channel': name}

        self.extract.side_effect = metadata
        self.submit('https://www.youtube.com/@artist')
        self.submit('https://music.youtube.com/@artist.live/videos?view=0#top')
        self.assertEqual(dict(Channel.objects.values_list('channel_name', 'channel_id')), ids)
        self.enqueue.assert_called_once_with(self.owner.pk, 'artist.live', mock.ANY)
        self.assertEqual(self.download.call_count, 2)

    def test_resolved_handle_does_not_require_provider_counts(self):
        self.extract.return_value = {
            'channel_id': 'UC' + 'a' * 22, 'channel': 'Artist',
            'playlist_count': None, 'channel_follower_count': None,
        }
        self.submit('https://youtube.com/@artist.live')
        channel = Channel.objects.get(channel_id=self.extract.return_value['channel_id'])
        self.assertEqual((channel.video_count, channel.subscriber_count), (0, 0))
        self.download.assert_called_once_with(channel.pk)

    def test_queued_url_and_encoded_handle_resolve_to_the_same_existing_subscription(self):
        channel_id = 'UC' + 'x' * 22
        original = _make_channel(self.owner, channel_id, name='Original')
        self.extract.return_value = {'channel_id': channel_id, 'channel': 'Changed'}
        handle = '音楽-étoile.live'
        subscribe_to_channel(self.owner.pk, f'https://youtube.com/@{handle}/shorts/')
        self.submit(f'https://m.youtube.com/@{quote(handle)}/videos')
        lookup = mock.call(f'https://www.youtube.com/@{handle}', download=False)
        self.assertEqual(self.extract.call_args_list, [lookup, lookup])
        self.assertEqual(Channel.objects.get().pk, original.pk)
        original.refresh_from_db()
        self.assertEqual(original.channel_name, 'Original')
        self.download.assert_not_called()

    def test_stable_id_and_same_spelling_on_other_routes_stay_distinct(self):
        channel_id = 'UC' + 'A_-01234567' * 2
        base = 'https://www.youtube.com/'
        self.extract.return_value = {'channel_id': channel_id}
        self.submit(channel_id)
        self.extract.assert_called_with(base + 'channel/' + channel_id, download=False)
        for route in ('channel/', '@', 'c/', 'user/'):
            with self.subTest(route=route):
                self.submit(base + route + channel_id + '/videos')
                self.extract.assert_called_with(base + route + channel_id, download=False)
        self.download.assert_called_once()

    def test_invalid_segments_never_resolve_a_prefix(self):
        base = 'https://youtube.com/'
        invalid = [
            base + '@artist+live', base + '@artist%2Flive', base + '@artist%FF',
            base + '@artist%252Elive', base + '@artist/../other', base + '@/videos',
            base + '@artist.live/videos/extra', base + '@artist.live/unknown',
            base + 'channel/UCshort', base + 'channel/UC' + 'x' * 22 + '.extra',
            'https://notyoutube.com/@artist', 'https://example.org/?next=youtube.com/@artist',
        ]
        for url in invalid:
            with self.subTest(url=url):
                response = self.client.post('/api/channel/', {'url': url}, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('url', response.data)
                with self.assertRaises(ValueError):
                    subscribe_to_channel(self.owner.pk, url)
        self.enqueue.assert_not_called()
        self.extract.assert_not_called()
        self.download.assert_not_called()

    def test_malformed_job_arguments_do_not_reach_the_resolver(self):
        with mock.patch('common.src.youtube_metadata.get_channel_metadata', return_value=None) as lookup:
            for reference in ('artist+live', 'artist/videos', 'user/artist/extra', '@artist%2Flive'):
                with self.subTest(reference=reference), self.assertRaises(ValueError):
                    subscribe_to_channel(self.owner.pk, reference)
        lookup.assert_not_called()

    def test_unresolved_handle_never_becomes_a_stored_id(self):
        for info in ({'id': '@artist.live'}, {'channel_id': 'artist'}, {'channel_id': None}):
            with self.subTest(info=info):
                self.extract.return_value = info
                with self.assertRaisesRegex(ValueError, 'Failed to fetch channel metadata'):
                    self.submit('https://youtube.com/@artist.live')
        self.assertFalse(Channel.objects.exists())
        self.download.assert_not_called()

    def test_direct_id_cannot_be_replaced_by_a_different_provider_id(self):
        self.extract.return_value = {'channel_id': 'UC' + 'a' * 22}
        with self.assertRaisesRegex(ValueError, 'Failed to fetch channel metadata'):
            self.submit('UC' + 'b' * 22)
        self.assertFalse(Channel.objects.exists())
        self.download.assert_not_called()


class _CapturingYDL:
    """Stand-in for yt_dlp.YoutubeDL that records the opts it was constructed with."""
    captured_opts = None

    def __init__(self, opts):
        _CapturingYDL.captured_opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def extract_info(self, url, download=False):
        return {'entries': []}


class ChannelSyncDepthTaskTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = Account.objects.create_user('depthuser', 'depth@test.local', 'Depthpw_2026!')

    def _fetch_opts_for_depth(self, sync_depth):
        channel = _make_channel(self.user, f'UC_depth_{sync_depth}', sync_depth=sync_depth)
        _CapturingYDL.captured_opts = None
        from task.tasks import download_channel_task
        with mock.patch('task.tasks.yt_dlp.YoutubeDL', _CapturingYDL):
            download_channel_task(channel.id)
        return _CapturingYDL.captured_opts

    def test_sync_depth_sets_playlistend(self):
        self.assertEqual(self._fetch_opts_for_depth(200).get('playlistend'), 200)

    def test_default_depth_sets_playlistend_50(self):
        self.assertEqual(self._fetch_opts_for_depth(50).get('playlistend'), 50)

    def test_zero_depth_fetches_all_history(self):
        self.assertNotIn('playlistend', self._fetch_opts_for_depth(0))


class ChannelSyncDepthApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_ch', 'alice_ch@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob_ch', 'bob_ch@test.local', 'Bobpw_2026!')

    def setUp(self):
        self.alice_channel = _make_channel(self.alice, 'UC_alice_ch')
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def _detail_url(self, channel_id='UC_alice_ch'):
        return f'/api/channel/{channel_id}/'

    def _sync_url(self, channel_id='UC_alice_ch'):
        return f'/api/channel/{channel_id}/sync/'

    def test_patch_updates_sync_depth(self):
        resp = self.client.patch(self._detail_url(), {'sync_depth': 100}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.alice_channel.refresh_from_db()
        self.assertEqual(self.alice_channel.sync_depth, 100)

    def test_patch_rejects_disallowed_depth(self):
        resp = self.client.patch(self._detail_url(), {'sync_depth': 999}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.alice_channel.refresh_from_db()
        self.assertEqual(self.alice_channel.sync_depth, 50)

    def test_patch_cross_owner_is_404(self):
        self.client.force_authenticate(user=self.bob)
        resp = self.client.patch(self._detail_url(), {'sync_depth': 100}, format='json')
        self.assertEqual(resp.status_code, 404)
        self.alice_channel.refresh_from_db()
        self.assertEqual(self.alice_channel.sync_depth, 50)

    def test_sync_endpoint_triggers_task(self):
        with mock.patch('task.tasks.download_channel_task.delay') as fake_delay:
            fake_delay.return_value = mock.Mock(id='task-123')
            resp = self.client.post(self._sync_url())
        self.assertEqual(resp.status_code, 202)
        fake_delay.assert_called_once_with(self.alice_channel.id)

    def test_sync_endpoint_conflicts_when_already_syncing(self):
        Channel.objects.filter(id=self.alice_channel.id).update(sync_status='syncing')
        with mock.patch('task.tasks.download_channel_task.delay') as fake_delay:
            resp = self.client.post(self._sync_url())
        self.assertEqual(resp.status_code, 409)
        fake_delay.assert_not_called()

    def test_sync_endpoint_cross_owner_is_404(self):
        self.client.force_authenticate(user=self.bob)
        with mock.patch('task.tasks.download_channel_task.delay') as fake_delay:
            resp = self.client.post(self._sync_url())
        self.assertEqual(resp.status_code, 404)
        fake_delay.assert_not_called()


class ChannelUnsubscribeKeepsMediaTests(TestCase):
    """SW-002: unsubscribing ends the subscription, not the archive."""

    def setUp(self):
        self.alice = Account.objects.create_user('alice_unsub', 'alice_unsub@test.local', 'Alicepw_2026!')
        self.channel = _make_channel(self.alice, 'UC_unsub')
        self.audio = Audio.objects.create(
            owner=self.alice,
            youtube_id='UNSUB_YT_001',
            title='Archived Track',
            channel_id='UC_unsub',
            channel_name='Channel',
            duration=60,
            file_path='Channel/archived.m4a',
            file_size=1,
            published_date=timezone.now(),
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def test_unsubscribe_stops_sync_and_preserves_audio(self):
        with mock.patch('pathlib.Path.unlink') as unlink, self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete('/api/channel/UC_unsub/')
        self.assertEqual(response.status_code, 200)
        unlink.assert_not_called()
        self.assertTrue(Audio.objects.filter(pk=self.audio.pk, file_path='Channel/archived.m4a').exists())
        self.assertEqual(self.client.get('/api/channel/').json()['data'], [])
        self.assertEqual(self.client.post('/api/channel/UC_unsub/sync/').status_code, 404)

    def test_other_owner_cannot_unsubscribe(self):
        bob = Account.objects.create_user('bob_unsub', 'bob_unsub@test.local', 'Bobpw_2026!')
        client = APIClient()
        client.force_authenticate(user=bob)
        self.assertEqual(client.delete('/api/channel/UC_unsub/').status_code, 404)
        self.assertTrue(Channel.objects.filter(pk=self.channel.pk).exists())


class ChannelPaginationTests(TestCase):
    """SW-010: at 50 subscriptions the old endpoint ignored `page` and the client looped forever."""

    def setUp(self):
        self.alice = Account.objects.create_user('alice_page', 'alice_page@test.local', 'Alicepw_2026!')
        self.bob = Account.objects.create_user('bob_page', 'bob_page@test.local', 'Bobpw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)
        _make_channel(self.bob, 'UC_bob_only', name='A Channel')

    def _subscribe(self, total):
        # The same name throughout: the order must still be total.
        for index in range(total):
            _make_channel(self.alice, f'UC_{index}', name='Same Name')

    def _traverse(self):
        """Walk `next` the way a client does, with a bound so a broken server fails, not hangs."""
        seen = []
        page = 1
        requests = 0
        while page is not None:
            requests += 1
            self.assertLess(requests, 10, 'pagination did not terminate')
            body = self.client.get('/api/channel/', {'page': page}).json()
            seen += [row['channel_id'] for row in body['data']]
            page = body['next']
        return seen, requests, body

    def test_boundaries_return_each_channel_exactly_once(self):
        for total, expected_requests in ((49, 1), (50, 1), (51, 2), (100, 2), (101, 3)):
            with self.subTest(total):
                Channel.objects.filter(owner=self.alice).delete()
                self._subscribe(total)
                seen, requests, body = self._traverse()
                self.assertEqual(sorted(seen), sorted(f'UC_{index}' for index in range(total)))
                self.assertEqual(requests, expected_requests)
                self.assertEqual(body['count'], total)

    def test_order_is_total_so_ties_cannot_repeat_between_pages(self):
        # Databases may order ties differently per query, so this checks the SQL itself.
        self._subscribe(2)
        with CaptureQueriesContext(connection) as queries:
            self.client.get('/api/channel/')
        ordered = [query['sql'] for query in queries if 'ORDER BY' in query['sql'] and 'channel_channel' in query['sql']]
        self.assertRegex(ordered[-1], r'ORDER BY .*"channel_name".*"id"')

    def test_no_subscriptions(self):
        body = self.client.get('/api/channel/').json()
        self.assertEqual((body['data'], body['count'], body['next']), ([], 0, None))

    def test_other_owners_channels_are_excluded(self):
        self._subscribe(1)
        seen, _, body = self._traverse()
        self.assertEqual(seen, ['UC_0'])
        self.assertEqual(body['count'], 1)

    def test_a_page_past_the_end_is_empty_and_final(self):
        self._subscribe(3)
        body = self.client.get('/api/channel/', {'page': 99}).json()
        self.assertEqual((body['data'], body['next']), ([], None))

    def test_malformed_pages_are_refused(self):
        for bad_page in ('abc', '0', '-1', '1.5', ''):
            with self.subTest(bad_page):
                self.assertEqual(self.client.get('/api/channel/', {'page': bad_page}).status_code, 400)


class ChannelQueueSourceTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('sources', 'sources@example.invalid')
        UserConfig.objects.create(user=self.owner, audio_quality='high')
        self.a = _make_channel(self.owner, 'UC_A', name='Music', download_quality='low')
        self.b = _make_channel(self.owner, 'UC_B', name='Music', download_quality='ultra')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.delay = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))
        self.provider = self.enterContext(mock.patch('task.tasks.youtube_session')).return_value.__enter__.return_value

    def sync(self, channel, *videos):
        self.provider.extract_info.return_value = {'entries': [{'id': video, 'title': video} for video in videos]}
        with self.captureOnCommitCallbacks(execute=True):
            download_channel_task(channel.pk)

    def restore(self, *videos):
        payload = {
            'app': 'soundwave', 'schema_version': 1,
            'audio': [{'youtube_id': video, 'channel_id': 'UC_A', 'channel_name': 'Music'} for video in videos],
        }
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post('/api/appsettings/restore/', payload, format='json')
        self.assertEqual(response.status_code, 200, response.content)

    def test_unsubscribe_only_cancels_the_issuing_subscription(self):
        self.sync(self.a, 'A', 'done', 'inflight')
        self.sync(self.b, 'B')
        rows = DownloadQueue.objects.filter(owner=self.owner)
        rows.filter(youtube_id='done').update(status='completed')
        rows.filter(youtube_id='inflight').update(status='downloading')
        rows.create(owner=self.owner, url='https://www.youtube.com/watch?v=manual', channel_name='Music')
        self.restore('restored')
        stranger = Account.objects.create_user('other', 'other@example.invalid')
        self.sync(_make_channel(stranger, 'UC_A', name='Music'), 'A')

        self.assertEqual(self.client.delete('/api/channel/UC_A/').status_code, 200)
        self.assertCountEqual(rows.values_list('youtube_id', 'status'), [
            ('', 'pending'), ('B', 'pending'), ('done', 'completed'), ('restored', 'pending'),
        ])
        self.assertTrue(DownloadQueue.objects.filter(owner=stranger, youtube_id='A', status='pending').exists())

    def test_counts_and_quality_follow_the_source_across_a_rename(self):
        self.sync(self.a, 'A', 'failed')
        self.sync(self.b, 'B')
        self.restore('restored')
        DownloadQueue.objects.filter(youtube_id='failed').update(status='failed')
        DownloadQueue.objects.filter(youtube_id='A').update(status='downloading')
        for label in ('Music', 'Renamed'):
            self.a.channel_name = label
            self.a.save(update_fields=['channel_name'])
            with self.subTest(label=label, check='counts'):
                counts = self.client.get('/api/channel/').json()['data']
                self.assertEqual({c['channel_id']: (c['pending'], c['failed']) for c in counts},
                                 {'UC_A': (1, 1), 'UC_B': (1, 0)})
            with self.subTest(label=label, check='quality'):
                quality = {row.youtube_id: _resolve_download_quality(row) for row in DownloadQueue.objects.all()}
                self.assertEqual(quality, {'A': 'low', 'failed': 'low', 'B': 'ultra', 'restored': 'high'})

        self.assertEqual(self.client.delete('/api/channel/UC_A/').status_code, 200)
        self.assertCountEqual(DownloadQueue.objects.values_list('youtube_id', flat=True), ['B', 'restored'])

    def test_sync_does_not_take_over_an_existing_job_or_a_restore_restart(self):
        self.sync(self.a, 'failed', 'completed')
        for status in ('failed', 'completed'):
            DownloadQueue.objects.filter(youtube_id=status).update(status=status)
        self.restore('failed', 'completed')
        manual = DownloadQueue.objects.create(
            owner=self.owner, url='https://www.youtube.com/watch?v=manual', channel_name='Music',
        )
        self.sync(self.a, 'manual')
        self.assertEqual(self.client.delete('/api/channel/UC_A/').status_code, 200)
        self.assertTrue(DownloadQueue.objects.filter(pk=manual.pk, auto_start=False).exists())
        self.assertCountEqual(DownloadQueue.objects.filter(auto_start=True, status='pending').values_list(
            'youtube_id', flat=True,
        ), ['failed', 'completed'])

    def test_unsubscribe_during_lookup_cannot_publish_stale_work(self):
        def unsubscribe(*args, **kwargs):
            self.client.delete('/api/channel/UC_A/')
            _make_channel(self.owner, 'UC_A', name='New subscription')
            return {'entries': [{'id': 'stale'}]}

        self.provider.extract_info.side_effect = unsubscribe
        self.sync(self.a)
        self.assertEqual(Channel.objects.get(owner=self.owner, channel_id='UC_A').channel_name, 'New subscription')
        self.delay.assert_not_called()
        self.assertFalse(DownloadQueue.objects.exists())

    def test_rename_during_a_capped_fetch_keeps_the_source_and_the_last_full_count(self):
        def edit(*args, **kwargs):
            Channel.objects.filter(pk=self.a.pk).update(channel_name='Renamed', sync_depth=0)
            return {'entries': [{'id': 'first'}]}

        Channel.objects.filter(pk=self.a.pk).update(video_count=450)
        self.provider.extract_info.side_effect = edit
        self.sync(self.a)
        self.a.refresh_from_db()
        self.assertEqual(self.a.video_count, 450)
        self.assertEqual(self.a.sync_status, 'stale')
        self.assertIsNone(ChannelSerializer(self.a).data['window_total'])
        row = DownloadQueue.objects.get()
        self.assertEqual((row.source_channel_id, row.channel_name), ('UC_A', 'Renamed'))
        self.delay.assert_called_once_with(row.pk)

    def test_retry_batch_cannot_recreate_a_cancelled_channel_job(self):
        self.sync(self.b, 'B')
        self.sync(self.a, 'A')
        DownloadQueue.objects.update(status='failed')
        self.delay.reset_mock()
        # Both failures have been read when B is dispatched. Cancel A before its turn.
        self.delay.side_effect = lambda pk: self.client.delete('/api/channel/UC_A/')
        retry_failed_downloads()
        self.assertEqual(list(DownloadQueue.objects.values_list('youtube_id', 'status')), [('B', 'pending')])
        self.delay.assert_called_once_with(DownloadQueue.objects.get().pk)


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locks')
class ChannelCancellationTests(TransactionTestCase):
    def test_unsubscribe_locks_the_subscription_and_rolls_back_cancellation(self):
        owner = Account.objects.create_user('cancel', 'cancel@example.invalid')
        channel = _make_channel(owner, 'UC_cancel')
        job = DownloadQueue.objects.create(
            owner=owner, source_channel_id=channel.channel_id, url='https://www.youtube.com/watch?v=job',
        )
        client = APIClient()
        client.force_authenticate(owner)

        def competing_sync():
            try:
                with transaction.atomic():
                    Channel.objects.select_for_update(nowait=True).get(pk=channel.pk)
            finally:
                connection.close()

        def interrupt(*args, **kwargs):
            with ThreadPoolExecutor(1) as pool, self.assertRaises(OperationalError):
                pool.submit(competing_sync).result(timeout=5)
            self.assertEqual(cancel_unfinished_downloads(*args, **kwargs), 1)
            raise RuntimeError('interrupted unsubscribe')

        with mock.patch('channel.views.cancel_unfinished_downloads', side_effect=interrupt), \
                self.assertLogs('django.request', level='ERROR'), \
                self.assertRaisesRegex(RuntimeError, 'interrupted unsubscribe'):
            client.delete('/api/channel/UC_cancel/')
        self.assertTrue(Channel.objects.filter(pk=channel.pk).exists())
        self.assertTrue(DownloadQueue.objects.filter(pk=job.pk, status='pending').exists())


class ChannelCountTests(TestCase):
    """Channel totals and playable tracks in the selected sync window."""

    def setUp(self):
        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media_root.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.owner = Account.objects.create_user('count_u', 'count_u@test.local', 'Countpw_2026!')
        self.stranger = Account.objects.create_user('count_s', 'count_s@test.local', 'Countpw_2026!')
        self.channel = _make_channel(self.owner, 'UC_counted', name='Counted', sync_depth=0, video_count=9)

    def _track(self, owner, youtube_id, channel_id='UC_counted', on_disk=True):
        file_path = f'{owner.pk}-{youtube_id}.m4a'
        if on_disk:
            (Path(settings.MEDIA_ROOT) / file_path).write_bytes(b'audio')
        return Audio.objects.create(
            owner=owner, youtube_id=youtube_id, title=youtube_id, channel_id=channel_id,
            channel_name='Any', duration=1, file_path=file_path, file_size=5,
            published_date=timezone.now(),
        )

    def _sync(self, entries=None, **listing):
        if entries is None:
            entries = [{'id': 'LISTED_1', 'title': 'One'}, {'id': 'LISTED_2', 'title': 'Two'}]
        with mock.patch('task.tasks.youtube_session') as session, mock.patch('task.tasks.download_audio_task.delay'):
            session.return_value.__enter__.return_value.extract_info.return_value = {'entries': entries, **listing}
            download_channel_task(self.channel.id)
        self.channel.refresh_from_db()

    def test_downloaded_count_is_this_owners_files_from_this_channel(self):
        self._track(self.owner, 'LISTED_1')
        self._track(self.owner, 'ELSEWHERE', channel_id='UC_other')
        self._track(self.owner, 'NO_FILE', on_disk=False)
        self._track(self.stranger, 'LISTED_2')

        self._sync()

        self.assertEqual(self.channel.downloaded_count, 1)

    def test_track_from_another_channel_still_is_not_queued_again(self):
        self._track(self.owner, 'LISTED_1', channel_id='UC_other')

        self._sync()

        self.assertFalse(DownloadQueue.objects.filter(owner=self.owner, youtube_id='LISTED_1').exists())
        self.assertTrue(DownloadQueue.objects.filter(owner=self.owner, youtube_id='LISTED_2').exists())

    def test_full_scan_updates_the_remote_total_but_a_capped_scan_does_not(self):
        self._sync()
        self.assertEqual(self.channel.video_count, 2)

        self.channel.sync_depth = 25
        self.channel.video_count = 9
        self.channel.save()
        self._sync()
        self.assertEqual(self.channel.video_count, 9)

    def assert_window(self, available, total, percent):
        data = ChannelSerializer(self.channel).data
        self.assertEqual(data['progress_percent'], percent)
        self.assertEqual((data['window_available'], data['window_total']), (available, total))
        self.assertNotIn('refresh_token', data)

    def test_capped_window_rolls_forward_without_losing_older_files(self):
        self.channel.video_count = 100
        self.channel.sync_depth = 25
        self.channel.save()
        older = [{'id': f'old{i}'} for i in range(25)]
        latest = [{'id': f'new{i}'} for i in range(25)]
        for entry in older:
            self._track(self.owner, entry['id'])
        self._sync(older, playlist_count=100)
        self.assertEqual(ChannelSerializer(self.channel).data['progress_percent'], 100)
        self._sync(latest, playlist_count=100)
        self.assert_window(0, 25, 0)
        self.assertEqual(self.channel.sync_status, 'success')
        self.assertEqual(self.channel.video_count, 100)
        self.assertEqual(DownloadQueue.objects.filter(status='pending').count(), 25)
        self._track(self.owner, 'new0')
        self._sync(latest, playlist_count=100)
        self.assert_window(1, 25, 4)
        client = APIClient()
        client.force_authenticate(self.owner)
        data = client.get('/api/channel/').json()['data'][0]
        self.assertEqual((data['local_available'], data['downloaded_count'], data['progress_percent']), (26, 26, 4))
        self.assertEqual(Audio.objects.filter(owner=self.owner).count(), 26)

    def test_limit_applies_before_deduplication_and_stops_lazy_iteration(self):
        self.channel.sync_depth = 25
        self.channel.save()
        self._track(self.owner, 'kept')

        def entries():
            yield {'id': 'kept'}
            yield {'id': 'kept'}
            for index in range(23):
                yield {'id': f'new{index}'}
            self.fail('Read beyond the selected depth')

        self._sync(entries(), playlist_count=100)
        self.assert_window(1, 24, 4)
        self.assertEqual(DownloadQueue.objects.count(), 23)

    def test_depth_change_waits_for_a_complete_window_at_the_new_depth(self):
        self._track(self.owner, 'LISTED_1')
        self._sync()
        self.assert_window(1, 2, 50)
        client = APIClient()
        client.force_authenticate(self.owner)
        url = '/api/channel/UC_counted/'
        response = client.patch(url, {'sync_depth': 25}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['progress_percent'], 0)
        self.assertIsNone(response.data['window_total'])
        self._sync([{'id': 'LISTED_1'}], playlist_count=100)
        self.assert_window(None, None, 0)
        self._sync([{'id': 'LISTED_1'}, {'id': 'LISTED_2'}, {'id': 'third'}], playlist_count=3)
        self.assert_window(1, 3, 33)
        self.assertEqual(client.get(url, {'page': 1}).json()['window_available'], 1)

    def test_only_playable_files_from_this_owner_and_channel_count_once(self):
        self._track(self.owner, 'kept')
        self._track(self.owner, 'older')
        self._track(self.owner, 'missing', on_disk=False)
        self._track(self.owner, 'wrong_source', channel_id='UC_other')
        self._track(self.stranger, 'other_owner')
        self._sync([
            {'id': 'kept', 'title': '[Private video]'}, {'id': 'kept'},
            {'id': 'gone', 'availability': 'private'}, {'id': 'deleted', 'title': '[Deleted video]'},
            {'id': 'missing'}, {'id': 'wrong_source'}, {'id': 'other_owner'},
        ], playlist_count=7)
        self.assert_window(1, 6, 16)
        self.assertEqual((self.channel.downloaded_count, self.channel.video_count), (2, 6))
        self.assertEqual(list(DownloadQueue.objects.values_list('youtube_id', flat=True)), ['other_owner'])

    def test_valid_and_stale_listings_break_a_run_of_invalid_reports(self):
        for incomplete in (False, True):
            with self.subTest(incomplete=incomplete):
                Channel.objects.filter(pk=self.channel.pk).update(
                    consecutive_sync_failures=4, consecutive_invalid_failures=2,
                )
                self._sync([{'id': 'LISTED_1'}], playlist_count=2 if incomplete else 1)
                self.assertEqual(self.channel.sync_status, 'stale' if incomplete else 'success')
                self.assertEqual(self.channel.consecutive_sync_failures, 0)
                self.assertEqual(self.channel.consecutive_invalid_failures, 0)
                self.assertNotIn('consecutive_invalid_failures', ChannelSerializer(self.channel).data)

    def test_incomplete_or_failed_fetch_keeps_the_last_verified_window(self):
        self._track(self.owner, 'LISTED_1')
        self._sync()
        for extra in ([], [None], [{}]):
            with self.subTest(extra=extra):
                self._sync([{'id': 'LISTED_1'}, *extra], playlist_count=None if extra else 2)
                self.assertEqual(self.channel.sync_status, 'stale')
                self.assert_window(1, 2, 50)
        self._sync(iter(()))
        self.assertEqual(self.channel.sync_status, 'failed')
        self.assert_window(1, 2, 50)

    def test_an_older_fetch_cannot_overwrite_a_newer_complete_window(self):
        self._track(self.owner, 'LISTED_1')

        def finish_newer_sync(*args, **kwargs):
            self._sync()
            return {'entries': [{'id': 'LISTED_1'}]}

        with mock.patch('task.tasks.youtube_session') as session:
            session.return_value.__enter__.return_value.extract_info.side_effect = finish_newer_sync
            download_channel_task(self.channel.id)
        self.channel.refresh_from_db()
        self.assert_window(1, 2, 50)
        self.assertEqual(self.channel.video_count, 2)

    def test_outstanding_work_is_this_owners_rows_for_this_channel(self):
        rows = [
            (self.owner, 'UC_counted', 'P', 'pending'),
            (self.owner, 'UC_counted', 'F', 'failed'),
            (self.owner, 'UC_other', 'O', 'failed'),
            (self.stranger, 'UC_counted', 'S', 'failed'),
            (self.owner, None, 'unknown', 'pending'),
        ]
        for owner, source, youtube_id, status in rows:
            DownloadQueue.objects.create(
                owner=owner, channel_name='Counted', source_channel_id=source, youtube_id=youtube_id, status=status,
                url=f'https://www.youtube.com/watch?v={youtube_id}',
            )

        data = ChannelSerializer(self.channel).data

        self.assertEqual((data['pending'], data['failed']), (1, 1))
        self.assertEqual(data['remote_total'], self.channel.video_count)

    def test_backfill_scopes_counts_without_touching_tracks(self):
        self.channel.downloaded_count = 50
        self.channel.save()
        self._track(self.owner, 'LISTED_1')
        self._track(self.owner, 'ELSEWHERE', channel_id='UC_other')
        tracks_before = Audio.objects.count()

        import_module('channel.migrations.0004_scope_downloaded_counts').scope_downloaded_counts_to_channel(apps, None)

        self.channel.refresh_from_db()
        self.assertEqual(self.channel.downloaded_count, 1)
        self.assertEqual(Audio.objects.count(), tracks_before)


class AutoDisabledChannelTests(TestCase):
    """FIX-019: a subscription the sync switched off stays in view, and its owner can resume or remove it."""

    CHANNEL_ID = 'UC_gone_away'
    INVALID_CHANNEL_ERROR = 'ERROR: [youtube:tab] This channel does not exist'

    def setUp(self):
        self.owner = Account.objects.create_user('one_slot', 'one_slot@test.local', 'Oneslotpw_2026!')
        Account.objects.filter(pk=self.owner.pk).update(max_channels=1)
        self.owner.refresh_from_db()
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.sync = self.enterContext(mock.patch('task.tasks.download_channel_task.delay'))
        self.channel = _make_channel(self.owner, self.CHANNEL_ID)
        self.fail_until_disabled()

    def fail_until_disabled(self):
        for _ in range(INVALID_CHANNEL_FAILURE_THRESHOLD):
            Channel.objects.filter(pk=self.channel.pk).update(refresh_token=uuid4())
            self.channel.refresh_from_db()
            register_channel_sync_failure(self.channel, self.INVALID_CHANNEL_ERROR)
        self.channel.refresh_from_db()

    def listed(self):
        return {row['channel_id']: row for row in self.client.get('/api/channel/').json()['data']}

    def resume(self, channel_id=CHANNEL_ID):
        return self.client.post(f'/api/channel/{channel_id}/resume/')

    def test_the_disabled_subscription_stays_listed_with_its_reason_and_is_not_restarted(self):
        row = self.listed()[self.CHANNEL_ID]

        self.assertTrue(row['auto_disabled'])
        self.assertFalse(row['subscribed'])
        self.assertIn('Auto-disabled', row['auto_disabled_reason'])
        self.assertFalse(Channel.objects.filter(subscribed=True, auto_download=True).exists())
        self.sync.assert_not_called()

    def test_an_ordinary_unsubscribed_row_is_still_left_out(self):
        _make_channel(self.owner, 'UC_plain_off', subscribed=False)

        self.assertEqual(set(self.listed()), {self.CHANNEL_ID})

    def test_resuming_restores_the_subscription_and_schedules_one_sync(self):
        response = self.resume()

        self.assertEqual(response.status_code, 202, response.content)
        self.channel.refresh_from_db()
        restored = {name: getattr(self.channel, name) for name in REENABLED_SUBSCRIPTION_STATE}
        self.assertEqual(restored, REENABLED_SUBSCRIPTION_STATE)
        self.sync.assert_called_once_with(self.channel.id)

    def test_resume_commits_even_if_notification_must_wait_for_periodic_sync(self):
        from task.tasks import update_subscriptions_task

        self.sync.side_effect = OSError('offline')
        with self.assertLogs('task.tasks', level='WARNING'):
            response = self.resume()
        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.json()['sync_deferred'])
        self.assertIsNone(response.json()['task_id'])
        self.assertTrue(self.listed()[self.CHANNEL_ID]['subscribed'])
        self.sync.reset_mock()
        self.sync.side_effect = None
        update_subscriptions_task()
        self.sync.assert_called_once_with(self.channel.pk)

    def test_a_second_resume_schedules_nothing_more(self):
        self.resume()

        self.assertEqual(self.resume().status_code, 409)
        self.sync.assert_called_once()

    def test_only_a_disabled_subscription_of_the_caller_can_be_resumed(self):
        stranger = Account.objects.create_user('stranger', 'stranger@test.local', 'Strangerpw_2026!')
        _make_channel(stranger, 'UC_not_mine', auto_disabled=True, subscribed=False)
        Channel.objects.filter(pk=self.channel.pk).update(**REENABLED_SUBSCRIPTION_STATE)

        self.assertEqual(self.resume('UC_not_mine').status_code, 404)
        self.assertEqual(self.resume().status_code, 409)
        self.sync.assert_not_called()

    @mock.patch('task.tasks.INVALID_CHANNEL_FAILURE_THRESHOLD', 3)
    def test_only_uninterrupted_current_invalid_reports_can_pause(self):
        self.resume()
        def fail(message):
            Channel.objects.filter(pk=self.channel.pk).update(refresh_token=uuid4())
            self.channel.refresh_from_db()
            register_channel_sync_failure(self.channel, message)
            self.channel.refresh_from_db()

        invalid = self.INVALID_CHANNEL_ERROR
        for message in ('temporary', 'timeout', invalid):
            fail(message)
        self.assertFalse(self.channel.auto_disabled)
        self.assertEqual(self.channel.consecutive_sync_failures, 3)
        self.assertEqual(self.channel.consecutive_invalid_failures, 1)
        fail('temporary')
        self.assertEqual(self.channel.consecutive_invalid_failures, 0)
        fail(invalid)
        fail(invalid)
        stale = Channel.objects.get(pk=self.channel.pk)
        stale.refresh_token = uuid4()
        for message in ('timeout', invalid):
            register_channel_sync_failure(stale, message)
        self.channel.refresh_from_db()
        self.assertFalse(self.channel.auto_disabled)
        self.assertEqual(self.channel.consecutive_invalid_failures, 2)
        fail(invalid)
        self.assertTrue(self.channel.auto_disabled)
        self.assertEqual(self.channel.consecutive_sync_failures, 7)
        self.assertEqual(self.channel.consecutive_invalid_failures, 3)
        self.assertEqual(self.resume().status_code, 202)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.consecutive_invalid_failures, 0)

    def test_a_resumed_subscription_that_keeps_failing_is_disabled_again_after_a_full_count(self):
        self.resume()
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.consecutive_sync_failures, 0)

        self.fail_until_disabled()

        self.assertTrue(self.channel.auto_disabled)
        self.assertEqual(self.channel.consecutive_sync_failures, INVALID_CHANNEL_FAILURE_THRESHOLD)

    def test_removing_it_frees_the_slot_and_keeps_its_tracks(self):
        Audio.objects.create(
            owner=self.owner, youtube_id='kept_track1', title='kept', channel_id=self.CHANNEL_ID, channel_name='x',
            duration=1, file_path='kept.m4a', file_size=1, published_date=timezone.now(),
        )
        self.assertFalse(self.owner.can_add_channel)

        self.assertEqual(self.client.delete(f'/api/channel/{self.CHANNEL_ID}/').status_code, 200)

        self.assertTrue(self.owner.can_add_channel)
        self.assertTrue(Audio.objects.filter(youtube_id='kept_track1').exists())
