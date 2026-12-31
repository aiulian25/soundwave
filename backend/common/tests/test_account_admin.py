"""FIX-018: exercise the optional Django admin through its real forms and actions."""
from django.contrib import admin
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path, reverse

from user.models import Account, Passkey


urlpatterns = [path('admin/', admin.site.urls)]


@override_settings(ROOT_URLCONF=__name__)
class AccountAdminTests(TestCase):
    def setUp(self):
        self.manager = Account.objects.create_superuser('manager', 'manager@example.test', 'Fixture_only_42!')
        self.member = Account.objects.create_user('member', 'member@example.test')
        self.client.force_login(self.manager)
        self.list_url = reverse('admin:user_account_changelist')
        self.change_url = reverse('admin:user_account_change', args=[self.manager.pk])

    def edit_manager(self, **fields):
        return self.client.post(self.change_url, {
            'username': self.manager.username, 'email': self.manager.email,
            'storage_quota_gb': 75, 'max_channels': 50, 'max_playlists': 50,
            'is_staff': 'on', **fields,
        })

    def action(self, name, *accounts, **fields):
        return self.client.post(self.list_url, {
            'action': name, '_selected_action': [user.pk for user in accounts], **fields,
        })

    def test_change_form_cannot_demote_or_suspend_the_last_manager(self):
        for flags in ({'is_active': 'on'}, {'is_admin': 'on', 'is_superuser': 'on'}):
            with self.subTest(flags=flags):
                response = self.edit_manager(**flags)
                if response.status_code == 302:
                    notices = get_messages(response.wsgi_request)
                    self.assertIn('last active admin', ' '.join(map(str, notices)).lower())
                else:
                    self.assertContains(response, 'last active admin')
                self.manager.refresh_from_db()
                self.assertTrue(self.manager.is_active and self.manager.is_admin and self.manager.is_superuser)
                self.assertEqual(self.manager.storage_quota_gb, 50)

    def test_normal_edit_preserves_authenticator_settings(self):
        Account.objects.filter(pk=self.manager.pk).update(two_factor_enabled=True, two_factor_secret='fixture')
        response = self.edit_manager(is_active='on', is_admin='on', is_superuser='on', two_factor_secret='')
        self.assertEqual(response.status_code, 302)
        self.manager.refresh_from_db()
        self.assertEqual(self.manager.storage_quota_gb, 75)
        self.assertTrue(self.manager.two_factor_enabled)
        self.assertEqual(self.manager.two_factor_secret, 'fixture')

    def test_bulk_suspension_is_all_or_nothing(self):
        response = self.action('disable_users', self.member, self.manager)
        self.assertIn(response.status_code, (302, 403))
        self.assertEqual(Account.objects.filter(is_active=True).count(), 2)
        for action, expected in (('disable_users', False), ('enable_users', True)):
            self.assertEqual(self.action(action, self.member).status_code, 302)
            self.member.refresh_from_db()
            self.assertIs(self.member.is_active, expected)

    def test_self_deletion_refuses_the_whole_selection_even_with_another_manager(self):
        Account.objects.create_superuser('other', 'other@example.test', 'Fixture_only_53!')
        url = reverse('admin:user_account_delete', args=[self.manager.pk])
        self.assertIn(self.client.post(url, {'post': 'yes'}).status_code, (302, 403))
        self.assertEqual(Account.objects.count(), 3)
        response = self.action('delete_selected', self.member, self.manager, post='yes')
        self.assertIn(response.status_code, (302, 403))
        self.assertEqual(Account.objects.count(), 3)
        self.assertFalse(LogEntry.objects.filter(action_flag=DELETION).exists())

    def test_staff_with_delete_permission_cannot_delete_the_only_manager(self):
        self.member.is_staff = True
        self.member.save(update_fields=['is_staff'])
        self.member.user_permissions.set(Permission.objects.filter(
            content_type__app_label='user', codename__in=['view_account', 'delete_account'],
        ))
        self.client.force_login(self.member)
        self.assertIn(self.action('delete_selected', self.manager, post='yes').status_code, (302, 403))
        self.assertTrue(Account.objects.filter(pk=self.manager.pk).exists())
        self.assertFalse(LogEntry.objects.filter(action_flag=DELETION).exists())

        Account.objects.create_superuser('other', 'other@example.test', 'Fixture_only_53!')
        self.assertEqual(self.action('delete_selected', self.manager, post='yes').status_code, 302)
        self.assertFalse(Account.objects.filter(pk=self.manager.pk).exists())
        self.assertEqual(LogEntry.objects.filter(action_flag=DELETION).count(), 1)

    def test_bulk_reset_requires_confirmation_and_only_resets_selected_accounts(self):
        Account.objects.filter(pk=self.member.pk).update(
            two_factor_enabled=True, two_factor_secret='fixture', backup_codes=['fixture-code'],
        )
        for user in (self.manager, self.member):
            Passkey.objects.create(
                user=user, name='Example', rp_id='example.test', credential_id=user.username, public_key='fixture',
            )

        prompt = self.action('reset_2fa', self.member, index='0')
        self.assertContains(prompt, 'name="confirm_reset"')
        self.assertContains(prompt, 'name="_selected_action"')
        for phrase in ('passkeys', 'backup codes', 'authenticator', self.member.username):
            self.assertIn(phrase, prompt.content.decode().lower())
        self.member.refresh_from_db()
        self.assertTrue(self.member.two_factor_enabled)
        self.assertEqual(self.member.backup_codes, ['fixture-code'])
        self.assertTrue(self.member.passkeys.exists())

        response = self.action('reset_2fa', self.member, confirm_reset='yes')
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertFalse(self.member.two_factor_enabled)
        self.assertFalse(self.member.two_factor_secret)
        self.assertEqual(self.member.backup_codes, [])
        self.assertFalse(self.member.passkeys.exists())
        self.assertTrue(self.manager.passkeys.exists())

    def test_view_permission_does_not_allow_lifecycle_changes(self):
        self.member.is_staff = True
        self.member.save(update_fields=['is_staff'])
        self.member.user_permissions.add(Permission.objects.get(content_type__app_label='user', codename='view_account'))
        self.client.force_login(self.member)
        self.assertEqual(self.edit_manager(is_active='on').status_code, 403)
        request = RequestFactory().get(self.list_url)
        request.user = self.member
        actions = admin.site.get_model_admin(Account).get_actions(request)
        self.assertTrue({'enable_users', 'disable_users', 'reset_2fa', 'delete_selected'}.isdisjoint(actions))

    @override_settings(ENABLE_DJANGO_ADMIN=True)
    def test_storage_bars_render_in_populated_list(self):
        account_admin = admin.site.get_model_admin(Account)
        self.assertIn('>0.0%<', account_admin.storage_usage(self.manager))
        self.member.storage_used_gb = 6.267
        self.member.save(update_fields=['storage_used_gb'])
        bar = account_admin.storage_usage(self.member)
        self.assertIn('>12.5%<', bar)
        self.assertIn('width:12.534%', bar)
        response = self.client.get(self.list_url)
        self.assertContains(response, '>0.0%<')
        self.assertContains(response, '>12.5%<')
        self.member.storage_used_gb = 60
        over = account_admin.storage_usage(self.member)
        self.assertIn("width:100%", over)
        self.assertIn(">120.0%<", over)


class AccountBookmarksTests(TestCase):
    def test_legacy_bookmark_is_narrow_and_both_api_prefixes_stay_separate(self):
        from django.conf import settings
        from django.urls import resolve

        for old in ('/admin/users', '/admin/users/'):
            self.assertRedirects(self.client.get(old), '/settings/users', fetch_redirect_response=False)
        self.assertEqual(resolve('/settings/users').url_name, 'frontend')
        for path in ('/admin/', '/admin/users/other/'):
            self.assertEqual(self.client.get(path).status_code, 302 if settings.ENABLE_DJANGO_ADMIN else 404)
        for prefix in ('/api/', '/api/v1/'):
            self.assertIn(self.client.get(prefix + 'user/admin/users/').status_code, (401, 403))
