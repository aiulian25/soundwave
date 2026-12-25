"""An authenticator code works once: seeing one being used gives nothing to whoever saw it.

Run: python manage.py test common.tests.test_two_factor_replay --settings=config.settings_test
"""
import time

import pyotp
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from user.models import Account
from user.two_factor import encrypt_secret, generate_totp_secret

LOGIN_URL = '/api/user/login/'
DISABLE_URL = '/api/user/2fa/disable/'
PASSWORD = 'Replaypw_2026!'
PREVIOUS_STEP = -1
NEXT_STEP = 1


class TwoFactorReplayTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.secret = generate_totp_secret()
        self.owner = self.account_with_two_factor('replay_owner')

    def account_with_two_factor(self, username):
        account = Account.objects.create_user(username, f'{username}@test.local', PASSWORD)
        Account.objects.filter(pk=account.pk).update(
            two_factor_enabled=True, two_factor_secret=encrypt_secret(self.secret),
        )
        return Account.objects.get(pk=account.pk)

    def code(self, steps_from_now=0):
        return pyotp.TOTP(self.secret).at(time.time(), counter_offset=steps_from_now)

    def sign_in(self, code, username='replay_owner'):
        # A new client each time: whoever replays a code is not the browser that used it.
        return APIClient().post(
            LOGIN_URL, {'username': username, 'password': PASSWORD, 'two_factor_code': code}, format='json',
        )

    def test_a_code_signs_in_once_and_is_refused_when_sent_again(self):
        code = self.code()

        self.assertEqual(self.sign_in(code).status_code, 200)
        self.assertEqual(self.sign_in(code).status_code, 401)

    def test_an_older_code_is_refused_once_a_newer_one_was_used(self):
        older_code = self.code(PREVIOUS_STEP)
        self.assertEqual(self.sign_in(self.code()).status_code, 200)

        self.assertEqual(self.sign_in(older_code).status_code, 401)

    def test_a_newer_code_still_works_after_an_older_one_was_used(self):
        self.assertEqual(self.sign_in(self.code(PREVIOUS_STEP)).status_code, 200)

        self.assertEqual(self.sign_in(self.code(NEXT_STEP)).status_code, 200)

    def test_a_code_used_to_sign_in_cannot_then_disable_two_factor(self):
        code = self.code()
        self.assertEqual(self.sign_in(code).status_code, 200)
        signed_in = APIClient()
        signed_in.force_authenticate(self.owner)

        response = signed_in.post(DISABLE_URL, {'code': code}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertTrue(Account.objects.get(pk=self.owner.pk).two_factor_enabled)

    def test_one_accounts_code_use_does_not_spend_another_accounts(self):
        self.account_with_two_factor('replay_other')
        code = self.code()

        self.assertEqual(self.sign_in(code).status_code, 200)
        self.assertEqual(self.sign_in(code, 'replay_other').status_code, 200)
