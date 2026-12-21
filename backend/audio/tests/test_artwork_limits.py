"""Requested artwork downloads are charged to the account's quota and cannot fill the shared workers.

Run: python manage.py test audio.tests.test_artwork_limits --settings=config.settings_test
"""
import os
from io import BytesIO, StringIO
from unittest import mock

import requests
from celery.exceptions import SoftTimeLimitExceeded
from django.core.management import call_command
from PIL import Image
from rest_framework.test import APIClient

from audio import tasks_artwork
from audio.models_artwork import Artwork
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
        self.download(self.artwork, image_data)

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
        self.assertEqual(self.audio.file_size, track.stat().st_size)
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
