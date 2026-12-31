"""FIX-031. A transferred subscription stays paused until its owner decides what to do."""

from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from appsettings import backup, backup_format
from channel.models import Channel
from playlist.models import Playlist
from task.tasks import INVALID_CHANNEL_FAILURE_THRESHOLD, download_channel_task, update_subscriptions_task
from user.models import Account, UserConfig


class PausedChannelRestoreTests(TestCase):
    channel_id = 'UC_paused'
    detail = f'/api/channel/{channel_id}/'

    def setUp(self):
        self.source = Account.objects.create_user('source', 'source@example.test')
        self.owner = Account.objects.create_user('destination', 'destination@example.test')
        self.owner.max_channels = 1
        self.owner.save(update_fields=['max_channels'])
        self.writer = APIClient()
        self.writer.force_authenticate(self.source)
        self.reader = APIClient()
        self.reader.force_authenticate(self.owner)
        self.sync = self.enterContext(mock.patch('task.tasks.download_channel_task.delay'))
        self.download = self.enterContext(mock.patch('task.tasks.download_audio_task.delay'))

    def export(self, version):
        response = self.writer.post('/api/appsettings/backup/')
        self.assertEqual(response.status_code, 200, response.content[:200])
        self.assertEqual(response.json()['schema_version'], version)
        return response.content

    def restore(self, payload, *, preview=False, status=200):
        url = '/api/appsettings/restore/?recover_legacy=1' + ('&dry_run=1' if preview else '')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.reader.post(url, payload, content_type='application/json')
        self.assertEqual(response.status_code, status, response.content[:250])
        return response.json().get('summary')

    def listed(self):
        return self.reader.get('/api/channel/').json()['data']

    def transfer_pause(self, version):
        source = Channel.objects.create(owner=self.source, channel_id=self.channel_id, channel_name='Music')
        with mock.patch('task.tasks.youtube_session') as session:
            extract = session.return_value.__enter__.return_value.extract_info
            extract.side_effect = ValueError('This channel does not exist (provider diagnostic)')
            for _ in range(INVALID_CHANNEL_FAILURE_THRESHOLD):
                download_channel_task(source.pk)
        source.refresh_from_db()
        self.assertTrue(source.auto_disabled)
        self.assertTrue(source.auto_disabled_reason)
        payload = self.export(version)
        self.assertNotIn(b'provider diagnostic', payload)
        self.assertEqual(self.restore(payload, preview=True)['channels_new'], 1)
        self.assertFalse(self.owner.channels.exists())
        self.assertEqual(self.restore(payload)['channels_created'], 1)
        self.assertFalse(self.owner.can_add_channel)
        update_subscriptions_task()
        self.sync.assert_not_called()
        self.download.assert_not_called()
        rows = self.listed()
        self.assertEqual([row['channel_id'] for row in rows], [self.channel_id])
        row = rows[0]
        self.assertTrue(row['auto_disabled'])
        self.assertEqual(row['auto_disabled_reason'], source.auto_disabled_reason)
        self.assertEqual(row['sync_status'], 'failed')
        self.assertEqual(row['error_message'], '')
        for field in ('subscribed', 'auto_download', 'active'):
            self.assertFalse(row[field], field)
        return payload

    def test_v1_explicit_resume_syncs_once_and_reimport_keeps_the_owners_choice(self):
        payload = self.transfer_pause(1)
        restored = self.owner.channels.get()
        self.assertEqual(self.reader.post(self.detail + 'resume/').status_code, 202)
        self.assertEqual(self.reader.post(self.detail + 'resume/').status_code, 409)
        self.assertEqual(self.restore(payload)['channels_created'], 0)
        restored.refresh_from_db()
        self.assertTrue(restored.active and restored.subscribed and restored.auto_download)
        self.assertFalse(restored.auto_disabled)
        self.assertEqual(restored.auto_disabled_reason, '')
        self.assertTrue(self.source.channels.get().auto_disabled)
        self.sync.assert_called_once_with(restored.pk)

    def test_multipart_pause_can_be_removed_to_free_the_only_slot(self):
        # Trigger the real v2 exporter without changing the one-channel destination.
        Playlist.objects.bulk_create([
            Playlist(owner=self.source, playlist_id=f'P{i}', title='List') for i in range(2)
        ])
        with mock.patch('appsettings.backup.MAX_PLAYLISTS', 1):
            self.transfer_pause(2)
        self.assertEqual(self.reader.delete(self.detail).status_code, 200)
        self.assertTrue(self.owner.can_add_channel)
        self.assertTrue(self.source.channels.get().auto_disabled)
        self.sync.assert_not_called()

    def files(self, channel):
        data = {
            'schema_version': 1, 'app': 'soundwave', 'exported_at': '2026-01-01T00:00:00Z',
            'channels': [{'channel_id': self.channel_id, **channel}], 'user_config': {'volume': 31},
            'audio': [], 'playlists': [], 'smart_playlists': [],
        }
        multipart = backup_format.pack(data, backup._section_limits(), backup.MAX_PART_BYTES, backup.MAX_PARTS)
        return backup_format.encode(data), backup_format.encode(multipart)

    def test_legacy_files_warn_and_allow_owner_review_and_removal_without_guessing_a_pause(self):
        for version, payload in enumerate(self.files({'subscribed': False, 'auto_download': False}), 1):
            with self.subTest(version=version):
                warnings = self.restore(payload, preview=True)['warnings']
                self.assertTrue(any('pause' in w and 'slot' in w for w in warnings), warnings)
                self.assertEqual(self.restore(payload)['channels_created'], 1)
                self.assertEqual(self.listed(), [])
                self.assertFalse(self.owner.can_add_channel)
                row = self.reader.get(self.detail + '?page=1').json()
                self.assertFalse(row['subscribed'] or row['auto_disabled'] or row['auto_download'])
                self.assertEqual(row['auto_disabled_reason'], '')
                self.assertEqual(self.reader.post(self.detail + 'resume/').status_code, 409)
                self.assertEqual(self.writer.delete(self.detail).status_code, 404)
                self.assertEqual(self.reader.delete(self.detail).status_code, 200)
                self.assertTrue(self.owner.can_add_channel)
        self.sync.assert_not_called()

    def test_ordinary_unsubscribed_channel_stays_off_and_does_not_replace_an_existing_pause(self):
        Channel.objects.create(
            owner=self.source, channel_id=self.channel_id, subscribed=False, auto_download=False, active=False,
        )
        payload = self.export(1)
        self.assertEqual(self.restore(payload, preview=True)['warnings'], [])
        self.restore(payload)
        self.assertEqual(self.listed(), [])
        self.assertFalse(self.owner.channels.get().active)
        self.assertEqual(self.reader.post(self.detail + 'resume/').status_code, 409)
        self.owner.channels.update(auto_disabled=True, auto_disabled_reason='Destination reason')
        self.assertEqual(self.restore(payload)['channels_created'], 0)
        self.assertEqual(self.listed()[0]['auto_disabled_reason'], 'Destination reason')
        self.sync.assert_not_called()

    def test_invalid_or_contradictory_pause_is_rejected_before_any_writes(self):
        paused = {'subscribed': False, 'auto_download': False, 'auto_disabled': True}
        for channel in (
            {**paused, 'auto_disabled': 'true'}, {**paused, 'auto_disabled_reason': 4}, {**paused, 'active': 0},
            {**paused, 'subscribed': True}, {**paused, 'auto_download': True}, {**paused, 'active': True},
            {'auto_disabled': True, 'subscribed': False}, {'auto_disabled': True, 'auto_download': False},
            {'auto_disabled': False, 'auto_disabled_reason': 'Conflicting reason'},
        ):
            for version, payload in enumerate(self.files(channel), 1):
                with self.subTest(version=version, channel=channel):
                    self.restore(payload, preview=True, status=400)
                    self.restore(payload, status=400)
        self.assertFalse(self.owner.channels.exists())
        self.assertFalse(UserConfig.objects.filter(user=self.owner).exists())
        self.sync.assert_not_called()
        self.download.assert_not_called()
