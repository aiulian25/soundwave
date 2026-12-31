"""SW-002. Exercise the standalone importer against Django's PostgreSQL test database."""
import hashlib
import runpy
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest import mock, skipUnless

from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, connections
from django.db.utils import ConnectionHandler
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from audio.models_artwork import ArtistInfo
from audio.models_export import ExportJob
from audio.models_local import LocalAudio
from audio.models_playback_sync import PlaybackSession
from channel.models import Channel
from playlist.models import Playlist
from stats.models import Achievement
from user.models import Account, Passkey


SCRIPT = Path(__file__).resolve().parents[3] / 'scripts/migrate_sqlite_to_pg.py'


@skipUnless(connection.vendor == 'sqlite', 'Exercises the default SQLite fallback')
class MigrationDestinationTests(SimpleTestCase):
    def test_sqlite_destination_is_refused_before_opening_source(self):
        helper = runpy.run_path(str(SCRIPT))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'missing.sqlite3'
            with self.assertRaisesRegex(helper['MigrationRefused'], 'must be PostgreSQL'):
                helper['migrate'](path)
            self.assertFalse(path.exists())


def build_snapshots(folder):
    """Use real migrations and ORM defaults. Keep this alias out of the test runner's databases."""
    alias = 'sw002_sqlite'
    path = folder / 'library.sqlite3'
    config = ConnectionHandler({'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': path}})
    with mock.patch.dict(connections.databases, {alias: config.settings['default']}):
        try:
            call_command('migrate', database=alias, interactive=False, verbosity=0, skip_checks=True)
            with connections[alias].cursor() as cursor:
                cursor.execute('VACUUM INTO %s', [str(folder / 'empty.sqlite3')])
            owner = Account.objects.using(alias).create(pk=41, username='listener', email='listen@example.invalid')
            channel = Channel.objects.using(alias).create(pk=71, owner=owner, channel_id='fixture', channel_name='Mix')
            ArtistInfo.objects.using(alias).create(channel=channel, tags=['muzică'], metadata_fetched=True)
            PlaybackSession.objects.using(alias).create(user=owner, youtube_id='clip', position=12.5)
            LocalAudio.objects.using(alias).create(pk=81, owner=owner, title='Mix', file='mix.wav', file_size=123)
            Achievement.objects.using(alias).create(user=owner, achievement_type='tracks_10', seen=True)
            Passkey.objects.using(alias).create(pk=31, user=owner, credential_id='fixture', sign_count=7)
            playlist = Playlist.objects.using(alias).create(owner=owner, title='List', playlist_id='fixture')
            ExportJob.objects.using(alias).create(owner=owner, playlist=playlist)
            permission = Permission.objects.using(alias).get(codename='add_passkey')
            owner.user_permissions.through.objects.using(alias).create(account=owner, permission=permission)
        finally:
            connections[alias].close()
            del connections[alias]


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL locks, deferred constraints and sequences')
class MigrationPreflightTests(TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        build_snapshots(cls.folder)
        helper = runpy.run_path(str(SCRIPT))
        cls.migrate = staticmethod(helper['migrate'])
        cls.refused = helper['MigrationRefused']
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        # Wait for existing VACUUM/ANALYZE work once, outside the importer's
        # savepoints. Hold its lock mode until TestCase rolls back the class.
        # Ordinary writers can still enter and must be refused by the importer.
        with connection.cursor() as cursor:
            tables = connection.introspection.table_names(cursor)
            names = ', '.join(connection.ops.quote_name(name) for name in sorted(tables))
            cursor.execute('SHOW lock_timeout')
            previous = cursor.fetchone()[0]
            cursor.execute("SET LOCAL lock_timeout = '10s'")
            cursor.execute(f'LOCK TABLE {names} IN SHARE UPDATE EXCLUSIVE MODE')
            cursor.execute("SELECT set_config('lock_timeout', %s, true)", [previous])

    def test_maintenance_is_excluded_but_importer_still_refuses_a_writer(self):
        other = connection.copy()
        try:
            other.set_autocommit(False)
            with other.cursor() as cursor:
                for table in ('auth_permission', 'audio_audio'):
                    with self.assertRaises(DatabaseError) as conflict:
                        cursor.execute(f'LOCK TABLE {table} IN SHARE UPDATE EXCLUSIVE MODE NOWAIT')
                    self.assertEqual(conflict.exception.__cause__.sqlstate, '55P03')
                    other.rollback()
                cursor.execute('LOCK TABLE audio_audio IN ROW EXCLUSIVE MODE NOWAIT')
                with CaptureQueriesContext(connection) as queries, self.assertRaises(DatabaseError) as busy:
                    self.migrate(self.source)
                self.assertEqual(busy.exception.__cause__.sqlstate, '55P03')
                self.assertTrue(any('IN SHARE ROW EXCLUSIVE MODE NOWAIT' in q['sql'] for q in queries))
                self.assertFalse(Account.objects.exists())
        finally:
            other.close()
        self.migrate(self.source)
        self.assertTrue(Account.objects.filter(pk=41).exists())

    def setUp(self):
        self.source = self.folder / 'test.sqlite3'
        shutil.copyfile(self.folder / 'library.sqlite3', self.source)

    def edit_source(self, sql):
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript(sql)

    def test_empty_snapshot_accepts_only_framework_seed_data(self):
        self.migrate(self.folder / 'empty.sqlite3')
        self.assertFalse(Account.objects.exists())
        self.assertTrue(Permission.objects.filter(codename='add_passkey').exists())

    def test_populated_destination_refused_before_any_write_even_for_empty_source_table(self):
        Group.objects.create(name='keep')
        with CaptureQueriesContext(connection) as queries, self.assertRaisesRegex(self.refused, 'auth_group'):
            self.migrate(self.source)
        for query in queries:
            self.assertNotIn(query['sql'].split()[0].upper(), {'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'ALTER'})
        self.assertEqual(Group.objects.get().name, 'keep')
        self.assertFalse(Account.objects.exists())

    def test_data_in_another_schema_disqualifies_the_database(self):
        with connection.cursor() as cursor:
            cursor.execute('CREATE SCHEMA sw002_other')
            cursor.execute('CREATE TABLE sw002_other.saved AS SELECT 7 AS value')
            with self.assertRaisesRegex(self.refused, 'dedicated PostgreSQL'):
                self.migrate(self.source)
            cursor.execute('SELECT value FROM sw002_other.saved')
            self.assertEqual(cursor.fetchall(), [(7,)])
        self.assertFalse(Account.objects.exists())

    def test_extra_permission_is_not_framework_seed_data(self):
        content_type = Permission.objects.get(codename='add_passkey').content_type
        Permission.objects.create(content_type=content_type, name='Keep', codename='keep')
        with self.assertRaisesRegex(self.refused, 'auth_permission'):
            self.migrate(self.source)
        self.assertTrue(Permission.objects.filter(codename='keep').exists())
        self.assertFalse(Account.objects.exists())

    def test_copies_non_id_keys_related_rows_and_real_next_inserts(self):
        # Generated permission IDs are installation-specific, and deleted IDs must stay reserved.
        self.edit_source("""
            UPDATE auth_permission SET id = 9001 WHERE codename = 'add_passkey';
            UPDATE user_account_user_permissions SET permission_id = 9001;
            UPDATE sqlite_sequence SET seq = 99 WHERE name = 'audio_localaudio';
        """)
        original = hashlib.sha256(self.source.read_bytes()).digest()
        self.migrate(self.source)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).digest(), original)
        owner = Account.objects.get(pk=41)
        self.assertEqual(owner.user_permissions.get().codename, 'add_passkey')
        self.assertEqual(ArtistInfo.objects.get(pk=71).channel.owner, owner)
        self.assertEqual(ArtistInfo.objects.get().tags, ['muzică'])
        self.assertTrue(ArtistInfo.objects.get().metadata_fetched)
        self.assertEqual(PlaybackSession.objects.get(pk=41).position, 12.5)
        self.assertEqual(LocalAudio.objects.get(owner=owner).file.name, 'mix.wav')
        self.assertTrue(Achievement.objects.get(user=owner).seen)
        self.assertEqual(Passkey.objects.get(user=owner).sign_count, 7)
        self.assertEqual(ExportJob.objects.get().playlist.owner, owner)
        self.assertEqual(Account.objects.create(username='next', email='next@example.invalid').pk, 42)
        self.assertEqual(LocalAudio.objects.create(owner=owner, file='next.wav', file_size=1).pk, 100)
        self.assertEqual(Passkey.objects.create(user=owner, credential_id='next').pk, 32)

    def test_late_insert_failure_rolls_back_earlier_tables(self):
        original = self.source.read_bytes()
        with connection.cursor() as cursor:
            cursor.execute('ALTER TABLE user_passkey ADD CONSTRAINT fixture_late CHECK (sign_count = 0)')
        with self.assertRaisesRegex(IntegrityError, 'fixture_late'):
            self.migrate(self.source)
        self.assertFalse(Account.objects.exists())
        self.assertFalse(ArtistInfo.objects.exists())
        self.assertFalse(ExportJob.objects.exists())
        self.assertEqual(self.source.read_bytes(), original)

    def test_silently_skipped_insert_fails_count_check_and_rolls_back(self):
        with connection.cursor() as cursor:
            cursor.execute('CREATE RULE omit_passkey AS ON INSERT TO user_passkey DO INSTEAD NOTHING')
        with self.assertRaisesRegex(self.refused, 'Row count mismatch for user_passkey'):
            self.migrate(self.source)
        self.assertFalse(Account.objects.exists())
        self.assertFalse(ArtistInfo.objects.exists())

    def test_late_sequence_failure_rolls_back_data_and_earlier_restarts(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT nextval(pg_get_serial_sequence('user_account', 'id'))")
            expected_next = cursor.fetchone()[0] + 1
        self.edit_source("UPDATE sqlite_sequence SET seq = 9223372036854775807 WHERE name = 'user_passkey'")
        with self.assertRaises(DatabaseError):
            self.migrate(self.source)
        self.assertFalse(Account.objects.exists())
        self.assertFalse(Passkey.objects.exists())
        self.assertEqual(Account.objects.create(username='first', email='first@example.invalid').pk, expected_next)

    def test_incompatible_sources_are_refused_even_when_affected_table_is_empty(self):
        for statement in (
            'ALTER TABLE audio_lyrics ADD COLUMN unexpected TEXT',
            'DROP TABLE audio_lyrics',
            'CREATE TABLE unknown_data (key TEXT PRIMARY KEY)',
            "DELETE FROM django_migrations WHERE app = 'user'",
            'UPDATE audio_artistinfo SET channel_id = 9999',
        ):
            with self.subTest(statement=statement):
                shutil.copyfile(self.folder / 'library.sqlite3', self.source)
                self.edit_source(statement)
                with self.assertRaises(self.refused):
                    self.migrate(self.source)
                self.assertFalse(Account.objects.exists())
