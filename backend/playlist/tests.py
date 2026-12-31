"""F13 — playlist ZIP export endpoint.

Verifies the acceptance contract: N downloaded items -> ZIP with N files; an empty
playlist returns a friendly 400 (not a 500); owner-scoping; and unique arcnames.
export_track_to_file is mocked to write a dummy file so tests don't need ffmpeg.

Run: python manage.py test playlist --settings=config.settings_test
"""
import tempfile
import zipfile
from io import BytesIO, StringIO
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from user.models import Account
from audio.export import ExportedTrack
from audio.models import Audio
from playlist.models import Playlist, PlaylistItem


def _make_audio(owner, youtube_id, title, file_path='Channel/track.m4a'):
    return Audio.objects.create(
        owner=owner, youtube_id=youtube_id, title=title, channel_id='UC_test',
        channel_name='Channel', duration=10, file_path=file_path, file_size=1000,
        published_date=timezone.now(),
    )


def _fake_export(audio, target_format, quality, output_dir, *,
                 embed_lyrics=True, embed_artwork=True, artwork_url='', filename=None):
    written = Path(output_dir) / filename
    written.write_bytes(b'FAKE_AUDIO_' + (audio.youtube_id or '').encode())
    return ExportedTrack(written)


class PlaylistExportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_pl', 'alice_pl@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob_pl', 'bob_pl@test.local', 'Bobpw_2026!')

    def setUp(self):
        self.media = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.media))
        (self.media / 'Channel').mkdir()
        (self.media / 'Channel/track.m4a').write_bytes(b'audio')
        cache.clear()  # isolate the per-user export lock between tests
        self.playlist = Playlist.objects.create(owner=self.alice, playlist_id='PL_alice', title='My Mix')
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def _add(self, audio, position):
        PlaylistItem.objects.create(playlist=self.playlist, audio=audio, position=position)

    def _url(self, playlist_id='PL_alice'):
        return f'/api/playlist/{playlist_id}/export/'

    def _zip_names(self, response):
        data = b''.join(response.streaming_content)
        with zipfile.ZipFile(BytesIO(data)) as archive:
            return sorted(archive.namelist())

    def test_empty_playlist_returns_400_not_500(self):
        resp = self.client.post(self._url(), {'format': 'mp3'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('error', resp.json())

    def test_items_without_downloaded_file_are_treated_as_empty(self):
        self._add(_make_audio(self.alice, 'YT_nofile', 'No File', file_path=''), 0)
        resp = self.client.post(self._url(), {'format': 'mp3'}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_export_yields_zip_with_one_file_per_track(self):
        self._add(_make_audio(self.alice, 'YT_a', 'Track A'), 0)
        self._add(_make_audio(self.alice, 'YT_b', 'Track B'), 1)
        with mock.patch('audio.export.export_track_to_file', side_effect=_fake_export):
            resp = self.client.post(self._url(), {'format': 'mp3'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/zip')
        self.assertEqual(self._zip_names(resp), ['Track A.mp3', 'Track B.mp3'])

    def test_stale_path_is_unavailable_in_pages_inline_items_and_zip(self):
        self._add(_make_audio(self.alice, 'YT_here', 'Here'), 0)
        self._add(_make_audio(self.alice, 'YT_gone', 'Gone', file_path='gone.m4a'), 1)
        PlaylistItem.objects.filter(playlist=self.playlist).update(file_available=True)
        base = '/api/playlist/PL_alice/'
        for rows in (self.client.get(base + 'items/').json()['data'],
                     self.client.get(base + '?include_items=true').json()['items']):
            self.assertEqual([row['file_available'] for row in rows], [True, False])
        with mock.patch('audio.export.export_track_to_file', side_effect=_fake_export):
            response = self.client.post(self._url(), {'format': 'mp3'}, format='json')
        self.assertEqual(self._zip_names(response), ['Here.mp3'])

    def test_duplicate_titles_get_unique_arcnames(self):
        self._add(_make_audio(self.alice, 'YT_a', 'Same'), 0)
        self._add(_make_audio(self.alice, 'YT_b', 'Same'), 1)
        with mock.patch('audio.export.export_track_to_file', side_effect=_fake_export):
            resp = self.client.post(self._url(), {'format': 'mp3'}, format='json')
        self.assertEqual(self._zip_names(resp), ['Same (2).mp3', 'Same.mp3'])

    def test_invalid_format_returns_400(self):
        self._add(_make_audio(self.alice, 'YT_a', 'Track A'), 0)
        resp = self.client.post(self._url(), {'format': 'wav'}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_cross_owner_is_404(self):
        self._add(_make_audio(self.alice, 'YT_a', 'Track A'), 0)
        self.client.force_authenticate(user=self.bob)
        with mock.patch('audio.export.export_track_to_file', side_effect=_fake_export):
            resp = self.client.post(self._url(), {'format': 'mp3'}, format='json')
        self.assertEqual(resp.status_code, 404)

    def test_over_cap_returns_400(self):
        self._add(_make_audio(self.alice, 'YT_a', 'Track A'), 0)
        self._add(_make_audio(self.alice, 'YT_b', 'Track B'), 1)
        with mock.patch('playlist.views.MAX_EXPORT_TRACKS', 1):
            resp = self.client.post(self._url(), {'format': 'mp3'}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_export_already_in_progress_returns_429(self):
        self._add(_make_audio(self.alice, 'YT_a', 'Track A'), 0)
        cache.add(f'playlist_export_lock:{self.alice.id}', True, 900)
        with mock.patch('audio.export.export_track_to_file', side_effect=_fake_export):
            resp = self.client.post(self._url(), {'format': 'mp3'}, format='json')
        self.assertEqual(resp.status_code, 429)


class LegacyMembershipTests(TestCase):
    """An old invalid link is visible to diagnostics, never to listeners."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.root))
        self.owner = Account.objects.create_user('listener', 'listener@example.test')
        self.other = Account.objects.create_user('other', 'other@example.test')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.playlist = Playlist.objects.create(
            owner=self.owner, playlist_id='mix', playlist_type='custom', item_count=2, downloaded_count=2,
        )
        self.own = _make_audio(self.owner, 'owned', 'Mine', 'one.m4a')
        self.foreign = _make_audio(self.other, 'foreign', 'Other title', 'two.m4a')
        for track in (self.own, self.foreign):
            (self.root / track.file_path).write_bytes(track.title.encode())
        self.valid, self.invalid = PlaylistItem.objects.bulk_create([
            PlaylistItem(playlist=self.playlist, audio=self.own, position=2, file_available=True),
            PlaylistItem(playlist=self.playlist, audio=self.foreign, position=9, file_available=True),
        ])

    def test_membership_pages_detail_and_counts_agree_before_recount(self):
        for prefix in ('/api/playlist/', '/api/v1/playlist/'):
            with self.subTest(prefix=prefix):
                page = self.client.get(prefix + 'mix/items/').json()
                detail = self.client.get(prefix + 'mix/', {'include_items': 'true'}).json()
                listed = self.client.get(prefix).json()['data'][0]
                self.assertEqual(page['count'], 1)
                for tracks in (page['data'], detail['items']):
                    self.assertEqual([row['audio']['youtube_id'] for row in tracks], ['owned'])
                for record in (detail, listed):
                    self.assertEqual(record['item_count'], 1)
                    self.assertEqual(record['local_available'], 1)
                    self.assertEqual(record['downloaded_count'], 1)
                    self.assertEqual(record['progress_percent'], 100)
                containing = self.client.get(prefix + 'containing/owned/').json()['data']
                self.assertEqual(containing[0]['item_count'], 1)

    def test_diagnostic_precedes_recount_and_never_changes_memberships_or_audio(self):
        before = list(PlaylistItem.objects.values())
        for apply in (False, True):
            output = StringIO()
            call_command('rebuild_playlist_counts', owner=self.owner.username, apply=apply, stdout=output)
            report = output.getvalue()
            self.assertIn(f'membership_id={self.invalid.pk}', report)
            self.assertIn(f'playlist_id={self.playlist.pk}', report)
            self.assertIn(f'audio_id={self.foreign.pk}', report)
            self.assertIn(f'playlist_owner_id={self.owner.pk}', report)
            self.assertIn(f'audio_owner_id={self.other.pk}', report)
            self.assertTrue(report.startswith('Owner mismatch:'))
            self.assertNotIn(self.foreign.title, report)
            self.assertNotIn(self.foreign.file_path, report)
            self.playlist.refresh_from_db()
            expected = 1 if apply else 2
            self.assertEqual((self.playlist.item_count, self.playlist.downloaded_count), (expected, expected))
            self.assertEqual(list(PlaylistItem.objects.values()), before)
            for track in (self.own, self.foreign):
                self.assertEqual((self.root / track.file_path).read_bytes(), track.title.encode())
        output = StringIO()
        call_command('rebuild_playlist_counts', owner=self.other.username, stdout=output)
        self.assertNotIn('membership_id=', output.getvalue())

    def test_invalid_item_never_contributes_even_on_incremental_refresh_or_delete(self):
        PlaylistItem.objects.filter(pk=self.invalid.pk).update(file_available=None)
        self.invalid.refresh_from_db()
        self.playlist.refresh_local_counts()
        self.playlist.refresh_member(self.invalid, created=False)
        self.invalid.refresh_from_db()
        self.assertIsNone(self.invalid.file_available)
        # An old contribution flag must not subtract from the valid track on removal.
        PlaylistItem.objects.filter(pk=self.invalid.pk).update(file_available=True)
        self.invalid.delete()
        self.playlist.refresh_from_db()
        self.assertEqual((self.playlist.item_count, self.playlist.downloaded_count), (1, 1))
        self.assertTrue(Audio.objects.filter(pk=self.foreign.pk).exists())

    def test_removing_the_last_mismatch_before_a_recount_clears_stale_totals(self):
        self.invalid.delete()
        self.playlist.refresh_from_db()
        self.assertEqual((self.playlist.item_count, self.playlist.downloaded_count), (1, 1))
        self.assertEqual(self.client.get('/api/playlist/mix/').json()['local_available'], 1)

    def test_bulk_removal_of_valid_and_invalid_links_counts_only_survivors(self):
        self.playlist.items.all().delete()
        self.playlist.refresh_from_db()
        self.assertEqual((self.playlist.item_count, self.playlist.downloaded_count), (0, 0))
        self.assertEqual(Audio.objects.count(), 2)

    def test_snapshot_does_not_reorder_or_detach_an_inconsistent_row(self):
        from task.tasks import apply_complete_snapshot, read_remote_snapshot

        self.playlist.playlist_type = 'youtube'
        self.playlist.save(update_fields=['playlist_type'])
        for ids in (['foreign', 'owned'], ['owned']):
            snapshot = read_remote_snapshot({'entries': [{'id': key} for key in ids]})
            apply_complete_snapshot(self.playlist, snapshot)
            self.playlist.refresh_local_counts()
            self.invalid.refresh_from_db()
            self.assertEqual(self.invalid.position, 9)
            self.assertEqual((self.playlist.item_count, self.playlist.downloaded_count), (len(ids), 1))


class PlaylistDeleteKeepsMediaTests(TestCase):
    """SW-002: removing a list is not removing its tracks."""

    def setUp(self):
        self.alice = Account.objects.create_user('alice_keep', 'alice_keep@test.local', 'Alicepw_2026!')
        self.audio = _make_audio(self.alice, 'KEEP_YT_0001', 'Shared Track')
        self.first = Playlist.objects.create(owner=self.alice, playlist_id='PL_first', title='First')
        self.second = Playlist.objects.create(owner=self.alice, playlist_id='PL_second', title='Second')
        PlaylistItem.objects.create(playlist=self.first, audio=self.audio, position=0)
        PlaylistItem.objects.create(playlist=self.second, audio=self.audio, position=0)
        self.client = APIClient()
        self.client.force_authenticate(user=self.alice)

    def test_common_track_survives_in_library_and_other_list(self):
        with mock.patch('pathlib.Path.unlink') as unlink, self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete('/api/playlist/PL_first/')
        self.assertEqual(response.status_code, 200)
        unlink.assert_not_called()
        self.assertFalse(Playlist.objects.filter(pk=self.first.pk).exists())
        self.assertFalse(PlaylistItem.objects.filter(playlist_id=self.first.pk).exists())
        self.assertTrue(Audio.objects.filter(pk=self.audio.pk).exists())
        self.assertTrue(PlaylistItem.objects.filter(playlist=self.second, audio=self.audio).exists())

    def test_other_owner_cannot_delete(self):
        bob = Account.objects.create_user('bob_keep', 'bob_keep@test.local', 'Bobpw_2026!')
        client = APIClient()
        client.force_authenticate(user=bob)
        self.assertEqual(client.delete('/api/playlist/PL_first/').status_code, 404)
        self.assertTrue(Playlist.objects.filter(pk=self.first.pk).exists())


class PlaylistItemPagesTests(TestCase):
    """A big playlist used to arrive as one response: seconds of work and megabytes (SW-116)."""

    TRACKS = 120
    MAX_QUERIES_PER_PAGE = 5
    ITEMS_URL = '/api/playlist/PL_PAGES/items/'
    DETAIL_URL = '/api/playlist/PL_PAGES/'

    @classmethod
    def setUpTestData(cls):
        cls.owner = Account.objects.create_user('pages_u', 'pages_u@test.local', 'Pagespw_2026!')
        cls.playlist = Playlist.objects.create(owner=cls.owner, playlist_id='PL_PAGES', title='Long', playlist_type='custom')
        PlaylistItem.objects.bulk_create(
            PlaylistItem(
                playlist=cls.playlist,
                audio=_make_audio(cls.owner, f'PAGE_{number:04d}', f'Track {number}'),
                # Stored out of order, so the test shows the playlist's own order is what is served.
                position=cls.TRACKS - number,
            )
            for number in range(cls.TRACKS)
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def _page(self, page):
        return self.client.get(self.ITEMS_URL, {'page': page})

    def test_items_arrive_a_page_at_a_time_in_playlist_order(self):
        first = self._page(1).json()

        self.assertEqual(first['count'], self.TRACKS)
        self.assertEqual(len(first['data']), first['page_size'])
        self.assertLess(first['page_size'], self.TRACKS)
        self.assertEqual(first['next'], 2)
        self.assertEqual([item['position'] for item in first['data']], list(range(1, first['page_size'] + 1)))
        self.assertEqual(first['data'][0]['audio']['youtube_id'], f'PAGE_{self.TRACKS - 1:04d}')

    def test_following_next_reaches_every_item_exactly_once(self):
        seen, page = [], 1
        while page is not None:
            body = self._page(page).json()
            seen.extend(item['audio']['youtube_id'] for item in body['data'])
            page = body['next']

        self.assertEqual(len(seen), self.TRACKS)
        self.assertEqual(len(set(seen)), self.TRACKS)

    def test_a_page_is_a_few_queries_not_one_per_track(self):
        with CaptureQueriesContext(connection) as queries:
            self._page(2)

        self.assertLessEqual(len(queries), self.MAX_QUERIES_PER_PAGE)

    def test_the_playlist_itself_no_longer_carries_its_items(self):
        self.assertNotIn('items', self.client.get(self.DETAIL_URL).json())

    def test_an_older_app_still_gets_items_but_a_bounded_number(self):
        from playlist.views import LEGACY_INCLUDED_ITEMS_LIMIT

        body = self.client.get(self.DETAIL_URL, {'include_items': 'true'}).json()

        self.assertEqual(len(body['items']), min(self.TRACKS, LEGACY_INCLUDED_ITEMS_LIMIT))
        self.assertLess(LEGACY_INCLUDED_ITEMS_LIMIT, self.TRACKS)

    def test_another_users_playlist_has_no_pages(self):
        stranger = APIClient()
        stranger.force_authenticate(Account.objects.create_user('pages_v', 'pages_v@test.local', 'Pagespw_2026!'))

        self.assertEqual(stranger.get(self.ITEMS_URL).status_code, 404)

    def test_a_page_that_is_not_a_number_is_refused(self):
        self.assertEqual(self._page('many').status_code, 400)


class RemoteActionsOnLocalPlaylistTests(TestCase):
    """FIX-031: syncing with YouTube is for playlists that came from YouTube."""

    REMOTE_ACTIONS = ('download', 'force_recheck')

    def setUp(self):
        self.owner = Account.objects.create_user('list_maker', 'list_maker@test.local', 'Listmakerpw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.dispatch = self.enterContext(mock.patch('task.tasks.download_playlist_task.delay'))

    def make_local_playlist(self):
        created = self.client.post('/api/playlist/', {'name': 'Mine'}, format='json')
        self.assertEqual(created.status_code, 201, created.content)
        return Playlist.objects.get(playlist_id=created.json()['playlist_id'])

    def act(self, playlist, action):
        return self.client.post(f'/api/playlist/{playlist.playlist_id}/', {'action': action}, format='json')

    def test_a_local_playlist_refuses_remote_actions_without_queueing_anything(self):
        playlist = self.make_local_playlist()

        for action in self.REMOTE_ACTIONS:
            with self.subTest(action):
                response = self.act(playlist, action)

                self.assertEqual(response.status_code, 409, response.content)
                self.assertIn('YouTube', response.json()['detail'])
        self.dispatch.assert_not_called()

    def test_a_youtube_playlist_still_accepts_both_actions(self):
        playlist = Playlist.objects.create(owner=self.owner, playlist_id='PL_remote_one', title='Remote')

        self.assertEqual(self.act(playlist, 'download').status_code, 202)
        self.assertEqual(self.act(playlist, 'force_recheck').status_code, 202)
        self.assertEqual(self.dispatch.call_args_list, [mock.call(playlist.id), mock.call(playlist.id, force=True)])

    def test_an_accepted_action_says_what_the_playlist_looked_like_before_it(self):
        refreshed = timezone.now()
        playlist = Playlist.objects.create(
            owner=self.owner, playlist_id='PL_remote_two', title='Remote', sync_status='failed',
            error_message='old error', last_refresh=refreshed,
        )

        for action in self.REMOTE_ACTIONS:
            with self.subTest(action):
                accepted = self.act(playlist, action).json()
                listed = next(
                    row for row in self.client.get('/api/playlist/').json()['data']
                    if row['playlist_id'] == playlist.playlist_id
                )

                self.assertEqual(accepted['sync_status'], 'failed')
                self.assertEqual(accepted['error_message'], 'old error')
                self.assertEqual(accepted['last_refresh'], listed['last_refresh'])

    def test_an_unknown_action_is_still_invalid(self):
        self.assertEqual(self.act(self.make_local_playlist(), 'explode').status_code, 400)

    def test_a_job_queued_earlier_for_a_local_playlist_changes_nothing_and_asks_youtube_nothing(self):
        from task.tasks import download_playlist_task

        playlist = self.make_local_playlist()
        before = Playlist.objects.filter(pk=playlist.pk).values('sync_status', 'error_message', 'refresh_token').get()

        with mock.patch('task.tasks.youtube_session') as youtube:
            for force in (False, True):
                download_playlist_task(playlist.id, force=force)

        youtube.assert_not_called()
        after = Playlist.objects.filter(pk=playlist.pk).values('sync_status', 'error_message', 'refresh_token').get()
        self.assertEqual(after, before)

    def test_a_local_playlist_keeps_its_own_operations(self):
        playlist = self.make_local_playlist()
        _make_audio(self.owner, 'local_item1', 'Kept track')

        added = self.client.post(f'/api/playlist/{playlist.playlist_id}/items/', {'youtube_id': 'local_item1'}, format='json')

        self.assertIn(added.status_code, (200, 201), added.content)
        reopened = self.client.get(f'/api/playlist/{playlist.playlist_id}/').json()
        self.assertEqual(reopened['playlist_type'], 'custom')
        self.assertEqual(reopened['item_count'], 1)


class PlaylistIdentityTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('maker65', 'maker65@example.test')
        self.other = Account.objects.create_user('other65', 'other65@example.test')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def test_external_id_round_trip_and_owner_conflict(self):
        Account.objects.filter(pk=self.owner.pk).update(max_playlists=1)
        for prefix in ('/api/playlist/', '/api/v1/playlist/'):
            payload = {'name': 'Mine', 'playlist_type': 'custom', 'playlist_id': 'shared-Id_1'}
            foreign, _ = Playlist.objects.get_or_create(owner=self.other, playlist_id='shared-Id_1', title='Other')
            track, _ = Audio.objects.get_or_create(owner=self.owner, youtube_id='sample65', defaults={
                'title': 'Track', 'duration': 20, 'file_size': 0, 'published_date': timezone.now(),
            })
            url = prefix + 'shared-Id_1/'
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(prefix, payload, format='json').status_code, 201)
            self.assertEqual(self.client.post(prefix, payload, format='json').status_code, 409)
            self.assertEqual(self.client.get(url).json()['title'], 'Mine')
            self.assertEqual(self.client.post(url + 'items/', {'youtube_id': track.youtube_id}).status_code, 201)
            self.assertEqual(self.client.get(url + 'items/').status_code, 200)
            self.assertEqual(self.client.delete(url).status_code, 200)
            foreign.refresh_from_db()

    def test_reserved_and_unrestorable_keys_and_server_fields(self):
        for key in ('smart', 'containing', 'a/b', 'a?b', 'a#b', 'a ', '', 'x' * 101, None, 7):
            response = self.client.post('/api/playlist/', {'title': 'Title', 'playlist_id': key}, format='json')
            self.assertEqual(response.status_code, 400, key)
        for field, value in [('playlist_type', 'youtube'), ('downloaded_count', 50), ('subscribed', True),
                             ('sync_status', 'success'), ('auto_download', True)]:
            response = self.client.post('/api/playlist/', {'title': 'Title', field: value}, format='json')
            self.assertEqual(response.status_code, 400, field)
        self.assertFalse(Playlist.objects.exists())

    def test_absent_and_foreign_items_and_real_failure_rollback(self):
        _make_audio(self.other, 'foreign65', 'Other')
        _make_audio(self.owner, 'mine65', 'Mine')
        playlist = Playlist.objects.create(owner=self.owner, title='Local', playlist_id='local65', playlist_type='custom')
        for prefix in ('/api/playlist/', '/api/v1/playlist/'):
            self.assertEqual(self.client.post(prefix + 'missing/items/', {'youtube_id': 'mine65'}).status_code, 404)
            url = prefix + 'local65/items/'
            for key in ('unknown', 'foreign65'):
                self.assertEqual(self.client.post(url, {'youtube_id': key}).status_code, 404)
                self.assertEqual(self.client.get(prefix + 'containing/' + key + '/').status_code, 404)
            with mock.patch.object(Playlist, 'refresh_member', side_effect=RuntimeError):
                self.assertEqual(self.client.post(url, {'youtube_id': 'mine65'}).status_code, 500)
            self.assertFalse(playlist.items.exists())

    def test_restore_and_subscription_do_not_insert_reserved_ids(self):
        payload = {'app': 'soundwave', 'schema_version': 1,
                   'playlists': [{'playlist_id': 'smart', 'playlist_type': 'custom', 'title': 'Old'}]}
        for query in ('?dry_run=1', ''):
            response = self.client.post('/api/appsettings/restore/' + query, payload, format='json')
            self.assertEqual(response.status_code, 400)
        with mock.patch('task.tasks.subscribe_to_playlist.delay') as delay:
            response = self.client.post('/api/playlist/', {'url': 'https://www.youtube.com/playlist?list=smart'})
            self.assertEqual(response.status_code, 400)
            delay.assert_not_called()
        self.assertFalse(Playlist.objects.exists())

    def test_recovery_map_preserves_membership_and_updates_only_the_owner(self):
        import json
        from download.models import DownloadQueue
        from user.models import UserConfig

        row = Playlist.objects.create(owner=self.owner, title='Old', playlist_id='smart', playlist_type='custom')
        Playlist.objects.create(owner=self.owner, title='Taken', playlist_id=f'custom-recovered-{row.pk}')
        remote = Playlist.objects.create(owner=self.owner, title='Remote', playlist_id='containing')
        member = PlaylistItem.objects.create(playlist=row, audio=_make_audio(self.owner, 'item65', 'Track'), position=0)
        key = 'soundwave-playlist-order'
        config, _ = UserConfig.objects.update_or_create(user=self.owner, defaults={'extra_settings': {key: ['smart']}})
        for user in (self.owner, self.other):
            DownloadQueue.objects.create(owner=user, url='https://example.test/item', source_playlist_id='smart')

        def recover(apply=False):
            return json.loads(call_command('recover_playlist_ids', owner=self.owner.pk, apply_custom=apply, stdout=StringIO()))

        preview = recover()
        row.refresh_from_db()
        self.assertEqual(row.playlist_id, 'smart')
        self.assertEqual(recover(True), preview)
        new = preview[0]['new']
        self.assertEqual(new, f'custom-recovered-{row.pk}-2')
        self.assertEqual(recover(True), [{'owner': self.owner.pk, 'pk': remote.pk, 'old': 'containing', 'new': None}])
        config.refresh_from_db()
        self.assertEqual(config.extra_settings[key], [new])
        self.assertEqual(DownloadQueue.objects.get(owner=self.owner).source_playlist_id, new)
        self.assertEqual(DownloadQueue.objects.get(owner=self.other).source_playlist_id, 'smart')
        self.assertEqual(PlaylistItem.objects.get(pk=member.pk).playlist.playlist_id, new)
        self.assertEqual(self.client.get(f'/api/playlist/{new}/').status_code, 200)
