"""Request bodies and the stored extra settings each have a size they cannot exceed.

Run: python manage.py test common.tests.test_request_size --settings=config.settings_test
"""
import json

from django.conf import settings
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from user.models import EXTRA_SETTINGS_MAX_BYTES, Account, UserConfig

LOGIN_URL = '/api/user/login/'
CONFIG_URL = '/api/user/config/'
RESTORE_URL = '/api/appsettings/restore/?dry_run=1'
JSON = 'application/json'
# How Django answers a body over DATA_UPLOAD_MAX_MEMORY_SIZE; it checks the declared length first.
REFUSED = 400
PASSWORD = 'Sizepw_2026!'
GENERAL_LIMIT = settings.DATA_UPLOAD_MAX_MEMORY_SIZE


def json_body_of(size, **fields):
    """A JSON object of exactly this many bytes, padded in a field no endpoint uses."""
    unpadded = json.dumps({**fields, 'padding': ''})
    return json.dumps({**fields, 'padding': 'x' * (size - len(unpadded))})


class RequestSizeTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('size_owner', 'size_owner@test.local', PASSWORD)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def stored_extra_settings(self):
        return UserConfig.objects.get_or_create(user=self.owner)[0].extra_settings

    def test_an_oversized_sign_in_is_refused_for_anyone(self):
        body = json_body_of(GENERAL_LIMIT + 1, username='size_owner', password=PASSWORD)

        response = APIClient().post(LOGIN_URL, body, content_type=JSON)

        self.assertEqual(response.status_code, REFUSED)

    def test_a_sign_in_at_the_limit_still_works(self):
        body = json_body_of(GENERAL_LIMIT, username='size_owner', password=PASSWORD)

        response = APIClient().post(LOGIN_URL, body, content_type=JSON)

        self.assertEqual(response.status_code, 200, response.content)

    def test_an_oversized_form_body_is_refused_too(self):
        body = 'username=size_owner&padding=' + 'x' * GENERAL_LIMIT

        response = APIClient().post(LOGIN_URL, body, content_type='application/x-www-form-urlencoded')

        self.assertEqual(response.status_code, REFUSED)

    def test_a_backup_larger_than_other_bodies_is_still_read(self):
        backup = json.dumps({
            'schema_version': 1, 'app': 'soundwave', 'exported_at': timezone.now().isoformat(),
            'audio': [], 'playlists': [], 'smart_playlists': [], 'channels': [],
        })
        padded_backup = backup + ' ' * (GENERAL_LIMIT + 1 - len(backup))

        response = self.client.post(RESTORE_URL, padded_backup, content_type=JSON)

        self.assertEqual(response.status_code, 200, response.content)

    def test_extra_settings_too_large_to_keep_are_refused_and_nothing_changes(self):
        original = {'equalizer': {'activePresetId': 'flat'}}
        saved = self.client.post(CONFIG_URL, {'extra_settings': original}, format='json')
        self.assertEqual(saved.status_code, 200)
        too_many = {'extension': 'x' * EXTRA_SETTINGS_MAX_BYTES}

        response = self.client.post(CONFIG_URL, {'extra_settings': too_many}, format='json')

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('extra_settings', response.json())
        self.assertEqual(self.stored_extra_settings(), original)

    def test_ordinary_extra_settings_are_saved(self):
        response = self.client.post(CONFIG_URL, {'extra_settings': {'keep_screen_on': True}}, format='json')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.stored_extra_settings(), {'keep_screen_on': True})

    def test_a_backup_does_not_restore_extra_settings_too_large_to_keep(self):
        backup = {
            'schema_version': 1, 'app': 'soundwave', 'exported_at': timezone.now().isoformat(),
            'audio': [], 'playlists': [], 'smart_playlists': [], 'channels': [],
            'user_config': {'theme': 'light', 'extra_settings': {'extension': 'x' * EXTRA_SETTINGS_MAX_BYTES}},
        }

        response = self.client.post('/api/appsettings/restore/', json.dumps(backup), content_type=JSON)

        self.assertEqual(response.status_code, 200, response.content)
        config = UserConfig.objects.get(user=self.owner)
        self.assertEqual((config.theme, config.extra_settings), ('light', {}))
