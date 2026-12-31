"""SW-002: physical paths are shared between owners of the same video, so one owner's
delete must leave bytes another row references, and bytes only go after the commit.

Run: python manage.py test audio.tests.test_media_retention --settings=config.settings_test
"""
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib import admin
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db import transaction
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from audio.models import Audio
from audio.models_local import LocalAudio
from user.models import Account

SHARED_PATH = 'Channel/shared-YT_SHARED_01.m4a'
PRIVATE_PATH = 'Channel/private-YT_PRIVATE1.m4a'
FILE_CONTENT = b'synthetic audio bytes'


def make_audio(owner, youtube_id, file_path):
    return Audio.objects.create(
        owner=owner,
        youtube_id=youtube_id,
        title=youtube_id,
        channel_id='UC_retention',
        channel_name='Channel',
        duration=1,
        file_path=file_path,
        file_size=1,
        published_date=timezone.now(),
    )


class MediaRetentionFixture:
    def setUp(self):
        super().setUp()
        self.media_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.media_root)
        settings_override = override_settings(MEDIA_ROOT=str(self.media_root))
        settings_override.enable()
        self.addCleanup(settings_override.disable)

        (self.media_root / 'Channel').mkdir()
        self.shared_file = self.media_root / SHARED_PATH
        self.private_file = self.media_root / PRIVATE_PATH
        self.shared_file.write_bytes(FILE_CONTENT)
        self.private_file.write_bytes(FILE_CONTENT)

        self.alice = Account.objects.create_user('alice_ret', 'alice_ret@test.local', 'Alicepw_2026!')
        self.bob = Account.objects.create_user('bob_ret', 'bob_ret@test.local', 'Bobpw_2026!')
        self.alice_shared = make_audio(self.alice, 'YT_SHARED_01', SHARED_PATH)
        self.bob_shared = make_audio(self.bob, 'YT_SHARED_01', SHARED_PATH)
        self.alice_private = make_audio(self.alice, 'YT_PRIVATE1', PRIVATE_PATH)


class MediaRetentionTests(MediaRetentionFixture, TestCase):
    def _delete_track(self, owner, youtube_id):
        client = APIClient()
        client.force_authenticate(owner)
        with self.captureOnCommitCallbacks(execute=True):
            return client.delete(f'/api/audio/{youtube_id}/')

    def test_shared_bytes_stay_readable_for_the_other_owner(self):
        self.assertEqual(self._delete_track(self.alice, 'YT_SHARED_01').status_code, 204)
        self.assertEqual(self.shared_file.read_bytes(), FILE_CONTENT)
        self.assertTrue(Audio.objects.filter(pk=self.bob_shared.pk).exists())

    def test_last_reference_removes_the_file(self):
        self._delete_track(self.alice, 'YT_SHARED_01')
        self._delete_track(self.bob, 'YT_SHARED_01')
        self.assertFalse(self.shared_file.exists())

    def test_sole_owner_delete_removes_the_file(self):
        self._delete_track(self.alice, 'YT_PRIVATE1')
        self.assertFalse(self.private_file.exists())

    def test_already_missing_file_is_not_an_error(self):
        self.private_file.unlink()
        self.assertEqual(self._delete_track(self.alice, 'YT_PRIVATE1').status_code, 204)

    def test_rollback_keeps_row_and_bytes(self):
        class Abort(Exception):
            pass

        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaises(Abort), transaction.atomic():
                self.alice_private.delete()
                raise Abort
        self.assertEqual(callbacks, [])
        self.assertTrue(self.private_file.exists())
        self.assertTrue(Audio.objects.filter(youtube_id='YT_PRIVATE1').exists())


class AccountMediaRetentionTests(MediaRetentionFixture, TransactionTestCase):
    def test_registered_admin_bulk_deletion_preserves_references_and_rollback(self):
        request = RequestFactory().post('/')
        request.user = Account.objects.create_superuser('admin_bulk', 'admin_bulk@test.local', 'Adminpw_2026!')
        request.session = {}
        request._messages = FallbackStorage(request)
        upload = self.media_root / 'upload.mp3'
        upload.write_bytes(FILE_CONTENT)
        LocalAudio.objects.create(owner=self.alice, title='Upload', file=upload.name, file_size=len(FILE_CONTENT))
        make_audio(self.alice, 'LEGACY', upload.name)
        tracks = admin.site.get_model_admin(Audio)
        accounts = admin.site.get_model_admin(Account)
        with transaction.atomic():
            tracks.delete_queryset(request, Audio.objects.filter(owner=self.alice))
            self.assertFalse(Audio.objects.filter(owner=self.alice).exists())
            self.assertTrue(self.private_file.exists())
            transaction.set_rollback(True)
        self.assertEqual(Audio.objects.filter(owner=self.alice).count(), 3)
        with transaction.atomic():
            accounts.delete_queryset(request, Account.objects.filter(pk=self.alice.pk))
            self.assertTrue(upload.exists())
            self.assertTrue(self.private_file.exists())
            transaction.set_rollback(True)
        self.assertTrue(Account.objects.filter(pk=self.alice.pk).exists())
        tracks.delete_queryset(request, Audio.objects.filter(owner=self.alice))
        self.assertFalse(self.private_file.exists())
        self.assertEqual(upload.read_bytes(), FILE_CONTENT)
        self.assertEqual(self.shared_file.read_bytes(), FILE_CONTENT)
        accounts.delete_queryset(request, Account.objects.filter(pk=self.alice.pk))
        self.assertFalse(upload.exists())
        self.assertTrue(self.shared_file.exists())
        tracks.delete_queryset(request, Audio.objects.filter(owner=self.bob))
        self.assertFalse(self.shared_file.exists())

    def test_single_admin_delete_reloads_the_current_path_and_reports_cleanup_failure(self):
        request = RequestFactory().post('/')
        request.user = Account.objects.create_superuser('manager', 'manager@test.local', 'Adminpw_2026!')
        request.session = {}
        request._messages = FallbackStorage(request)
        current = self.media_root / 'current.m4a'
        current.write_bytes(FILE_CONTENT)
        Audio.objects.filter(pk=self.alice_private.pk).update(file_path=current.name)
        model_admin = admin.site.get_model_admin(Audio)
        model_admin.delete_model(request, self.alice_private)
        self.assertFalse(current.exists())
        self.assertTrue(self.private_file.exists())
        with mock.patch('user.account_lifecycle.remove_if_unreferenced', side_effect=PermissionError('busy')):
            model_admin.delete_queryset(request, Audio.objects.all())
        self.assertFalse(Audio.objects.exists())
        self.assertTrue(self.shared_file.exists())
        self.assertIn('cleanup is incomplete', str(next(iter(request._messages))))

    def delete_account(self):
        admin = Account.objects.create_superuser('admin_ret', 'admin_ret@test.local', 'Adminpw_2026!')
        client = APIClient()
        client.force_authenticate(admin)
        return client.delete(f'/api/user/admin/users/{self.alice.pk}/')

    def test_admin_user_delete_leaves_other_owners_bytes(self):
        response = self.delete_account()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['files_deleted'], 1)
        self.assertEqual(response.json()['outcome'], 'deleted')
        self.assertEqual(self.shared_file.read_bytes(), FILE_CONTENT)
        self.assertFalse(self.private_file.exists())
        self.assertTrue(Audio.objects.filter(pk=self.bob_shared.pk).exists())

    def test_partial_cleanup_reports_the_failure_without_disclosing_paths(self):
        other_file = self.media_root / 'second.m4a'
        other_file.write_bytes(FILE_CONTENT)
        make_audio(self.alice, 'YT_PRIVATE2', other_file.name)
        unlink = Path.unlink

        def refuse_one(path, *args, **kwargs):
            if path == self.private_file:
                raise PermissionError(13, 'Permission denied', str(path))
            return unlink(path, *args, **kwargs)

        with mock.patch.object(Path, 'unlink', refuse_one):
            response = self.delete_account()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Account.objects.filter(pk=self.alice.pk).exists())
        self.assertFalse(other_file.exists())
        self.assertEqual(self.private_file.read_bytes(), FILE_CONTENT)
        self.assertEqual(self.shared_file.read_bytes(), FILE_CONTENT)
        body = response.json()
        self.assertEqual(body['files_deleted'], 1)
        self.assertEqual(len(body['file_errors']), 1)
        self.assertEqual(body['outcome'], 'cleanup_incomplete')
        self.assertIn('incomplete', body['message'].lower())
        self.assertNotIn(str(self.media_root), response.content.decode())
        self.assertNotIn(PRIVATE_PATH, response.content.decode())
