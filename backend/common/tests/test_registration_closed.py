"""Public sign-up does not exist: the register path refuses everyone, and only an admin makes accounts."""

import importlib.util
from pathlib import Path

from django.test import TestCase
from rest_framework.test import APIClient

from user.models import Account

REGISTER_PATHS = ('/api/user/register/', '/api/v1/user/register/')
ADMIN_USERS_PATH = '/api/user/admin/users/'
POLICY_DOCUMENT = Path(__file__).resolve().parents[2] / 'user' / 'REGISTRATION_POLICY.md'
RETIRED_MODULE = 'config.user_settings'
RETIRED_SWITCH = 'ALLOW_PUBLIC_REGISTRATION'
WANTED_PASSWORD = 'Tr0ub4dour-ZX9q'
SIGN_UP = {'username': 'visitor', 'email': 'visitor@example.com', 'password': WANTED_PASSWORD}


class RegistrationClosedTests(TestCase):
    def test_both_api_prefixes_refuse_a_complete_sign_up_the_same_way(self):
        answers = [APIClient().post(path, SIGN_UP, format='json') for path in REGISTER_PATHS]

        for answer in answers:
            self.assertEqual(answer.status_code, 403)
            self.assertEqual(answer.json()['error'], 'Public registration is disabled')
            self.assertIn('administrators', answer.json()['message'])
        self.assertEqual(answers[0].json(), answers[1].json())
        self.assertFalse(Account.objects.filter(username=SIGN_UP['username']).exists())

    def test_a_signed_in_user_is_refused_too(self):
        member = Account.objects.create_user(username='member', email='member@example.com', password=WANTED_PASSWORD)
        client = APIClient()
        client.force_authenticate(user=member)

        self.assertEqual(client.post(REGISTER_PATHS[0], SIGN_UP, format='json').status_code, 403)

    def test_an_administrator_still_creates_an_account(self):
        admin = Account.objects.create_user(username='boss', email='boss@example.com', password=WANTED_PASSWORD)
        admin.is_admin = True
        admin.save()
        client = APIClient()
        client.force_authenticate(user=admin)

        answer = client.post(
            ADMIN_USERS_PATH,
            {**SIGN_UP, 'password_confirm': WANTED_PASSWORD, 'is_admin': False},
            format='json',
        )

        self.assertEqual(answer.status_code, 201, answer.content)
        member = Account.objects.get(username=SIGN_UP['username'])
        self.assertFalse(member.is_admin or member.is_staff or member.is_superuser)

    def test_bootstrap_manager_is_privileged(self):
        manager = Account.objects.create_superuser('initial', 'initial@example.test', WANTED_PASSWORD)
        self.assertTrue(manager.is_admin and manager.is_staff and manager.is_superuser)

    def test_no_switch_is_left_in_the_code_or_the_policy_document(self):
        self.assertIsNone(importlib.util.find_spec(RETIRED_MODULE))
        self.assertNotIn(RETIRED_SWITCH, POLICY_DOCUMENT.read_text())
        self.assertNotIn(RETIRED_MODULE.replace('.', '/'), POLICY_DOCUMENT.read_text())
