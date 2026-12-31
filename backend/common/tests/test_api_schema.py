"""FIX-018: the generated API description covers a chosen set of operations, and is right about them.

Run: python manage.py test common.tests.test_api_schema --settings=config.settings_test
"""
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from drf_spectacular.generators import SchemaGenerator
from rest_framework.test import APIClient

from audio.models import Audio
from config.api_schema import DOCUMENTED_VIEWS
from config.version import APP_VERSION
from user.models import Account, APIKey

SPLIT = '/api/audio/{youtube_id}/split/'
SEGMENTS = '/api/audio/{youtube_id}/segments/'
WIDGET = '/api/stats/widget/'
APP_CONFIG = '/api/appsettings/config/'
DOCUMENTED_PATHS = {SPLIT, SEGMENTS, WIDGET, APP_CONFIG}
JSON = 'application/json'


class DocumentedApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = Account.objects.create_user('schema_reader', 'schema_reader@test.local', 'Schemapw_2026!')
        cls.mix = Audio.objects.create(
            owner=cls.owner, youtube_id='SCHEMA_MIX1', title='Mix', description='0:00 A\n3:20 B\n7:10 C',
            channel_id='UC', channel_name='C', duration=600, file_path='mix.m4a', file_size=1,
            published_date=timezone.now(),
        )
        cls.plain = Audio.objects.create(
            owner=cls.owner, youtube_id='SCHEMA_PLN1', title='Plain', description='No times here',
            channel_id='UC', channel_name='C', duration=600, file_path='plain.m4a', file_size=1,
            published_date=timezone.now(),
        )
        cls.schema = SchemaGenerator().get_schema(request=None, public=True)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def described(self, path, method, status):
        """The property names the schema promises for this answer."""
        content = self.schema['paths'][path][method]['responses'][str(status)]['content'][JSON]['schema']
        component = content['$ref'].rsplit('/', 1)[-1]
        return set(self.schema['components']['schemas'][component]['properties'])

    def assert_answer_matches(self, response, path, method):
        self.assertIn(str(response.status_code), self.schema['paths'][path][method]['responses'])
        self.assertEqual(set(response.json()), self.described(path, method, response.status_code))

    def test_generation_reports_no_error_and_no_warning(self):
        with tempfile.TemporaryDirectory() as folder:
            call_command('spectacular', '--fail-on-warn', '--file', str(Path(folder) / 'schema.yml'))

    def test_the_version_is_the_running_one(self):
        self.assertEqual(self.schema['info']['version'], APP_VERSION)

    def test_only_the_chosen_operations_are_described_and_each_once(self):
        self.assertEqual(set(self.schema['paths']), DOCUMENTED_PATHS)
        self.assertEqual(len(DOCUMENTED_VIEWS), len(DOCUMENTED_PATHS))

    def test_the_description_says_what_is_left_out_and_names_the_alias(self):
        description = self.schema['info']['description']

        self.assertIn('/api/v1/', description)
        self.assertIn('not described here', description)

    def test_splitting_a_mix_answers_as_described(self):
        response = self.client.post(SPLIT.format(youtube_id=self.mix.youtube_id))

        self.assertEqual(response.status_code, 201)
        self.assert_answer_matches(response, SPLIT, 'post')

    def test_a_mix_with_no_tracklist_is_refused_as_described(self):
        response = self.client.post(SPLIT.format(youtube_id=self.plain.youtube_id))

        self.assertEqual(response.status_code, 400)
        self.assert_answer_matches(response, SPLIT, 'post')

    def test_listing_segments_answers_as_described(self):
        self.client.post(SPLIT.format(youtube_id=self.mix.youtube_id))

        response = self.client.get(SEGMENTS.format(youtube_id=self.mix.youtube_id))

        self.assertEqual(response.status_code, 200)
        self.assert_answer_matches(response, SEGMENTS, 'get')
        segment = self.schema['components']['schemas']['AudioSegment']['properties']
        self.assertEqual(set(response.json()['segments'][0]), set(segment))

    def test_the_configuration_answers_as_described(self):
        response = self.client.get(APP_CONFIG)

        self.assertEqual(response.status_code, 200)
        self.assert_answer_matches(response, APP_CONFIG, 'get')

    def test_the_widget_answers_as_described_with_and_without_a_key(self):
        _, raw_key = APIKey.create_for_user(self.owner)

        with_key = APIClient().get(WIDGET, HTTP_AUTHORIZATION=f'ApiKey {raw_key}')
        without_key = APIClient().get(WIDGET)

        self.assertEqual((with_key.status_code, without_key.status_code), (200, 401))
        self.assert_answer_matches(with_key, WIDGET, 'get')
        self.assert_answer_matches(without_key, WIDGET, 'get')
        self.assertEqual(self.schema['paths'][WIDGET]['get']['security'], [{'ApiKey': []}])
        self.assertIn('ApiKey', self.schema['components']['securitySchemes'])
