"""Static files are served to this application's own pages, not offered to every website.

Run: python manage.py test common.tests.test_static_headers --settings=config.settings_test
"""
import os
import tempfile

from django.test import Client, SimpleTestCase, override_settings

ALLOW_ORIGIN_HEADER = 'Access-Control-Allow-Origin'


class StaticFileHeaderTests(SimpleTestCase):
    def test_a_static_file_carries_no_cross_origin_permission(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, 'probe.js'), 'w') as script:
                script.write('export {};\n')
            with override_settings(STATICFILES_DIRS=[folder]):
                response = Client().get('/assets/probe.js', HTTP_ORIGIN='https://another.example')
                served = b''.join(response.streaming_content) if response.streaming else response.content

        self.assertEqual(response.status_code, 200)
        self.assertEqual(served, b'export {};\n')
        self.assertNotIn(ALLOW_ORIGIN_HEADER, response.headers)
