"""AUD-12: connection settings keep a password whole, whatever characters it is made of.

Synthetic settings and disposable SQLite files only.

Run: python manage.py test common.tests.test_connection_settings --settings=config.settings_test
"""
import os
import runpy
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
from unittest import TestCase, mock
from urllib.parse import quote

from celery import Celery
from celery.backends.redis import RedisBackend
from django.db.utils import ConnectionHandler, OperationalError
from django.test import SimpleTestCase
from kombu import Connection as BrokerConnection
from kombu.utils.url import parse_url as celery_parse_url
from redis import ConnectionPool
from redis.connection import parse_url as redis_parse_url

import config.settings
from config.settings import REDIS_PORT, _build_database_config, _redis_url

PASSWORD_OF_DELIMITERS = 'p/ss?word#tag@host:5432 %41&=+'
PLAIN_PASSWORD = 'plainPass_123-x'
DATABASE_HOST = 'db.test'
REDIS_HOST = 'redis.test'
CACHE_DATABASE = 1
CELERY_DATABASE = 0
REDIS_CONNECTION_PARTS = ('password', 'host', 'port', 'db')
SECRETS_OF_DELIMITERS = {
    'a slash': 'dummy/secret',
    'a question mark': 'dummy?secret',
    'a hash': 'dummy#secret',
    'a percent sign': 'dummy%secret',
    'a percent sign that looks like an encoding': 'dummy%2Fsecret',
    'all four at once': '/?#%dummy%#?/',
}


def encoded(value):
    return quote(value, safe='')


class DatabaseSettingsTests(SimpleTestCase):
    def database_built_from(self, **environment):
        with mock.patch.dict(os.environ, environment, clear=True):
            return _build_database_config()['default']

    def test_postgres_checks_reused_connections_without_changing_their_lifetime(self):
        for source in (
            {'POSTGRES_HOST': DATABASE_HOST},
            {'DATABASE_URL': f'postgresql://{DATABASE_HOST}/library'},
            {'DATABASE_URL': f'postgres://{DATABASE_HOST}/library'},
        ):
            for age in (None, 0, 120):
                with self.subTest(source=source, age=age):
                    overrides = {} if age is None else {'POSTGRES_CONN_MAX_AGE': str(age)}
                    database = self.database_built_from(**source, **overrides)
                    self.assertEqual(database['ENGINE'], 'django.db.backends.postgresql')
                    self.assertEqual(database['CONN_MAX_AGE'], 60 if age is None else age)
                    self.assertIs(database.get('CONN_HEALTH_CHECKS'), True)

    def test_sqlite_keeps_its_default_connection_policy(self):
        for source in ({}, {'DATABASE_URL': 'sqlite:///library.sqlite3'}):
            with self.subTest(source=source):
                database = self.database_built_from(**source)
                self.assertEqual(database['ENGINE'], 'django.db.backends.sqlite3')
                self.assertNotIn('CONN_MAX_AGE', database)
                self.assertNotIn('CONN_HEALTH_CHECKS', database)

    def test_separate_settings_carry_the_password_as_it_is(self):
        database = self.database_built_from(
            POSTGRES_HOST=DATABASE_HOST, POSTGRES_PORT='6432', POSTGRES_DB='library', POSTGRES_USER='librarian',
            POSTGRES_PASSWORD=PASSWORD_OF_DELIMITERS,
        )

        self.assertEqual(
            (database['HOST'], database['PORT'], database['NAME'], database['USER'], database['PASSWORD']),
            (DATABASE_HOST, '6432', 'library', 'librarian', PASSWORD_OF_DELIMITERS),
        )

    def test_a_percent_encoded_url_is_decoded(self):
        credentials = f'{encoded("li@brarian")}:{encoded(PASSWORD_OF_DELIMITERS)}'
        url = f'postgresql://{credentials}@{DATABASE_HOST}:6432/{encoded("my library")}'

        database = self.database_built_from(DATABASE_URL=url)

        self.assertEqual(
            (database['HOST'], database['PORT'], database['NAME'], database['USER'], database['PASSWORD']),
            (DATABASE_HOST, '6432', 'my library', 'li@brarian', PASSWORD_OF_DELIMITERS),
        )

    def test_a_url_with_a_plain_password_reads_as_before(self):
        url = f'postgresql://soundwave:{PLAIN_PASSWORD}@{DATABASE_HOST}:5432/soundwave'

        database = self.database_built_from(DATABASE_URL=url)

        self.assertEqual(
            (database['HOST'], database['PORT'], database['NAME'], database['USER'], database['PASSWORD']),
            (DATABASE_HOST, '5432', 'soundwave', 'soundwave', PLAIN_PASSWORD),
        )

    def test_a_url_still_takes_priority_over_the_separate_settings(self):
        database = self.database_built_from(
            DATABASE_URL=f'postgresql://soundwave:{PLAIN_PASSWORD}@{DATABASE_HOST}:5432/soundwave',
            POSTGRES_HOST='another.test', POSTGRES_PASSWORD='another password',
        )

        self.assertEqual((database['HOST'], database['PASSWORD']), (DATABASE_HOST, PLAIN_PASSWORD))


class RedisUrlTests(SimpleTestCase):
    def test_the_cache_client_reads_back_the_password_and_the_rest(self):
        parsed = redis_parse_url(_redis_url(REDIS_HOST, PASSWORD_OF_DELIMITERS, CACHE_DATABASE))

        self.assertEqual(
            (parsed['password'], parsed['host'], parsed['port'], parsed['db']),
            (PASSWORD_OF_DELIMITERS, REDIS_HOST, REDIS_PORT, CACHE_DATABASE),
        )

    def test_celery_reads_back_the_password_and_the_rest(self):
        parsed = celery_parse_url(_redis_url(REDIS_HOST, PASSWORD_OF_DELIMITERS, CACHE_DATABASE))

        self.assertEqual(
            (parsed['password'], parsed['hostname'], parsed['port'], parsed['virtual_host']),
            (PASSWORD_OF_DELIMITERS, REDIS_HOST, REDIS_PORT, str(CACHE_DATABASE)),
        )

    def test_a_plain_password_gives_the_same_url_as_before(self):
        self.assertEqual(
            _redis_url(REDIS_HOST, PLAIN_PASSWORD, CACHE_DATABASE), f'redis://:{PLAIN_PASSWORD}@{REDIS_HOST}:6379/1',
        )

    def test_no_password_means_no_credentials_in_the_url(self):
        self.assertEqual(_redis_url(REDIS_HOST, '', CACHE_DATABASE), f'redis://{REDIS_HOST}:6379/1')


def settings_loaded_with(**environment):
    """Load isolated settings. Pass None to omit a variable supplied by the fixture."""
    with tempfile.TemporaryDirectory() as folder:
        process_environment = {
            'DJANGO_DEBUG': 'True',
            'DATA_DIR': os.path.join(folder, 'data'),
            'MEDIA_ROOT': os.path.join(folder, 'media'),
            'UPLOAD_TEMP_DIR': os.path.join(folder, 'uploads'),
            'EXPORT_SCRATCH_DIR': os.path.join(folder, 'exports'),
            **environment,
        }
        inputs = {key: value for key, value in process_environment.items() if value is not None}
        with mock.patch.dict(os.environ, inputs, clear=True):
            return runpy.run_path(config.settings.__file__)


class CookieSettingsTests(SimpleTestCase):
    public = 'https://music.example.invalid'
    local = 'http://localhost:8889'

    def load(self, **environment):
        return settings_loaded_with(
            DJANGO_DEBUG='False', DJANGO_SECRET_KEY='test-only', NUM_PROXIES='1', **environment,
        )

    def assert_cookie_policy(self, loaded, secure):
        self.assertIs(loaded['SESSION_COOKIE_SECURE'], secure)
        self.assertIs(loaded['CSRF_COOKIE_SECURE'], secure)
        self.assertEqual(loaded.get('SECURE_HSTS_SECONDS', 0) > 0, secure)

    def test_https_host_with_production_compose_defaults(self):
        with self.assertNoLogs(level='WARNING'):
            loaded = self.load(SW_HOST=self.public, CORS_ALLOWED_ORIGINS=self.local, SECURE_COOKIES='auto')
        self.assert_cookie_policy(loaded, True)
        self.assertEqual(loaded['SECURE_PROXY_SSL_HEADER'], ('HTTP_X_FORWARDED_PROTO', 'https'))
        self.assertFalse(loaded['SECURE_SSL_REDIRECT'])
        self.assertEqual(loaded['CSRF_TRUSTED_ORIGINS'], [self.local])
        self.assertCountEqual(loaded['PASSKEY_ALLOWED_ORIGINS'], [self.local, self.public])

    def test_http_development_and_explicit_secure_override(self):
        with self.assertNoLogs(level='WARNING'):
            self.assert_cookie_policy(self.load(SW_HOST=self.local), False)
            for value in ('True', '1', 'yes'):
                with self.subTest(value=value):
                    self.assert_cookie_policy(self.load(SW_HOST=self.local, SECURE_COOKIES=value), True)

    def test_explicit_false_on_https_is_respected_and_warns(self):
        with self.assertLogs(level='WARNING') as warnings:
            loaded = self.load(SW_HOST=self.public, SECURE_COOKIES='False')
        self.assert_cookie_policy(loaded, False)
        self.assertIn('Secure cookies and HSTS are DISABLED', ' '.join(warnings.output))

    def test_http_host_keeps_http_access_and_warns_about_mixed_origins(self):
        with self.assertLogs(level='WARNING') as warnings:
            loaded = self.load(SW_HOST=self.local, CORS_ALLOWED_ORIGINS=self.public)
        self.assert_cookie_policy(loaded, False)
        self.assertIn('Secure cookies and HSTS are DISABLED', ' '.join(warnings.output))

    def test_without_an_explicit_http_scheme_the_origin_fallback_still_applies(self):
        for host in ({}, {'SW_HOST': 'music.example.invalid'}):
            with self.subTest(host=host):
                self.assert_cookie_policy(self.load(**host, CORS_ALLOWED_ORIGINS=self.public), True)
                self.assert_cookie_policy(self.load(**host, CORS_ALLOWED_ORIGINS=self.local), False)


class SettingsAsLoadedTests(SimpleTestCase):
    """Audit regression test 10: the loaded settings, read back by the clients that connect with them.

    Each client object is only built. None of them connects before it is first used.
    """

    def database_parts(self, loaded):
        database = loaded['DATABASES']['default']
        return database['HOST'], database['PORT'], database['NAME'], database['USER'], database['PASSWORD']

    def test_separate_database_settings_hold_each_secret_exactly(self):
        for description, secret in SECRETS_OF_DELIMITERS.items():
            with self.subTest(description):
                loaded = settings_loaded_with(
                    POSTGRES_HOST=DATABASE_HOST, POSTGRES_PORT='6432', POSTGRES_DB='library', POSTGRES_USER='librarian',
                    POSTGRES_PASSWORD=secret,
                )

                self.assertEqual(self.database_parts(loaded), (DATABASE_HOST, '6432', 'library', 'librarian', secret))

    def test_a_database_url_gives_each_secret_back_as_user_password_and_name(self):
        for description, secret in SECRETS_OF_DELIMITERS.items():
            with self.subTest(description):
                url = f'postgresql://{encoded(secret)}:{encoded(secret)}@{DATABASE_HOST}:6432/{encoded(secret)}'

                loaded = settings_loaded_with(DATABASE_URL=url)

                self.assertEqual(self.database_parts(loaded), (DATABASE_HOST, '6432', secret, secret, secret))

    def test_the_cache_connects_with_each_secret_exactly(self):
        for description, secret in SECRETS_OF_DELIMITERS.items():
            with self.subTest(description):
                loaded = settings_loaded_with(REDIS_HOST=REDIS_HOST, REDIS_PASSWORD=secret)

                connecting_with = ConnectionPool.from_url(loaded['CACHES']['default']['LOCATION']).connection_kwargs

                self.assertEqual(
                    tuple(connecting_with[part] for part in REDIS_CONNECTION_PARTS),
                    (secret, REDIS_HOST, REDIS_PORT, CACHE_DATABASE),
                )

    def test_the_celery_broker_connects_with_each_secret_exactly(self):
        for description, secret in SECRETS_OF_DELIMITERS.items():
            with self.subTest(description):
                loaded = settings_loaded_with(REDIS_HOST=REDIS_HOST, REDIS_PASSWORD=secret)

                broker = BrokerConnection(loaded['CELERY_BROKER_URL'])

                self.assertEqual(
                    (broker.password, broker.hostname, broker.port, broker.virtual_host),
                    (secret, REDIS_HOST, REDIS_PORT, str(CELERY_DATABASE)),
                )

    def test_the_celery_result_store_connects_with_each_secret_exactly(self):
        for description, secret in SECRETS_OF_DELIMITERS.items():
            with self.subTest(description):
                loaded = settings_loaded_with(REDIS_HOST=REDIS_HOST, REDIS_PASSWORD=secret)

                store = RedisBackend(app=Celery(set_as_current=False), url=loaded['CELERY_RESULT_BACKEND'])
                connecting_with = store.connparams

                self.assertEqual(
                    tuple(connecting_with[part] for part in REDIS_CONNECTION_PARTS),
                    (secret, REDIS_HOST, REDIS_PORT, CELERY_DATABASE),
                )


class SQLiteLifecycleTests(TestCase):
    def journal(self, path):
        with closing(sqlite3.connect(path)) as db:
            return db.execute('PRAGMA journal_mode').fetchone()[0]

    def test_only_selected_file_receives_options_on_open_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            sibling = Path(folder, 'db.sqlite3')
            selected = Path(folder, 'target.sqlite3')
            self.assertEqual(self.journal(sibling), 'delete')
            loaded = settings_loaded_with(DATA_DIR=folder, DATABASE_URL=f'sqlite://{selected}')
            self.assertFalse(selected.exists())
            self.assertEqual(self.journal(sibling), 'delete')
            db = ConnectionHandler(loaded['DATABASES'])['default']
            for _ in range(2):
                with closing(db), db.cursor() as cursor:
                    for option, value in [('journal_mode', 'wal'), ('synchronous', 1), ('busy_timeout', 30000)]:
                        cursor.execute(f'PRAGMA {option}')
                        self.assertEqual(cursor.fetchone()[0], value)
                self.assertEqual(self.journal(selected), 'wal')
                self.assertEqual(self.journal(sibling), 'delete')

    def test_read_only_and_memory_connections_keep_their_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'archive.sqlite3')
            self.assertEqual(self.journal(path), 'delete')
            for url, journal in [(f'sqlite://{path}?mode=ro', 'delete'),
                                 (f'sqlite://{path}?immutable=1', 'delete'),
                                 ('sqlite:///:memory:', 'memory'),
                                 (f'sqlite://{path}?mode=memory', 'memory')]:
                with self.subTest(url=url):
                    settings = settings_loaded_with(DATABASE_URL=url)['DATABASES']
                    self.assertNotIn('init_command', settings['default']['OPTIONS'])
                    db = ConnectionHandler(settings)['default']
                    with closing(db), db.cursor() as cursor:
                        cursor.execute('PRAGMA journal_mode')
                        self.assertEqual(cursor.fetchone()[0], journal)
                        if journal == 'delete':
                            with self.assertRaises(OperationalError):
                                cursor.execute('CREATE TABLE forbidden (id INTEGER)')
                    if db.connection is not None:
                        db.connection.close()
            self.assertEqual(self.journal(path), 'delete')
