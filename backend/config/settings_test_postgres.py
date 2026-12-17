"""Opt in to the disposable local PostgreSQL service used by the release job."""
import os

from django.core.exceptions import ImproperlyConfigured

from config.settings_test import *  # noqa: F401,F403

# Never derive the test target from DATABASE_URL or the application's POSTGRES_*.
# Django creates and drops test_soundwave_ci on this service.
if not os.environ.get('SW_TEST_PG_PORT') or not os.environ.get('SW_TEST_PG_PASSWORD'):
    raise ImproperlyConfigured('Set SW_TEST_PG_PORT and SW_TEST_PG_PASSWORD for the disposable PostgreSQL service.')

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'HOST': '127.0.0.1',
        'PORT': os.environ['SW_TEST_PG_PORT'],
        'NAME': 'soundwave_ci',
        'USER': 'soundwave_ci',
        'PASSWORD': os.environ['SW_TEST_PG_PASSWORD'],
    },
}
