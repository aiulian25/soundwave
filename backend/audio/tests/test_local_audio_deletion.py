"""Uploaded files are removed only after the database change that orphans them commits.

Covers local tracks and their cover art, and local playlist covers.

Run: python manage.py test audio.tests.test_local_audio_deletion --settings=config.settings_test
"""
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib import admin
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, transaction
from django.db.models import Model
from django.db.models.query import QuerySet
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from audio.models_local import LocalAudio, LocalAudioPlaylist
from audio.tests.test_local_storage_quota import LARGE_COVER, SMALL_COVER
from audio.views_local import BYTES_PER_GB
from user.models import Account

UPLOAD_BYTES = b'synthetic audio bytes'
COVER_BYTES = b'synthetic cover bytes'
STORAGE_USED_GB = 1.0


class LocalAudioDeletionFixture:
    def setUp(self):
        super().setUp()
        self.media_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.media_root)
        settings_override = override_settings(MEDIA_ROOT=str(self.media_root))
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.owner = Account.objects.create_user('local_del', 'local_del@test.local', 'Localpw_2026!')
        Account.objects.filter(pk=self.owner.pk).update(storage_used_gb=STORAGE_USED_GB)
        self.upload = LocalAudio.objects.create(
            owner=self.owner, title='Upload', original_filename='upload.mp3', file_size=len(UPLOAD_BYTES),
            file=SimpleUploadedFile('upload.mp3', UPLOAD_BYTES),
            cover_art=SimpleUploadedFile('cover.jpg', COVER_BYTES),
        )
        # delete() clears the instance's pk, so the row is looked up by the value kept here.
        self.upload_pk = self.upload.pk
        self.paths = [Path(self.upload.file.path), Path(self.upload.cover_art.path)]
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.client.raise_request_exception = False

    def files_on_disk(self):
        return [path.is_file() for path in self.paths]

    def upload_exists(self):
        return LocalAudio.objects.filter(pk=self.upload_pk).exists()

    def storage_used(self):
        return Account.objects.get(pk=self.owner.pk).storage_used_gb


class LocalAudioDeleteTests(LocalAudioDeletionFixture, TestCase):
    def delete_through_api(self):
        return self.client.delete(f'/api/audio/local-audio/{self.upload_pk}/')

    def test_delete_removes_the_row_the_quota_and_then_the_files(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.delete_through_api()

        self.assertEqual(response.status_code, 204)
        self.assertFalse(self.upload_exists())
        self.assertEqual(self.files_on_disk(), [False, False])
        self.assertAlmostEqual(self.storage_used(), STORAGE_USED_GB - len(UPLOAD_BYTES) / BYTES_PER_GB)

    def test_a_failure_after_the_row_delete_keeps_the_files_and_the_row(self):
        failing_quota_update = mock.patch.object(QuerySet, 'update', side_effect=DatabaseError('synthetic'))

        with self.captureOnCommitCallbacks(execute=True), failing_quota_update:
            response = self.delete_through_api()

        self.assertEqual(response.status_code, 500)
        self.assertTrue(self.upload_exists())
        self.assertEqual(self.files_on_disk(), [True, True])
        self.assertEqual(self.storage_used(), STORAGE_USED_GB)

    def test_a_failed_row_delete_keeps_the_files(self):
        with self.captureOnCommitCallbacks(execute=True), \
                mock.patch.object(Model, 'delete', side_effect=DatabaseError('synthetic')):
            with self.assertRaises(DatabaseError):
                self.upload.delete()

        self.assertTrue(self.upload_exists())
        self.assertEqual(self.files_on_disk(), [True, True])

    def test_a_rolled_back_transaction_keeps_the_files(self):
        class Abort(Exception):
            pass

        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(Abort), transaction.atomic():
                self.upload.delete()
                raise Abort

        self.assertTrue(self.upload_exists())
        self.assertEqual(self.files_on_disk(), [True, True])

    def test_files_already_gone_are_not_an_error(self):
        for path in self.paths:
            path.unlink()

        with self.captureOnCommitCallbacks(execute=True):
            response = self.delete_through_api()

        self.assertEqual(response.status_code, 204)
        self.assertFalse(self.upload_exists())

    def test_a_file_that_cannot_be_removed_is_logged_and_the_delete_stands(self):
        refused = mock.patch('audio.models_local.os.remove', side_effect=PermissionError(13, 'Permission denied'))
        # Innermost, so the removal runs while the refusal and the log capture are still active.
        with self.assertLogs('audio.models_local', level='WARNING') as logged, refused, \
                self.captureOnCommitCallbacks(execute=True):
            response = self.delete_through_api()

        self.assertEqual(response.status_code, 204)
        self.assertFalse(self.upload_exists())
        self.assertEqual(len(logged.records), 2)
        self.assertIn('Could not delete local_audio/', logged.output[0])
        self.assertNotIn(str(self.media_root), ' '.join(logged.output))


class CoverCleanupTests(LocalAudioDeletionFixture, TestCase):
    """A cover file goes with its playlist, and when another cover replaces it."""

    def setUp(self):
        super().setUp()
        self.playlist = LocalAudioPlaylist.objects.create(
            owner=self.owner, title='Mix', cover_image=SimpleUploadedFile('mix.png', SMALL_COVER),
        )
        self.playlist_pk = self.playlist.pk
        self.playlist_url = f'/api/audio/local-playlists/{self.playlist_pk}/'
        self.playlist_cover = Path(self.playlist.cover_image.path)

    def current_playlist_cover(self):
        return Path(LocalAudioPlaylist.objects.get(pk=self.playlist_pk).cover_image.path)

    def replace_playlist_cover(self, name='new.png'):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.patch(
                self.playlist_url, {'cover_image': SimpleUploadedFile(name, LARGE_COVER)}, format='multipart',
            )

    def test_deleting_a_playlist_removes_its_cover(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(self.playlist_url)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(self.playlist_cover.exists())

    def test_a_rolled_back_playlist_delete_keeps_its_cover(self):
        class Abort(Exception):
            pass

        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(Abort), transaction.atomic():
                self.playlist.delete()
                raise Abort

        self.assertTrue(LocalAudioPlaylist.objects.filter(pk=self.playlist_pk).exists())
        self.assertTrue(self.playlist_cover.exists())

    def test_replacing_a_playlist_cover_removes_the_old_file(self):
        response = self.replace_playlist_cover()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(self.playlist_cover.exists())
        self.assertEqual(self.current_playlist_cover().read_bytes(), LARGE_COVER)

    def test_clearing_a_playlist_cover_removes_the_file(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(self.playlist_url, {'cover_image': None}, format='json')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(LocalAudioPlaylist.objects.get(pk=self.playlist_pk).cover_image)
        self.assertFalse(self.playlist_cover.exists())

    def test_a_refused_replacement_keeps_the_old_cover_and_stores_nothing(self):
        Account.objects.filter(pk=self.owner.pk).update(storage_quota_gb=0)

        response = self.replace_playlist_cover()

        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(self.current_playlist_cover(), self.playlist_cover)
        self.assertEqual(list(self.playlist_cover.parent.iterdir()), [self.playlist_cover])

    def test_a_new_cover_given_a_missing_covers_name_is_kept(self):
        self.playlist_cover.unlink()

        response = self.replace_playlist_cover(name=self.playlist_cover.name)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.current_playlist_cover(), self.playlist_cover)
        self.assertEqual(self.playlist_cover.read_bytes(), LARGE_COVER)

    def test_replacing_a_tracks_cover_removes_the_old_file(self):
        old_cover = Path(self.upload.cover_art.path)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(
                f'/api/audio/local-audio/{self.upload_pk}/',
                {'cover_art': SimpleUploadedFile('new.png', LARGE_COVER)}, format='multipart',
            )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(old_cover.exists())
        self.assertEqual(Path(LocalAudio.objects.get(pk=self.upload_pk).cover_art.path).read_bytes(), LARGE_COVER)


class AccountDeletionTests(LocalAudioDeletionFixture, TransactionTestCase):
    """Exercise real commits so the serialized response includes final file counts."""

    def setUp(self):
        super().setUp()
        self.manager = Account.objects.create_superuser('local_admin', 'local_admin@test.local', 'Adminpw_2026!')
        self.admin_client = APIClient()
        self.admin_client.force_authenticate(self.manager)
        self.admin_client.raise_request_exception = False

    def delete_account(self):
        return self.admin_client.delete(f'/api/user/admin/users/{self.owner.pk}/')

    def test_shared_upload_survives_partial_cleanup_and_operator_gets_a_warning(self):
        LocalAudio.objects.create(owner=self.manager, title='Shared', file=self.upload.file.name,
                                  file_size=len(UPLOAD_BYTES))
        with self.assertLogs('user.account_lifecycle', level='WARNING') as logs, mock.patch(
            'user.account_lifecycle.remove_if_unreferenced', side_effect=PermissionError('private detail')
        ):
            response = self.admin_client.delete(f'/api/user/admin/users/{self.owner.pk}/delete_user/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Account.objects.filter(pk=self.owner.pk).exists())
        self.assertEqual(response.json()['files_deleted'], 0)
        self.assertTrue(response.json()['file_errors'])
        self.assertIn('incomplete', response.json()['message'])
        self.assertNotIn('private detail', response.content.decode())
        self.assertNotIn(self.upload.cover_art.name, response.content.decode())
        self.assertTrue(any(self.upload.cover_art.name in line and 'PermissionError' in line for line in logs.output))
        self.assertEqual([path.read_bytes() for path in self.paths], [UPLOAD_BYTES, COVER_BYTES])

    def test_deleting_the_account_removes_its_uploads(self):
        response = self.delete_account()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Account.objects.filter(pk=self.owner.pk).exists())
        self.assertEqual(self.files_on_disk(), [False, False])
        self.assertEqual(response.json()['files_deleted'], 2)

    def test_deleting_the_account_removes_its_playlist_covers(self):
        playlist = LocalAudioPlaylist.objects.create(
            owner=self.owner, title='Mix', cover_image=SimpleUploadedFile('mix.png', SMALL_COVER),
        )
        playlist_cover = Path(playlist.cover_image.path)

        response = self.delete_account()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(playlist_cover.exists())

    def test_deleting_the_account_removes_its_uploaded_avatar(self):
        avatar_dir = self.media_root / 'avatars'
        avatar_dir.mkdir()
        avatar_file = avatar_dir / 'local_del_avatar.png'
        avatar_file.write_bytes(COVER_BYTES)
        Account.objects.filter(pk=self.owner.pk).update(avatar=f'avatars/{avatar_file.name}')

        with mock.patch('user.account_lifecycle.AVATAR_DIR', avatar_dir):
            response = self.delete_account()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(avatar_file.exists())

    def test_shared_avatar_and_playlist_cover_survive_account_deletion(self):
        avatar = self.media_root / 'shared.png'
        avatar.write_bytes(COVER_BYTES)
        Account.objects.filter(pk__in=[self.owner.pk, self.manager.pk]).update(avatar='avatars/shared.png')
        playlist = LocalAudioPlaylist.objects.create(
            owner=self.owner, title='Mix', cover_image=SimpleUploadedFile('mix.png', SMALL_COVER),
        )
        LocalAudioPlaylist.objects.create(owner=self.manager, title='Other', cover_image=playlist.cover_image.name)
        with mock.patch('user.account_lifecycle.AVATAR_DIR', self.media_root):
            response = self.delete_account()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['files_deleted'], 2)
        self.assertEqual(avatar.read_bytes(), COVER_BYTES)
        self.assertEqual(Path(playlist.cover_image.path).read_bytes(), SMALL_COVER)

    def test_a_failed_account_deletion_keeps_every_upload(self):
        with mock.patch.object(Account, 'delete', side_effect=DatabaseError('synthetic')):
            response = self.delete_account()

        self.assertEqual(response.status_code, 500)
        self.assertTrue(Account.objects.filter(pk=self.owner.pk).exists())
        self.assertTrue(self.upload_exists())
        self.assertEqual(self.files_on_disk(), [True, True])

    def test_outer_rollback_after_success_restores_the_account_with_its_files(self):
        with transaction.atomic():
            response = self.delete_account()
            self.assertEqual(response.status_code, 200, response.content)
            self.assertFalse(self.upload_exists())
            self.assertEqual(self.files_on_disk(), [True, True])
            transaction.set_rollback(True)

        self.assertTrue(Account.objects.filter(pk=self.owner.pk).exists())
        self.assertTrue(self.upload_exists())
        self.assertEqual([path.read_bytes() for path in self.paths], [UPLOAD_BYTES, COVER_BYTES])

    def test_legacy_shared_upload_and_cover_stay_available_to_the_surviving_account(self):
        LocalAudio.objects.create(
            owner=self.manager, title='Shared', file=self.upload.file.name,
            cover_art=self.upload.cover_art.name, file_size=len(UPLOAD_BYTES),
        )
        response = self.admin_client.delete(f'/api/v1/user/admin/users/{self.owner.pk}/delete_user/')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['files_deleted'], 0)
        self.assertFalse(self.upload_exists())
        self.assertEqual([path.read_bytes() for path in self.paths], [UPLOAD_BYTES, COVER_BYTES])

    def django_admin_request(self):
        request = RequestFactory().post('/')
        request.user = self.manager
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def test_django_admin_single_delete_waits_for_the_outer_commit(self):
        model_admin = admin.site.get_model_admin(Account)
        with transaction.atomic():
            model_admin.delete_model(self.django_admin_request(), self.owner)
            self.assertFalse(self.upload_exists())
            self.assertEqual(self.files_on_disk(), [True, True])

        self.assertEqual(self.files_on_disk(), [False, False])

    def test_django_admin_bulk_delete_removes_both_accounts_and_their_files(self):
        other = Account.objects.create_user('other', 'other@test.local', 'Otherpw_2026!')
        playlist = LocalAudioPlaylist.objects.create(
            owner=other, title='Mix', cover_image=SimpleUploadedFile('mix.png', SMALL_COVER),
        )
        selected_ids = [self.owner.pk, other.pk]
        admin.site.get_model_admin(Account).delete_queryset(
            self.django_admin_request(), Account.objects.filter(pk__in=selected_ids),
        )

        self.assertFalse(Account.objects.filter(pk__in=selected_ids).exists())
        self.assertTrue(Account.objects.filter(pk=self.manager.pk).exists())
        self.assertEqual(self.files_on_disk(), [False, False])
        self.assertFalse(Path(playlist.cover_image.path).exists())


class PlaylistCoverLifecycleTests(LocalAudioDeletionFixture, TestCase):
    """The audit's designed test 3: a playlist's cover outlives nothing but its own committed delete."""

    def setUp(self):
        super().setUp()
        created = self.client.post(
            '/api/audio/local-playlists/',
            {'title': 'Mix', 'cover_image': SimpleUploadedFile('mix.png', SMALL_COVER, content_type='image/png')},
            format='multipart',
        )
        self.assertEqual(created.status_code, 201, created.content)
        self.playlist = LocalAudioPlaylist.objects.get(pk=created.json()['id'])
        self.playlist_pk = self.playlist.pk
        self.stored_cover = Path(self.playlist.cover_image.path)
        self.assertEqual(self.stored_cover.read_bytes(), SMALL_COVER)
        admin = Account.objects.create_superuser('cover_admin', 'cover_admin@test.local', 'Adminpw_2026!')
        self.admin_client = APIClient()
        self.admin_client.force_authenticate(admin)
        self.admin_client.raise_request_exception = False

    def playlist_exists(self):
        return LocalAudioPlaylist.objects.filter(pk=self.playlist_pk).exists()

    def delete_account(self):
        return self.admin_client.delete(f'/api/user/admin/users/{self.owner.pk}/')

    def test_the_cover_is_removed_only_once_the_row_delete_has_committed(self):
        with self.captureOnCommitCallbacks() as waiting_for_the_commit:
            response = self.client.delete(f'/api/audio/local-playlists/{self.playlist_pk}/')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(self.playlist_exists())
        self.assertTrue(self.stored_cover.exists(), 'the file went before the delete had committed')

        for run_after_commit in waiting_for_the_commit:
            run_after_commit()

        self.assertFalse(self.stored_cover.exists())

    def test_a_delete_that_rolls_back_keeps_the_playlist_and_its_cover(self):
        class RolledBack(Exception):
            pass

        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(RolledBack), transaction.atomic():
                self.playlist.delete()
                raise RolledBack

        self.assertTrue(self.playlist_exists())
        self.assertEqual(self.stored_cover.read_bytes(), SMALL_COVER)

    def test_deleting_the_owners_account_removes_the_cover(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.delete_account()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(self.playlist_exists())
        self.assertFalse(self.stored_cover.exists())

    def test_an_account_deletion_that_fails_keeps_the_playlist_and_its_cover(self):
        with mock.patch.object(Account, 'delete', side_effect=DatabaseError('synthetic')):
            response = self.delete_account()

        self.assertEqual(response.status_code, 500)
        self.assertTrue(self.playlist_exists())
        self.assertEqual(self.stored_cover.read_bytes(), SMALL_COVER)
