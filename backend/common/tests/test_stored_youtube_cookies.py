"""No account can store YouTube cookie text: nothing read it, and it was kept unencrypted.

Run: python manage.py test common.tests.test_stored_youtube_cookies --settings=config.settings_test
"""
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from user.models import Account, UserYouTubeAccount

ACCOUNTS_URL = '/api/user/admin/youtube-accounts/'
COOKIES_COLUMN = 'cookies_file'
BEFORE_REMOVAL = [('user', '0016_account_pending_email_sent_at')]
AFTER_REMOVAL = [('user', '0017_remove_useryoutubeaccount_cookies_file')]
COOKIE_TEXT = '# Netscape HTTP Cookie File\n.example.invalid\tTRUE\t/\tTRUE\t0\tSID\tnot-a-real-session'


def stored_columns():
    with connection.cursor() as cursor:
        table = connection.introspection.get_table_description(cursor, UserYouTubeAccount._meta.db_table)
    return {column.name for column in table}


class StoredCookiesEndpointTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(Account.objects.create_user('cookie_user', 'cu@test.local', 'Owner-Strong_2026!'))

    def test_cookie_text_cannot_be_submitted_or_listed(self):
        submitted = self.client.post(
            ACCOUNTS_URL, {'account_name': 'mine', COOKIES_COLUMN: COOKIE_TEXT}, format='json',
        )

        self.assertEqual(submitted.status_code, 404)
        self.assertEqual(self.client.get(ACCOUNTS_URL).status_code, 404)
        self.assertFalse(UserYouTubeAccount.objects.exists())

    def test_the_database_has_nowhere_to_keep_cookie_text(self):
        self.assertNotIn(COOKIES_COLUMN, stored_columns())


class StoredCookiesRemovalTests(TransactionTestCase):
    def migrate_to(self, target):
        MigrationExecutor(connection).migrate(target)
        return MigrationExecutor(connection).loader.project_state(target).apps

    def test_upgrading_drops_stored_cookie_text_and_keeps_the_account_row(self):
        self.addCleanup(self.migrate_to, MigrationExecutor(connection).loader.graph.leaf_nodes())
        before = self.migrate_to(BEFORE_REMOVAL)
        owner = before.get_model('user', 'Account').objects.create(username='upgraded', email='up@test.local')
        before.get_model('user', 'UserYouTubeAccount').objects.create(
            user=owner, account_name='kept', cookies_file=COOKIE_TEXT,
        )

        after = self.migrate_to(AFTER_REMOVAL)

        self.assertNotIn(COOKIES_COLUMN, stored_columns())
        kept_names = after.get_model('user', 'UserYouTubeAccount').objects.values_list('account_name', flat=True)
        self.assertEqual(list(kept_names), ['kept'])
