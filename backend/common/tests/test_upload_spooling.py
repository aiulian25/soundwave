"""Large uploads wait on the cache volume while they arrive, not in the small system temp directory.

Run: python manage.py test common.tests.test_upload_spooling --settings=config.settings_test
"""
import os
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile, TemporaryUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from audio.models_local import LocalAudio
from common.scratch import EXPORT, create_workspace, prepare_upload_spool
from common.tests.test_connection_settings import settings_loaded_with
from user.models import Account

UPLOAD_URL = '/api/audio/local-audio/'
CACHE_VOLUME = '/app/cache/'
BYTES_PAST_THE_MEMORY_LIMIT = 1024


class UploadSpoolLocationTests(SimpleTestCase):
    def test_unsafe_scratch_settings_are_rejected_before_the_spool_is_created(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            media = base / 'media'
            data = base / 'data'
            export = base / 'exports'
            spool = base / 'spool'
            alias = base / 'alias'
            alias.symlink_to(export, target_is_directory=True)
            for key in ('EXPORT_SCRATCH_DIR', 'UPLOAD_TEMP_DIR'):
                other = spool if key == 'EXPORT_SCRATCH_DIR' else export
                for bad in ('', '  ', '.', 'relative', '/', '/tmp', '//tmp', '/app/cache', base, media,
                            '/' + str(media), media / 'music', data, data / 'avatars', alias, alias / 'nested',
                            other, other / 'nested', base / 'spare' / '..' / 'audio'):
                    with self.subTest(key=key, bad=bad):
                        values = dict(MEDIA_ROOT=str(media), DATA_DIR=str(data),
                                      EXPORT_SCRATCH_DIR=str(export), UPLOAD_TEMP_DIR=str(spool))
                        values[key] = str(bad)
                        with self.assertRaisesRegex(ValueError, key):
                            settings_loaded_with(**values)
            self.assertFalse(spool.exists())

    def test_standalone_sibling_directories_remain_usable(self):
        with tempfile.TemporaryDirectory() as folder:
            loaded = settings_loaded_with(
                DATA_DIR=folder, MEDIA_ROOT=f'{folder}/audio',
                EXPORT_SCRATCH_DIR=f'{folder}/export-scratch', UPLOAD_TEMP_DIR=f'{folder}/upload-tmp',
            )
            self.assertTrue(Path(loaded['FILE_UPLOAD_TEMP_DIR']).is_dir())

    def test_boot_collects_only_its_own_interrupted_uploads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            legacy = root / 'tmpold.upload.mp3'
            foreign = root / 'other' / 'recording.mp3'
            foreign.parent.mkdir()
            export = create_workspace(root, EXPORT) / 'current.zip'
            for path in (foreign, legacy, export):
                path.write_bytes(b'keep')

            previous = prepare_upload_spool(root)
            (previous / 'tmp1.upload.mp3').write_bytes(b'incomplete')
            link = root / '.soundwave-upload-link'
            link.symlink_to(foreign.parent, target_is_directory=True)
            current = prepare_upload_spool(root)

            self.assertTrue(current.is_dir())
            self.assertEqual(current.parent, root)
            self.assertFalse(previous.exists())
            self.assertTrue(link.is_symlink())
            for path in (foreign, legacy, export):
                self.assertEqual(path.read_bytes(), b'keep')

    def test_an_installed_instance_spools_on_the_cache_volume(self):
        # Read the installation default without creating directories on the host.
        with mock.patch('os.makedirs') as make_directory:
            spool_directory = settings_loaded_with(UPLOAD_TEMP_DIR=None)['FILE_UPLOAD_TEMP_DIR']

        make_directory.assert_any_call(spool_directory, exist_ok=True)
        self.assertTrue(spool_directory.startswith(CACHE_VOLUME), spool_directory)
        self.assertNotEqual(os.path.commonpath([spool_directory, tempfile.gettempdir()]), tempfile.gettempdir())

    def test_the_directory_can_be_moved_and_is_made_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            moved_to = os.path.join(folder, 'spool')

            self.assertEqual(settings_loaded_with(UPLOAD_TEMP_DIR=moved_to)['FILE_UPLOAD_TEMP_DIR'], moved_to)
            self.assertTrue(os.path.isdir(moved_to))


class LargeUploadTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.media_root = os.path.join(folder.name, 'media')
        self.spool_directory = os.path.join(folder.name, 'cache', 'upload-tmp')
        os.makedirs(self.spool_directory)
        self.client = APIClient()
        self.client.force_authenticate(Account.objects.create_user('uploader', 'uploader@test.local', 'Uploadpw_2026!'))

    def upload(self, size):
        """Post a track of this size; `spooled_names` then lists uploads written to the spool directory."""
        track = SimpleUploadedFile('long-mix.mp3', b'\0' * size, content_type='audio/mpeg')
        self.spooled_names = []
        write_to_disk = TemporaryUploadedFile.__init__

        def recording_write_to_disk(upload, name, *args, **kwargs):
            write_to_disk(upload, name, *args, **kwargs)
            if os.path.dirname(upload.temporary_file_path()) == self.spool_directory:
                self.spooled_names.append(name)

        with override_settings(MEDIA_ROOT=self.media_root, FILE_UPLOAD_TEMP_DIR=self.spool_directory), \
                mock.patch.object(TemporaryUploadedFile, '__init__', recording_write_to_disk):
            return self.client.post(UPLOAD_URL, {'file': track, 'title': 'Long mix'}, format='multipart')

    def test_an_upload_too_large_for_memory_is_spooled_there_and_then_stored(self):
        size = settings.FILE_UPLOAD_MAX_MEMORY_SIZE + BYTES_PAST_THE_MEMORY_LIMIT

        response = self.upload(size)

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.spooled_names, ['long-mix.mp3'])
        self.assertEqual(os.listdir(self.spool_directory), [])
        self.assertEqual(LocalAudio.objects.get().file_size, size)

    def test_a_small_upload_stays_in_memory(self):
        response = self.upload(BYTES_PAST_THE_MEMORY_LIMIT)

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.spooled_names, [])
