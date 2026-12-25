"""Addresses a fetch may reach: only ones routable on the public internet.

Literal addresses only, so nothing is resolved or contacted.

Run: python manage.py test common.tests.test_url_security --settings=config.settings_test
"""
from django.test import SimpleTestCase

from common.url_security import check_public_http_url, is_public_ip

SHARED_RANGE_ADDRESSES = ('100.64.0.1', '100.100.100.200', '100.127.255.254')
ADDRESSES_BESIDE_THE_SHARED_RANGE = ('100.63.255.255', '100.128.0.1')
PUBLIC_ADDRESSES = ('1.1.1.1', '93.184.216.34', '2606:4700:4700::1111')
INTERNAL_ADDRESSES = (
    '127.0.0.1', '10.0.0.5', '172.16.0.1', '192.168.1.10', '169.254.169.254', '0.0.0.0', '224.0.0.1',
    '::1', 'fe80::1', 'fc00::1', '::ffff:127.0.0.1',
)
INTERNAL_ADDRESS_CODE = 'internal_address'


class PublicAddressTests(SimpleTestCase):
    def test_the_shared_address_range_is_not_public(self):
        for address in SHARED_RANGE_ADDRESSES:
            with self.subTest(address=address):
                self.assertFalse(is_public_ip(address))
                self.assertFalse(is_public_ip(f'::ffff:{address}'))
                self.assertEqual(check_public_http_url(f'http://{address}/'), (False, INTERNAL_ADDRESS_CODE))

    def test_public_addresses_stay_reachable(self):
        for address in (*PUBLIC_ADDRESSES, *ADDRESSES_BESIDE_THE_SHARED_RANGE):
            with self.subTest(address=address):
                self.assertTrue(is_public_ip(address))

    def test_public_address_urls_are_accepted(self):
        self.assertEqual(check_public_http_url('https://1.1.1.1/cover.jpg'), (True, None))

    def test_internal_addresses_are_still_refused(self):
        for address in INTERNAL_ADDRESSES:
            with self.subTest(address=address):
                self.assertFalse(is_public_ip(address))
