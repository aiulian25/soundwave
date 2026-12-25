"""A username chosen on the profile page holds only letters, digits and underscores.

Run: python manage.py test common.tests.test_profile_username --settings=config.settings_test
"""
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from user.models import Account

PROFILE_URL = '/api/user/profile/'
PASSWORD = 'Owner-Strong_2026!'
ORIGINAL_NAME = 'profile_owner'
LONGEST_NAME = 'a' * 30
REFUSED_NAMES = {
    'a line break': 'forged_name\nINFO security.audit Successful login user=admin',
    'a control character': 'tab_\tname',
    'a space': 'two_words here',
    'punctuation': 'drop_table;--',
    'markup': '<b>_bold</b>',
    'a letter from another script': 'имя_пользователя',
    'too few characters': 'ab',
    'too many characters': LONGEST_NAME + 'a',
    'a list': ['list_name'],
}


@override_settings(EMAIL_VERIFICATION_REQUIRED=False)
class ProfileUsernameTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner = Account.objects.create_user(ORIGINAL_NAME, 'owner@test.local', PASSWORD)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def rename_to(self, username, **other_fields):
        return self.client.patch(
            PROFILE_URL, {'username': username, 'current_password': PASSWORD, **other_fields}, format='json',
        )

    def stored_name(self):
        return Account.objects.get(pk=self.owner.pk).username

    def test_names_with_anything_but_letters_digits_and_underscores_are_refused(self):
        for reason, name in REFUSED_NAMES.items():
            with self.subTest(reason=reason):
                response = self.rename_to(name)

                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(self.stored_name(), ORIGINAL_NAME)

    def test_plain_names_are_accepted_up_to_the_longest_the_account_can_hold(self):
        for name in ('new_name_2026', 'ABC', LONGEST_NAME):
            with self.subTest(name=name):
                response = self.rename_to(name)

                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(self.stored_name(), name)

    def test_an_older_name_sent_back_unchanged_does_not_block_other_edits(self):
        Account.objects.filter(pk=self.owner.pk).update(username='older.name-1')
        self.owner.refresh_from_db()

        response = self.rename_to('older.name-1', email='moved@test.local')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Account.objects.get(pk=self.owner.pk).email, 'moved@test.local')
