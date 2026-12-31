"""FIX-024: the M4A-only repair command is retired; the maintenance commands that remain are still found.

Run: python manage.py test audio.tests.test_maintenance_commands --settings=config.settings_test
"""
import shutil
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import CommandError, call_command, get_commands
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from audio.models import Audio
from audio.models_local import LocalAudio, LocalAudioPlaylist
from audio.storage_service import lock_storage_owner
from user.models import Account

RETIRED_COMMAND = 'fix_audio_extensions'
RETAINED_COMMANDS = (
    'backfill_chapters', 'backfill_features', 'backfill_loudness', 'channel_failure_report', 'sync_diagnostics',
    'migrate_media_paths', 'rebuild_playlist_counts', 'reconcile_media_sizes', 'reconcile_restore_downloads',
    'remove_orphan_artwork', 'readiness',
)
OPUS_PATH = 'mixed/track.opus'
M4A_SIBLING_PATH = 'mixed/track.m4a'


class RetiredExtensionRepairTests(TestCase):
    def setUp(self):
        self.media_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.media_root)
        settings_override = override_settings(MEDIA_ROOT=str(self.media_root))
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        for relative_path in (OPUS_PATH, M4A_SIBLING_PATH):
            target = self.media_root / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'audio')
        owner = Account.objects.create_user('mixed_formats', 'mixed_formats@test.local', 'Mixedpw_2026!')
        self.track = Audio.objects.create(
            owner=owner, youtube_id='opus_track1', title='Opus', channel_id='c', channel_name='n', duration=1,
            file_path=OPUS_PATH, file_size=5, published_date=timezone.now(),
        )

    def test_the_retired_command_cannot_repoint_a_valid_opus_track_at_its_m4a_sibling(self):
        with self.assertRaises(CommandError):
            call_command(RETIRED_COMMAND, stdout=StringIO())

        self.track.refresh_from_db()
        self.assertEqual(self.track.file_path, OPUS_PATH)
        self.assertNotIn(RETIRED_COMMAND, get_commands())

    def test_the_maintenance_commands_that_remain_are_still_found(self):
        discovered = get_commands()

        for name in RETAINED_COMMANDS:
            with self.subTest(name):
                self.assertIn(name, discovered)


class CoverUpgradeTests(TransactionTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.root))
        self.owner = Account.objects.create_user('legacy', 'legacy@example.test')

    def reconcile(self, *args):
        output = StringIO()
        call_command('reconcile_media_sizes', *args, stdout=output)
        return output.getvalue()

    def test_upgrade_counts_both_historical_cover_fields(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        previous = executor.migrate([('audio', '0017_audio_rating')]).apps
        previous.get_model('audio', 'LocalAudio').objects.create(
            owner_id=self.owner.pk, title='Track', file='song.mp3', file_size=3, cover_art='track.jpg',
        )
        previous.get_model('audio', 'LocalAudioPlaylist').objects.create(
            owner_id=self.owner.pk, title='Mix', cover_image='mix.jpg',
        )
        for name, size in [('song.mp3', 3), ('track.jpg', 17), ('mix.jpg', 19)]:
            (self.root / name).write_bytes(b'x' * size)
        MigrationExecutor(connection).migrate(latest)
        self.reconcile('--apply')
        self.reconcile('--artwork', '--apply')
        self.assertEqual(self.owner.stored_bytes(), 3)
        for kind in ('tracks', 'playlists'):
            self.assertIn('Would update 1', self.reconcile('--local-covers', kind))
        self.assertEqual(self.owner.stored_bytes(), 3)
        for kind in ('tracks', 'playlists'):
            result = self.reconcile('--local-covers', kind, '--apply')
            self.assertIn('Updated 1', result)
            self.assertIn('Updated 0', self.reconcile('--local-covers', kind, '--apply'))
        self.assertEqual(LocalAudio.objects.get().cover_art_size, 17)
        self.assertEqual(LocalAudioPlaylist.objects.get().cover_image_size, 19)
        self.assertEqual(self.owner.stored_bytes(), 39)
        self.assertIn('local_stored_bytes=39', result)

    def test_resume_skips_missing_and_concurrently_replaced_covers(self):
        first = LocalAudioPlaylist.objects.create(owner=self.owner, title='Missing', cover_image='gone', cover_image_size=9)
        second = LocalAudioPlaylist.objects.create(owner=self.owner, title='Replaced', cover_image='old')
        (self.root / 'old').write_bytes(b'old')
        (self.root / 'new').write_bytes(b'replaced')
        args = ('--local-covers', 'playlists', '--apply', '--limit', '1')
        self.assertIn(f'last_pk={first.pk}', self.reconcile(*args))
        first.refresh_from_db()
        self.assertEqual(first.cover_image_size, 9)

        def replace(owner_id):
            LocalAudioPlaylist.objects.filter(pk=second.pk).update(cover_image='new', cover_image_size=8)
            return lock_storage_owner(owner_id)

        with mock.patch('audio.management.commands.reconcile_media_sizes.lock_storage_owner', side_effect=replace):
            result = self.reconcile(*args, '--start-after', str(first.pk))
        self.assertIn('Updated 0', result)
        self.assertIn(f'last_pk={second.pk}', result)
        second.refresh_from_db()
        self.assertEqual((second.cover_image.name, second.cover_image_size), ('new', 8))
