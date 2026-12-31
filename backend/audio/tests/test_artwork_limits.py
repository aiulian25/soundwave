"""Requested artwork downloads are charged to the account's quota and cannot fill the shared workers.

Run: python manage.py test audio.tests.test_artwork_limits --settings=config.settings_test
"""
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO, StringIO
from pathlib import Path
from threading import Barrier
from unittest import mock, skipUnless

import requests
from celery.exceptions import SoftTimeLimitExceeded
from django.core.management import call_command
from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from audio import tasks_artwork
from audio.artwork_archive import archive_track_artwork
from audio.id3_service import ID3TagService
from audio.models import Audio
from audio.tests.test_media_lifecycle import write_wav
from download.models import DownloadQueue
from audio.models_artwork import Artwork
from audio.storage_service import publish_tagged_copy
from audio.tasks_artwork import download_artwork, embed_artwork_in_audio
from audio.tests.test_artwork_fetch import ArtworkFetchTestCase
from channel.models import Channel
from common.safe_http import FetchedResponse
from user.models import Account

ARTWORK_ROOT = '/api/audio/api/artwork/'
FETCH = 'audio.tasks_artwork.fetch_public_url'
DOWNLOAD_DELAY = 'audio.tasks_artwork.download_artwork.delay'
EMBED_DELAY = 'audio.tasks_artwork.embed_artwork_in_audio.delay'
GIGABYTE = 1024 ** 3
JOBS_PER_HOUR = 60


def noise_image(side, image_format='PNG'):
    """An image whose size on disk follows its dimensions."""
    buffer = BytesIO()
    Image.frombytes('RGB', (side, side), os.urandom(side * side * 3)).save(buffer, format=image_format)
    return buffer.getvalue()


class ArtworkLimitTestCase(ArtworkFetchTestCase):
    def setUp(self):
        super().setUp()
        embed = mock.patch(EMBED_DELAY)
        embed.start()
        self.addCleanup(embed.stop)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def another_artwork(self, **fields):
        details = {'artwork_type': 'audio_cover', 'source': 'manual', 'url': 'https://images.example.org/a', **fields}
        return Artwork.objects.create(audio=self.audio, **details)

    def download(self, artwork, image_data):
        with mock.patch(FETCH, return_value=FetchedResponse(image_data, 'image/png')):
            download_artwork(artwork.pk)
        artwork.refresh_from_db()

    def bytes_on_disk(self):
        return sum(image.stat().st_size for image in self.stored_files())

    def leave_free(self, free_bytes):
        Account.objects.filter(pk=self.owner.pk).update(storage_quota_gb=1)
        self.owner.refresh_from_db()
        self.audio.file_size = 0
        self.audio.save(update_fields=['file_size'])
        self.audio.file_size = GIGABYTE - self.owner.stored_bytes() - free_bytes
        self.audio.save(update_fields=['file_size'])


class ArtworkQuotaTests(ArtworkLimitTestCase):
    def archive(self, data):
        with mock.patch('audio.artwork_archive.fetch_public_url', return_value=FetchedResponse(data, 'image/png')):
            return archive_track_artwork(self.audio)

    def test_archive_checks_reservations_exact_fit_and_replacement_delta(self):
        image = noise_image(20)
        self.leave_free(len(image))
        job = DownloadQueue.objects.create(owner=self.owner, status='downloading', reserved_bytes=1, url='https://example.test/')
        self.assertIsNone(self.archive(image))
        self.assertEqual(self.stored_files(), [])
        job.delete()
        kept = self.archive(image)
        self.assertEqual(self.owner.stored_bytes(), GIGABYTE)
        original = self.media_root / kept.local_path
        self.audio.thumbnail_url += '-replacement'
        self.audio.save(update_fields=['thumbnail_url'])
        self.assertEqual(self.archive(noise_image(40)).pk, kept.pk)
        self.assertEqual(original.read_bytes(), image)
        smaller = noise_image(10)
        with self.captureOnCommitCallbacks(execute=True):
            replaced = self.archive(smaller)
            self.assertEqual(original.read_bytes(), image)
        self.assertFalse(original.exists())
        self.assertEqual((self.media_root / replaced.local_path).read_bytes(), smaller)
        self.assertEqual(self.owner.stored_bytes(), GIGABYTE - len(image) + len(smaller))

    def test_archive_honors_admin_and_preserves_previous_file_on_rollback(self):
        self.leave_free(-1)
        image = noise_image(10)
        self.assertIsNone(self.archive(image))
        Account.objects.filter(pk=self.owner.pk).update(is_admin=True)
        saved = self.archive(image)
        self.audio.thumbnail_url += '-another'
        self.audio.save(update_fields=['thumbnail_url'])
        with transaction.atomic():
            self.archive(noise_image(20))
            transaction.set_rollback(True)
        saved.refresh_from_db()
        self.assertEqual((self.media_root / saved.local_path).read_bytes(), image)

    def test_real_wav_embedding_at_full_quota_preserves_media_then_publishes_after_room_opens(self):
        self.audio.file_path = 'track.wav'
        original = self.media_root / self.audio.file_path
        write_wav(original)
        before = original.read_bytes()
        self.audio.file_size = len(before)
        self.audio.save(update_fields=['file_path', 'file_size'])
        image = noise_image(10)
        self.download(self.artwork, image)
        Account.objects.filter(pk=self.owner.pk).update(storage_quota_gb=1)
        filler = Audio.objects.create(owner=self.owner, youtube_id='other', title='Other', duration=1,
                                      file_path='other.mp3', file_size=GIGABYTE - self.owner.stored_bytes(),
                                      published_date=self.audio.published_date)
        embed_artwork_in_audio(self.audio.pk, self.artwork.pk)
        self.audio.refresh_from_db()
        self.assertEqual(original.read_bytes(), before)
        self.assertEqual((self.audio.file_path, self.owner.stored_bytes()), ('track.wav', GIGABYTE))
        filler.delete()
        with self.captureOnCommitCallbacks(execute=True):
            embed_artwork_in_audio(self.audio.pk, self.artwork.pk)
            self.assertEqual(original.read_bytes(), before)
        self.audio.refresh_from_db()
        current = self.media_root / self.audio.file_path
        self.assertEqual(ID3TagService().extract_cover_art(str(current)), image)
        self.assertEqual(self.owner.stored_bytes(), current.stat().st_size + len(image))
        self.assertFalse(original.exists())

    def test_failed_writer_only_damages_its_stage(self):
        original = self.media_root / self.audio.file_path
        original.write_bytes(b'original')
        self.download(self.artwork, noise_image(10))

        def damage(path, *_):
            with open(path, 'wb') as output:
                output.write(b'partial')
            return False

        with mock.patch.object(ID3TagService, 'embed_cover_art', side_effect=damage):
            embed_artwork_in_audio(self.audio.pk, self.artwork.pk)
        self.assertEqual(original.read_bytes(), b'original')
        self.assertEqual(list(self.media_root.rglob('*.m4a')), [original])

    def test_every_kept_image_counts_to_the_byte(self):
        before = self.owner.stored_bytes()
        same_type_and_source = self.another_artwork()

        self.download(self.artwork, noise_image(20))
        self.download(same_type_and_source, noise_image(40))

        self.assertEqual(len(self.stored_files()), 2)
        self.assertEqual(self.owner.stored_bytes() - before, self.bytes_on_disk())

    def test_deleting_one_of_two_images_frees_exactly_its_own_bytes(self):
        before = self.owner.stored_bytes()
        large = self.another_artwork()
        self.download(self.artwork, noise_image(10))
        self.download(large, noise_image(60))

        with self.captureOnCommitCallbacks(execute=True):
            large.delete()

        self.assertEqual(self.owner.stored_bytes() - before, self.bytes_on_disk())
        self.assertEqual(self.bytes_on_disk(), self.artwork.file_size)

    def test_downloading_again_in_another_format_leaves_one_file(self):
        before = self.owner.stored_bytes()
        for image_format in ('PNG', 'JPEG', 'WEBP'):
            with self.captureOnCommitCallbacks(execute=True):
                self.download(self.artwork, noise_image(30, image_format))

        self.assertEqual([image.suffix for image in self.stored_files()], ['.webp'])
        self.assertEqual(self.owner.stored_bytes() - before, self.bytes_on_disk())

    def test_an_image_past_the_quota_is_not_kept(self):
        image_data = noise_image(40)
        self.leave_free(len(image_data) - 1)

        self.download(self.artwork, image_data)

        self.assertEqual(self.stored_files(), [])
        self.assertEqual(self.artwork.local_path, '')

    def test_an_image_that_exactly_fits_is_kept_and_can_be_replaced_by_one_its_size(self):
        image_data = noise_image(40)
        self.leave_free(len(image_data))

        self.download(self.artwork, image_data)
        original = self.media_root / self.artwork.local_path
        with self.captureOnCommitCallbacks(execute=True):
            self.download(self.artwork, image_data)
            self.assertEqual(original.read_bytes(), image_data)
        self.assertFalse(original.exists())
        self.assertEqual(self.bytes_on_disk(), len(image_data))
        self.assertEqual(self.owner.stored_bytes(), GIGABYTE)

    def test_an_artwork_deleted_during_the_fetch_leaves_nothing(self):
        def deleted_meanwhile(*_args):
            Artwork.objects.filter(pk=self.artwork.pk).delete()
            return FetchedResponse(noise_image(10), 'image/png')

        with mock.patch(FETCH, side_effect=deleted_meanwhile):
            download_artwork(self.artwork.pk)

        self.assertEqual(self.stored_files(), [])
        self.assertFalse(Artwork.objects.filter(pk=self.artwork.pk).exists())

    def test_an_image_embedded_in_a_track_counts_as_part_of_the_track(self):
        track = self.media_root / self.audio.file_path
        track.write_bytes(b'audio')
        self.download(self.artwork, noise_image(20))

        def grow_the_track(_service, path, image_data, _mime_type):
            with open(path, 'ab') as output:
                output.write(image_data)
            return True

        with mock.patch('audio.tasks_artwork.ID3TagService.embed_cover_art', autospec=True, side_effect=grow_the_track):
            embed_artwork_in_audio(self.audio.pk, self.artwork.pk)

        self.audio.refresh_from_db()
        self.assertEqual(self.audio.file_size, (self.media_root / self.audio.file_path).stat().st_size)
        self.assertGreater(self.audio.file_size, self.artwork.file_size)

    def test_sizes_missing_from_older_downloads_can_be_filled_in(self):
        self.download(self.artwork, noise_image(20))
        Artwork.objects.filter(pk=self.artwork.pk).update(file_size=None)

        call_command('reconcile_media_sizes', '--artwork', stdout=StringIO())
        self.artwork.refresh_from_db()
        self.assertIsNone(self.artwork.file_size)

        call_command('reconcile_media_sizes', '--artwork', '--apply', stdout=StringIO())
        self.artwork.refresh_from_db()
        self.assertEqual(self.artwork.file_size, self.bytes_on_disk())


class ArtworkJobLimitTests(ArtworkLimitTestCase):
    def ask_for(self, artwork, client=None):
        return (client or self.client).post(f'{ARTWORK_ROOT}{artwork.pk}/download/')

    def test_asking_repeatedly_queues_one_job(self):
        with mock.patch(DOWNLOAD_DELAY) as delay:
            statuses = {self.ask_for(self.artwork).status_code for _ in range(5)}

        self.assertEqual(statuses, {200})
        delay.assert_called_once()

    def test_an_account_has_one_download_pending_whatever_it_asks_for(self):
        stranger = Account.objects.create_user('fetch_s', 'fetch_s@test.local', 'Fetchpw_2026!')
        their_channel = Channel.objects.create(owner=stranger, channel_id='UC_S', channel_name='S')
        theirs = Artwork.objects.create(
            channel=their_channel, artwork_type='artist_image', source='manual', url=self.artwork.url,
        )
        their_client = APIClient()
        their_client.force_authenticate(stranger)

        with mock.patch(DOWNLOAD_DELAY) as delay:
            self.assertEqual(self.ask_for(self.artwork).status_code, 200)
            self.assertEqual(self.ask_for(self.another_artwork()).status_code, 429)
            self.assertEqual(self.ask_for(theirs, their_client).status_code, 200)

        self.assertEqual(delay.call_count, 2)

    def test_the_next_download_can_be_asked_for_however_the_last_one_ended(self):
        endings = {
            'kept': {'return_value': FetchedResponse(noise_image(5), 'image/png')},
            'not an image': {'return_value': FetchedResponse(b'<html>', 'text/html')},
            'network failure': {'side_effect': requests.ConnectionError('synthetic')},
            'out of time': {'side_effect': SoftTimeLimitExceeded()},
        }
        for ending, outcome in endings.items():
            with self.subTest(ending), mock.patch(FETCH, **outcome) as fetch, \
                    mock.patch(DOWNLOAD_DELAY, side_effect=download_artwork):
                self.assertEqual(self.ask_for(self.artwork).status_code, 200)
                self.assertEqual(self.ask_for(self.another_artwork()).status_code, 200)
                # One attempt each: a request is not retried behind the asker's back.
                self.assertEqual(fetch.call_count, 2)

    def test_a_job_that_could_not_be_queued_does_not_block_the_next(self):
        self.client.raise_request_exception = False
        with mock.patch(DOWNLOAD_DELAY, side_effect=ConnectionError('synthetic')):
            self.assertEqual(self.ask_for(self.artwork).status_code, 500)
        with mock.patch(DOWNLOAD_DELAY) as delay:
            self.assertEqual(self.ask_for(self.another_artwork()).status_code, 200)
        delay.assert_called_once()

    def test_a_late_job_does_not_clear_a_newer_request(self):
        newer = self.another_artwork()
        with mock.patch(DOWNLOAD_DELAY):
            self.ask_for(newer)
        with mock.patch(FETCH, side_effect=requests.ConnectionError('synthetic')):
            download_artwork(self.artwork.pk, requested_by=self.owner.pk)
        with mock.patch(DOWNLOAD_DELAY):
            self.assertEqual(self.ask_for(self.artwork).status_code, 429)

    def test_an_account_over_its_quota_cannot_queue(self):
        self.leave_free(0)
        with mock.patch(DOWNLOAD_DELAY) as delay:
            self.assertEqual(self.ask_for(self.artwork).status_code, 403)
        delay.assert_not_called()

    def test_all_artwork_jobs_share_one_hourly_limit(self):
        with mock.patch(DOWNLOAD_DELAY), mock.patch('audio.views_artwork.fetch_artwork_for_audio.delay') as fetch_delay:
            for _ in range(JOBS_PER_HOUR - 1):
                self.assertEqual(self.ask_for(self.artwork).status_code, 200)
            fetch_url = f'/api/audio/api/audio-artwork/{self.audio.pk}/fetch_artwork/'
            self.assertEqual(self.client.post(fetch_url).status_code, 200)
            self.assertEqual(self.client.post(fetch_url).status_code, 429)
            self.assertEqual(self.ask_for(self.artwork).status_code, 429)

        fetch_delay.assert_called_once()
        self.assertEqual(self.client.get(ARTWORK_ROOT).status_code, 200)

    def test_the_task_is_ended_even_if_the_fetch_is_not(self):
        self.assertLess(tasks_artwork.ARTWORK_FETCH_DEADLINE_SECONDS, download_artwork.soft_time_limit)
        self.assertLess(download_artwork.soft_time_limit, download_artwork.time_limit)
        self.assertLess(download_artwork.time_limit, tasks_artwork.PENDING_DOWNLOAD_EXPIRY_SECONDS)


@skipUnless(connection.vendor == 'postgresql', 'Requires separate concurrent writer transactions')
class ConcurrentEmbedTests(TransactionTestCase):
    def test_only_one_staged_edit_of_the_same_source_can_publish(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root))
        owner = Account.objects.create_user('tag_owner', 'tag_owner@example.test')
        original = root / 'mix.wav'
        write_wav(original)
        audio = Audio.objects.create(owner=owner, youtube_id='mix', title='Mix', duration=1, file_path='mix.wav',
                                     file_size=original.stat().st_size, published_date=timezone.now())
        staged = Barrier(2)
        images = [noise_image(10), noise_image(20)]

        def publish(image):
            def write(path):
                success = ID3TagService().embed_cover_art(path, image, 'image/png')
                staged.wait(timeout=10)
                return success

            try:
                return publish_tagged_copy(Audio.objects.get(pk=audio.pk), write)
            finally:
                connection.close()

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(publish, images))
        self.assertCountEqual(results, [True, False])
        audio.refresh_from_db()
        target = root / audio.file_path
        self.assertEqual(list(root.rglob('*.wav')), [target])
        self.assertEqual(ID3TagService().extract_cover_art(str(target)), images[results.index(True)])
        self.assertEqual(owner.stored_bytes(), target.stat().st_size)
