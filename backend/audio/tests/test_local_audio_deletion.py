"""AUD-02: an uploaded file's bytes are removed only after its database delete commits.

Run: python manage.py test audio.tests.test_local_audio_deletion --settings=config.settings_test
"""
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, transaction
from django.db.models import Model
from django.db.models.query import QuerySet
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from audio.models_local import LocalAudio
from audio.views_local import BYTES_PER_GB
from user.models import Account

UPLOAD_BYTES = b'synthetic audio bytes'
COVER_BYTES = b'synthetic cover bytes'
STORAGE_USED_GB = 1.0


class LocalAudioDeletionTestCase(TestCase):
    def setUp(self):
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


class LocalAudioDeleteTests(LocalAudioDeletionTestCase):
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


class AccountDeletionTests(LocalAudioDeletionTestCase):
    def setUp(self):
        super().setUp()
        admin = Account.objects.create_superuser('local_admin', 'local_admin@test.local', 'Adminpw_2026!')
        self.admin_client = APIClient()
        self.admin_client.force_authenticate(admin)
        self.admin_client.raise_request_exception = False

    def delete_account(self):
        return self.admin_client.delete(f'/api/user/admin/users/{self.owner.pk}/')

    def test_deleting_the_account_removes_its_uploads(self):
        response = self.delete_account()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Account.objects.filter(pk=self.owner.pk).exists())
        self.assertEqual(self.files_on_disk(), [False, False])
        self.assertEqual(response.json()['files_deleted'], 2)

    def test_a_failed_account_deletion_keeps_every_upload(self):
        with mock.patch.object(Account, 'delete', side_effect=DatabaseError('synthetic')):
            response = self.delete_account()

        self.assertEqual(response.status_code, 500)
        self.assertTrue(Account.objects.filter(pk=self.owner.pk).exists())
        self.assertTrue(self.upload_exists())
        self.assertEqual(self.files_on_disk(), [True, True])
