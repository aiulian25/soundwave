"""AUD-12: connection settings keep a password whole, whatever characters it is made of.

Parser-only: synthetic values, and nothing here connects to a database or to Redis.

Run: python manage.py test common.tests.test_connection_settings --settings=config.settings_test
"""
import os
import runpy
import tempfile
from unittest import mock
from urllib.parse import quote

from celery import Celery
from celery.backends.redis import RedisBackend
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
    """What the settings module holds in a process started with this environment and nothing else."""
    with tempfile.TemporaryDirectory() as folder:
        process_environment = {'DJANGO_DEBUG': 'True', 'DATA_DIR': folder, 'MEDIA_ROOT': folder, **environment}
        with mock.patch.dict(os.environ, process_environment, clear=True):
            return runpy.run_path(config.settings.__file__)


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
