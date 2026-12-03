"""APP-09: avatar uploads are validated by magic bytes and re-encoded through
Pillow, rejecting renamed/polyglot/SVG/oversized files.

Run: python manage.py test common.tests --settings=config.settings_test
"""

import errno
import itertools
import shutil
import tempfile
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from unittest import mock

from django.db import DatabaseError
from django.test import TestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient
from PIL import Image

from user.models import Account
from user.avatar_utils import process_avatar_image, InvalidAvatarImage, MAX_DIMENSION
from user.views import AvatarUploadView


def make_image_bytes(fmt='PNG', size=(64, 64), color=(10, 120, 200)):
    img = Image.new('RGB', size, color)
    buf = BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


class AvatarProcessingTests(TestCase):
    def test_valid_png_processed(self):
        data, ext = process_avatar_image(make_image_bytes('PNG'))
        self.assertEqual(ext, '.png')
        self.assertEqual(Image.open(BytesIO(data)).format, 'PNG')

    def test_valid_jpeg_processed(self):
        data, ext = process_avatar_image(make_image_bytes('JPEG'))
        self.assertEqual(ext, '.jpg')
        self.assertEqual(Image.open(BytesIO(data)).format, 'JPEG')

    def test_gif_normalized_to_png(self):
        data, ext = process_avatar_image(make_image_bytes('GIF'))
        self.assertEqual(ext, '.png')  # animation/vector stripped
        self.assertEqual(Image.open(BytesIO(data)).format, 'PNG')

    def test_renamed_text_file_rejected(self):
        with self.assertRaises(InvalidAvatarImage) as cm:
            process_avatar_image(b'this is definitely not an image' * 10)
        self.assertEqual(cm.exception.code, 'invalid_image')

    def test_svg_rejected(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        with self.assertRaises(InvalidAvatarImage):
            process_avatar_image(svg)

    def test_polyglot_payload_is_stripped(self):
        polyglot = make_image_bytes('PNG') + b'<?php system($_GET[0]); ?>'
        data, ext = process_avatar_image(polyglot)
        self.assertNotIn(b'<?php', data)  # re-encoded, trailing payload gone

    def test_oversized_dimensions_downscaled(self):
        data, ext = process_avatar_image(make_image_bytes('PNG', size=(4000, 3000)))
        w, h = Image.open(BytesIO(data)).size
        self.assertLessEqual(max(w, h), MAX_DIMENSION)


class AvatarUploadViewTests(TestCase):
    def setUp(self):
        self.user = Account.objects.create_user('avataruser', 'av@test.local', 'Pw_2026!aA')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_valid_upload_accepted(self):
        upload = SimpleUploadedFile('a.png', make_image_bytes('PNG'), content_type='image/png')
        resp = self.client.post('/api/user/avatar/upload/', {'avatar': upload}, format='multipart')
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.avatar and self.user.avatar.endswith('.png'))

    def test_renamed_file_with_image_content_type_rejected(self):
        # Lying Content-Type must not bypass validation (the core APP-09 fix).
        upload = SimpleUploadedFile('evil.png', b'MZ\x90\x00 not an image', content_type='image/png')
        resp = self.client.post('/api/user/avatar/upload/', {'avatar': upload}, format='multipart')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json().get('code'), 'invalid_image')


class AvatarReplacementTests(TestCase):
    """AUD-03: the previous picture stays until the account points at a new one that is on disk."""

    UPLOAD_URL = '/api/user/avatar/upload/'
    PRESET_URL = '/api/user/avatar/preset/'
    SAME_SECOND = datetime(2026, 12, 3, 12, 0, 0)

    def setUp(self):
        self.avatar_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.avatar_dir)
        # Each upload lands in its own second unless a test says otherwise, so a reused name
        # cannot hide a lost picture.
        seconds = itertools.count()
        ticking_clock = mock.patch('user.views.datetime')
        for target in (mock.patch.object(AvatarUploadView, 'AVATAR_DIR', self.avatar_dir),
                       mock.patch('user.views.AVATAR_DIR', self.avatar_dir), ticking_clock):
            started = target.start()
            self.addCleanup(target.stop)
        started.now.side_effect = lambda: self.SAME_SECOND + timedelta(seconds=next(seconds))
        self.user = Account.objects.create_user('replaceuser', 'replace@test.local', 'Pw_2026!aA')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.client.raise_request_exception = False

    def upload(self, color=(10, 120, 200)):
        image = SimpleUploadedFile('a.png', make_image_bytes('PNG', color=color), content_type='image/png')
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.UPLOAD_URL, {'avatar': image}, format='multipart')

    def stored_avatar(self):
        return Account.objects.get(pk=self.user.pk).avatar

    def file_of(self, avatar_value):
        return self.avatar_dir / avatar_value.split('/')[-1]

    def files_on_disk(self):
        return sorted(path.name for path in self.avatar_dir.iterdir())

    def with_first_avatar(self):
        self.assertEqual(self.upload().status_code, 200)
        first = self.stored_avatar()
        self.assertTrue(self.file_of(first).is_file())
        return first

    def test_a_replacement_removes_the_previous_picture_only_after_saving(self):
        first = self.with_first_avatar()

        response = self.upload(color=(200, 10, 10))

        self.assertEqual(response.status_code, 200)
        second = self.stored_avatar()
        self.assertNotEqual(second, first)
        self.assertEqual(response.json()['avatar'], second)
        self.assertEqual(self.files_on_disk(), [self.file_of(second).name])

    def test_a_failed_write_keeps_the_previous_picture_and_leaves_nothing_behind(self):
        first = self.with_first_avatar()
        disk_full = OSError(errno.ENOSPC, 'No space left on device')
        failure_points = {
            'opening the new file': mock.patch('user.views.open', create=True, side_effect=disk_full),
            'flushing it to disk': mock.patch('user.views.os.fsync', side_effect=disk_full),
        }

        for failure_point, failure in failure_points.items():
            with self.subTest(failure_point), failure:
                response = self.upload(color=(200, 10, 10))

                self.assertEqual(response.status_code, 500)
                self.assertEqual(self.stored_avatar(), first)
                self.assertEqual(self.files_on_disk(), [self.file_of(first).name])

    def test_a_failed_save_keeps_the_previous_picture_and_removes_the_new_file(self):
        first = self.with_first_avatar()

        with mock.patch.object(Account, 'save', side_effect=DatabaseError('synthetic')):
            response = self.upload(color=(200, 10, 10))

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.stored_avatar(), first)
        self.assertEqual(self.files_on_disk(), [self.file_of(first).name])

    def test_uploads_in_the_same_second_never_share_a_file(self):
        with mock.patch('user.views.datetime') as clock:
            clock.now.side_effect = None
            clock.now.return_value = self.SAME_SECOND
            first = self.with_first_avatar()
            response = self.upload(color=(200, 10, 10))

        self.assertEqual(response.status_code, 200)
        second = self.stored_avatar()
        self.assertNotEqual(second, first)
        self.assertEqual(self.files_on_disk(), [self.file_of(second).name])

    def test_choosing_a_preset_removes_the_custom_picture_only_after_saving(self):
        first = self.with_first_avatar()

        with mock.patch.object(Account, 'save', side_effect=DatabaseError('synthetic')), \
                self.captureOnCommitCallbacks(execute=True):
            failed = self.client.post(self.PRESET_URL, {'preset': 3}, format='json')
        self.assertEqual(failed.status_code, 500)
        self.assertEqual(self.files_on_disk(), [self.file_of(first).name])

        with self.captureOnCommitCallbacks(execute=True):
            chosen = self.client.post(self.PRESET_URL, {'preset': 3}, format='json')
        self.assertEqual(chosen.status_code, 200)
        self.assertEqual(self.stored_avatar(), 'preset_3')
        self.assertEqual(self.files_on_disk(), [])

    def test_removing_the_picture_deletes_the_file_only_after_saving(self):
        first = self.with_first_avatar()

        with mock.patch.object(Account, 'save', side_effect=DatabaseError('synthetic')), \
                self.captureOnCommitCallbacks(execute=True):
            failed = self.client.delete(self.UPLOAD_URL)
        self.assertEqual(failed.status_code, 500)
        self.assertEqual(self.stored_avatar(), first)
        self.assertEqual(self.files_on_disk(), [self.file_of(first).name])

        with self.captureOnCommitCallbacks(execute=True):
            removed = self.client.delete(self.UPLOAD_URL)
        self.assertEqual(removed.status_code, 200)
        self.assertIsNone(self.stored_avatar())
        self.assertEqual(self.files_on_disk(), [])

