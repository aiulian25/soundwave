"""Storage-quota accounting tests (CODE_REVIEW_REPORT Step 10).

The previous implementation was check-then-act on an in-memory copy:

    if user.storage_used_gb >= user.storage_quota_gb: raise
    ...
    user.storage_used_gb += file_size_gb
    user.save()                      # full-row write from a possibly stale instance

Two failure modes follow, and both are reproduced below: a concurrent increment is lost,
and unrelated fields edited concurrently are silently overwritten by the stale row.

Run: python manage.py test audio --settings=config.settings_test
"""
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from audio.models import Audio
from audio.models_local import LocalAudio, LocalAudioPlaylist
from audio.serializers_local import LocalAudioPlaylistSerializer
from audio.views_local import BYTES_PER_GB, LocalAudioPlaylistViewSet, LocalAudioViewSet

User = get_user_model()


class StorageQuotaAccountingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('quota_u', 'quota@test.local', 'Quotapw_2026!')
        User.objects.filter(pk=cls.user.pk).update(storage_used_gb=0.0, storage_quota_gb=50)

    # --- helpers -------------------------------------------------------------
    def _view(self, user):
        """Viewset holding an in-memory user, exactly as a real request would."""
        view = LocalAudioViewSet()
        view.request = SimpleNamespace(user=user)
        return view

    def _serializer(self, gb):
        serializer = mock.Mock()
        size = int(gb * BYTES_PER_GB)
        serializer.validated_data = {'file': SimpleNamespace(size=size)}
        serializer.save.return_value = SimpleNamespace(file_size=size)
        return serializer

    def _used(self):
        return User.objects.get(pk=self.user.pk).storage_used_gb

    def _set(self, **fields):
        User.objects.filter(pk=self.user.pk).update(**fields)

    # --- quota enforcement ---------------------------------------------------
    def test_upload_is_rejected_when_over_quota(self):
        Audio.objects.create(
            owner=self.user, youtube_id='QUOTA_FULL', title='T', channel_id='UC', channel_name='C', duration=1,
            file_path='x.m4a', file_size=50 * BYTES_PER_GB, published_date=timezone.now(),
        )
        serializer = self._serializer(gb=1)
        with self.assertRaises(PermissionDenied):
            self._view(User.objects.get(pk=self.user.pk)).perform_create(serializer)
        serializer.save.assert_not_called()  # no file written for a rejected upload

    def test_admin_bypasses_the_quota(self):
        self._set(storage_used_gb=50.0, is_admin=True)
        admin = User.objects.get(pk=self.user.pk)
        self._view(admin).perform_create(self._serializer(gb=1))
        self.assertAlmostEqual(self._used(), 51.0, places=3)

    # --- the races the old code lost ----------------------------------------
    def test_increment_does_not_lose_a_concurrent_increment(self):
        """Old code wrote `stale + 2`, discarding a concurrent writer's 5 GB."""
        view = self._view(User.objects.get(pk=self.user.pk))   # stale copy: used = 0.0
        self._set(storage_used_gb=5.0)                          # concurrent upload lands
        view.perform_create(self._serializer(gb=2))
        self.assertAlmostEqual(self._used(), 7.0, places=3)     # not 2.0

    def test_increment_does_not_overwrite_unrelated_concurrent_edits(self):
        """Old full-row save() rewrote every column from the stale instance."""
        view = self._view(User.objects.get(pk=self.user.pk))   # stale quota = 50
        self._set(storage_quota_gb=999)                         # admin raises the quota
        view.perform_create(self._serializer(gb=1))
        self.assertEqual(User.objects.get(pk=self.user.pk).storage_quota_gb, 999)

    # --- release on delete ---------------------------------------------------
    def test_delete_releases_quota(self):
        self._set(storage_used_gb=10.0)
        instance = LocalAudio.objects.create(owner=self.user, title='Synthetic', file_size=3 * BYTES_PER_GB)
        self._view(self.user).perform_destroy(instance)
        self.assertFalse(LocalAudio.objects.filter(pk=instance.pk).exists())
        self.assertAlmostEqual(self._used(), 7.0, places=3)

    def test_delete_never_drives_the_counter_negative(self):
        self._set(storage_used_gb=1.0)
        instance = LocalAudio.objects.create(owner=self.user, title='Synthetic', file_size=99 * BYTES_PER_GB)
        self._view(self.user).perform_destroy(instance)
        self.assertEqual(self._used(), 0.0)


TRACKS_URL = '/api/audio/local-audio/'
PLAYLISTS_URL = '/api/audio/local-playlists/'
QUOTA_GB = 1
QUOTA_BYTES = QUOTA_GB * BYTES_PER_GB
AUDIO_BYTES = b'synthetic audio bytes'
ONE_BYTE_OF_AUDIO = b'a'
ONE_KIB = 1024
SMALL_COVER_SIDE = 16
LARGE_COVER_SIDE = 64
NOISE_SIGMA = 64


def cover_bytes(side):
    """A real PNG; noise keeps it from compressing to nothing, so a larger side is a larger file."""
    encoded = BytesIO()
    Image.effect_noise((side, side), NOISE_SIGMA).save(encoded, format='PNG')
    return encoded.getvalue()


SMALL_COVER = cover_bytes(SMALL_COVER_SIDE)
LARGE_COVER = cover_bytes(LARGE_COVER_SIDE)


class CoverImageQuotaTests(TestCase):
    """AUD-02: uploaded cover images are bounded and count against the storage quota."""

    def setUp(self):
        self.media_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.media_root)
        settings_override = override_settings(MEDIA_ROOT=str(self.media_root))
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.user = User.objects.create_user('cover_u', 'cover@test.local', 'Coverpw_2026!')
        User.objects.filter(pk=self.user.pk).update(storage_used_gb=0.0, storage_quota_gb=QUOTA_GB)
        self.filler = Audio.objects.create(
            owner=self.user, youtube_id='COVER_FILLER', title='T', channel_id='UC', channel_name='C', duration=1,
            file_path='filler.m4a', file_size=0, published_date=timezone.now(),
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    # --- helpers -------------------------------------------------------------
    def account(self):
        return User.objects.get(pk=self.user.pk)

    def leave_free(self, free_bytes):
        """Fill the account so exactly `free_bytes` of its quota remain."""
        Audio.objects.filter(pk=self.filler.pk).update(file_size=0)
        used_by_uploads = self.account().stored_bytes()
        Audio.objects.filter(pk=self.filler.pk).update(file_size=QUOTA_BYTES - used_by_uploads - free_bytes)

    def cover(self, image_bytes=SMALL_COVER):
        return SimpleUploadedFile('cover.png', image_bytes, content_type='image/png')

    def upload_track(self, audio_bytes=AUDIO_BYTES, **extra):
        audio = SimpleUploadedFile('song.mp3', audio_bytes, content_type='audio/mpeg')
        return self.client.post(TRACKS_URL, {'file': audio, 'title': 'Song', **extra}, format='multipart')

    def replace_track_cover(self, track, image_bytes):
        return self.client.patch(
            f'{TRACKS_URL}{track.pk}/', {'cover_art': self.cover(image_bytes)}, format='multipart',
        )

    def create_playlist(self, **extra):
        return self.client.post(PLAYLISTS_URL, {'title': 'Mix', **extra}, format='multipart')

    def stored_files(self):
        return [path for path in self.media_root.rglob('*') if path.is_file()]

    def counter_bytes(self):
        return self.account().storage_used_gb * BYTES_PER_GB

    # --- track covers --------------------------------------------------------
    def test_a_cover_that_does_not_fit_refuses_the_whole_upload(self):
        self.leave_free(len(AUDIO_BYTES) + len(SMALL_COVER) - 1)

        response = self.upload_track(cover_art=self.cover())

        self.assertEqual(response.status_code, 403, response.content)
        self.assertFalse(LocalAudio.objects.filter(owner=self.user).exists())
        self.assertEqual(self.stored_files(), [])

    def test_a_track_and_cover_that_exactly_fit_are_accepted_and_counted(self):
        self.leave_free(len(AUDIO_BYTES) + len(SMALL_COVER))

        response = self.upload_track(cover_art=self.cover())

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(LocalAudio.objects.get(owner=self.user).cover_art_size, len(SMALL_COVER))
        self.assertEqual(self.account().stored_bytes(), QUOTA_BYTES)
        self.assertAlmostEqual(self.counter_bytes(), len(AUDIO_BYTES) + len(SMALL_COVER), delta=1)

    def test_a_larger_replacement_cover_must_fit_too(self):
        self.leave_free(len(AUDIO_BYTES) + len(SMALL_COVER))
        self.upload_track(cover_art=self.cover())
        track = LocalAudio.objects.get(owner=self.user)
        original_cover_name = track.cover_art.name

        response = self.replace_track_cover(track, LARGE_COVER)

        self.assertEqual(response.status_code, 403, response.content)
        track.refresh_from_db()
        self.assertEqual(track.cover_art.name, original_cover_name)
        self.assertEqual(track.cover_art_size, len(SMALL_COVER))

    def test_a_replacement_cover_counts_for_the_difference(self):
        self.upload_track(cover_art=self.cover())
        track = LocalAudio.objects.get(owner=self.user)
        self.leave_free(len(LARGE_COVER) - len(SMALL_COVER))

        response = self.replace_track_cover(track, LARGE_COVER)

        self.assertEqual(response.status_code, 200, response.content)
        track.refresh_from_db()
        self.assertEqual(track.cover_art_size, len(LARGE_COVER))
        self.assertEqual(self.account().stored_bytes(), QUOTA_BYTES)
        self.assertAlmostEqual(self.counter_bytes(), len(AUDIO_BYTES) + len(LARGE_COVER), delta=1)

    def test_editing_details_stays_possible_with_a_full_quota(self):
        self.upload_track(cover_art=self.cover())
        track = LocalAudio.objects.get(owner=self.user)
        self.leave_free(0)

        response = self.client.patch(f'{TRACKS_URL}{track.pk}/', {'title': 'Renamed'}, format='multipart')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(LocalAudio.objects.get(pk=track.pk).title, 'Renamed')

    def test_deleting_a_track_releases_its_cover_bytes(self):
        self.upload_track(cover_art=self.cover())
        track = LocalAudio.objects.get(owner=self.user)

        response = self.client.delete(f'{TRACKS_URL}{track.pk}/')

        self.assertEqual(response.status_code, 204)
        self.assertAlmostEqual(self.counter_bytes(), 0, delta=1)

    # --- playlist covers -----------------------------------------------------
    def test_a_playlist_cover_that_does_not_fit_is_refused(self):
        self.leave_free(len(SMALL_COVER) - 1)

        response = self.create_playlist(cover_image=self.cover())

        self.assertEqual(response.status_code, 403, response.content)
        self.assertFalse(LocalAudioPlaylist.objects.filter(owner=self.user).exists())
        self.assertEqual(self.stored_files(), [])

    def test_a_playlist_cover_counts_until_the_playlist_is_deleted(self):
        self.leave_free(len(SMALL_COVER))

        response = self.create_playlist(cover_image=self.cover())

        self.assertEqual(response.status_code, 201, response.content)
        playlist = LocalAudioPlaylist.objects.get(owner=self.user)
        self.assertEqual(playlist.cover_image_size, len(SMALL_COVER))
        self.assertEqual(self.account().stored_bytes(), QUOTA_BYTES)
        self.assertAlmostEqual(self.counter_bytes(), len(SMALL_COVER), delta=1)

        self.client.delete(f'{PLAYLISTS_URL}{playlist.pk}/')

        self.assertAlmostEqual(self.counter_bytes(), 0, delta=1)

    def test_a_larger_replacement_playlist_cover_must_fit_too(self):
        self.leave_free(len(SMALL_COVER))
        self.create_playlist(cover_image=self.cover())
        playlist = LocalAudioPlaylist.objects.get(owner=self.user)

        response = self.client.patch(
            f'{PLAYLISTS_URL}{playlist.pk}/', {'cover_image': self.cover(LARGE_COVER)}, format='multipart',
        )

        self.assertEqual(response.status_code, 403, response.content)
        playlist.refresh_from_db()
        self.assertEqual(playlist.cover_image_size, len(SMALL_COVER))

    def test_a_playlist_without_a_cover_needs_no_free_space(self):
        self.leave_free(0)

        response = self.create_playlist()

        self.assertEqual(response.status_code, 201, response.content)

    # --- the audit's designed scenario: 1 KiB left, one byte of audio, a larger image ----------
    def assert_refused_before_storage(self, response):
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(self.stored_files(), [])
        self.assertEqual(self.account().stored_bytes(), QUOTA_BYTES - ONE_KIB)
        self.assertAlmostEqual(self.counter_bytes(), 0, delta=1)

    def test_one_byte_of_audio_with_an_image_larger_than_the_kibibyte_left_is_refused_before_storage(self):
        self.assertGreater(len(LARGE_COVER), ONE_KIB)
        self.leave_free(ONE_KIB)

        response = self.upload_track(ONE_BYTE_OF_AUDIO, cover_art=self.cover(LARGE_COVER))

        self.assert_refused_before_storage(response)
        self.assertFalse(LocalAudio.objects.filter(owner=self.user).exists())

    def test_a_playlist_image_larger_than_the_kibibyte_left_is_refused_before_storage(self):
        self.leave_free(ONE_KIB)

        response = self.create_playlist(cover_image=self.cover(LARGE_COVER))

        self.assert_refused_before_storage(response)
        self.assertFalse(LocalAudioPlaylist.objects.filter(owner=self.user).exists())

    def test_the_same_uploads_with_room_are_measured_to_the_byte(self):
        self.leave_free(len(ONE_BYTE_OF_AUDIO) + 2 * len(LARGE_COVER))
        used_before = self.account().stored_bytes()

        track = self.upload_track(ONE_BYTE_OF_AUDIO, cover_art=self.cover(LARGE_COVER))
        used_after_the_track = self.account().stored_bytes()
        playlist = self.create_playlist(cover_image=self.cover(LARGE_COVER))

        self.assertEqual((track.status_code, playlist.status_code), (201, 201))
        self.assertEqual(used_after_the_track - used_before, len(ONE_BYTE_OF_AUDIO) + len(LARGE_COVER))
        self.assertEqual(self.account().stored_bytes() - used_after_the_track, len(LARGE_COVER))
        self.assertEqual(self.account().stored_bytes(), QUOTA_BYTES)
        on_disk = sum(path.stat().st_size for path in self.stored_files())
        self.assertEqual(on_disk, len(ONE_BYTE_OF_AUDIO) + 2 * len(LARGE_COVER))
        self.assertAlmostEqual(self.counter_bytes(), on_disk, delta=1)

    # --- limits on one image ------------------------------------------------
    def assert_every_cover_upload_is_refused(self):
        self.upload_track()
        track = LocalAudio.objects.get(owner=self.user)
        attempts = {
            'new track': lambda: self.upload_track(cover_art=self.cover()),
            'track update': lambda: self.replace_track_cover(track, SMALL_COVER),
            'new playlist': lambda: self.create_playlist(cover_image=self.cover()),
        }
        for name, attempt in attempts.items():
            with self.subTest(name):
                self.assertEqual(attempt().status_code, 400)

    def test_a_cover_over_the_byte_limit_is_refused(self):
        with mock.patch('audio.serializers_local.MAX_ARTWORK_BYTES', len(SMALL_COVER) - 1):
            self.assert_every_cover_upload_is_refused()

    def test_a_cover_over_the_pixel_limit_is_refused(self):
        with mock.patch('audio.serializers_local.MAX_ARTWORK_PIXELS', SMALL_COVER_SIDE * SMALL_COVER_SIDE - 1):
            self.assert_every_cover_upload_is_refused()


class CoverRaceTests(TransactionTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=directory.name))
        self.owner = User.objects.create_user('cover_race', 'race@test.invalid')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def cover(self, data):
        return SimpleUploadedFile('image.png', data, content_type='image/png')

    def test_rename_preserves_replacement_and_late_updates_cannot_reinsert(self):
        self.client.post(PLAYLISTS_URL, {'title': 'Mix', 'cover_image': self.cover(SMALL_COVER)})
        old = LocalAudioPlaylist.objects.get()
        url = f'{PLAYLISTS_URL}{old.pk}/'
        rename = LocalAudioPlaylistSerializer(old, data={'title': 'New'}, partial=True)
        rename.is_valid(raise_exception=True)
        response = self.client.patch(url, {'cover_image': self.cover(LARGE_COVER), 'description': 'Keep'})
        self.assertEqual(response.status_code, 200)
        rename.save()
        current = LocalAudioPlaylist.objects.get()
        self.assertEqual((current.title, current.description, current.cover_image_size), ('New', 'Keep', len(LARGE_COVER)))
        self.assertEqual(Path(current.cover_image.path).read_bytes(), LARGE_COVER)
        self.assertFalse(Path(old.cover_image.path).exists())
        self.assertEqual(self.client.delete(url).status_code, 204)
        with mock.patch.object(LocalAudioPlaylistViewSet, 'get_object', return_value=current):
            self.assertEqual(self.client.patch(url, {'title': 'Late'}).status_code, 404)
            self.assertEqual(self.client.delete(url).status_code, 404)
        self.assertFalse(LocalAudioPlaylist.objects.exists())

    def test_delete_during_cover_replacement(self):
        if connection.vendor != 'postgresql':
            self.skipTest('Requires independent row locks')
        for model, view, base, field in (
            (LocalAudioPlaylist, LocalAudioPlaylistViewSet, PLAYLISTS_URL, 'cover_image'),
            (LocalAudio, LocalAudioViewSet, TRACKS_URL, 'cover_art'),
        ):
            with self.subTest(model=model):
                data = {'title': 'Original', field: self.cover(SMALL_COVER)}
                if model is LocalAudio:
                    data['file'] = SimpleUploadedFile('a.mp3', AUDIO_BYTES, content_type='audio/mpeg')
                self.assertEqual(self.client.post(base, data).status_code, 201)
                old = model.objects.get()
                url = f'{base}{old.pk}/'
                ready = Event()

                def delete():
                    try:
                        stale = model.objects.get(pk=old.pk)
                        ready.set()
                        view().perform_destroy(stale)
                    finally:
                        connections.close_all()

                with ThreadPoolExecutor(max_workers=1) as pool:
                    with transaction.atomic():
                        self.assertEqual(self.client.patch(url, {field: self.cover(LARGE_COVER)}).status_code, 200)
                        latest = Path(getattr(model.objects.get(), field).path)
                        future = pool.submit(delete)
                        self.assertTrue(ready.wait(10))
                    future.result(timeout=10)
                self.assertFalse(model.objects.exists())
                self.assertFalse(latest.exists())
                self.assertFalse(Path(getattr(old, field).path).exists())
                self.owner.refresh_from_db()
                self.assertEqual(self.owner.storage_used_gb, 0)
