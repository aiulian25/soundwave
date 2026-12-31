"""Three unused helper modules were removed; the live rate limiter beside them stays."""

import importlib.util

from django.test import SimpleTestCase

RETIRED_MODULES = ('common.src.rate_limiter', 'common.mixins', 'common.serializers')
KEPT_MODULES = ('common.rate_limiter', 'common.src.youtube_metadata')


class RetiredHelperTests(SimpleTestCase):
    def test_the_retired_modules_cannot_be_imported(self):
        for dotted_path in RETIRED_MODULES:
            with self.subTest(module=dotted_path):
                self.assertIsNone(importlib.util.find_spec(dotted_path))

    def test_the_modules_beside_them_are_still_there(self):
        for dotted_path in KEPT_MODULES:
            with self.subTest(module=dotted_path):
                self.assertIsNotNone(importlib.util.find_spec(dotted_path))
