"""Changing an API key accepts only values the key can hold, and only for its owner.

Run: python manage.py test common.tests.test_api_key_update --settings=config.settings_test
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from user.models import Account, APIKey

PASSWORD = 'Owner-Strong_2026!'
LONGEST_NAME = 'n' * 100
INVALID_CHANGES = {
    'a permission that does not exist': {'permission': 'root'},
    'a scope that is not yes or no': {'scope_audio': 'sometimes'},
    'an active flag that is not yes or no': {'is_active': {'nested': True}},
    'an empty name': {'name': ''},
    'a name longer than the key can hold': {'name': LONGEST_NAME + 'n'},
}


class ApiKeyUpdateTests(TestCase):
    def setUp(self):
        self.owner = Account.objects.create_user('key_owner', 'key_owner@test.local', PASSWORD)
        self.key, _raw_key = APIKey.create_for_user(self.owner, name='widget')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def change(self, changes, key=None):
        return self.client.patch(f'/api/user/api-keys/{(key or self.key).id}/', changes, format='json')

    def stored(self):
        return APIKey.objects.get(pk=self.key.pk)

    def test_values_the_key_cannot_hold_are_refused_and_nothing_changes(self):
        before = APIKey.objects.filter(pk=self.key.pk).values().get()
        for reason, changes in INVALID_CHANGES.items():
            with self.subTest(reason=reason):
                response = self.change(changes)

                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn(next(iter(changes)), response.json())
                self.assertEqual(APIKey.objects.filter(pk=self.key.pk).values().get(), before)

    def test_valid_changes_are_saved_and_returned(self):
        response = self.change({'name': LONGEST_NAME, 'permission': 'write', 'scope_audio': True, 'is_active': False})

        self.assertEqual(response.status_code, 200, response.content)
        key = self.stored()
        self.assertEqual((key.name, key.permission, key.scope_audio, key.is_active), (LONGEST_NAME, 'write', True, False))
        self.assertEqual(response.json()['name'], LONGEST_NAME)

    def test_a_change_touches_only_the_fields_it_names(self):
        self.change({'scope_audio': True})

        key = self.stored()
        self.assertEqual((key.name, key.permission, key.scope_stats, key.is_active), ('widget', 'read', True, True))

    def test_what_identifies_or_expires_a_key_cannot_be_changed(self):
        expiry = timezone.now() + timedelta(days=1)
        APIKey.objects.filter(pk=self.key.pk).update(expires_at=expiry)
        before = self.stored()

        response = self.change({
            'expires_at': None, 'key_prefix': 'changed0', 'key_hash': 'f' * 64, 'user': 999, 'id': 999,
        })

        self.assertEqual(response.status_code, 200, response.content)
        after = self.stored()
        self.assertEqual(
            (after.expires_at, after.key_prefix, after.key_hash, after.user_id, after.pk),
            (expiry, before.key_prefix, before.key_hash, self.owner.pk, before.pk),
        )

    def test_another_accounts_key_cannot_be_changed(self):
        stranger = Account.objects.create_user('key_stranger', 'key_stranger@test.local', PASSWORD)
        strangers_key, _raw_key = APIKey.create_for_user(stranger, name='theirs')

        response = self.change({'name': 'taken over'}, key=strangers_key)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(APIKey.objects.get(pk=strangers_key.pk).name, 'theirs')

    def test_documented_statistics_require_only_stats_scope(self):
        for enabled in (True, False):
            key, raw = APIKey.create_for_user(self.owner, name='stats example')
            if not enabled:
                reserved = dict(permission='admin', scope_channels=True, scope_playlists=True, scope_downloads=True)
                saved = self.change(dict(scope_stats=False, **reserved), key)
                self.assertEqual(saved.status_code, 200)
                for field, value in reserved.items():
                    self.assertEqual(saved.json()[field], value)
            for prefix in ('/api/', '/api/v1/'):
                for route in ('widget/', 'download', 'video', 'channel', 'playlist'):
                    with self.subTest(enabled=enabled, prefix=prefix, route=route):
                        scheme = 'ApiKey' if route == 'widget/' else 'Token'
                        response = APIClient().get(f'{prefix}stats/{route}', HTTP_AUTHORIZATION=f'{scheme} {raw}')
                        self.assertEqual(response.status_code, 200 if enabled else 403)
                        if enabled:
                            field = {'widget/': 'audio', 'download': 'pending'}.get(route, 'doc_count')
                            self.assertEqual(response.json()[field], 0)
