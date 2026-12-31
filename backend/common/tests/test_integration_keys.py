"""FIX-042: sample values copied from an old .env.example must not switch an integration on.

Run: python manage.py test common.tests.test_integration_keys --settings=config.settings_test
"""
import os
from unittest import mock

from django.test import SimpleTestCase

from config import settings as base_settings

KEY_NAME = 'LASTFM_API_KEY'


class IntegrationKeyTests(SimpleTestCase):
    def read(self, value):
        with mock.patch.dict(os.environ, {KEY_NAME: value}):
            return base_settings._integration_key(KEY_NAME)

    def test_a_real_key_is_used_as_given(self):
        self.assertEqual(self.read('0123456789abcdef'), '0123456789abcdef')

    def test_the_sample_values_and_blanks_mean_not_configured(self):
        for sample in ('your-lastfm-api-key-here', 'your-fanart-api-key-here', '', '   '):
            with self.subTest(sample):
                self.assertEqual(self.read(sample), '')

    def test_an_unset_key_means_not_configured(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(KEY_NAME, None)
            self.assertEqual(base_settings._integration_key(KEY_NAME), '')
