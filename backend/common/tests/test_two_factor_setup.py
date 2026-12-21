"""An active second factor is only replaced by someone who can prove they hold it.

Run: python manage.py test common.tests.test_two_factor_setup --settings=config.settings_test
"""
import pyotp
from django.core.cache import cache
from django.test import TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from common.rate_limiter import SENSITIVE_ACTION_MAX_ATTEMPTS
from user.models import Account
from user.two_factor import (
    decrypt_secret,
    encrypt_secret,
    generate_backup_codes,
    generate_totp_secret,
    hash_backup_codes,
)

SETUP_URL = '/api/user/2fa/setup/'
VERIFY_URL = '/api/user/2fa/verify/'
DISABLE_URL = '/api/user/2fa/disable/'
CHANGE_PASSWORD_URL = '/api/user/change-password/'
PASSWORD = 'Twofactorpw_2026!'
WRONG_PASSWORD = 'not-the-password'


def current_code(secret):
    return pyotp.TOTP(secret).now()


class TwoFactorSetupTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = Account.objects.create_user('setup_u', 'setup_u@test.local', PASSWORD)
        self.secret = generate_totp_secret()
        self.backup_codes = generate_backup_codes()

    def enable_two_factor(self):
        Account.objects.filter(pk=self.user.pk).update(
            two_factor_enabled=True, two_factor_secret=encrypt_secret(self.secret),
            backup_codes=hash_backup_codes(self.backup_codes),
        )

    def signed_in(self):
        """A session and a token, each as someone who took it from the account would hold it."""
        with_session = APIClient()
        with_session.force_login(self.user)
        with_token = APIClient()
        with_token.credentials(HTTP_AUTHORIZATION=f'Token {Token.objects.get_or_create(user=self.user)[0].key}')
        return {'session': with_session, 'token': with_token}

    def set_up(self, client, password=PASSWORD):
        return client.post(SETUP_URL, {'password': password}, format='json')

    def stored(self):
        self.user.refresh_from_db()
        return self.user.two_factor_enabled, self.user.two_factor_secret, self.user.backup_codes

    def test_a_session_or_token_cannot_replace_and_then_disable_an_active_second_factor(self):
        self.enable_two_factor()
        before = self.stored()

        for held, client in self.signed_in().items():
            with self.subTest(held):
                # Even with the password: the current factor is what has to be proven.
                setup = self.set_up(client)
                returned_secret = setup.json().get('secret') or generate_totp_secret()
                disable = client.post(DISABLE_URL, {'code': current_code(returned_secret)}, format='json')

                self.assertEqual((setup.status_code, disable.status_code), (400, 400))
                self.assertFalse({'secret', 'qr_code', 'backup_codes'} & set(setup.json()))
                self.assertEqual(self.stored(), before)

    def test_two_factor_enabled_after_the_request_was_authenticated_is_not_overwritten(self):
        client = APIClient()
        client.force_authenticate(Account.objects.get(pk=self.user.pk))  # loaded while still disabled
        self.enable_two_factor()
        before = self.stored()

        self.assertEqual(self.set_up(client).status_code, 400)
        self.assertEqual(self.stored(), before)

    def test_setup_can_be_started_over_until_it_is_confirmed(self):
        client = self.signed_in()['session']
        abandoned = self.set_up(client).json()['secret']
        chosen = self.set_up(client).json()['secret']

        self.assertEqual(client.post(VERIFY_URL, {'code': current_code(abandoned)}, format='json').status_code, 400)
        self.assertEqual(client.post(VERIFY_URL, {'code': current_code(chosen)}, format='json').status_code, 200)

        enabled, stored_secret, _codes = self.stored()
        self.assertTrue(enabled)
        self.assertEqual(decrypt_secret(stored_secret), chosen)

    def test_a_wrong_backup_code_does_not_disable(self):
        self.enable_two_factor()
        response = self.signed_in()['session'].post(DISABLE_URL, {'code': 'AAAA-BBBB-CCCC'}, format='json')

        self.assertEqual((response.status_code, response.json()['remaining_attempts']), (400, 4))
        self.assertTrue(self.stored()[0])

    def test_the_holder_of_the_factor_can_move_to_a_new_authenticator(self):
        client = self.signed_in()['session']
        for proof in ('a current code', 'a backup code'):
            with self.subTest(proof):
                self.enable_two_factor()
                code = current_code(self.secret) if proof == 'a current code' else self.backup_codes[0]

                self.assertEqual(client.post(DISABLE_URL, {'code': code}, format='json').status_code, 200)
                self.assertEqual(self.set_up(client).status_code, 200)

    def test_a_session_or_token_without_the_password_cannot_plant_a_second_factor(self):
        before = self.stored()
        for held, client in self.signed_in().items():
            for attempt, status_code in (({}, 400), ({'password': ''}, 400), ({'password': WRONG_PASSWORD}, 401)):
                with self.subTest(held, attempt=attempt):
                    response = client.post(SETUP_URL, attempt, format='json')

                    self.assertEqual(response.status_code, status_code)
                    self.assertFalse({'secret', 'qr_code', 'backup_codes'} & set(response.json()))
                    self.assertEqual(self.stored(), before)

    def test_setup_gives_no_extra_guesses_at_the_password(self):
        client = self.signed_in()['session']
        guess = {'current_password': WRONG_PASSWORD, 'new_password': 'Anotherpw_2026!'}
        for _ in range(SENSITIVE_ACTION_MAX_ATTEMPTS - 1):
            self.assertEqual(client.post(CHANGE_PASSWORD_URL, guess, format='json').status_code, 401)

        self.assertEqual(self.set_up(client, WRONG_PASSWORD).status_code, 429)
        self.assertEqual(self.set_up(client).status_code, 429)
        self.assertEqual(client.post(CHANGE_PASSWORD_URL, guess, format='json').status_code, 429)
