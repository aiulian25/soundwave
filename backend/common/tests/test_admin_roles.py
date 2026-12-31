"""One meaning of "admin" across the API, and an instance always keeps one.

Run: python manage.py test common.tests.test_admin_roles --settings=config.settings_test
"""
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from unittest import mock, skipUnless

from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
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

    def test_an_inactive_manager_can_be_deleted_through_either_route(self):
        for index, suffix in enumerate(('', 'delete_user/')):
            with self.subTest(suffix=suffix):
                inactive = account(f'inactive{index}', is_superuser=True, is_active=False)
                response = self.client.delete(f'/api/user/admin/users/{inactive.pk}/{suffix}')
                self.assertEqual(response.status_code, 200, response.content)
                self.assertFalse(Account.objects.filter(pk=inactive.pk).exists())
                self.assertTrue(self.stored(self.admin).is_active)

    def test_self_deletion_is_refused_even_with_another_manager(self):
        account('another_admin', is_superuser=True)
        for suffix in ('', 'delete_user/'):
            response = self.client.delete(f'/api/v1/user/admin/users/{self.admin.pk}/{suffix}')
            self.assertEqual(response.status_code, 400, response.content)
            self.assertTrue(self.stored(self.admin).is_active)

    def test_an_admin_can_step_down_while_another_remains(self):
        account('second_admin', is_admin=True)

        self.assertEqual(self.edit(self.admin, is_admin=False).status_code, 200)
        self.assertFalse(self.stored(self.admin).is_admin)

    def test_other_edits_to_the_last_admin_still_work(self):
        response = self.edit(self.admin, storage_quota_gb=77, user_notes='kept')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.stored(self.admin).storage_quota_gb, 77)

    def test_an_edit_that_leaves_the_note_out_keeps_it(self):
        member = account('member')
        note = 'Family account.\nQuota raised in March.'
        self.assertEqual(self.edit(member, user_notes=note).status_code, 200)

        response = self.edit(member, max_channels=60)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.stored(member).max_channels, 60)
        self.assertEqual(self.stored(member).user_notes, note)
        self.assertEqual(self.edit(member, user_notes='').status_code, 200)
        self.assertEqual(self.stored(member).user_notes, '')

    def test_ordinary_accounts_are_suspended_and_restored_as_before(self):
        member = account('member')

        self.assertEqual(self.toggle_active(member).status_code, 200)
        self.assertFalse(self.stored(member).is_active)
        self.assertEqual(self.toggle_active(member).status_code, 200)
        self.assertTrue(self.stored(member).is_active)


class AdminUserListPagingTests(TestCase):
    """FIX-048: every account is on exactly one page, whatever the join dates."""

    PAGE_SIZE = 50
    SAME_MOMENT = '2026-01-01T00:00:00Z'

    def setUp(self):
        self.admin = account('paging_admin', is_admin=True)
        self.client = client_for(self.admin)

    def fill_to(self, total):
        existing = Account.objects.count()
        Account.objects.bulk_create(
            Account(username=f'member{number}', email=f'member{number}@test.local')
            for number in range(existing, total)
        )
        Account.objects.update(date_joined=self.SAME_MOMENT)

    def pages(self):
        listed, page = [], 1
        while page:
            body = self.client.get('/api/user/admin/users/', {'page': page}).json()
            listed.append([row['id'] for row in body['results']])
            self.assertEqual(body['count'], Account.objects.count())
            page = page + 1 if body['next'] else None
        return listed

    def test_every_account_appears_once_across_pages(self):
        for total in (50, 51, 101):
            with self.subTest(total):
                self.fill_to(total)

                pages = self.pages()

                self.assertEqual([len(page) for page in pages], [self.PAGE_SIZE] * (total // self.PAGE_SIZE) + (
                    [total % self.PAGE_SIZE] if total % self.PAGE_SIZE else []
                ))
                seen = [account_id for page in pages for account_id in page]
                self.assertEqual(seen, sorted(Account.objects.values_list('pk', flat=True), reverse=True))

    def test_a_page_past_the_end_is_refused(self):
        self.assertEqual(self.client.get('/api/user/admin/users/', {'page': 2}).status_code, 404)


class StorageRecalculationTests(TestCase):
    """FIX-049: the admin action reports what the account really stores; it frees and limits nothing."""

    GIGABYTE = 1024 ** 3
    STORED_BYTES = GIGABYTE + GIGABYTE // 2 + GIGABYTE // 4
    STORED_GB = 1.75

    def setUp(self):
        self.admin = account('storage_admin', is_admin=True)
        self.member = account('storage_member', storage_used_gb=9.99, storage_quota_gb=7)
        self.client = client_for(self.admin)

    def recalculate(self, target):
        return self.client.post(f'/api/user/admin/users/{target.pk}/reset_storage/')

    def displayed(self, target):
        return Account.objects.get(pk=target.pk).storage_used_gb

    def fill(self):
        from audio.models import Audio
        from audio.models_artwork import Artwork
        from audio.models_local import LocalAudio
        from django.utils import timezone
        from download.models import DownloadQueue

        track = Audio.objects.create(
            owner=self.member, youtube_id='stored_one1', title='T', channel_id='UC', channel_name='C', duration=1,
            file_path='x/stored_one1.opus', file_size=self.GIGABYTE, published_date=timezone.now(),
        )
        LocalAudio.objects.create(
            owner=self.member, title='L', file='l.wav', file_size=self.GIGABYTE // 2, duration=1, audio_format='wav',
        )
        Artwork.objects.create(
            audio=track, artwork_type='audio_cover', source='manual', url='https://example.test/a.png',
            file_size=self.GIGABYTE // 4,
        )
        DownloadQueue.objects.create(
            owner=self.member, url='https://www.youtube.com/watch?v=reserved001', status='downloading',
            reserved_bytes=self.GIGABYTE,
        )
        return track

    def test_an_empty_account_is_reported_as_using_nothing(self):
        response = self.recalculate(self.member)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['storage_used_gb'], 0.0)
        self.assertEqual(self.displayed(self.member), 0.0)

    def test_downloads_uploads_and_artwork_are_counted_and_nothing_else_changes(self):
        from audio.models import Audio

        track = self.fill()

        response = self.recalculate(self.member)

        self.assertEqual(response.json()['storage_used_gb'], self.STORED_GB)
        self.assertEqual(self.displayed(self.member), self.STORED_GB)
        member = Account.objects.get(pk=self.member.pk)
        self.assertEqual(member.storage_quota_gb, 7)
        self.assertEqual(member.storage_used_bytes(), self.STORED_BYTES + self.GIGABYTE)
        self.assertEqual(Audio.objects.get(pk=track.pk).owner_id, self.member.pk)

    def test_the_figure_is_the_same_after_the_account_is_read_again(self):
        self.fill()
        self.recalculate(self.member)

        own_view = client_for(Account.objects.get(pk=self.member.pk)).get('/api/user/account/').json()

        self.assertEqual(own_view['storage_used_gb'], self.STORED_GB)
        self.assertEqual(self.displayed(self.member), self.STORED_GB)

    def test_the_system_total_follows_the_recalculated_figure(self):
        self.fill()
        self.recalculate(self.member)

        totals = self.client.get('/api/user/admin/users/system_stats/').json()

        self.assertEqual(totals['storage']['used_gb'], self.STORED_GB)

    def test_the_django_admin_batch_action_recalculates_too(self):
        from django.contrib import admin
        from user.admin_users import AccountAdmin

        self.fill()
        model_admin = AccountAdmin(Account, admin.site)
        with mock.patch.object(model_admin, 'message_user') as told:
            model_admin.recalculate_storage_usage(None, Account.objects.filter(pk=self.member.pk))

        self.assertEqual(self.displayed(self.member), self.STORED_GB)
        told.assert_called_once()


@skipUnless(connection.vendor == 'postgresql', 'Requires concurrent PostgreSQL transactions')
class ConcurrentAdminTests(TransactionTestCase):
    def overlap(self, first, second):
        """Commit the first request only after PostgreSQL confirms the second is waiting on it."""
        pids = Queue()

        def send():
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pids.put(cursor.fetchone()[0])
                return second()
            finally:
                connection.close()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                response = first()
                self.assertEqual(response.status_code, 200, response.content)
                pending = pool.submit(send)
                worker = pids.get(timeout=5)
                deadline = time.monotonic() + 5
                while True:
                    cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [worker])
                    if cursor.fetchone()[0]:
                        break
                    if pending.done() or time.monotonic() >= deadline:
                        self.fail('Account requests did not overlap at the locked row')
                    time.sleep(0.01)
            return pending.result(timeout=5)

    def test_delete_waiting_on_demotion_keeps_the_last_manager(self):
        admin = account('admin', is_admin=True)
        manager = account('manager', is_superuser=True)
        response = self.overlap(
            lambda: client_for(manager).patch(
                f'/api/user/admin/users/{admin.pk}/', {'is_admin': False}, format='json',
            ),
            lambda: client_for(admin).delete(f'/api/user/admin/users/{manager.pk}/'),
        )
        self.assertIn(response.status_code, (400, 403), response.content)
        admin.refresh_from_db()
        manager.refresh_from_db()
        self.assertFalse(admin.is_admin)
        self.assertTrue(manager.is_active and manager.is_superuser)

    def test_toggle_waiting_on_delete_cannot_recreate_the_account(self):
        admin = account('admin', is_admin=True)
        member = account('member')
        response = self.overlap(
            lambda: client_for(admin).delete(f'/api/v1/user/admin/users/{member.pk}/delete_user/'),
            lambda: client_for(admin).post(f'/api/user/admin/users/{member.pk}/toggle_active/'),
        )
        self.assertEqual(response.status_code, 404, response.content)
        self.assertFalse(Account.objects.filter(pk=member.pk).exists())


class LastLoginTests(TestCase):
    def test_only_login_changes_the_admin_timestamp(self):
        manager = client_for(account('login_manager', is_admin=True))
        member = account('login_member', is_admin=False)
        url = f'/api/user/admin/users/{member.pk}/'
        self.assertIsNone(member.last_login)
        self.assertIsNone(manager.get(url).json()['last_login'])
        self.assertEqual(manager.patch(url, {'user_notes': 'before'}, format='json').status_code, 200)
        self.assertIsNone(manager.get(url).json()['last_login'])
        login = APIClient().post('/api/user/login/', {
            'username': member.username, 'password': PASSWORD,
        }, format='json')
        self.assertEqual(login.status_code, 200)
        stamp = manager.get(url).json()['last_login']
        self.assertTrue(stamp)
        self.assertEqual(stamp, login.json()['user']['last_login'])
        self.assertEqual(manager.patch(url, {'user_notes': 'after'}, format='json').status_code, 200)
        self.assertEqual(manager.get(url).json()['last_login'], stamp)
