"""APP-08: login lockout is keyed on (client IP + username) and the client IP is
resolved safely, so an attacker cannot lock a victim out, nor spoof their IP to
evade the lockout/throttle.

Run: python manage.py test common.tests --settings=config.settings_test
"""

from django.test import TestCase, Client, RequestFactory, override_settings
from django.conf import settings
from django.core.cache import cache

from user.models import Account
from user.two_factor import encrypt_secret, generate_totp_secret
from common.rate_limiter import ACCOUNT_MAX_LOGIN_FAILURES, get_client_ip, MAX_LOGIN_ATTEMPTS


class LoginLockoutKeyingTests(TestCase):
    ATTACKER_IP = '203.0.113.50'
    VICTIM_IP = '198.51.100.20'

    def setUp(self):
        cache.clear()  # locmem cache persists across tests; isolate lockout state
        self.password = 'Victim-Strong_2026!'
        self.user = Account.objects.create_user('lockout_user', 'lo@test.local', self.password)
        self.client = Client()

    def _login(self, password, ip, **headers):
        return self.client.post(
            '/api/user/login/',
            {'username': 'lockout_user', 'password': password},
            content_type='application/json',
            REMOTE_ADDR=ip,
            **headers,
        )

    @override_settings(NUM_PROXIES=None)
    def test_a_forged_forwarded_address_does_not_evade_the_lockout(self):
        """With no proxy declared the header is the client's own claim (SW-103)."""
        for attempt in range(MAX_LOGIN_ATTEMPTS):
            self._login('wrong-password', self.ATTACKER_IP, HTTP_X_FORWARDED_FOR=f'198.18.0.{attempt}')

        response = self._login(self.password, self.ATTACKER_IP, HTTP_X_FORWARDED_FOR='198.18.0.99')

        self.assertEqual(response.status_code, 429)

    def test_attacker_ip_lockout_does_not_block_victim_from_other_ip(self):
        # Attacker hammers the victim's username from their own IP until locked.
        for _ in range(MAX_LOGIN_ATTEMPTS):
            self._login('wrong-password', self.ATTACKER_IP)
        self.assertEqual(self._login('wrong-password', self.ATTACKER_IP).status_code, 429)

        # The victim, from a DIFFERENT IP, is NOT locked out and can log in.
        resp = self._login(self.password, self.VICTIM_IP)
        self.assertEqual(resp.status_code, 200)

    def test_generic_error_no_user_enumeration(self):
        # Wrong password for a real user and a non-existent user both return the
        # same generic 401 (no username enumeration).
        cache.clear()
        real = self.client.post('/api/user/login/', {'username': 'lockout_user', 'password': 'nope'},
                                content_type='application/json', REMOTE_ADDR='192.0.2.10')
        fake = self.client.post('/api/user/login/', {'username': 'ghost_user', 'password': 'nope'},
                                content_type='application/json', REMOTE_ADDR='192.0.2.11')
        self.assertEqual(real.status_code, 401)
        self.assertEqual(fake.status_code, 401)



# As a deployment with NUM_PROXIES=1 sets them: the lockout and the throttles read one each.
BEHIND_ONE_PROXY = {'NUM_PROXIES': 1, 'REST_FRAMEWORK': {**settings.REST_FRAMEWORK, 'NUM_PROXIES': 1}}


@override_settings(**BEHIND_ONE_PROXY)
class AccountWideLoginLimitTests(TestCase):
    """Guessing is bounded per account, so presenting a new address each time gains nothing.

    Every request here reaches the application directly and sends its own X-Forwarded-For,
    which a declared proxy count makes the application believe.
    """
    PROXY_ADDRESS = '192.0.2.1'
    OWNER_ADDRESS = '198.51.100.20'
    USERNAME = 'account_limit_user'
    PASSWORD = 'Owner-Strong_2026!'

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        Account.objects.create_user(self.USERNAME, 'al@test.local', self.PASSWORD)
        self.client = Client()

    def sign_in(self, password, claimed_address, username=USERNAME):
        return self.client.post(
            '/api/user/login/',
            {'username': username, 'password': password},
            content_type='application/json',
            REMOTE_ADDR=self.PROXY_ADDRESS,
            HTTP_X_FORWARDED_FOR=claimed_address,
        )

    def guess_from_new_addresses(self, count, username=USERNAME):
        return [self.sign_in('wrong-password', f'203.0.113.{guess}', username) for guess in range(count)]

    def test_guesses_from_ever_new_addresses_lock_the_account(self):
        guesses = self.guess_from_new_addresses(ACCOUNT_MAX_LOGIN_FAILURES)
        self.assertEqual({guess.status_code for guess in guesses}, {401})

        from_another_new_address = self.sign_in(self.PASSWORD, '203.0.113.250')

        self.assertEqual(from_another_new_address.status_code, 429)
        self.assertTrue(from_another_new_address.json()['locked'])
        self.assertGreater(from_another_new_address.json()['remaining_seconds'], 0)

    def test_the_owner_still_signs_in_from_an_address_they_have_used(self):
        self.assertEqual(self.sign_in(self.PASSWORD, self.OWNER_ADDRESS).status_code, 200)
        self.guess_from_new_addresses(ACCOUNT_MAX_LOGIN_FAILURES)

        self.assertEqual(self.sign_in(self.PASSWORD, self.OWNER_ADDRESS).status_code, 200)

    def test_fewer_failures_than_the_limit_lock_nothing(self):
        self.guess_from_new_addresses(ACCOUNT_MAX_LOGIN_FAILURES - 1)

        self.assertEqual(self.sign_in(self.PASSWORD, '203.0.113.250').status_code, 200)

    def test_one_locked_account_does_not_lock_another(self):
        Account.objects.create_user('bystander_user', 'by@test.local', self.PASSWORD)
        self.guess_from_new_addresses(ACCOUNT_MAX_LOGIN_FAILURES)

        self.assertEqual(self.sign_in(self.PASSWORD, '203.0.113.250', 'bystander_user').status_code, 200)

    def test_wrong_two_factor_codes_count_towards_the_limit(self):
        Account.objects.filter(username=self.USERNAME).update(
            two_factor_enabled=True, two_factor_secret=encrypt_secret(generate_totp_secret()),
        )
        for guess in range(ACCOUNT_MAX_LOGIN_FAILURES):
            self.client.post(
                '/api/user/login/',
                {'username': self.USERNAME, 'password': self.PASSWORD, 'two_factor_code': '000000'},
                content_type='application/json',
                REMOTE_ADDR=self.PROXY_ADDRESS,
                HTTP_X_FORWARDED_FOR=f'203.0.113.{guess}',
            )

        self.assertEqual(self.sign_in(self.PASSWORD, '203.0.113.250').status_code, 429)


class ClientIpResolutionTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()

    def _req(self, remote_addr, xff=None):
        headers = {'REMOTE_ADDR': remote_addr}
        if xff is not None:
            headers['HTTP_X_FORWARDED_FOR'] = xff
        return self.rf.get('/', **headers)

    @override_settings(NUM_PROXIES=None)
    def test_default_uses_remote_addr_without_xff(self):
        self.assertEqual(get_client_ip(self._req('10.0.0.9')), '10.0.0.9')

    @override_settings(NUM_PROXIES=None)
    def test_default_ignores_xff(self):
        ip = get_client_ip(self._req('10.0.0.9', xff='1.1.1.1, 2.2.2.2'))
        self.assertEqual(ip, '10.0.0.9')

    @override_settings(NUM_PROXIES=0)
    def test_zero_proxies_ignores_xff(self):
        # Spoofed XFF must be ignored entirely.
        ip = get_client_ip(self._req('10.0.0.9', xff='1.1.1.1, 2.2.2.2'))
        self.assertEqual(ip, '10.0.0.9')

    @override_settings(NUM_PROXIES=1)
    def test_one_proxy_uses_rightmost_real_client(self):
        # XFF = "spoofed, real_client" — our single trusted proxy appended the real
        # client on the right; the spoofed left entry must be ignored.
        ip = get_client_ip(self._req('10.0.0.1', xff='6.6.6.6, 203.0.113.7'))
        self.assertEqual(ip, '203.0.113.7')
