"""APP-07: Django password validators enforced on change and admin-create,
with stable codes for SPA localization.

Run: python manage.py test common.tests --settings=config.settings_test
"""

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from user.models import Account
from user.password_policy import check_password_strength


class PasswordPolicyHelperTests(TestCase):
    def test_common_password_rejected(self):
        messages, codes = check_password_strength('password')
        self.assertIn('password_too_common', codes)

    def test_short_password_rejected(self):
        messages, codes = check_password_strength('a1B!')
        self.assertIn('password_too_short', codes)

    def test_entirely_numeric_rejected(self):
        messages, codes = check_password_strength('918273645')
        self.assertIn('password_entirely_numeric', codes)

    def test_strong_password_accepted(self):
        messages, codes = check_password_strength('Tr0ub4dour-ZX9q')
        self.assertIsNone(codes)


class ChangePasswordValidationTests(TestCase):
    def setUp(self):
        self.user = Account.objects.create_user('pp_user', 'pp@test.local', 'Initial-Pw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_weak_new_password_rejected_with_code(self):
        resp = self.client.post('/api/user/change-password/', {
            'current_password': 'Initial-Pw_2026!',
            'new_password': 'password1',  # too common
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('password_too_common', resp.json().get('password_codes', []))
        # Password must be unchanged.
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Initial-Pw_2026!'))

    def test_strong_new_password_accepted(self):
        resp = self.client.post('/api/user/change-password/', {
            'current_password': 'Initial-Pw_2026!',
            'new_password': 'Zephyr9-Quokka_42x',
        }, format='json')
        self.assertEqual(resp.status_code, 200)


class PasswordChangeSessionTests(TestCase):
    """Exercise Django's real session and CSRF middleware on the request after a change."""

    current = 'Initial-Pw_2026!'
    replacement = 'Zephyr9-Quokka_42x'
    account_url = '/api/user/account/'
    change_url = '/api/user/change-password/'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = Account.objects.create_user('session_owner', 'owner@test.local', self.current)

    def sign_in(self, password):
        browser = APIClient(enforce_csrf_checks=True)
        response = browser.post('/api/user/login/', {
            'username': self.user.username, 'password': password,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['user']['id'], self.user.pk)
        return browser

    def change(self, browser, new_password):
        return browser.post(self.change_url, {
            'current_password': self.current, 'new_password': new_password,
        }, format='json', HTTP_X_CSRFTOKEN=browser.cookies[settings.CSRF_COOKIE_NAME].value)

    def assert_continues(self, browser):
        old_key = browser.session.session_key
        self.assertEqual(self.change(browser, self.replacement).status_code, 200)
        account = browser.get(self.account_url)
        self.assertEqual(account.status_code, 200)
        self.assertEqual(account.data['id'], self.user.pk)
        self.assertFalse(account.data['password_change_required'])
        self.assertTrue(browser.session.session_key != old_key, 'The initiating session must rotate')

    def test_settings_change_preserves_only_the_initiating_browser(self):
        browser = self.sign_in(self.current)
        other = self.sign_in(self.current)
        self.assert_continues(browser)
        self.assertEqual(other.get(self.account_url).status_code, 401)
        self.sign_in(self.replacement)

    def test_first_change_clears_the_flag_and_preserves_the_browser(self):
        Account.objects.filter(pk=self.user.pk).update(password_change_required=True)
        browser = self.sign_in(self.current)
        self.assertTrue(browser.get(self.account_url).data['password_change_required'])
        self.assert_continues(browser)

    def test_changed_password_keeps_whitespace_after_logout_and_on_profile_edits(self):
        password = '  Zephyr9 Quokka_42x\u00a0'
        Account.objects.filter(pk=self.user.pk).update(password_change_required=True)
        browser = self.sign_in(self.current)
        self.assertEqual(self.change(browser, password).status_code, 200)
        csrf = browser.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(browser.post('/api/user/logout/', HTTP_X_CSRFTOKEN=csrf).status_code, 200)
        self.assertEqual(browser.get(self.account_url).status_code, 401)

        refused = browser.post('/api/user/login/', {
            'username': self.user.username, 'password': password.strip(),
        }, format='json')
        self.assertEqual(refused.status_code, 401)

        browser = self.sign_in(password)
        response = browser.patch('/api/user/profile/', {
            'username': 'renamed_owner', 'current_password': password,
        }, format='json', HTTP_X_CSRFTOKEN=browser.cookies[settings.CSRF_COOKIE_NAME].value)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(browser.get(self.account_url).data['username'], 'renamed_owner')

    def test_existing_password_requires_the_stored_spelling_without_rewriting_the_hash(self):
        stored = self.user.password
        response = self.client.post('/api/v1/user/login/', {
            'username': self.user.username, 'password': f' {self.current} ',
        }, content_type='application/json')
        self.assertEqual(response.status_code, 401)
        self.sign_in(self.current)
        self.user.refresh_from_db()
        self.assertEqual(self.user.password, stored)

    def test_rejected_change_leaves_the_password_and_session_untouched(self):
        browser = self.sign_in(self.current)
        old_key = browser.session.session_key
        self.assertEqual(self.change(browser, 'password').status_code, 400)
        self.assertEqual(browser.get(self.account_url).data['id'], self.user.pk)
        self.assertTrue(browser.session.session_key == old_key)
        self.sign_in(self.current)

    def test_browser_change_still_requires_csrf(self):
        browser = self.sign_in(self.current)
        response = browser.post(self.change_url, {
            'current_password': self.current, 'new_password': self.replacement,
        }, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(browser.get(self.account_url).status_code, 200)
        self.sign_in(self.current)

    def test_token_change_replaces_the_token_without_starting_a_browser_session(self):
        login = self.client.post('/api/user/login/', {
            'username': self.user.username, 'password': self.current, 'return_token': True,
        }, content_type='application/json')
        self.assertEqual(login.status_code, 200)
        client = APIClient(enforce_csrf_checks=True)
        client.credentials(HTTP_AUTHORIZATION=f"Token {login.data['token']}")
        response = client.post(self.change_url, {
            'current_password': self.current, 'new_password': self.replacement,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, client.cookies)
        self.assertEqual(self.client.get(self.account_url).status_code, 401)
        self.assertEqual(client.get(self.account_url).status_code, 401)
        client.credentials(HTTP_AUTHORIZATION=f"Token {response.data['token']}")
        self.assertEqual(client.get(self.account_url).data['id'], self.user.pk)


class AdminCreateValidationTests(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_superuser('pp_admin', 'ppa@test.local', 'Admin-Pw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_admin_create_weak_password_rejected(self):
        resp = self.client.post('/api/user/admin/users/', {
            'username': 'weakling',
            'email': 'weak@test.local',
            'password': 'password1',
            'password_confirm': 'password1',
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('password_too_common', resp.json().get('password_codes', []))
        self.assertFalse(Account.objects.filter(username='weakling').exists())

    def test_admin_create_strong_password_accepted(self):
        resp = self.client.post('/api/user/admin/users/', {
            'username': 'stronguser',
            'email': 'strong@test.local',
            'password': 'Zephyr9-Quokka_42x',
            'password_confirm': 'Zephyr9-Quokka_42x',
        }, format='json')
        self.assertEqual(resp.status_code, 201)
        self.assertTrue(Account.objects.filter(username='stronguser').exists())

    def test_admin_creation_preserves_spaces_and_requires_exact_confirmation(self):
        password = ' Zephyr9 Quokka_42x  '
        data = {'username': 'space_owner', 'email': 'space@test.local', 'password': password}
        url = '/api/user/admin/users/'
        mismatch = self.client.post(url, {**data, 'password_confirm': password.strip()}, format='json')
        self.assertEqual(mismatch.status_code, 400)
        self.assertIn('password_mismatch', mismatch.data['password_codes'])
        self.assertFalse(Account.objects.filter(username=data['username']).exists())

        created = self.client.post(url, {**data, 'password_confirm': password}, format='json')
        self.assertEqual(created.status_code, 201)
        account = Account.objects.get(username=data['username'])
        self.assertTrue(account.check_password(password))
        self.assertFalse(account.check_password(password.strip()))
        login = APIClient().post('/api/v1/user/login/', {
            'username': account.username, 'password': password,
        }, format='json')
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.data['user']['id'], account.pk)


class CompatibilityLoginTests(TestCase):
    def setUp(self):
        from rest_framework.authtoken.models import Token

        cache.clear()
        self.addCleanup(cache.clear)
        self.data = {'username': 'compat', 'password': 'Initial-Pw_2026!'}
        self.user = Account.objects.create_user(email='compat@example.test', **self.data)
        self.token = Token.objects.create(user=self.user)

    def login_and_read(self):
        response = APIClient().post('/api/user/login/', {**self.data, 'return_token': True}, format='json')
        self.assertEqual(response.status_code, 200)
        key = response.data['token']
        account = APIClient().get('/api/user/account/', HTTP_AUTHORIZATION=f'Token {key}')
        self.assertEqual(account.status_code, 200)
        self.assertEqual(account.data['id'], self.user.pk)
        return key

    def test_expired_is_replaced_once(self):
        from datetime import timedelta
        from unittest.mock import patch
        from common.expiring_token import TOKEN_EXPIRY_HOURS

        later = self.token.created + timedelta(hours=TOKEN_EXPIRY_HOURS, seconds=1)
        with patch('django.utils.timezone.now', return_value=later):
            key = self.login_and_read()
            self.assertTrue(key != self.token.key)
            self.assertTrue(self.login_and_read() == key)

    def test_current_is_reused(self):
        self.assertTrue(self.login_and_read() == self.token.key)

    def test_session_only_does_not_issue_token(self):
        from rest_framework.authtoken.models import Token

        self.token.delete()
        browser = APIClient()
        response = browser.post('/api/user/login/', self.data, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('token', response.data)
        self.assertEqual(browser.get('/api/user/account/').status_code, 200)
        self.assertFalse(Token.objects.filter(user=self.user).exists())
