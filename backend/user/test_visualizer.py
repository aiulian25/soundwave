from django.test import SimpleTestCase

from .models import UserConfig


class VisualizerDefaultTests(SimpleTestCase):
    def test_only_new_unspecified_settings_take_the_default(self):
        self.assertEqual(UserConfig().visualizer_theme, 'radial-metallic')
        for saved in ('rounded-bars', 'flower'):
            self.assertEqual(UserConfig(visualizer_theme=saved).visualizer_theme, saved)
