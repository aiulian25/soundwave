"""One meaning of "admin" across the API, and an instance always keeps one.

Run: python manage.py test common.tests.test_admin_roles --settings=config.settings_test
"""
from django.test import TestCase
from rest_framework.test import APIClient

from user.models import Account

PASSWORD = 'Rolespw_2026!'
ADMIN_ONLY_URLS = ('/api/ready/', '/api/task/', '/api/audio/lyrics-cache/stats/', '/api/user/admin/users/')
REFUSED = 403


def account(username, **flags):
    created = Account.objects.create_user(username, f'{username}@test.local', PASSWORD)
    Account.objects.filter(pk=created.pk).update(**flags)
    return Account.objects.get(pk=created.pk)


def client_for(signed_in_account):
    client = APIClient()
    client.force_authenticate(signed_in_account)
    return client


class AdminMeaningTests(TestCase):
    def statuses_for(self, signed_in_account):
        client = client_for(signed_in_account)
        return {url: client.get(url).status_code for url in ADMIN_ONLY_URLS}

    def test_an_admin_made_in_the_interface_reaches_every_admin_endpoint(self):
        statuses = self.statuses_for(account('made_admin', is_admin=True))

        self.assertNotIn(REFUSED, statuses.values(), statuses)

    def test_a_superuser_reaches_every_admin_endpoint(self):
        statuses = self.statuses_for(account('super_only', is_superuser=True))

        self.assertNotIn(REFUSED, statuses.values(), statuses)

    def test_staff_alone_is_not_an_admin_anywhere(self):
        statuses = self.statuses_for(account('staff_only', is_staff=True))

        self.assertEqual(set(statuses.values()), {REFUSED}, statuses)

    def test_an_ordinary_account_is_refused_everywhere(self):
        statuses = self.statuses_for(account('ordinary'))

        self.assertEqual(set(statuses.values()), {REFUSED}, statuses)


class LastAdminTests(TestCase):
    def setUp(self):
        self.admin = account('only_admin', is_admin=True)
        self.client = client_for(self.admin)

    def edit(self, target, **changes):
        return self.client.patch(f'/api/user/admin/users/{target.pk}/', changes, format='json')

    def toggle_active(self, target):
        return self.client.post(f'/api/user/admin/users/{target.pk}/toggle_active/')

    def stored(self, target):
        return Account.objects.get(pk=target.pk)

    def test_the_last_active_admin_cannot_be_demoted_or_deactivated(self):
        attempts = {
            'demoted': lambda: self.edit(self.admin, is_admin=False),
            'deactivated in the edit form': lambda: self.edit(self.admin, is_active=False),
            'deactivated with the toggle': lambda: self.toggle_active(self.admin),
        }
        for change, attempt in attempts.items():
            with self.subTest(change=change):
                response = attempt()

                self.assertEqual(response.status_code, 400, response.content)
                self.assertTrue(self.stored(self.admin).is_admin)
                self.assertTrue(self.stored(self.admin).is_active)

    def test_an_inactive_admin_does_not_count_as_one_who_remains(self):
        account('suspended_admin', is_admin=True, is_active=False)

        self.assertEqual(self.edit(self.admin, is_admin=False).status_code, 400)

    def test_an_admin_can_step_down_while_another_remains(self):
        account('second_admin', is_admin=True)

        self.assertEqual(self.edit(self.admin, is_admin=False).status_code, 200)
        self.assertFalse(self.stored(self.admin).is_admin)

    def test_other_edits_to_the_last_admin_still_work(self):
        response = self.edit(self.admin, storage_quota_gb=77, user_notes='kept')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.stored(self.admin).storage_quota_gb, 77)

    def test_ordinary_accounts_are_suspended_and_restored_as_before(self):
        member = account('member')

        self.assertEqual(self.toggle_active(member).status_code, 200)
        self.assertFalse(self.stored(member).is_active)
        self.assertEqual(self.toggle_active(member).status_code, 200)
        self.assertTrue(self.stored(member).is_active)
