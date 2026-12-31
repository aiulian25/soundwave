"""F14 — library backup & restore.

Acceptance: a backup JSON round-trips into an empty account, recreating playlists +
smart-playlist rules + subscriptions and enqueuing the referenced tracks. Plus the
security invariants: owner ids in the JSON are ignored, the envelope is validated,
counts are capped, dry-run writes nothing, and it is per-user (not admin-only).

download_audio_task.delay is mocked so tests don't hit the network.
Run: python manage.py test appsettings --settings=config.settings_test
"""
import hashlib
import json
import tempfile
import wave
from io import StringIO
from pathlib import Path
from unittest import mock, skipUnless

from django.core.management import call_command
from django.db import DataError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from kombu.exceptions import OperationalError as BrokerError
from redis import RedisError
from rest_framework.test import APIClient

from appsettings import backup, backup_format
from user.models import Account, UserConfig
from audio.models import Audio
from audio.models_lyrics import Lyrics
from playlist.models import Playlist, PlaylistItem
from playlist.models_smart import SmartPlaylist, SmartPlaylistRule
from channel.models import Channel
from download.claims import claim_download
from download.models import DownloadQueue
from stats.models import ListeningHistory
from task.tasks import (
    _publish_download, download_audio_task, download_playlist_task, link_audio_to_playlists,
    resume_pending_downloads,
)


def _make_audio(owner, youtube_id, title, downloaded=False, favorite=False, rating=0):
    return Audio.objects.create(
        owner=owner, youtube_id=youtube_id, title=title, channel_id='UC_c',
        channel_name='Chan', duration=100,
        file_path=(f'Chan/{youtube_id}.m4a' if downloaded else ''),
        file_size=(1000 if downloaded else 0),
        published_date=timezone.now(), is_favorite=favorite, rating=rating,
    )


class BackupRestoreTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = Account.objects.create_user('alice_bk', 'alice_bk@test.local', 'Alicepw_2026!')
        cls.bob = Account.objects.create_user('bob_bk', 'bob_bk@test.local', 'Bobpw_2026!')

    def _seed_alice_library(self):
        a1 = _make_audio(self.alice, 'YT_track01', 'Track One', downloaded=True, favorite=True, rating=4)
        a2 = _make_audio(self.alice, 'YT_track02', 'Track Two', downloaded=False)
        playlist = Playlist.objects.create(owner=self.alice, playlist_id='PL_mix', title='Mix', playlist_type='youtube')
        PlaylistItem.objects.create(playlist=playlist, audio=a1, position=0)
        PlaylistItem.objects.create(playlist=playlist, audio=a2, position=1)
        smart = SmartPlaylist.objects.create(
            owner=self.alice, name='Heavy Rotation', match_mode='all', order_by='-downloaded_date',
        )
        SmartPlaylistRule.objects.create(
            smart_playlist=smart, field='play_count', operator='greater_than', value='5', order=0,
        )
        Channel.objects.create(
            owner=self.alice, channel_id='UC_sub01', channel_name='Sub Chan', subscribed=True, sync_depth=100,
        )
        config, _ = UserConfig.objects.get_or_create(user=self.alice)
        config.theme = 'blue'
        config.playback_sync_enabled = False
        config.extra_settings = {'foo': 'bar'}
        config.save()

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def _backup_as_alice(self):
        resp = self._client(self.alice).post('/api/appsettings/backup/')
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def test_backup_contains_expected_sections(self):
        self._seed_alice_library()
        data = self._backup_as_alice()
        self.assertEqual(data['schema_version'], 1)
        self.assertEqual(data['app'], 'soundwave')
        self.assertEqual({p['playlist_id'] for p in data['playlists']}, {'PL_mix'})
        self.assertEqual({s['name'] for s in data['smart_playlists']}, {'Heavy Rotation'})
        self.assertEqual({c['channel_id'] for c in data['channels']}, {'UC_sub01'})
        self.assertEqual(len(data['audio']), 2)
        favorite = next(a for a in data['audio'] if a['youtube_id'] == 'YT_track01')
        self.assertTrue(favorite['is_favorite'])

    def test_listening_totals_transfer_only_to_new_tracks_without_events(self):
        self._seed_alice_library()
        source = Audio.objects.get(owner=self.alice, youtube_id='YT_track01')
        ListeningHistory.objects.create(user=self.alice, audio=source, title=source.title, duration_listened=7)
        played = timezone.now().replace(microsecond=0)
        Audio.objects.filter(owner=self.alice).update(play_count=9, last_played=played)
        existing = _make_audio(self.bob, 'YT_track02', 'My track')
        earlier = played.replace(year=2020)
        Audio.objects.filter(pk=existing.pk).update(play_count=3, last_played=earlier)

        payload = self._backup_as_alice()
        response = self._client(self.bob).post('/api/appsettings/restore/', payload, format='json')
        self.assertEqual(response.status_code, 200)
        new = Audio.objects.get(owner=self.bob, youtube_id=source.youtube_id)
        existing.refresh_from_db()
        self.assertEqual((new.play_count, new.last_played), (9, played))
        self.assertEqual((existing.play_count, existing.last_played), (3, earlier))
        self.assertFalse(ListeningHistory.objects.filter(user=self.bob).exists())
        self.assertEqual(ListeningHistory.objects.filter(user=self.alice).count(), 1)

    def test_round_trip_into_empty_account_recreates_and_enqueues(self):
        self._seed_alice_library()
        backup = self._backup_as_alice()
        with mock.patch('task.tasks.download_audio_task.delay') as fake_delay, self.captureOnCommitCallbacks(execute=True):
            resp = self._client(self.bob).post('/api/appsettings/restore/', backup, format='json')
        self.assertEqual(resp.status_code, 200)
        summary = resp.json()['summary']

        playlist = Playlist.objects.get(owner=self.bob, playlist_id='PL_mix')
        self.assertEqual(playlist.items.count(), 2)

        smart = SmartPlaylist.objects.get(owner=self.bob, name='Heavy Rotation')
        self.assertEqual(smart.rules.count(), 1)
        self.assertEqual(smart.rules.first().field, 'play_count')

        self.assertTrue(Channel.objects.filter(owner=self.bob, channel_id='UC_sub01', sync_depth=100).exists())
        self.assertTrue(Audio.objects.filter(owner=self.bob, youtube_id='YT_track01', is_favorite=True).exists())

        self.assertEqual(summary['downloads_enqueued'], 2)
        self.assertEqual(fake_delay.call_count, 2)
        self.assertTrue(DownloadQueue.objects.filter(owner=self.bob, youtube_id='YT_track01').exists())

        config = UserConfig.objects.get(user=self.bob)
        self.assertEqual(config.theme, 'blue')
        self.assertFalse(config.playback_sync_enabled)
        self.assertEqual(config.extra_settings.get('foo'), 'bar')

    def test_ratings_travel_with_the_backup_without_replacing_existing_ones(self):
        self._seed_alice_library()
        backup = self._backup_as_alice()
        self.assertEqual({entry['youtube_id']: entry['rating'] for entry in backup['audio']},
                         {'YT_track01': 4, 'YT_track02': 0})
        already_rated = _make_audio(self.bob, 'YT_track01', 'Track One', downloaded=True, rating=2)
        not_rated_yet = _make_audio(self.bob, 'YT_track02', 'Track Two', downloaded=True)
        second_track = next(entry for entry in backup['audio'] if entry['youtube_id'] == 'YT_track02')
        second_track['rating'] = 5
        backup['audio'].append({**second_track, 'youtube_id': 'YT_track03', 'rating': 99})

        with mock.patch('task.tasks.download_audio_task.delay'):
            self._client(self.bob).post('/api/appsettings/restore/', backup, format='json')

        already_rated.refresh_from_db()
        not_rated_yet.refresh_from_db()
        self.assertEqual((already_rated.rating, already_rated.is_favorite), (2, True))
        self.assertEqual(not_rated_yet.rating, 5)
        self.assertEqual(Audio.objects.get(owner=self.bob, youtube_id='YT_track03').rating, 0)

    def test_restore_is_idempotent(self):
        self._seed_alice_library()
        backup = self._backup_as_alice()
        client = self._client(self.bob)
        with mock.patch('task.tasks.download_audio_task.delay'):
            client.post('/api/appsettings/restore/', backup, format='json')
            second = client.post('/api/appsettings/restore/', backup, format='json')
        summary = second.json()['summary']
        self.assertEqual(summary['playlists_created'], 0)
        self.assertEqual(summary['smart_playlists_created'], 0)
        self.assertEqual(summary['channels_created'], 0)
        self.assertEqual(summary['audio_created'], 0)
        self.assertEqual(summary['downloads_enqueued'], 0)
        self.assertEqual(Playlist.objects.filter(owner=self.bob, playlist_id='PL_mix').count(), 1)
        self.assertEqual(SmartPlaylist.objects.filter(owner=self.bob, name='Heavy Rotation').count(), 1)

    def test_restore_ignores_owner_ids_in_json(self):
        backup = {
            'schema_version': 1, 'app': 'soundwave', 'exported_at': timezone.now().isoformat(),
            'audio': [{
                'youtube_id': 'YT_evil0001', 'title': 'X', 'owner': 9999, 'is_favorite': True,
                'duration': 1, 'published_date': timezone.now().isoformat(),
                'channel_id': '', 'channel_name': '',
            }],
            'playlists': [], 'smart_playlists': [], 'channels': [], 'user_config': {},
        }
        with mock.patch('task.tasks.download_audio_task.delay'):
            resp = self._client(self.bob).post('/api/appsettings/restore/', backup, format='json')
        self.assertEqual(resp.status_code, 200)
        created = Audio.objects.get(youtube_id='YT_evil0001')
        self.assertEqual(created.owner, self.bob)  # owner comes from request.user, not the JSON

    def test_dry_run_previews_without_writing(self):
        self._seed_alice_library()
        backup = self._backup_as_alice()
        with mock.patch('task.tasks.download_audio_task.delay') as fake_delay:
            resp = self._client(self.bob).post('/api/appsettings/restore/?dry_run=1', backup, format='json')
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body['dry_run'])
        self.assertEqual(body['summary']['playlists_new'], 1)
        self.assertEqual(body['summary']['smart_playlists_new'], 1)
        self.assertEqual(body['summary']['channels_new'], 1)
        self.assertEqual(body['summary']['downloads_to_enqueue'], 2)
        self.assertFalse(Playlist.objects.filter(owner=self.bob).exists())
        fake_delay.assert_not_called()

    def test_wrong_schema_version_rejected(self):
        resp = self._client(self.bob).post(
            '/api/appsettings/restore/', {'schema_version': 99, 'app': 'soundwave'}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_unknown_top_level_key_rejected(self):
        resp = self._client(self.bob).post(
            '/api/appsettings/restore/', {'schema_version': 1, 'app': 'soundwave', 'evil': 1}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_over_cap_rejected(self):
        body = {'schema_version': 1, 'app': 'soundwave',
                'channels': [{'channel_id': 'a'}, {'channel_id': 'b'}]}
        with mock.patch('appsettings.backup.MAX_CHANNELS', 1):
            resp = self._client(self.bob).post('/api/appsettings/restore/', body, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_regular_non_staff_user_can_backup(self):
        self.assertFalse(self.alice.is_staff)
        resp = self._client(self.alice).post('/api/appsettings/backup/')
        self.assertEqual(resp.status_code, 200)  # AuthenticatedOwnerAccess (per-user), not AdminOnly

    def test_restore_clamps_out_of_range_sync_depth(self):
        backup = {
            'schema_version': 1, 'app': 'soundwave',
            'channels': [{'channel_id': 'UC_big001', 'channel_name': 'Big', 'subscribed': True, 'sync_depth': 999999}],
        }
        with mock.patch('task.tasks.download_audio_task.delay'):
            resp = self._client(self.bob).post('/api/appsettings/restore/', backup, format='json')
        self.assertEqual(resp.status_code, 200)
        channel = Channel.objects.get(owner=self.bob, channel_id='UC_big001')
        self.assertEqual(channel.sync_depth, 50)  # clamped from 999999 to the F6 allow-list default

    def test_restore_ignores_wrong_typed_user_config(self):
        backup = {
            'schema_version': 1, 'app': 'soundwave',
            'user_config': {'volume': 'not-an-int', 'theme': 'green'},
        }
        with mock.patch('task.tasks.download_audio_task.delay'):
            resp = self._client(self.bob).post('/api/appsettings/restore/', backup, format='json')
        self.assertEqual(resp.status_code, 200)
        config = UserConfig.objects.get(user=self.bob)
        self.assertEqual(config.theme, 'green')  # valid string applied
        self.assertIsInstance(config.volume, int)  # wrong-typed value skipped, stays a valid int

    def test_lossy_smart_playlist_is_refused_before_any_restore(self):
        backup = {
            'schema_version': 1, 'app': 'soundwave',
            'audio': [{'youtube_id': 'YT_valid001'}],
            'user_config': {'theme': 'changed'},
            'smart_playlists': [{
                'name': 'Mixed Rules', 'match_mode': 'all', 'order_by': '-downloaded_date',
                'rules': [
                    {'field': 'play_count', 'operator': 'greater_than', 'value': '3'},
                ],
            }],
        }
        config, _ = UserConfig.objects.get_or_create(user=self.bob)
        original_theme = config.theme
        rules = backup['smart_playlists'][0]['rules']
        with mock.patch('task.tasks.download_audio_task.delay') as delay:
            for field, operator in [('bogus_field', 'nope'), ('year', 'contains')]:
                rules.append({'field': field, 'operator': operator, 'value': 'x'})
                for suffix in ('?dry_run=1', ''):
                    with self.subTest(field=field, suffix=suffix):
                        resp = self._client(self.bob).post('/api/appsettings/restore/' + suffix, backup, format='json')
                        self.assertEqual(resp.status_code, 400, resp.content)
                rules.pop()
        config.refresh_from_db()
        self.assertEqual(config.theme, original_theme)
        self.assertFalse(Audio.objects.filter(owner=self.bob).exists())
        self.assertFalse(SmartPlaylist.objects.filter(owner=self.bob).exists())
        delay.assert_not_called()

    def test_restore_rejects_natural_key_with_trailing_newline(self):
        backup = {
            'schema_version': 1, 'app': 'soundwave',
            'channels': [{'channel_id': 'UC_ok01\n', 'channel_name': 'X', 'subscribed': True}],
        }
        with mock.patch('task.tasks.download_audio_task.delay'):
            resp = self._client(self.bob).post('/api/appsettings/restore/', backup, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Channel.objects.filter(owner=self.bob).exists())  # newline-suffixed key rejected


class RestoredTrackTests(TransactionTestCase):
    """Run restore and worker commits against temporary media, without a broker."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.root))
        self.owner = Account.objects.create_user('destination', 'destination@example.invalid')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.download = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))
        self.artwork = self.enterContext(mock.patch('task.tasks.archive_track_artwork'))
        self.link = self.enterContext(mock.patch(
            'task.tasks.link_audio_to_playlists.delay', side_effect=link_audio_to_playlists,
        ))
        self.loudness = self.enterContext(mock.patch('task.tasks.measure_loudness_task.delay'))
        self.features = self.enterContext(mock.patch('task.tasks.extract_features_task.delay'))
        self.info = {
            'id': 'second', 'title': 'Provider title', 'duration': 100, 'description': 'New description',
            'chapters': [{'title': 'Opening', 'start_time': 0, 'end_time': 12.5}],
            'view_count': 55, 'like_count': 3,
        }

    def test_mixed_playlist_round_trip_and_worker_redelivery(self):
        source = Account.objects.create_user('source', 'source@example.invalid')
        first = _make_audio(source, 'first', 'First', downloaded=True, rating=5)
        second = _make_audio(source, 'second', 'My title', downloaded=True, favorite=True, rating=4)
        for kind in ('custom', 'youtube'):
            playlist = Playlist.objects.create(owner=source, playlist_id=kind, playlist_type=kind, title=kind)
            for position, audio in enumerate((first, second)):
                PlaylistItem.objects.create(playlist=playlist, audio=audio, position=position)
        client = APIClient()
        client.force_authenticate(source)
        backup = client.post('/api/appsettings/backup/').json()

        present = _make_audio(self.owner, 'first', 'Already here', downloaded=True, rating=2)
        (self.root / present.file_path).parent.mkdir()
        (self.root / present.file_path).write_bytes(b'present')
        remote = Playlist.objects.create(
            owner=self.owner, playlist_id='youtube', title='Prior scan', item_count=3,
            remote_video_ids=['first', 'second', 'private'], remote_unavailable_count=1,
        )
        response = self.client.post('/api/appsettings/restore/', backup, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        row = DownloadQueue.objects.get(owner=self.owner)
        self.download.assert_called_once_with(row.pk)
        track = Audio.objects.get(owner=self.owner, youtube_id='second')
        Lyrics.objects.create(audio=track, plain_lyrics='My words', source='manual')
        event = ListeningHistory.objects.create(user=self.owner, audio=track, title='Earlier', duration_listened=7)

        def check_counts(available):
            for kind in ('custom', 'youtube'):
                with self.subTest(kind=kind, available=available):
                    data = self.client.get(f'/api/playlist/{kind}/').json()
                    self.assertEqual((data['item_count'], data['remote_total']), (2, None if kind == 'custom' else 3))
                    self.assertEqual((data['downloaded_count'], data['local_available']), (available, available))
                    self.assertEqual(data['progress_percent'], available * 50)

        check_counts(1)
        def transfer(info, download):
            options = session.call_args.args[0]
            path = Path(options['outtmpl'] % {'id': info['id'], 'ext': 'wav'})
            with wave.open(str(path), 'wb') as output:
                output.setparams((1, 2, 8000, 0, 'NONE', ''))
                output.writeframes(bytes(1600))
            return {**info, 'requested_downloads': [{'filepath': str(path)}]}

        with mock.patch('task.tasks.youtube_session') as session, \
                mock.patch('common.url_security.check_public_http_url', return_value=(True, None)), \
                mock.patch('audio.storage_service.shutil.disk_usage', return_value=mock.Mock(free=10**12)):
            provider = session.return_value.__enter__.return_value
            provider.extract_info.return_value = self.info
            provider.process_ie_result.side_effect = transfer
            download_audio_task(row.pk)
            download_audio_task(row.pk)
            provider.process_ie_result.assert_called_once()

        row.refresh_from_db()
        self.assertEqual(row.status, 'completed')
        check_counts(2)
        remote.refresh_from_db()
        self.assertEqual((remote.remote_video_ids, remote.remote_unavailable_count), (['first', 'second', 'private'], 1))
        items = self.client.get('/api/playlist/custom/items/').json()['data']
        self.assertEqual([item['audio']['id'] for item in items], [present.pk, track.pk])
        self.assertEqual([item['audio']['rating'] for item in items], [2, 4])
        audio = items[1]['audio']
        self.assertEqual((audio['title'], audio['is_favorite']), ('My title', True))
        self.assertEqual((audio['description'], audio['view_count'], audio['like_count']), ('New description', 55, 3))
        self.assertEqual(audio['chapters'], [{'title': 'Opening', 'start': 0, 'end': 12.5}])
        self.assertEqual(Lyrics.objects.get(audio=track).plain_lyrics, 'My words')
        self.assertEqual(ListeningHistory.objects.get(user=self.owner, audio=track).pk, event.pk)
        self.link.assert_called_once_with(track.pk, self.owner.pk)
        self.loudness.assert_called_once_with(track.pk)
        self.features.assert_called_once_with(track.pk)

    def test_publication_waits_for_commit_and_only_fills_gaps(self):
        track = _make_audio(self.owner, 'second', 'My title')
        track.description = 'My description'
        track.chapters = [{'title': 'My chapter', 'start': 0, 'end': 10}]
        track.loudness_lufs = 0
        track.save()
        row = DownloadQueue.objects.create(owner=self.owner, url='https://www.youtube.com/watch?v=second')
        token = claim_download(row.pk)
        args = (row.pk, token, self.info, 'second.wav', 'wav', 5)
        with transaction.atomic():
            self.assertTrue(_publish_download(*args))
            transaction.set_rollback(True)
        for job in (self.artwork, self.link, self.loudness, self.features):
            job.assert_not_called()
        track.refresh_from_db()
        self.assertEqual(track.file_path, '')
        self.assertTrue(_publish_download(*args))
        self.assertFalse(_publish_download(*args))
        track.refresh_from_db()
        self.assertEqual((track.description, track.chapters[0]['title']), ('My description', 'My chapter'))
        self.assertEqual(track.view_count, 55)
        self.loudness.assert_not_called()
        self.features.assert_called_once_with(track.pk)

    def test_reimport_recounts_after_commit_even_without_new_jobs_or_memberships(self):
        track = _make_audio(self.owner, 'first', 'Present', downloaded=True)
        (self.root / track.file_path).parent.mkdir()
        (self.root / track.file_path).touch()
        playlist = Playlist.objects.create(owner=self.owner, playlist_id='mix', playlist_type='custom')
        PlaylistItem.objects.create(playlist=playlist, audio=track)
        backup = self.client.post('/api/appsettings/backup/').json()
        with transaction.atomic():
            response = self.client.post('/api/appsettings/restore/', backup, format='json')
            self.assertEqual(response.json()['summary']['playlist_items_created'], 0)
            playlist.refresh_from_db()
            self.assertEqual((playlist.item_count, playlist.downloaded_count), (0, 0))
        self.download.assert_not_called()
        playlist.refresh_from_db()
        self.assertEqual((playlist.item_count, playlist.downloaded_count), (1, 1))

    @mock.patch('audio.management.commands.rebuild_playlist_counts.BATCH_SIZE', 1)
    def test_rebuild_previews_and_repairs_only_stale_counts_for_the_requested_owner(self):
        present = _make_audio(self.owner, 'first', 'Available', downloaded=True)
        missing = _make_audio(self.owner, 'second', 'Missing', downloaded=True)
        (self.root / present.file_path).parent.mkdir()
        (self.root / present.file_path).touch()
        custom = Playlist.objects.create(owner=self.owner, playlist_id='mix', playlist_type='custom')
        remote = Playlist.objects.create(owner=self.owner, playlist_id='remote', item_count=7)
        for playlist in (custom, remote):
            for audio in (present, missing):
                PlaylistItem.objects.create(playlist=playlist, audio=audio)
        other = Account.objects.create_user('other', 'other@example.invalid')
        untouched = Playlist.objects.create(owner=other, playlist_id='mix', downloaded_count=8)

        def rebuild(*args):
            out = StringIO()
            call_command('rebuild_playlist_counts', '--owner', self.owner.username, *args, stdout=out)
            return out.getvalue()

        self.assertIn('Would update 2', rebuild())
        custom.refresh_from_db()
        self.assertEqual((custom.item_count, custom.downloaded_count), (0, 0))
        self.assertIn('Updated 2', rebuild('--apply'))
        self.assertIn('Updated 0', rebuild('--apply'))
        custom.refresh_from_db()
        remote.refresh_from_db()
        untouched.refresh_from_db()
        self.assertEqual((custom.item_count, custom.downloaded_count), (2, 1))
        self.assertEqual((remote.item_count, remote.downloaded_count), (7, 1))
        self.assertEqual(untouched.downloaded_count, 8)


class RestoreQueueTests(TransactionTestCase):
    """Exercise real commits and redeliveries without a broker or remote media."""

    def setUp(self):
        self.owner = Account.objects.create_user('restore', 'restore@example.invalid')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.delay = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))

    def restore(self, *ids, preview=False):
        data = {'schema_version': 1, 'app': 'soundwave', 'audio': [{'youtube_id': key} for key in ids]}
        url = '/api/appsettings/restore/' + ('?dry_run=1' if preview else '')
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['summary']

    def test_restored_retry_survives_old_playlist_deletion(self):
        Playlist.objects.create(owner=self.owner, playlist_id='PL_before', title='Old')
        row = DownloadQueue.objects.create(owner=self.owner, youtube_id='restore1234', status='failed',
                                           source_playlist_id='PL_before', url='https://www.youtube.com/watch?v=restore1234')
        self.delay.side_effect = OSError('offline')
        self.assertEqual(self.restore(row.youtube_id, preview=True)['downloads_to_enqueue'], 1)
        row.refresh_from_db()
        self.assertEqual(row.source_playlist_id, 'PL_before')
        self.assertEqual(self.restore(row.youtube_id)['downloads_deferred'], 1)
        self.assertEqual(self.client.delete('/api/playlist/PL_before/').status_code, 200)
        self.assertTrue(DownloadQueue.objects.filter(pk=row.pk, status='pending', auto_start=True,
                                                    source_playlist_id='', source_channel_id=None).exists())

    def test_broker_outage_at_each_position_then_reimport_and_resume(self):
        for index, failure in enumerate((OSError, BrokerError, RedisError)):
            with self.subTest(disconnect_at=index + 1):
                ids = [f'track{index}_{i}' for i in range(3)]
                rows = DownloadQueue.objects.filter(owner=self.owner, youtube_id__in=ids)
                tracks = Audio.objects.filter(owner=self.owner, youtube_id__in=ids)
                sent = []

                def notify(queue_id):
                    self.assertFalse(connection.in_atomic_block)
                    self.assertEqual(tracks.count(), 3)
                    self.assertEqual(rows.filter(status='pending', auto_start=True).count(), 3)
                    if len(sent) >= index:
                        raise failure('broker offline')
                    sent.append(queue_id)

                self.delay.side_effect = notify
                summary = self.restore(*ids)
                self.assertEqual(summary['downloads_enqueued'], 3)
                self.assertEqual(summary['downloads_dispatched'], index)
                self.assertEqual(summary['downloads_deferred'], 3 - index)
                original = dict(tracks.values_list('youtube_id', 'pk'))
                self.delay.reset_mock()
                self.assertEqual(self.restore(*ids)['downloads_enqueued'], 0)
                self.delay.assert_not_called()
                self.assertCountEqual(rows.values_list('youtube_id', flat=True), ids)

                self.delay.side_effect = None
                resume_pending_downloads()
                resumed = [call.args[0] for call in self.delay.call_args_list]
                self.assertCountEqual(resumed, rows.values_list('pk', flat=True))
                # A previously sent task can still arrive after the sweep.
                with mock.patch('task.tasks.archive_track_artwork'), \
                        mock.patch('task.tasks.link_audio_to_playlists.delay'), \
                        mock.patch('task.tasks.measure_loudness_task.delay'), \
                        mock.patch('task.tasks.extract_features_task.delay'):
                    for pk in sent + resumed:
                        token = claim_download(pk)
                        if token is not None:
                            video = rows.get(pk=pk).youtube_id
                            self.assertTrue(_publish_download(pk, token, {'id': video}, f'{video}.opus', 'opus', 5))
                self.assertEqual(rows.filter(status='completed').count(), 3)
                self.assertEqual(dict(tracks.exclude(file_path='').values_list('youtube_id', 'pk')), original)

    def test_outer_rollback_never_notifies(self):
        with transaction.atomic():
            self.restore('one', 'two')
            self.assertEqual(DownloadQueue.objects.count(), 2)
            self.delay.assert_not_called()
            transaction.set_rollback(True)
        self.delay.assert_not_called()
        self.assertFalse(Audio.objects.exists())
        self.assertFalse(DownloadQueue.objects.exists())

    def test_queue_write_failure_rolls_back_the_definition(self):
        data = {'schema_version': 1, 'app': 'soundwave', 'audio': [{'youtube_id': 'one'}, {'youtube_id': 'two'}]}
        save = DownloadQueue.save

        def fail_second(row, *args, **kwargs):
            if row.youtube_id == 'two':
                raise DataError('synthetic queue failure')
            return save(row, *args, **kwargs)

        with mock.patch.object(DownloadQueue, 'save', fail_second):
            response = self.client.post('/api/appsettings/restore/', data, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Audio.objects.exists())
        self.assertFalse(DownloadQueue.objects.exists())
        self.delay.assert_not_called()

    def test_preview_and_apply_match_existing_files_and_queue_decisions(self):
        def queue(video, **fields):
            return DownloadQueue.objects.create(
                owner=self.owner, url=f'https://www.youtube.com/watch?v={video}', **fields,
            )

        existing = _make_audio(self.owner, 'present', 'Existing', downloaded=True)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root))
        (root / existing.file_path).parent.mkdir()
        (root / existing.file_path).write_bytes(b'present')
        parked = queue('parked', auto_start=False)
        running = queue('running', youtube_id='running', auto_start=True, reserved_bytes=0)
        token = claim_download(running.pk)
        DownloadQueue.objects.filter(pk=running.pk).update(reserved_bytes=400)
        queue('secret', status='failed', title='[Private video]')
        failed = queue('retry', status='failed', started_date=timezone.now(), error_message='temporary')
        completed = queue('missing', status='completed', completed_date=timezone.now())
        DownloadQueue.objects.create(owner=self.owner, url='https://youtu.be/gone', youtube_id='gone', status='ignored')
        ids = ['parked', 'present', 'running', 'secret', 'retry', 'missing', 'gone']
        self.assertEqual(self.restore(*ids, preview=True)['downloads_to_enqueue'], 2)
        self.delay.assert_not_called()
        summary = self.restore(*ids)
        self.assertEqual(summary['downloads_enqueued'], 2)
        self.assertEqual(summary['downloads_dispatched'], 2)
        self.assertEqual(summary['downloads_deferred'], 0)
        expected = [failed.pk, completed.pk]
        self.assertCountEqual([call.args[0] for call in self.delay.call_args_list], expected)
        self.delay.reset_mock()
        resume_pending_downloads()
        self.assertCountEqual([call.args[0] for call in self.delay.call_args_list], expected)
        parked.refresh_from_db()
        running.refresh_from_db()
        self.assertFalse(parked.auto_start)
        self.assertEqual((running.claim_token, running.reserved_bytes), (token, 400))
        self.assertEqual(Audio.objects.get(pk=existing.pk).file_path, existing.file_path)
        self.assertEqual(DownloadQueue.objects.count(), 6)

    def recheck(self, video, title, force=True, **metadata):
        playlist = Playlist.objects.create(owner=self.owner, playlist_id=f'PL_{video}', title='Test')
        with mock.patch('task.tasks.youtube_session') as session:
            session.return_value.__enter__.return_value.extract_info.return_value = {
                'entries': [{'id': video, 'title': title, **metadata}], 'playlist_count': 1,
            }
            download_playlist_task(playlist.pk, force=force)

    def test_force_repairs_a_playable_placeholder_without_a_queue_row(self):
        audio = _make_audio(self.owner, 'missing', 'Missing')
        self.recheck('missing', 'Playable')
        row = DownloadQueue.objects.get(owner=self.owner, youtube_id='missing', status='pending', auto_start=True)
        self.delay.assert_called_once_with(row.pk)
        self.assertEqual(PlaylistItem.objects.get().audio_id, audio.pk)

    def test_private_and_deleted_entries_are_never_repaired_by_force(self):
        for video, title in [('secret', '[Private video]'), ('gone', '[Deleted video]')]:
            _make_audio(self.owner, video, 'Old title')
            self.recheck(video, title)
        _make_audio(self.owner, 'restricted', 'Old title')
        self.recheck('restricted', 'Still titled', availability='private')
        self.assertFalse(DownloadQueue.objects.exists())
        self.delay.assert_not_called()

    def test_restore_and_force_preserve_intentional_deletion(self):
        _make_audio(self.owner, 'removed', 'Removed')
        self.assertEqual(self.client.delete('/api/audio/removed/').status_code, 204)
        self.assertEqual(self.restore('removed', preview=True)['downloads_to_enqueue'], 0)
        self.assertEqual(self.restore('removed')['downloads_enqueued'], 0)
        self.recheck('removed', 'Playable')
        self.assertEqual(DownloadQueue.objects.get().status, 'ignored')
        self.delay.assert_not_called()

    def test_reconciliation_is_owner_scoped_repeatable_and_only_fills_gaps(self):
        other = Account.objects.create_user('other', 'other@example.invalid')
        _make_audio(other, 'missing', 'Another account')
        _make_audio(self.owner, 'missing', 'Missing')
        _make_audio(self.owner, 'present', 'Present', downloaded=True)
        _make_audio(self.owner, 'secret', '[Private video]')
        _make_audio(self.owner, 'ignored', 'Ignored')
        _make_audio(self.owner, 'parked', 'Parked')
        DownloadQueue.objects.create(owner=self.owner, youtube_id='ignored', url='https://youtu.be/ignored', status='ignored')
        DownloadQueue.objects.create(owner=self.owner, url='https://www.youtube.com/watch?v=parked', auto_start=False)

        def reconcile(*args):
            call_command('reconcile_restore_downloads', '--owner', self.owner.username, *args, stdout=StringIO())

        call_command('reconcile_restore_downloads', '--owner', '', '--apply', stdout=StringIO())
        reconcile()
        self.assertEqual(DownloadQueue.objects.count(), 2)
        reconcile('--apply')
        reconcile('--apply')
        self.assertEqual(DownloadQueue.objects.count(), 3)
        row = DownloadQueue.objects.get(auto_start=True)
        self.assertEqual((row.owner_id, row.youtube_id, row.status), (self.owner.pk, 'missing', 'pending'))
        self.assertTrue(DownloadQueue.objects.filter(status='ignored').exists())
        self.assertFalse(DownloadQueue.objects.filter(owner=other).exists())
        self.delay.assert_not_called()
        resume_pending_downloads()
        self.delay.assert_called_once_with(row.pk)


class RestoreSubscriptionLimitTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('destination', 'destination@example.test')
        self.owner.max_channels = self.owner.max_playlists = 1
        self.owner.save(update_fields=['max_channels', 'max_playlists'])
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.dispatch = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))
        self.enterContext(mock.patch('download.broker_room.download_message_room', return_value=10))

    def restore(self, data, *, preview=False, status=200):
        url = '/api/appsettings/restore/?recover_legacy=1' + ('&dry_run=1' if preview else '')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status, response.content)
        return response.json()['summary' if status == 200 else 'error']

    def test_both_formats_refuse_each_limit_before_any_write_or_notification(self):
        config = UserConfig.objects.create(user=self.owner, volume=37)
        for section, key in (('channels', 'channel_id'), ('playlists', 'playlist_id')):
            data = {
                'app': 'soundwave', 'schema_version': 1, 'exported_at': '2026-01-01T00:00:00Z',
                'user_config': {'volume': 81}, 'audio': [{'youtube_id': 'song'}],
                'channels': [{'channel_id': 'channel'}], 'playlists': [{'playlist_id': 'list'}],
                'smart_playlists': [{'name': 'Smart'}],
            }
            data[section].append({key: 'extra'})
            multipart = backup_format.pack(data, backup._section_limits(), backup.MAX_PART_BYTES, backup.MAX_PARTS)
            for payload in (data, multipart):
                for preview in (True, False):
                    with (
                        self.subTest(section=section, version=payload['schema_version'], preview=preview),
                        transaction.atomic(),
                    ):
                        error = self.restore(payload, preview=preview, status=403)
                        self.assertIn(section[:-1], error.lower())
                        self.assertIn('needs 2', error)
                        self.assertIn('room for 1', error)
                        self.assertEqual(UserConfig.objects.get(pk=config.pk).updated_at, config.updated_at)
                        for model in (Channel, Playlist, SmartPlaylist, Audio, DownloadQueue):
                            self.assertFalse(model.objects.exists(), model.__name__)
                        self.dispatch.assert_not_called()

    def test_exact_fit_skips_invalid_legacy_channels_and_counts_only_this_owner(self):
        other = Account.objects.create_user('source', 'source@example.test')
        Channel.objects.create(owner=other, channel_id='C', channel_name='Other')
        Playlist.objects.create(owner=other, playlist_id='P', title='Other')
        data = {
            'app': 'soundwave', 'schema_version': 1,
            'channels': [{'channel_id': 'invalid id'}, {'channel_id': 'C', 'subscribed': False}],
            'playlists': [{'playlist_id': 'P', 'playlist_type': 'custom'}],
            'smart_playlists': [{'name': 'Smart'}],
        }
        preview = self.restore(data, preview=True)
        self.assertEqual((preview['channels_new'], preview['playlists_new']), (1, 1))
        self.assertIn('Channels with invalid IDs will be skipped.', preview['warnings'])
        self.assertIn('invalidChannels', preview['warning_codes'])
        self.assertEqual([backup.RESTORE_WARNINGS[code] for code in preview['warning_codes']], preview['warnings'])
        summary = self.restore(data)
        self.assertEqual((summary['channels_created'], summary['playlists_created']), (1, 1))
        self.assertEqual(summary['smart_playlists_created'], 1)
        self.assertFalse(Channel.objects.get(owner=self.owner).subscribed)
        self.assertEqual(Playlist.objects.get(owner=self.owner).playlist_type, 'custom')

    def test_v2_only_needs_room_for_missing_keys_in_a_partially_full_account(self):
        self.owner.max_channels = self.owner.max_playlists = 2
        self.owner.save(update_fields=['max_channels', 'max_playlists'])
        Channel.objects.create(owner=self.owner, channel_id='keep', channel_name='Here', subscribed=False)
        Playlist.objects.create(owner=self.owner, playlist_id='keep', title='Here', playlist_type='custom')
        data = {
            'app': 'soundwave', 'schema_version': 1, 'exported_at': '2026-01-01T00:00:00Z',
            'user_config': {}, 'audio': [], 'smart_playlists': [],
            'channels': [{'channel_id': 'keep', 'subscribed': True}, {'channel_id': 'new'}],
            'playlists': [{'playlist_id': 'keep', 'title': 'There'}, {'playlist_id': 'new'}],
        }
        multipart = backup_format.pack(data, backup._section_limits(), backup.MAX_PART_BYTES, backup.MAX_PARTS)
        preview = self.restore(multipart, preview=True)
        for section in ('channels', 'playlists'):
            self.assertEqual((preview[f'{section}_total'], preview[f'{section}_new']), (2, 1))
        result = self.restore(multipart)
        self.assertEqual((result['channels_created'], result['playlists_created']), (1, 1))
        self.assertFalse(Channel.objects.get(channel_id='keep').subscribed)
        self.assertEqual(Playlist.objects.get(playlist_id='keep').title, 'Here')

    def test_existing_keys_can_be_reimported_above_lowered_limits_but_new_keys_cannot(self):
        for key in ('first', 'second'):
            Channel.objects.create(owner=self.owner, channel_id=key, channel_name=key, subscribed=False)
            Playlist.objects.create(owner=self.owner, playlist_id=key, title=key, playlist_type='custom')
        exported = self.client.post('/api/appsettings/backup/').json()
        preview = self.restore(exported, preview=True)
        self.assertEqual((preview['channels_new'], preview['playlists_new']), (0, 0))
        result = self.restore(exported)
        self.assertEqual((result['channels_created'], result['playlists_created']), (0, 0))
        for section, key in (('channels', 'channel_id'), ('playlists', 'playlist_id')):
            data = {**exported, section: [*exported[section], {key: 'next'}]}
            self.restore(data, preview=True, status=403)
            self.restore(data, status=403)
        self.assertEqual(Channel.objects.filter(subscribed=False).count(), 2)
        self.assertEqual(Playlist.objects.filter(playlist_type='custom').count(), 2)

    def test_apply_rereads_limits_under_lock_after_a_successful_preview(self):
        data = {'app': 'soundwave', 'schema_version': 1, 'channels': [{'channel_id': 'new'}]}
        self.assertEqual(self.restore(data, preview=True)['channels_new'], 1)
        Account.objects.filter(pk=self.owner.pk).update(max_channels=0)
        self.restore(data, status=403)
        self.assertFalse(Channel.objects.exists())

    def test_admin_queue_exemption_does_not_waive_subscription_limits(self):
        self.owner.is_admin = True
        self.owner.save(update_fields=['is_admin'])
        Playlist.objects.create(owner=self.owner, playlist_id='local', title='Local', playlist_type='custom')
        data = {'app': 'soundwave', 'schema_version': 1, 'playlists': [{'playlist_id': 'new'}]}
        self.restore(data, preview=True, status=403)
        self.restore(data, status=403)
        self.assertEqual(Playlist.objects.get().playlist_id, 'local')


class BackupBoundaryTests(TestCase):
    """SW-005. Exercise the actual downloaded bytes and both restore modes."""

    @classmethod
    def setUpTestData(cls):
        cls.source = Account.objects.create_user('source', 'source@example.invalid')
        cls.target = Account.objects.create_user('target', 'target@example.invalid')

    def setUp(self):
        self.writer = APIClient()
        self.writer.force_authenticate(self.source)
        self.reader = APIClient()
        self.reader.force_authenticate(self.target)
        self.delay = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))

    def _export(self, version):
        response = self.writer.post('/api/appsettings/backup/')
        self.assertEqual(response.status_code, 200, response.content[:250])
        self.assertEqual(response.json()['schema_version'], version)
        return response

    def _restore(self, data, query='dry_run=1', refused=False):
        options = {'content_type': 'application/json'} if isinstance(data, bytes) else {'format': 'json'}
        response = self.reader.post('/api/appsettings/restore/?' + query, data, **options)
        if refused:
            self.assertIn(response.status_code, (400, 413), response.content[:250])
            return
        self.assertEqual(response.status_code, 200, response.content[:250])
        return response.json()['summary']

    def _assert_empty(self):
        for model in (Audio, Playlist, SmartPlaylist, Channel, DownloadQueue):
            self.assertFalse(model.objects.filter(owner=self.target).exists(), model.__name__)
        self.delay.assert_not_called()

    @staticmethod
    def _rules(count):
        return [
            {'field': 'year', 'operator': 'between', 'value': str(1900 + i), 'value_2': str(2000 + i)}
            for i in range(count)
        ]

    def test_export_5000_then_5001_tracks_previews_every_id(self):
        published = timezone.now()
        Audio.objects.bulk_create([
            Audio(owner=self.source, youtube_id=f'{i:011}', title='Song', channel_id='UC', channel_name='C',
                  duration=10, file_size=0, published_date=published)
            for i in range(5000)
        ], batch_size=250)
        legacy = self._export(1)
        self.assertEqual(self._restore(legacy.content)['audio_new'], 5000)
        _make_audio(self.source, 'YT_last0001', 'Ultimul cântec')
        multipart = self._export(2)
        self.assertEqual(self._restore(multipart.content)['downloads_to_enqueue'], 5001)
        self._assert_empty()

    def test_legacy_and_recovery_entity_limits_are_inclusive(self):
        # Give the destination room for the largest valid recovery file.
        self.target.max_playlists = 1000
        self.target.max_channels = 2000
        self.target.save(update_fields=['max_playlists', 'max_channels'])
        for section, key, cap in (
            ('audio', 'youtube_id', 5000), ('playlists', 'playlist_id', 500),
            ('smart_playlists', 'name', 200), ('channels', 'channel_id', 1000),
        ):
            with self.subTest(section=section):
                records = [{key: f'id_{i}'} for i in range(cap * 2 + 1)]
                for limit, query in ((cap, 'dry_run=1'), (2 * cap, 'dry_run=1&recover_legacy=1')):
                    data = {'schema_version': 1, 'app': 'soundwave', section: records[:limit]}
                    self.assertEqual(self._restore(data, query)[section + '_total'], limit)
                    data[section].append(records[limit])
                    self._restore(data, query, refused=True)
        self._assert_empty()

    def test_membership_limit_is_aggregate_across_playlists(self):
        tracks = [{'youtube_id': f'v{i}'} for i in range(4000)]
        items = [{**track, 'position': i} for i, track in enumerate(tracks)]
        for count, query in ((5, 'dry_run=1'), (10, 'dry_run=1&recover_legacy=1')):
            with self.subTest(memberships=count * len(items)):
                lists = [{'playlist_id': f'list{i}', 'items': items} for i in range(count)]
                data = {'schema_version': 1, 'app': 'soundwave', 'audio': tracks, 'playlists': lists}
                self.assertEqual(self._restore(data, query)['playlists_new'], count)
                lists.append({'playlist_id': 'one_more', 'items': items[:1]})
                self._restore(data, query, refused=True)
        self._assert_empty()

    def test_actual_multibyte_file_at_five_mib_then_one_byte_over(self):
        limit = 5 * 1024 * 1024
        first = Playlist.objects.create(owner=self.source, playlist_id='PL_1', title='Șir 🎧')
        second = Playlist.objects.create(owner=self.source, playlist_id='PL_2', title='Music')
        with mock.patch('appsettings.backup.timezone.now', return_value=timezone.now()):
            room = limit - len(self._export(1).content)
            # Split the UTF-8 text across records. Each record fits comfortably in one part.
            first.description = '🎧' * (room // 8)
            second.description = first.description + 'x' * (room % 8)
            first.save()
            second.save()
            legacy = self._export(1)
            self.assertEqual(len(legacy.content), limit)
            self.assertEqual(self._restore(legacy.content)['playlists_new'], 2)
            second.description += 'x'
            second.save()
            multipart = self._export(2)
        self._restore(multipart.content, query='')
        self.assertEqual(Playlist.objects.get(owner=self.target, playlist_id='PL_2').description, second.description)
        # A single record cannot be split. Its JSON wrapper must also fit.
        second.description = '🎧' * (limit // 4)
        second.save()
        self.assertIn(self.writer.post('/api/appsettings/backup/').status_code, (400, 413))

    def test_total_byte_limit_for_legacy_recovery(self):
        lists = [{'description': '', 'playlist_id': f'PL_{i}'} for i in range(5)]
        data = {'app': 'soundwave', 'playlists': lists, 'schema_version': 1}

        def encoded():
            return json.dumps(data, separators=(',', ':')).encode('utf-8')

        limit = 20 * 1024 * 1024
        space, remainder = divmod(limit - len(encoded()), len(lists))
        for i, item in enumerate(lists):
            item['description'] = 'x' * (space + (i < remainder))
        query = 'dry_run=1&recover_legacy=1'
        self.assertEqual(len(encoded()), limit)
        self.assertEqual(self._restore(encoded(), query)['playlists_new'], len(lists))
        lists[-1]['description'] += 'x'
        self._restore(encoded(), query, refused=True)
        self._assert_empty()

    def test_export_preserves_membership_order_and_all_fifty_and_fifty_one_rules(self):
        playlist = Playlist.objects.create(owner=self.source, playlist_id='PL_mix', title='Mix', playlist_type='custom')
        expected = [('YT_second01', 2), ('YT_first001', 7), ('YT_third001', 7)]
        for video, position in [expected[1], expected[0], expected[2]]:
            track = _make_audio(self.source, video, 'Muzică 🎵')
            PlaylistItem.objects.create(playlist=playlist, audio=track, position=position)
        for n in (50, 51):
            response = self.writer.post('/api/playlist/smart/', {
                'name': f'Years {n}', 'match_mode': 'any', 'order_by': '-rating', 'rules': self._rules(n),
            }, format='json')
            self.assertEqual(response.status_code, 201, response.content[:250])
            exported = self._export(1 if n == 50 else 2)
        self.assertTrue(exported.json()['omissions'])
        preview = self._restore(exported.content)
        self.assertEqual(preview['smart_playlists_new'], 2)
        self._assert_empty()
        with self.captureOnCommitCallbacks(execute=True):
            summary = self._restore(exported.content, query='')
        self.assertEqual(summary['playlist_items_created'], 3)
        restored = Playlist.objects.get(owner=self.target, playlist_id='PL_mix')
        memberships = restored.items.order_by('position', 'id').values_list('audio__youtube_id', 'position')
        self.assertEqual(list(memberships), expected)
        self.assertFalse(restored.items.exclude(audio__owner=self.target).exists())
        for n in (50, 51):
            smart = SmartPlaylist.objects.get(owner=self.target, name=f'Years {n}')
            self.assertEqual((smart.match_mode, smart.order_by), ('any', '-rating'))
            rules = smart.rules.order_by('order').values('field', 'operator', 'value', 'value_2')
            self.assertEqual(list(rules), self._rules(n))
        self.assertEqual(self.delay.call_count, 3)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self._restore(exported.content, query='')['smart_playlists_created'], 0)
        self.assertEqual(self.delay.call_count, 3)

    def test_old_file_with_fifty_one_rules_needs_explicit_recovery(self):
        smart = {'name': 'Years', 'rules': self._rules(51)}
        data = {'schema_version': 1, 'app': 'soundwave', 'smart_playlists': [smart]}
        self._restore(data, refused=True)
        self._restore(data, query='', refused=True)
        preview = self._restore(data, query='dry_run=1&recover_legacy=1')
        self.assertTrue(preview['legacy_recovery'])
        self._assert_empty()
        self._restore(data, query='recover_legacy=1')
        saved = SmartPlaylist.objects.get(owner=self.target, name='Years')
        self.assertEqual(list(saved.rules.values('field', 'operator', 'value', 'value_2')), smart['rules'])

    def test_preview_reports_legacy_fallbacks_and_existing_rule_conflicts(self):
        SmartPlaylist.objects.create(owner=self.target, name='Keep')
        data = {
            'schema_version': 1, 'app': 'soundwave', 'channels': [{'channel_id': 'UC', 'sync_depth': 42}],
            'user_config': {'volume': 'loud'}, 'smart_playlists': [{'name': 'Keep', 'rules': self._rules(2)}],
        }
        preview = self._restore(data)
        self.assertEqual(preview['smart_playlists_new'], 0)
        self.assertEqual(len(preview['warnings']), 3)
        self.assertFalse(Channel.objects.filter(owner=self.target).exists())
        self.assertFalse(SmartPlaylist.objects.get(owner=self.target).rules.exists())
        self.delay.assert_not_called()

    def test_multipart_sequence_and_references_are_checked_even_with_a_matching_checksum(self):
        for key in ('A', 'B'):
            _make_audio(self.source, key, key)
        with mock.patch('appsettings.backup.MAX_AUDIO', 1):
            bundle = self._export(2).json()
            first, second, settings = bundle['parts']
            for parts in (
                [first, first, settings], [second, first, settings],
                [first, {**second, 'records': first['records']}, settings],
                [first, second, {'id': 'audio:3', 'records': [{'youtube_id': 'C'}]}, settings],
            ):
                manifest = {key: value for key, value in bundle.items() if key != 'checksum'}
                manifest['parts'] = parts
                canonical = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
                manifest['checksum'] = hashlib.sha256(canonical.encode()).hexdigest()
                self._restore(manifest, query='', refused=True)
        self._assert_empty()

    def test_manifest_matches_non_system_definitions_and_excludes_other_owners(self):
        Channel.objects.create(owner=self.source, channel_id='UC_paused', subscribed=False)
        SmartPlaylist.objects.create(owner=self.source, name='Built in', is_system=True)
        counts = self.writer.get('/api/appsettings/backup/').json()['library']
        data = self._export(1).json()
        self.assertEqual(counts['channels'], len(data['channels']))
        self.assertFalse(data['channels'][0]['subscribed'])
        self.assertEqual(counts['smart_playlists'], 0)
        self.assertEqual(data['smart_playlists'], [])
        playlist = Playlist.objects.create(owner=self.source, playlist_id='PL', title='List')
        other = _make_audio(self.target, 'OTHER', 'Private track')
        PlaylistItem.objects.create(playlist=playlist, audio=other)
        response = self.writer.post('/api/appsettings/backup/')
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(other.youtube_id.encode(), response.content)

    def test_reference_and_value_errors_fail_before_preview_or_writes(self):
        data = {'schema_version': 1, 'app': 'soundwave', 'audio': [{'youtube_id': 'A'}]}
        for changes in (
            {'playlists': [{'playlist_id': 'PL', 'items': [{'youtube_id': 'missing'}]}]},
            {'playlists': [{'playlist_id': 'PL', 'items': [{'youtube_id': 'A'}] * 2}]},
            {'channels': [{'channel_id': 'UC', 'auto_download': 'false'}]},
            {'audio': [{'youtube_id': 'A', 'title': 'x' * 501}]},
            {'audio': [{'youtube_id': 'A'}, {'youtube_id': 'A'}]},
            {'smart_playlists': [{'name': 'Trim', 'rules': [
                {'field': 'title', 'operator': 'contains', 'value': ' trailing '},
            ]}]},
        ):
            with self.subTest(section=next(iter(changes))):
                self._restore({**data, **changes}, refused=True)
                self._restore({**data, **changes}, query='', refused=True)
        self._restore(b'{"schema_version":1,"app":"soundwave","audio":[],"audio":[]}', query='', refused=True)
        self._assert_empty()

    def test_multipart_total_includes_its_manifest_and_part_wrappers(self):
        smart = SmartPlaylist.objects.create(owner=self.source, name='Years')
        smart.replace_rules(self._rules(51))
        with mock.patch('appsettings.backup.timezone.now', return_value=timezone.now()):
            payload = self._export(2).content
            with mock.patch('appsettings.backup.MAX_BACKUP_BYTES', len(payload)):
                self.assertEqual(self._export(2).content, payload)
                self.assertEqual(self._restore(payload)['smart_playlists_new'], 1)
            with mock.patch('appsettings.backup.MAX_BACKUP_BYTES', len(payload) - 1):
                self.assertEqual(self.writer.post('/api/appsettings/backup/').status_code, 413)
                self._restore(payload, query='', refused=True)
        self._assert_empty()

    def test_export_rejects_unrepresentable_rule_sets(self):
        smart = SmartPlaylist.objects.create(owner=self.source, name='Ranges')
        smart.replace_rules(self._rules(100))
        self.assertEqual(self._restore(self._export(2).content)['smart_playlists_new'], 1)
        extra = SmartPlaylistRule.objects.create(smart_playlist=smart, order=100, **self._rules(1)[0])
        response = self.writer.post('/api/appsettings/backup/')
        self.assertIn(response.status_code, (400, 413))
        extra.delete()
        smart.rules.filter(order=99).update(operator='contains')
        self.assertEqual(self.writer.post('/api/appsettings/backup/').status_code, 400)
        self._assert_empty()

    def test_incomplete_duplicate_and_altered_parts_never_reach_apply(self):
        _make_audio(self.source, 'YT_valid001', 'Song')
        smart = SmartPlaylist.objects.create(owner=self.source, name='Years')
        smart.replace_rules(self._rules(51))
        bundle = self._export(2).json()
        parts = bundle['parts']
        ids = [part['id'] for part in parts]
        self.assertEqual(ids, [part['id'] for part in self._export(2).json()['parts']])
        self.assertEqual(len(set(ids)), len(parts))
        self.assertGreater(len(parts), 1)
        # Lower only the part limit so the checksum is still valid at the boundary.
        with mock.patch('appsettings.backup.MAX_PARTS', len(parts)):
            self._restore(bundle)
        with mock.patch('appsettings.backup.MAX_PARTS', len(parts) - 1):
            self._restore(bundle, refused=True)
            self.assertIn(self.writer.post('/api/appsettings/backup/').status_code, (400, 413))
        for label, broken in (
            ('missing', parts[:-1]), ('duplicate', parts + parts[:1]),
        ):
            with self.subTest(label=label):
                damaged = {**bundle, 'parts': broken}
                self._restore(damaged, refused=True)
                self._restore(damaged, query='', refused=True)
        # A valid metadata change should fail only because the checksum is stale.
        audio = next(part for part in parts if part['id'] == 'audio:1')
        audio['records'][0]['title'] = 'Changed'
        self._restore(bundle, refused=True)
        self._restore(bundle, query='', refused=True)
        self._assert_empty()


class MalformedRestoreTests(TestCase):
    """Values no export can produce get a clean refusal, with nothing half restored."""

    VALID_TRACK = {'youtube_id': 'abcdefghij1', 'title': 'Track'}

    def setUp(self):
        self.user = Account.objects.create_user('malformed_u', 'malformed@test.local', 'Malformedpw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _restore(self, **sections):
        envelope = {'schema_version': 1, 'app': 'soundwave', 'channels': [], 'playlists': [], 'smart_playlists': []}
        with mock.patch('task.tasks.download_audio_task.delay'):
            return self.client.post('/api/appsettings/restore/', {**envelope, **sections}, format='json')

    def _assert_refused_with_nothing_restored(self, response):
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(Audio.objects.filter(owner=self.user).count(), 0)
        self.assertEqual(Playlist.objects.filter(owner=self.user).count(), 0)

    def test_an_impossible_date_falls_back_like_any_other_unusable_date(self):
        impossible = {**self.VALID_TRACK, 'published_date': '2026-13-45T00:00:00', 'last_played': '2026-02-31T25:61:00'}

        response = self._restore(audio=[impossible])

        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(Audio.objects.get(owner=self.user).last_played)

    def test_out_of_range_numbers_are_refused(self):
        for field in ('year', 'duration', 'play_count'):
            with self.subTest(field):
                self._assert_refused_with_nothing_restored(
                    self._restore(audio=[self.VALID_TRACK, {'youtube_id': 'abcdefghij2', field: 10 ** 30}])
                )

    @skipUnless(connection.vendor == 'postgresql', 'SQLite stores these without complaint')
    def test_text_postgresql_cannot_store_is_refused(self):
        cases = {
            'too long': {'audio': [{**self.VALID_TRACK, 'title': 'x' * 5000}]},
            'NUL byte': {'audio': [{**self.VALID_TRACK, 'title': 'a\u0000b'}]},
            'playlist title': {'playlists': [{'playlist_id': 'PLaaaaaaaa', 'title': 't' * 5000}]},
        }
        for label, sections in cases.items():
            with self.subTest(label):
                self._assert_refused_with_nothing_restored(self._restore(**sections))


class LegacyPageSizeTests(TestCase):
    """`items_per_page` drives no list any more, but older backups and clients still carry it."""

    BACKUP_URL = '/api/appsettings/backup/'
    RESTORE_URL = '/api/appsettings/restore/'
    SETTINGS_URL = '/api/user/config/'
    LEGACY_FIELD = 'items_per_page'
    MODEL_DEFAULT = 50
    OLD_VALUE = 25
    OLD_BACKUP = {'schema_version': 1, 'app': 'soundwave', 'user_config': {LEGACY_FIELD: OLD_VALUE, 'theme': 'green'}}

    def setUp(self):
        self.owner = Account.objects.create_user(username='keeper', email='keeper@example.com', password='x')
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)

    def stored(self):
        return UserConfig.objects.get(user=self.owner).items_per_page

    def test_an_old_backup_is_previewed_restored_and_exported_again_with_its_value(self):
        preview = self.client.post(f'{self.RESTORE_URL}?dry_run=1', self.OLD_BACKUP, format='json')
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertFalse(UserConfig.objects.filter(user=self.owner, items_per_page=self.OLD_VALUE).exists())

        restored = self.client.post(self.RESTORE_URL, self.OLD_BACKUP, format='json')
        self.assertEqual(restored.status_code, 200, restored.content)
        self.assertEqual(self.stored(), self.OLD_VALUE)

        exported = self.client.post(self.BACKUP_URL).json()
        self.assertEqual(exported['user_config'][self.LEGACY_FIELD], self.OLD_VALUE)
        self.assertEqual(exported['user_config']['theme'], 'green')

    def test_a_backup_without_the_value_restores_and_leaves_the_stored_one(self):
        backup = {'schema_version': 1, 'app': 'soundwave', 'user_config': {'theme': 'green'}}

        self.assertEqual(self.client.post(self.RESTORE_URL, backup, format='json').status_code, 200)

        self.assertEqual(self.stored(), self.MODEL_DEFAULT)

    def test_an_older_client_still_loads_and_saves_settings_that_carry_the_value(self):
        loaded = self.client.get(self.SETTINGS_URL)
        self.assertEqual(loaded.status_code, 200)
        self.assertEqual(loaded.json()[self.LEGACY_FIELD], self.MODEL_DEFAULT)

        saved = self.client.post(self.SETTINGS_URL, {**loaded.json(), self.LEGACY_FIELD: self.OLD_VALUE}, format='json')
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(self.stored(), self.OLD_VALUE)

    def test_the_current_client_saves_a_supported_setting_without_sending_or_losing_the_value(self):
        UserConfig.objects.update_or_create(user=self.owner, defaults={'items_per_page': self.OLD_VALUE})

        saved = self.client.post(self.SETTINGS_URL, {'volume': 35}, format='json')

        self.assertEqual(saved.status_code, 200, saved.content)
        config = UserConfig.objects.get(user=self.owner)
        self.assertEqual((config.volume, config.items_per_page), (35, self.OLD_VALUE))

    def test_page_boundaries_do_not_follow_the_stored_value(self):
        UserConfig.objects.update_or_create(user=self.owner, defaults={'items_per_page': 1})
        for number in range(3):
            _make_audio(self.owner, f'YT_page{number:04d}', f'Track {number}')

        listed = self.client.get('/api/audio/list/')

        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()['data']), 3)

    def test_the_admin_form_no_longer_offers_it(self):
        from user.admin_users import UserConfigAdmin

        offered = [name for _title, options in UserConfigAdmin.fieldsets for name in options['fields']]

        self.assertNotIn(self.LEGACY_FIELD, offered)


class AppConfigContractTests(TestCase):
    """FIX-004: the configuration endpoint reports what this installation and this account use."""

    CONFIG_URL = '/api/appsettings/config/'

    def setUp(self):
        self.owner = Account.objects.create_user('config_reader', 'config_reader@test.local', 'Configpw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def reported(self):
        response = self.client.get(self.CONFIG_URL)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_a_fresh_account_sees_the_running_version_and_the_application_default_quality(self):
        from config.version import APP_VERSION
        from task.tasks import _DEFAULT_QUALITY

        config = self.reported()

        self.assertEqual(config['version'], APP_VERSION)
        self.assertEqual(config['audio_quality'], 'original')
        self.assertEqual(config['audio_quality'], _DEFAULT_QUALITY)
        self.assertEqual(set(config), {'app_name', 'version', 'sw_host', 'audio_quality', 'auto_update_ytdlp'})

    def test_the_quality_is_the_callers_own_download_preference(self):
        UserConfig.objects.update_or_create(user=self.owner, defaults={'audio_quality': 'high'})
        stranger = Account.objects.create_user('other_reader', 'other_reader@test.local', 'Otherpw_2026!')
        UserConfig.objects.update_or_create(user=stranger, defaults={'audio_quality': 'low'})

        self.assertEqual(self.reported()['audio_quality'], 'high')

    def test_no_runtime_updater_is_ever_reported_as_enabled(self):
        from django.conf import settings

        with mock.patch.dict('os.environ', {'SW_AUTO_UPDATE_YTDLP': 'true'}):
            self.assertIs(self.reported()['auto_update_ytdlp'], False)
        self.assertFalse(hasattr(settings, 'SW_AUTO_UPDATE_YTDLP'))

    def test_the_configuration_is_for_signed_in_callers(self):
        self.assertIn(APIClient().get(self.CONFIG_URL).status_code, (401, 403))
