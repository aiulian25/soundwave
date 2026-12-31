"""FIX-019: exercise the optional Django admin with real membership forms and files."""
import tempfile
from pathlib import Path

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path, reverse

from playlist.models import Playlist, PlaylistItem
from playlist.tests import _make_audio
from user.models import Account

urlpatterns = [path('admin/', admin.site.urls)]


@override_settings(ROOT_URLCONF=__name__)
class PlaylistMembershipAdminTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root))
        self.manager = Account.objects.create_superuser('manager', 'manager@example.test', 'Admin_019!')
        self.client.force_login(self.manager)
        alice = Account.objects.create_user('alice', 'alice@example.test')
        bob = Account.objects.create_user('bob', 'bob@example.test')
        self.custom = Playlist.objects.create(owner=alice, playlist_id='mine', title='Mine', playlist_type='custom')
        self.remote = Playlist.objects.create(owner=alice, playlist_id='remote', title='Remote', item_count=12)
        self.other = Playlist.objects.create(owner=bob, playlist_id='other', title='Other', playlist_type='custom')
        self.track = _make_audio(alice, 'same', 'First', 'first.m4a')
        self.foreign = _make_audio(bob, 'same', 'Second', 'second.m4a')
        self.missing = _make_audio(alice, 'missing', 'Missing', 'missing.m4a')
        for track in (self.track, self.foreign):
            (root / track.file_path).write_bytes(track.title.encode())

    def save_item(self, playlist, audio, item=None):
        url = (reverse('admin:playlist_playlistitem_change', args=[item.pk]) if item
               else reverse('admin:playlist_playlistitem_add'))
        return self.client.post(url, {'playlist': playlist.pk, 'audio': audio.pk, 'position': 3})

    def counts(self, playlist):
        playlist.refresh_from_db()
        return playlist.item_count, playlist.downloaded_count

    def test_cross_owner_add_and_move_are_form_errors(self):
        response = self.save_item(self.custom, self.foreign)
        self.assertEqual(response.status_code, 200)
        self.assertIn('audio', response.context['adminform'].form.errors)
        self.assertFalse(PlaylistItem.objects.exists())

        self.assertEqual(self.save_item(self.custom, self.track).status_code, 302)
        item = PlaylistItem.objects.get()
        response = self.save_item(self.other, self.track, item)
        self.assertEqual(response.status_code, 200)
        self.assertIn('audio', response.context['adminform'].form.errors)
        item.refresh_from_db()
        self.assertEqual(item.playlist_id, self.custom.pk)
        self.assertEqual(self.counts(self.custom), (1, 1))
        self.assertEqual(self.counts(self.other), (0, 0))

    def test_owner_change_between_validation_and_save_is_refused(self):
        request = RequestFactory().post('/')
        request.user = self.manager
        editor = admin.site.get_model_admin(PlaylistItem)
        form = editor.get_form(request)({'playlist': self.custom.pk, 'audio': self.track.pk, 'position': 1})
        self.assertTrue(form.is_valid(), form.errors)
        Playlist.objects.filter(pk=self.custom.pk).update(owner=self.other.owner)
        with self.assertRaises(PermissionDenied):
            editor.save_model(request, form.save(commit=False), form, change=False)
        self.assertFalse(PlaylistItem.objects.exists())
        self.assertEqual(self.counts(self.custom), (0, 0))

    def test_add_move_and_replace_keep_counts_and_remote_total(self):
        self.assertEqual(self.save_item(self.custom, self.track).status_code, 302)
        item = PlaylistItem.objects.get()
        self.assertIs(item.file_available, True)
        self.assertEqual(self.counts(self.custom), (1, 1))

        self.assertEqual(self.save_item(self.remote, self.track, item).status_code, 302)
        self.assertEqual(self.counts(self.custom), (0, 0))
        self.assertEqual(self.counts(self.remote), (12, 1))

        self.assertEqual(self.save_item(self.remote, self.missing, item).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.audio_id, self.missing.pk)
        self.assertIs(item.file_available, False)
        self.assertEqual(self.counts(self.remote), (12, 0))

    def test_rollback_restores_both_lists_and_the_membership(self):
        self.assertEqual(self.save_item(self.custom, self.track).status_code, 302)
        item = PlaylistItem.objects.get()
        with transaction.atomic():
            self.assertEqual(self.save_item(self.remote, self.track, item).status_code, 302)
            self.assertEqual(self.counts(self.remote), (12, 1))
            transaction.set_rollback(True)
        item.refresh_from_db()
        self.assertEqual(item.playlist_id, self.custom.pk)
        self.assertEqual(self.counts(self.custom), (1, 1))
        self.assertEqual(self.counts(self.remote), (12, 0))

    def test_linked_parent_owners_cannot_be_reassigned_in_admin(self):
        PlaylistItem.objects.create(playlist=self.custom, audio=self.track)
        for model, obj in (('playlist_playlist', self.custom), ('audio_audio', self.track)):
            with self.subTest(model=model):
                change = self.client.get(reverse(f'admin:{model}_change', args=[obj.pk]))
                self.assertNotIn('owner', change.context['adminform'].form.fields)
                add = self.client.get(reverse(f'admin:{model}_add'))
                self.assertIn('owner', add.context['adminform'].form.fields)
