"""Every registered middleware exists, and the retired pass-through one is gone."""

import importlib.util

from django.conf import settings
from django.test import SimpleTestCase
from django.utils.module_loading import import_string

RETIRED_MODULE = 'config.middleware'


class RegisteredMiddlewareTests(SimpleTestCase):
    def test_every_registered_middleware_can_be_loaded(self):
        for dotted_path in settings.MIDDLEWARE:
            with self.subTest(middleware=dotted_path):
                self.assertTrue(callable(import_string(dotted_path)))

    def test_the_pass_through_quota_middleware_is_not_registered_and_no_longer_exists(self):
        self.assertFalse([path for path in settings.MIDDLEWARE if path.startswith(f'{RETIRED_MODULE}.')])
        self.assertIsNone(importlib.util.find_spec(RETIRED_MODULE))
