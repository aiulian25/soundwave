"""APP-10: email-change verification — new address only applies after the signed
confirmation link is followed.

Run: python manage.py test common.tests --settings=config.settings_test
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core import mail
from django.db import connection
from django.db.models import QuerySet
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from common.tests.test_connection_settings import settings_loaded_with
from user.models import Account

LOCMEM = 'django.core.mail.backends.locmem.EmailBackend'
ROOT = Path(__file__).resolve().parents[3]


class InstalledEmailPolicyTests(TestCase):
    """Exercise the policy loaded from the installed environment, with mail kept in memory."""

    def test_direct_settings(self):
        for host, expected in [('', False), ('   ', False), ('mail.example.invalid', True)]:
            for flag, required in [(None, expected), ('', expected), ('  ', expected), ('auto', expected),
                                   ('true', True), ('false', False)]:
                with self.subTest(host=host, flag=flag):
                    env = {'EMAIL_HOST': host}
                    if flag is not None:
                        env['EMAIL_VERIFICATION_REQUIRED'] = flag
                    self.assertIs(settings_loaded_with(**env)['EMAIL_VERIFICATION_REQUIRED'], required)

    def test_required_without_smtp_cannot_claim_delivery_in_production(self):
        loaded = settings_loaded_with(DJANGO_DEBUG='False', DJANGO_SECRET_KEY='test-only', NUM_PROXIES='0',
                                      EMAIL_VERIFICATION_REQUIRED='true')
        account = Account.objects.create_user('nodelivery', 'old@test.local', 'Owner-Strong_2026!')
        client = APIClient()
        client.force_authenticate(account)
        with self.settings(EMAIL_HOST=loaded['EMAIL_HOST'], EMAIL_BACKEND=loaded['EMAIL_BACKEND'],
                           EMAIL_VERIFICATION_REQUIRED=loaded['EMAIL_VERIFICATION_REQUIRED']):
            response = client.patch('/api/user/profile/', {
                'email': 'new@test.local', 'current_password': 'Owner-Strong_2026!',
            }, format='json')
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.data['code'], 'email_send_failed')
        account.refresh_from_db()
        self.assertEqual(account.email, 'old@test.local')
        self.assertIsNone(account.pending_email)

    def test_compose_profile_changes(self):
        # Render copies with only fixture inputs. Never inherit the checkout's .env.
        with tempfile.TemporaryDirectory() as folder:
            env = {'PATH': os.environ['PATH'], 'HOME': folder, 'DJANGO_SECRET_KEY': 'test-only', 'NUM_PROXIES': '0',
                   'SW_PASSWORD': 'test-only', 'POSTGRES_PASSWORD': 'test-only', 'REDIS_PASSWORD': 'test-only'}
            if not shutil.which('docker') or subprocess.run(
                ['docker', 'compose', 'version'], cwd=folder, env=env, capture_output=True, timeout=10,
            ).returncode:
                self.skipTest('Docker Compose is required to render the service environments')
            for filename in ('docker-compose.yml', 'docker-compose.prod.yml'):
                shutil.copyfile(ROOT / filename, Path(folder) / filename)
                for host, auto in [('', False), ('mail.example.invalid', True)]:
                    for flag, required in [(None, auto), ('', auto), ('true', True), ('false', False)]:
                        with self.subTest(compose=filename, host=host, flag=flag):
                            inputs = env.copy()
                            if host:
                                inputs['EMAIL_HOST'] = host
                            if flag is not None:
                                inputs['EMAIL_VERIFICATION_REQUIRED'] = flag
                            loaded = self._render_settings(filename, folder, inputs)
                            self._assert_profile_change(loaded, required)

    def _render_settings(self, filename, folder, inputs):
        rendered = subprocess.check_output(
            ['docker', 'compose', '-p', 'sw007', '-f', filename, 'config', '--format', 'json'],
            cwd=folder, env=inputs, timeout=15,
        )
        service = json.loads(rendered)['services']['soundwave']['environment']
        loaded = settings_loaded_with(**{k: v for k, v in service.items() if v is not None})
        host = inputs.get('EMAIL_HOST', '')
        self.assertEqual(loaded['EMAIL_HOST'], host)
        backend = 'smtp' if host else 'dummy'
        self.assertEqual(loaded['EMAIL_BACKEND'], f'django.core.mail.backends.{backend}.EmailBackend')
        return loaded

    def _assert_profile_change(self, loaded, required):
        mail.outbox.clear()
        name = f'mailer{Account.objects.count()}'
        old, new = f'{name}@old.test', f'{name}@new.test'
        password = 'Owner-Strong_2026!'
        account = Account.objects.create_user(name, old, password)
        client = APIClient()
        client.force_authenticate(account)
        url = '/api/user/profile/'
        with self.settings(EMAIL_HOST=loaded['EMAIL_HOST'], EMAIL_BACKEND=LOCMEM,
                           EMAIL_VERIFICATION_REQUIRED=loaded['EMAIL_VERIFICATION_REQUIRED']):
            self.assertEqual(client.patch(url, {'email': new}, format='json').status_code, 400)
            response = client.patch(url, {'email': new, 'current_password': password}, format='json')
        self.assertEqual(response.status_code, 200)
        account.refresh_from_db()
        self.assertEqual(account.email, old if required else new)
        self.assertEqual(account.pending_email, new if required else None)
        self.assertEqual(response.data.get('code'), 'email_confirmation_sent' if required else None)
        self.assertEqual([message.to for message in mail.outbox], [[new]] if required else [])


@override_settings(EMAIL_VERIFICATION_REQUIRED=True, EMAIL_BACKEND=LOCMEM,
                   DEFAULT_FROM_EMAIL='SoundWave <no-reply@test>', SW_HOST='http://localhost:8889')
class EmailChangeVerificationTests(TestCase):
    def setUp(self):
        mail.outbox = []
        self.password = 'Owner-Strong_2026!'
        self.user = Account.objects.create_user('mailer', 'old@test.local', self.password)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _request_change(self, new_email='new@test.local'):
        return self.client.patch('/api/user/profile/', {
            'email': new_email,
            'current_password': self.password,
            'language': 'en',
        }, format='json')

    def _token_from_outbox(self):
        match = re.search(r'token=([\w:\-\.]+)', mail.outbox[-1].body)
        return match.group(1) if match else None

    def _edit_profile(self):
        return self.client.patch('/api/user/profile/', {
            'username': 'renamed', 'first_name': 'New', 'last_name': 'Name',
            'email': 'new@test.local', 'current_password': self.password,
        }, format='json')

    def _assert_profile(self, response, **expected):
        self.user.refresh_from_db()
        saved = {field: getattr(self.user, field) for field in expected}
        self.assertEqual(saved, expected)
        self.assertEqual({k: response.data['user'][k] for k in expected}, saved)
        account = self.client.get('/api/user/account/').json()
        self.assertEqual({k: account[k] for k in expected}, saved)

    def test_timeout_preserves_entire_edit_and_previous_confirmation(self):
        self.user.first_name, self.user.last_name = 'Original', 'Owner'
        self.user.save(update_fields=['first_name', 'last_name'])
        self._request_change('prior@test.local')
        token = self._token_from_outbox()
        with patch('user.email_verification.send_mail', side_effect=TimeoutError('mail timeout')):
            response = self._edit_profile()
        self.assertEqual((response.status_code, response.data['code']), (502, 'email_send_failed'))
        self._assert_profile(response, username='mailer', first_name='Original', last_name='Owner',
                             email='old@test.local', pending_email='prior@test.local')
        confirmed = APIClient().post('/api/user/email/confirm/', {'token': token}, format='json')
        self.assertEqual(confirmed.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'prior@test.local')

    def test_zero_messages_is_a_failure_and_retry_applies_the_edit_once(self):
        with patch('user.email_verification.send_mail', return_value=0):
            failed = self._edit_profile()
        self.assertEqual((failed.status_code, failed.data['code']), (502, 'email_send_failed'))
        self._assert_profile(failed, username='mailer', first_name='', last_name='',
                             email='old@test.local', pending_email=None)

        for _ in range(2):
            response = self._edit_profile()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data['code'], 'email_confirmation_sent')
            self.assertEqual(response.data['pending_email'], 'new@test.local')
            self._assert_profile(response, username='renamed', first_name='New', last_name='Name',
                                 email='old@test.local', pending_email='new@test.local')
        self.assertEqual([message.to for message in mail.outbox], [['new@test.local']])
        self.assertIn('Hi renamed,', mail.outbox[0].body)

    def test_successful_replacement_invalidates_only_the_previous_address(self):
        self._request_change('prior@test.local')
        prior = self._token_from_outbox()
        self.assertEqual(self._edit_profile().status_code, 200)
        current = self._token_from_outbox()
        self.assertEqual([message.to for message in mail.outbox], [['prior@test.local'], ['new@test.local']])
        for token, expected in ((prior, 400), (current, 200), (current, 400)):
            response = APIClient().post('/api/user/email/confirm/', {'token': token}, format='json')
            self.assertEqual(response.status_code, expected)
        self.user.refresh_from_db()
        self.assertEqual((self.user.email, self.user.pending_email), ('new@test.local', None))

    def test_same_pending_address_can_be_requested_again_after_expiry(self):
        self._request_change()
        self._request_change()
        self.assertEqual(len(mail.outbox), 1)
        with self.settings(EMAIL_CHANGE_TOKEN_TTL=0):
            self.assertEqual(self._request_change().status_code, 200)
        self.assertEqual(len(mail.outbox), 2)

    def test_oversized_edits_never_send_an_unusable_link(self):
        for field, value in [('username', 'a' * 31), ('first_name', 'a' * 151), ('last_name', 'a' * 151),
                             ('email', 'a' * 55 + '@test.local')]:
            with self.subTest(field=field):
                data = {'email': 'new@test.local', 'current_password': self.password, field: value}
                response = self.client.patch('/api/user/profile/', data, format='json')
                self.assertEqual(response.status_code, 400)
        self.assertEqual(mail.outbox, [])
        self.user.refresh_from_db()
        self.assertIsNone(self.user.pending_email)

    def test_prior_link_confirmed_during_delivery_wins_over_late_edit(self):
        self._request_change('prior@test.local')
        token = self._token_from_outbox()

        def deliver(*args, **kwargs):
            confirmed = APIClient().post('/api/user/email/confirm/', {'token': token}, format='json')
            self.assertEqual(confirmed.status_code, 200)
            return 1

        with patch('user.email_verification.send_mail', side_effect=deliver):
            response = self._edit_profile()
        self.assertEqual((response.status_code, response.data['code']), (409, 'profile_conflict'))
        self._assert_profile(response, username='mailer', first_name='', last_name='',
                             email='prior@test.local', pending_email=None)

    def test_confirmation_in_progress_cannot_clear_a_replacement(self):
        self._request_change('prior@test.local')
        token = self._token_from_outbox()
        exists = QuerySet.exists

        def replace_after_availability_check(queryset):
            taken = exists(queryset)
            if queryset.model is Account:
                with patch.object(QuerySet, 'exists', exists):
                    self.assertEqual(self._request_change().status_code, 200)
            return taken

        with patch.object(QuerySet, 'exists', replace_after_availability_check):
            response = APIClient().post('/api/user/email/confirm/', {'token': token}, format='json')
        self.assertEqual((response.status_code, response.data['code']), (400, 'invalid'))
        self.user.refresh_from_db()
        self.assertEqual((self.user.email, self.user.pending_email), ('old@test.local', 'new@test.local'))
        replacement = APIClient().post('/api/user/email/confirm/', {'token': self._token_from_outbox()}, format='json')
        self.assertEqual(replacement.status_code, 200)

    def test_change_request_sets_pending_and_sends_email(self):
        resp = self._request_change('new@test.local')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json().get('code'), 'email_confirmation_sent')
        self.user.refresh_from_db()
        # Email NOT changed yet; pending recorded; one email sent to the NEW address.
        self.assertEqual(self.user.email, 'old@test.local')
        self.assertEqual(self.user.pending_email, 'new@test.local')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['new@test.local'])

    def test_confirm_applies_change(self):
        self._request_change('new@test.local')
        token = self._token_from_outbox()
        self.assertIsNotNone(token)
        resp = APIClient().post('/api/user/email/confirm/', {'token': token}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json().get('code'), 'confirmed')
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'new@test.local')
        self.assertIsNone(self.user.pending_email)

    def test_invalid_token_rejected(self):
        self._request_change('new@test.local')
        resp = APIClient().post('/api/user/email/confirm/', {'token': 'garbage.token'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json().get('code'), 'invalid')
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'old@test.local')

    def test_token_is_single_use(self):
        self._request_change('new@test.local')
        token = self._token_from_outbox()
        APIClient().post('/api/user/email/confirm/', {'token': token}, format='json')
        # Re-using the same link after the change is committed must fail.
        resp = APIClient().post('/api/user/email/confirm/', {'token': token}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_confirm_rejected_if_email_taken_meanwhile(self):
        # Request a free address, then someone else grabs it before confirmation.
        self._request_change('contested@test.local')
        token = self._token_from_outbox()
        Account.objects.create_user('squatter', 'contested@test.local', 'Squatter_2026!aa')
        resp = APIClient().post('/api/user/email/confirm/', {'token': token}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json().get('code'), 'email_taken')


@override_settings(EMAIL_VERIFICATION_REQUIRED=True, EMAIL_BACKEND=LOCMEM)
class ProfileDeliveryTests(TransactionTestCase):
    def test_mail_runs_before_profile_write_and_outside_database_transaction(self):
        owner = Account.objects.create_user('profile', 'old@test.local', 'test-password')
        client = APIClient()
        client.force_authenticate(owner)

        def deliver(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            stored = Account.objects.get(pk=owner.pk)
            self.assertEqual((stored.username, stored.pending_email), ('profile', None))
            Account.objects.filter(pk=owner.pk).update(last_name='Concurrent')
            return 1

        with patch('user.email_verification.send_mail', side_effect=deliver):
            response = client.patch('/api/user/profile/', {
                'username': 'renamed', 'email': 'new@test.local', 'current_password': 'test-password',
            }, format='json')
        self.assertEqual(response.status_code, 200)
        owner.refresh_from_db()
        self.assertEqual((owner.username, owner.pending_email, owner.last_name),
                         ('renamed', 'new@test.local', 'Concurrent'))
        self.assertEqual(response.data['user']['last_name'], 'Concurrent')


@override_settings(EMAIL_VERIFICATION_REQUIRED=False)
class EmailChangeLegacyTests(TestCase):
    def setUp(self):
        self.password = 'Owner-Strong_2026!'
        self.user = Account.objects.create_user('legacy', 'old2@test.local', self.password)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_change_applies_immediately_without_verification(self):
        resp = self.client.patch('/api/user/profile/', {
            'email': 'imm@test.local', 'current_password': self.password,
        }, format='json')
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'imm@test.local')


@override_settings(EMAIL_BACKEND=LOCMEM, SW_HOST='http://localhost:8889')
class ProfileBoundaryTests(TestCase):
    def setUp(self):
        self.password = 'Fixture-only_2026!'
        self.user = Account.objects.create_user('old-name', 'old@example.test', self.password)
        self.user.pending_email = 'prior@example.test'
        self.user.save()
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def edit(self, **fields):
        return self.client.patch('/api/user/profile/', fields, format='json')

    def test_reject_whole_edit_before_writing_or_sending(self):
        row = Account.objects.filter(pk=self.user.pk)
        original = row.values().get()
        for verify in (False, True):
            with self.settings(EMAIL_VERIFICATION_REQUIRED=verify):
                for field, value in [('first_name', 'a' * 151), ('last_name', 'b' * 151),
                                     ('first_name', 3), ('last_name', 'x\x00y'), ('username', 1234),
                                     ('email', 'invalid'), ('email', 'a' * 48 + '@example.test')]:
                    for mixed in (False, True):
                        with self.subTest(field=field, verify=verify, mixed=mixed):
                            data = {'current_password': self.password} if mixed or field in ('email', 'username') else {}
                            if mixed:
                                data.update(email='next@example.test', first_name='edited')
                            data[field] = value
                            self.assertEqual(self.edit(**data).status_code, 400)
                            self.assertEqual(row.values().get(), original)
                            self.assertEqual(mail.outbox, [])

    def test_name_only_limits(self):
        self.assertEqual(self.edit(first_name='a' * 150, last_name='b' * 150).status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, 'a' * 150)
        self.assertEqual(self.user.last_name, 'b' * 150)
        self.assertEqual(mail.outbox, [])

    def assert_email_limit(self, verify):
        address = 'a' * 47 + '@example.test'
        with self.settings(EMAIL_VERIFICATION_REQUIRED=verify):
            response = self.edit(username='a' * 30, email=address, first_name='b' * 150,
                                 last_name='c' * 150, current_password=self.password)
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, 'a' * 30)
        self.assertEqual(self.user.pending_email if verify else self.user.email, address)
        self.assertEqual(len(mail.outbox), int(verify))

    def test_immediate_limit(self):
        self.assert_email_limit(False)

    def test_pending_limit(self):
        self.assert_email_limit(True)
