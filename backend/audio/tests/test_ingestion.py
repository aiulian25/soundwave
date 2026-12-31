"""SW-005: every way bytes enter respects the quota, and only real, finished audio is published.

RealPipelineTests runs real yt-dlp and FFmpeg against a loopback server, because the path
yt-dlp reports after conversion is exactly what fakes cannot prove.

Run: python manage.py test audio.tests.test_ingestion --settings=config.settings_test
"""
import os
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest import mock, skipUnless

from django.core.files.uploadedfile import SimpleUploadedFile
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from audio import storage_service
from audio.models import Audio
from audio.models_local import LocalAudio
from audio.views_local import LocalAudioViewSet
from audio.storage_service import (
    DISK_FULL_MARKER,
    DOWNLOAD_TOO_LARGE_MARKER,
    INVALID_OUTPUT_MARKER,
    IngestionRefused,
    NOT_SINGLE_ITEM_MARKER,
    QUOTA_EXCEEDED_MARKER,
    reserve_download,
)
from channel.models import Channel
from download.claims import claim_download, fail_claim, requeue_for_manual_retry
from download.models import DownloadQueue
from playlist.models import Playlist
from task.tasks import (
    _publish_download,
    download_audio_task, reset_stuck_downloads, retry_failed_downloads, subscribe_to_channel, subscribe_to_playlist,
)
from user.models import Account, UserConfig

GIGABYTE = 1024 ** 3
MIB = 1024 ** 2
URL = 'https://www.youtube.com/watch?v=INGEST_YT_01'
YOUTUBE_ID = 'INGEST_YT_01'
DISK_USAGE = 'audio.storage_service.shutil.disk_usage'
PLENTY_OF_DISK = mock.Mock(free=10 ** 13)
# Where yt-dlp takes output options for the FFmpeg run of its audio conversion.
CONVERSION_OUTPUT_OPTIONS = 'extractaudio+ffmpeg_o'
FLAC_CONVERSION = {'preferredcodec': 'flac'}
TEN_MINUTES = 600
OPUS_SAMPLE_RATE = 48_000
STEREO = 2
# FFmpeg writes FLAC from decoded audio at 24 bits a sample.
FLAC_BYTES_PER_SAMPLE = 3
# The reservation before this change: 320 kbps, whatever the conversion.
OLD_RESERVATION_BYTES_PER_SECOND = 40_000


def uncompressed_bytes(seconds, channels=STEREO):
    return seconds * OPUS_SAMPLE_RATE * channels * FLAC_BYTES_PER_SAMPLE


def conversion_limit(options):
    """The output size limit given to FFmpeg, or None when the conversion has none."""
    output_options = (options.get('postprocessor_args') or {}).get(CONVERSION_OUTPUT_OPTIONS) or []
    return int(output_options[output_options.index('-fs') + 1]) if '-fs' in output_options else None


def wav_bytes(frames=1600):
    buffer = BytesIO()
    with wave.open(buffer, 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(8000)
        output.writeframes(bytes(frames))
    return buffer.getvalue()


def make_audio(owner, youtube_id, file_size):
    return Audio.objects.create(
        owner=owner, youtube_id=youtube_id, title='T', channel_id='UC', channel_name='C', duration=1,
        file_path=f'x/{youtube_id}.wav', file_size=file_size, published_date=timezone.now(),
    )


class TemporaryMediaTestCase(TestCase):
    def setUp(self):
        self.media_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.media_root)
        settings_override = override_settings(MEDIA_ROOT=str(self.media_root))
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.owner = Account.objects.create_user('ingest_u', 'ingest_u@test.local', 'Ingestpw_2026!')
        Account.objects.filter(pk=self.owner.pk).update(storage_quota_gb=1)
        self.owner.refresh_from_db()


class DownloadOrphanTests(TemporaryMediaTestCase):
    def attempt(self, pk):
        path = storage_service.new_download_workspace(self.owner.pk, pk)
        (path / 'track.wav').write_bytes(wav_bytes())
        for item in [*path.iterdir(), path]:
            os.utime(item, (1, 1))
        return path

    def review(self, *args):
        out = StringIO()
        call_command('review_download_orphans', *args, stdout=out)
        return out.getvalue()

    def test_review_and_remove_only_the_selected_signed_attempt(self):
        abandoned = self.attempt(100)
        second = self.attempt(101)
        legacy = abandoned.parent / 'legacy.wav'
        legacy.write_bytes(wav_bytes())
        unmarked = abandoned.parent / 'sw-download-102-foreign'
        unmarked.mkdir()
        (unmarked / 'other').write_bytes(b'untouched')
        os.utime(unmarked, (1, 1))
        name = storage_service.relative_media_path(abandoned)
        report = self.review()
        self.assertIn(name, report)
        self.assertIn(second.name, report)
        self.assertNotIn('foreign', report)
        self.assertTrue(abandoned.is_dir())
        self.review('--remove', name)
        self.assertFalse(abandoned.exists())
        self.assertTrue(second.is_dir())
        self.assertEqual(legacy.read_bytes(), wav_bytes())
        self.assertEqual((unmarked / 'other').read_bytes(), b'untouched')

    def test_removal_rechecks_claim_age_links_and_references_after_review(self):
        job = DownloadQueue.objects.create(owner=self.owner, url=URL, auto_start=True)
        active = self.attempt(job.pk)
        shared, recent, linked = [self.attempt(job.pk + i) for i in (1, 2, 3)]
        report = self.review()
        self.assertIsNotNone(claim_download(job.pk))
        other = Account.objects.create_user('other', 'other@example.test')
        track = make_audio(other, YOUTUBE_ID, 12)
        Audio.objects.filter(pk=track.pk).update(file_path=storage_service.relative_media_path(shared / 'track.wav'))
        (recent / 'track.wav').touch()
        (linked / 'link').symlink_to(shared / 'track.wav')
        os.utime(linked, (1, 1))
        for path in (active, shared, recent, linked):
            name = storage_service.relative_media_path(path)
            self.assertIn(name, report)
            with self.assertRaises(CommandError):
                self.review('--remove', name)
            self.assertTrue((path / 'track.wav').is_file())


class AccountingTests(TemporaryMediaTestCase):
    def test_usage_counts_downloads_uploads_and_active_reservations(self):
        make_audio(self.owner, 'A', 100)
        LocalAudio.objects.create(owner=self.owner, title='L', file='l.wav', file_size=20, duration=1, audio_format='wav')
        DownloadQueue.objects.create(owner=self.owner, url=f'{URL}1', status='downloading', reserved_bytes=3)
        self.assertEqual(self.owner.stored_bytes(), 120)
        self.assertEqual(self.owner.storage_used_bytes(), 123)

    def test_reservation_is_released_by_any_way_out_of_downloading(self):
        for status_value in ('pending', 'completed', 'failed', 'ignored'):
            with self.subTest(status_value):
                row = DownloadQueue.objects.create(owner=self.owner, url=URL, status='downloading', reserved_bytes=9)
                DownloadQueue.objects.filter(pk=row.pk).update(status=status_value)
                self.assertEqual(self.owner.storage_used_bytes(), 0)
                row.delete()

    def test_free_disk_counts_what_other_accounts_downloads_have_reserved(self):
        stranger = Account.objects.create_user('ingest_s', 'ingest_s@test.local', 'Ingestpw_2026!')
        theirs = DownloadQueue.objects.create(
            owner=stranger, url=f'{URL}s', status='downloading', reserved_bytes=300 * MIB,
        )
        row = DownloadQueue.objects.create(owner=self.owner, url=URL)
        token = claim_download(row.pk)
        room_for_this_download_only = settings.MIN_FREE_DISK_BYTES + 200 * MIB

        with mock.patch(DISK_USAGE, return_value=mock.Mock(free=room_for_this_download_only)):
            with self.assertRaisesRegex(IngestionRefused, 'disk_full'):
                reserve_download(row.pk, self.owner.pk, 100 * MIB, claim_token=token)
            DownloadQueue.objects.filter(pk=theirs.pk).update(status='completed')
            self.assertTrue(reserve_download(row.pk, self.owner.pk, 100 * MIB, claim_token=token))
            # Its own earlier reservation is replaced, not counted twice.
            self.assertTrue(reserve_download(row.pk, self.owner.pk, 200 * MIB, claim_token=token))

    @mock.patch(DISK_USAGE, return_value=PLENTY_OF_DISK)
    def test_replacing_an_estimate_keeps_other_claims_and_stored_bytes(self, _disk):
        make_audio(self.owner, 'MOST', 900 * MIB)
        other = DownloadQueue.objects.create(owner=self.owner, url=f'{URL}x')
        other_token = claim_download(other.pk)
        self.assertTrue(reserve_download(other.pk, self.owner.pk, 24 * MIB, claim_token=other_token))
        row = DownloadQueue.objects.create(owner=self.owner, url=URL, reserved_bytes=100 * MIB)
        token = claim_download(row.pk)
        self.assertEqual(self.owner.storage_used_bytes(), 924 * MIB)

        for size in (100, 100, 80, 100):
            self.assertTrue(reserve_download(row.pk, self.owner.pk, size * MIB, claim_token=token))
            self.assertEqual(self.owner.storage_used_bytes(), (924 + size) * MIB)
        self.assertIsNone(claim_download(row.pk))
        with self.assertRaisesRegex(IngestionRefused, 'quota_exceeded'):
            reserve_download(row.pk, self.owner.pk, 101 * MIB, claim_token=token)
        self.assertEqual(self.owner.storage_used_bytes(), GIGABYTE)
        self.assertTrue(fail_claim(row.pk, token, 'interrupted'))
        row.refresh_from_db()
        self.assertEqual(row.reserved_bytes, 0)
        self.assertEqual(self.owner.storage_used_bytes(), 924 * MIB)

    def test_invalid_claims_cannot_change_an_estimate_even_with_no_free_disk(self):
        other = Account.objects.create_user('other', 'other@test.local', 'Ingestpw_2026!')
        row = DownloadQueue.objects.create(owner=self.owner, url=URL)
        token = claim_download(row.pk)
        queue = DownloadQueue.objects.filter(pk=row.pk)
        queue.update(reserved_bytes=17)
        with mock.patch(DISK_USAGE, return_value=mock.Mock(free=0)):
            self.assertFalse(reserve_download(row.pk, other.pk, 9, claim_token=token))
            queue.update(status='ignored')
            self.assertFalse(reserve_download(row.pk, self.owner.pk, 9, claim_token=token))
            queue.update(status='downloading', claim_token=None)
            self.assertFalse(reserve_download(row.pk, self.owner.pk, 9, claim_token=None))
            self.assertFalse(reserve_download(row.pk, self.owner.pk, 9, claim_token=token))
            row.refresh_from_db()
            self.assertEqual(row.reserved_bytes, 17)
            queue.delete()
            self.assertFalse(reserve_download(row.pk, self.owner.pk, 9, claim_token=token))

    def test_account_fetch_no_longer_erases_local_file_usage(self):
        LocalAudio.objects.create(owner=self.owner, title='L', file='l.wav', file_size=GIGABYTE, duration=1, audio_format='wav')
        client = APIClient()
        client.force_authenticate(self.owner)
        self.assertEqual(client.get('/api/user/account/').json()['storage_used_gb'], 1.0)


class FakeDownloader:
    """Everything outside the task replaced; `result` decides what the download produces."""

    source = {'id': YOUTUBE_ID, 'title': 'T', 'duration': 10, 'channel': 'C'}
    result = None
    transfers = 0

    def __init__(self, options):
        self.options = options
        self.params = options

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def extract_info(self, url, download=False):
        return dict(FakeDownloader.source)

    def process_ie_result(self, info, download=True):
        FakeDownloader.transfers += 1
        FakeDownloader.output = Path(self.options['outtmpl'] % {'id': info['id'], 'ext': 'wav'})
        return {**info, **FakeDownloader.result(self.options)}


class WorkerTests(TemporaryMediaTestCase):
    def setUp(self):
        super().setUp()
        FakeDownloader.source = {'id': YOUTUBE_ID, 'title': 'T', 'duration': 10, 'channel': 'C'}
        FakeDownloader.transfers = 0
        FakeDownloader.output = None
        FakeDownloader.result = staticmethod(self._write_real_audio)
        self.row = DownloadQueue.objects.create(owner=self.owner, url=URL, youtube_id=YOUTUBE_ID)
        for active_patch in (
            mock.patch('task.tasks.yt_dlp.YoutubeDL', FakeDownloader),
            mock.patch('common.url_security.check_public_http_url', return_value=(True, None)),
            mock.patch(DISK_USAGE, return_value=PLENTY_OF_DISK),
            mock.patch('task.tasks._resolve_download_quality', return_value='opus'),
            mock.patch('task.tasks._postprocessor_for_quality', return_value={}),
            mock.patch('task.tasks.link_audio_to_playlists.delay'),
            mock.patch('task.tasks.measure_loudness_task.delay'),
            mock.patch('task.tasks.extract_features_task.delay'),
        ):
            active_patch.start()
            self.addCleanup(active_patch.stop)

    def output_path(self):
        return FakeDownloader.output or self.media_root / f'users/{self.owner.pk}/{YOUTUBE_ID}.wav'

    def _write_real_audio(self, _options):
        path = self.output_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(wav_bytes())
        return {'requested_downloads': [{'filepath': str(path)}]}

    def reserve_less_than_is_written(self, reserved_bytes=40):
        """For tests of the check made when publishing, which must hold whatever was reserved."""
        generous = SimpleNamespace(source_bytes=GIGABYTE, output_bytes=GIGABYTE, reserved_bytes=reserved_bytes)
        budget = mock.patch('task.tasks.download_budget', return_value=generous)
        budget.start()
        self.addCleanup(budget.stop)

    def assert_refused_with(self, marker, transfers=0):
        download_audio_task(self.row.pk)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, 'failed')
        self.assertIn(marker, self.row.error_message)
        self.assertEqual(FakeDownloader.transfers, transfers)
        self.assertFalse(Audio.objects.filter(youtube_id=YOUTUBE_ID).exists())

    def test_stored_size_is_the_size_on_disk(self):
        download_audio_task(self.row.pk)
        self.assertEqual(Audio.objects.get(youtube_id=YOUTUBE_ID).file_size, self.output_path().stat().st_size)

    def test_over_quota_is_refused_before_any_network_work(self):
        make_audio(self.owner, 'FULL', GIGABYTE)
        with mock.patch.object(FakeDownloader, 'extract_info') as extract:
            self.assert_refused_with(QUOTA_EXCEEDED_MARKER)
        extract.assert_not_called()

    def test_estimate_that_would_not_fit_is_refused_before_transfer(self):
        make_audio(self.owner, 'MOST', GIGABYTE - 100)
        self.assert_refused_with(QUOTA_EXCEEDED_MARKER)

    def test_incompatible_metadata_is_refused_before_transfer(self):
        FakeDownloader.source['channel'] = 'x' * 201
        self.assert_refused_with(INVALID_OUTPUT_MARKER)

    def test_invalid_date_is_treated_like_a_missing_date(self):
        FakeDownloader.source['upload_date'] = '20260231'
        download_audio_task(self.row.pk)
        self.assertEqual(Audio.objects.get().published_date.date().isoformat(), '2023-01-01')

    def test_reported_output_cannot_reuse_another_attempts_file(self):
        other = self.media_root / 'other.wav'
        other.write_bytes(wav_bytes())
        FakeDownloader.result = staticmethod(lambda options: {'requested_downloads': [{'filepath': str(other)}]})
        self.assert_refused_with(INVALID_OUTPUT_MARKER, transfers=1)
        self.assertEqual(other.read_bytes(), wav_bytes())

    def test_other_active_reservations_count(self):
        DownloadQueue.objects.create(owner=self.owner, url=f'{URL}x', status='downloading', reserved_bytes=GIGABYTE - 100)
        self.assert_refused_with(QUOTA_EXCEEDED_MARKER)

    def test_actual_bytes_over_quota_are_refused_and_removed(self):
        self.reserve_less_than_is_written()
        make_audio(self.owner, 'MOST', GIGABYTE - 1_000_000)
        Account.objects.filter(pk=self.owner.pk).update(storage_quota_gb=1)
        FakeDownloader.source = {**FakeDownloader.source, 'duration': 1}

        def huge_output(options):
            result = self._write_real_audio(options)
            self.output_path().write_bytes(wav_bytes(frames=2_000_000))
            return result

        FakeDownloader.result = staticmethod(huge_output)
        self.assert_refused_with(QUOTA_EXCEEDED_MARKER, transfers=1)
        self.assertFalse(self.output_path().exists())

    def test_replacing_a_track_only_counts_the_difference(self):
        self.reserve_less_than_is_written()
        existing = make_audio(self.owner, YOUTUBE_ID, GIGABYTE - 1_000)
        FakeDownloader.source = {**FakeDownloader.source, 'duration': 0.001}
        download_audio_task(self.row.pk)
        existing.refresh_from_db()
        self.assertEqual(existing.file_size, self.output_path().stat().st_size)

    def test_quota_lowered_during_transfer_preserves_an_over_limit_library(self):
        Account.objects.filter(pk=self.owner.pk).update(storage_quota_gb=2)
        existing = make_audio(self.owner, 'PRIOR', 1040 * MIB)
        prior_path = self.media_root / existing.file_path
        prior_path.parent.mkdir()
        with prior_path.open('wb') as prior:
            prior.truncate(existing.file_size)

        def lower_quota(options):
            Account.objects.filter(pk=self.owner.pk).update(storage_quota_gb=1)
            return self._write_real_audio(options)

        FakeDownloader.result = staticmethod(lower_quota)
        self.assert_refused_with(QUOTA_EXCEEDED_MARKER, transfers=1)
        self.assertFalse(self.output_path().exists())
        self.assertEqual(prior_path.stat().st_size, 1040 * MIB)
        self.assertEqual(self.owner.storage_used_bytes(), 1040 * MIB)
        self.assertEqual(self.owner.calculate_storage_usage(), round(1040 / 1024, 2))

    def test_admin_has_no_quota(self):
        make_audio(self.owner, 'FULL', 5 * GIGABYTE)
        Account.objects.filter(pk=self.owner.pk).update(is_admin=True)
        download_audio_task(self.row.pk)
        self.assertTrue(Audio.objects.filter(youtube_id=YOUTUBE_ID).exists())

    def test_low_disk_is_refused_before_transfer(self):
        with mock.patch(DISK_USAGE, return_value=mock.Mock(free=10)):
            self.assert_refused_with(DISK_FULL_MARKER)

    def test_collections_and_live_streams_are_refused_before_transfer(self):
        for source in ({'_type': 'playlist'}, {'_type': 'multi_video'}, {'is_live': True}):
            with self.subTest(source):
                FakeDownloader.source = {'id': YOUTUBE_ID, 'title': 'T', **source}
                DownloadQueue.objects.filter(pk=self.row.pk).update(status='pending')
                self.assert_refused_with(NOT_SINGLE_ITEM_MARKER)

    def test_source_longer_than_the_limit_is_refused_before_transfer(self):
        with override_settings(MAX_DOWNLOAD_DURATION_SECONDS=5):
            self.assert_refused_with(DOWNLOAD_TOO_LARGE_MARKER)

    def test_oversized_output_is_refused(self):
        with override_settings(MAX_DOWNLOAD_BYTES=10):
            self.assert_refused_with(DOWNLOAD_TOO_LARGE_MARKER, transfers=1)
        self.assertFalse(self.output_path().exists())

    def test_progress_over_the_byte_limit_stops_the_transfer(self):
        kept_transferring = []

        def hook_fires(options):
            options['progress_hooks'][0]({'downloaded_bytes': 11})
            kept_transferring.append(True)
            return self._write_real_audio(options)

        FakeDownloader.result = staticmethod(hook_fires)
        with override_settings(MAX_DOWNLOAD_BYTES=10):
            self.assert_refused_with(DOWNLOAD_TOO_LARGE_MARKER, transfers=1)
        self.assertEqual(kept_transferring, [], 'the hook must stop the transfer itself')

    def convert_with(self, conversion):
        patcher = mock.patch('task.tasks._postprocessor_for_quality', return_value=conversion)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_flac_conversion_reserves_its_source_and_its_uncompressed_size_before_transfer(self):
        self.convert_with(FLAC_CONVERSION)
        FakeDownloader.source = {
            **FakeDownloader.source, 'duration': TEN_MINUTES, 'asr': OPUS_SAMPLE_RATE, 'audio_channels': STEREO,
            'filesize': 10 * MIB,
        }
        at_transfer = {}

        def record_what_was_set(options):
            at_transfer['reserved'] = DownloadQueue.objects.get(pk=self.row.pk).reserved_bytes
            at_transfer['output_limit'] = conversion_limit(options)
            return self._write_real_audio(options)

        FakeDownloader.result = staticmethod(record_what_was_set)
        download_audio_task(self.row.pk)

        self.assertIsNotNone(at_transfer['output_limit'], 'FFmpeg must be given a size limit')
        self.assertGreaterEqual(at_transfer['output_limit'], uncompressed_bytes(TEN_MINUTES))
        self.assertGreaterEqual(at_transfer['reserved'], 10 * MIB + at_transfer['output_limit'])

    def test_a_conversion_cut_off_at_its_limit_is_refused_and_removed(self):
        self.convert_with(FLAC_CONVERSION)
        seconds = 10
        FakeDownloader.source = {**FakeDownloader.source, 'duration': seconds, 'filesize': MIB}

        def convert_like_ffmpeg(options):
            result = self._write_real_audio(options)
            # FFmpeg stops just past its limit; with none it writes the whole uncompressed track.
            limit = conversion_limit(options)
            written = limit + 1 if limit else uncompressed_bytes(seconds)
            with self.output_path().open('r+b') as output:
                output.truncate(written)
            return result

        FakeDownloader.result = staticmethod(convert_like_ffmpeg)
        self.assert_refused_with(DOWNLOAD_TOO_LARGE_MARKER, transfers=1)
        self.assertFalse(self.output_path().exists())
        self.assertEqual(self.owner.storage_used_bytes(), 0)

    def test_the_source_transfer_is_held_to_its_share_of_the_reservation(self):
        FakeDownloader.source = {**FakeDownloader.source, 'filesize': MIB}
        kept_transferring = []

        def transfer_four_times_the_reported_size(options):
            options['progress_hooks'][0]({'downloaded_bytes': 4 * MIB})
            kept_transferring.append(True)
            return self._write_real_audio(options)

        FakeDownloader.result = staticmethod(transfer_four_times_the_reported_size)
        self.assert_refused_with(DOWNLOAD_TOO_LARGE_MARKER, transfers=1)
        self.assertEqual(kept_transferring, [])

    def test_outputs_that_are_not_finished_audio_never_appear_completed(self):
        def no_path(_options):
            return {}

        def missing_file(_options):
            return {'requested_downloads': [{'filepath': str(self.output_path())}]}

        def not_audio(_options):
            result = self._write_real_audio(_options)
            self.output_path().write_bytes(b'<html>not audio</html>')
            return result

        def truncated(_options):
            result = self._write_real_audio(_options)
            self.output_path().write_bytes(b'')
            return result

        for label, result in (('no path', no_path), ('missing', missing_file), ('html', not_audio), ('empty', truncated)):
            with self.subTest(label):
                FakeDownloader.result = staticmethod(result)
                DownloadQueue.objects.filter(pk=self.row.pk).update(status='pending')
                FakeDownloader.transfers = 0
                self.assert_refused_with(INVALID_OUTPUT_MARKER, transfers=1)
                self.assertFalse(self.output_path().exists())

    def test_unrecognised_content_never_appears_completed(self):
        def garbage(_options):
            unknown_format = self.output_path().with_suffix('.bin')
            unknown_format.parent.mkdir(parents=True, exist_ok=True)
            unknown_format.write_bytes(b'not any audio format')
            return {'requested_downloads': [{'filepath': str(unknown_format)}]}

        FakeDownloader.result = staticmethod(garbage)
        self.assert_refused_with(INVALID_OUTPUT_MARKER, transfers=1)
        self.assertFalse(self.output_path().with_suffix('.bin').exists())

    def test_audio_with_no_length_never_appears_completed(self):
        def silent_header_only(options):
            result = self._write_real_audio(options)
            self.output_path().write_bytes(wav_bytes(frames=0))
            return result

        FakeDownloader.result = staticmethod(silent_header_only)
        self.assert_refused_with(INVALID_OUTPUT_MARKER, transfers=1)
        self.assertFalse(self.output_path().exists())

    def test_failed_replacement_keeps_the_existing_file(self):
        existing_path = 'x/existing.wav'
        (self.media_root / 'x').mkdir()
        (self.media_root / existing_path).write_bytes(wav_bytes())
        audio = make_audio(self.owner, YOUTUBE_ID, 10)
        Audio.objects.filter(pk=audio.pk).update(file_path=existing_path)
        FakeDownloader.result = staticmethod(lambda _options: {})
        self.assert_refused_with_row_kept(existing_path)

    def assert_refused_with_row_kept(self, existing_path):
        download_audio_task(self.row.pk)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, 'failed')
        self.assertEqual(Audio.objects.get(youtube_id=YOUTUBE_ID).file_path, existing_path)
        self.assertTrue((self.media_root / existing_path).exists())

    def test_refusal_releases_the_reservation(self):
        FakeDownloader.result = staticmethod(lambda _options: {})
        download_audio_task(self.row.pk)
        self.assertEqual(self.owner.storage_used_bytes(), 0)

    def test_claim_itself_reserves_nothing_until_the_size_is_known(self):
        claim_download(self.row.pk)
        self.row.refresh_from_db()
        self.assertEqual(self.row.reserved_bytes, 0)

    def assert_retry_at_limit(self, *, manual=False):
        with mock.patch('task.tasks.download_audio_task.delay') as dispatch:
            if manual:
                client = APIClient()
                client.force_authenticate(self.owner)
                with self.captureOnCommitCallbacks(execute=True):
                    response = client.post('/api/download/retry/', {'id': self.row.pk}, format='json')
                self.assertEqual(response.status_code, 200)
            else:
                retry_failed_downloads()
            dispatch.assert_called_once_with(self.row.pk)

        def finish(options):
            self.assertEqual(self.owner.storage_used_bytes(), GIGABYTE)
            return self._write_real_audio(options)

        # Unknown duration reserves 200 MiB: 100 MiB of source, and as much for the copy made of it.
        FakeDownloader.source['duration'] = 0
        FakeDownloader.result = staticmethod(finish)
        download_audio_task(self.row.pk)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, 'completed', self.row.error_message)
        self.assertEqual(self.owner.storage_used_bytes(), 824 * MIB + self.output_path().stat().st_size)

    def test_manual_retry_at_limit_drops_a_legacy_estimate(self):
        make_audio(self.owner, 'MOST', 824 * MIB)
        DownloadQueue.objects.filter(pk=self.row.pk).update(status='failed', reserved_bytes=100 * MIB)
        self.assert_retry_at_limit(manual=True)

    def test_automatic_retry_at_limit_after_interrupted_transfer(self):
        make_audio(self.owner, 'MOST', 824 * MIB)
        FakeDownloader.source['duration'] = 0
        FakeDownloader.result = mock.Mock(side_effect=RuntimeError('interrupted'))
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            download_audio_task(self.row.pk)
        self.assert_retry_at_limit()

    def test_expired_lease_retry_at_limit(self):
        make_audio(self.owner, 'MOST', 824 * MIB)
        claim_download(self.row.pk)
        DownloadQueue.objects.filter(pk=self.row.pk).update(
            reserved_bytes=100 * MIB, lease_expires_at=timezone.now() - timedelta(seconds=1),
        )
        reset_stuck_downloads()
        self.row.refresh_from_db()
        self.assertEqual(self.row.reserved_bytes, 0)
        self.assert_retry_at_limit()

    def test_worker_replaced_during_metadata_cannot_reserve_or_transfer(self):
        def takeover(*args, **kwargs):
            row = DownloadQueue.objects.filter(pk=self.row.pk)
            self.row.refresh_from_db()
            row.update(lease_expires_at=timezone.now() - timedelta(seconds=1))
            reset_stuck_downloads()
            with mock.patch('task.tasks.download_audio_task.delay'):
                retry_failed_downloads()
            claim_download(self.row.pk)
            row.update(reserved_bytes=17 * MIB)
            return FakeDownloader.source

        with mock.patch.object(FakeDownloader, 'extract_info', side_effect=takeover):
            download_audio_task(self.row.pk)
        self.assertFalse(fail_claim(self.row.pk, self.row.claim_token, 'late failure'))
        current = DownloadQueue.objects.get(pk=self.row.pk)
        self.assertIsNotNone(current.claim_token)
        self.assertNotEqual(current.claim_token, self.row.claim_token)
        self.assertEqual(current.status, 'downloading')
        self.assertEqual(current.reserved_bytes, 17 * MIB)
        self.assertEqual(FakeDownloader.transfers, 0)

    def test_actual_1025_mib_is_refused_after_an_exact_fit_estimate(self):
        self.reserve_less_than_is_written(reserved_bytes=100 * MIB)
        make_audio(self.owner, 'MOST', 924 * MIB)

        def larger_output(options):
            result = self._write_real_audio(options)
            with self.output_path().open('r+b') as output:
                output.truncate(101 * MIB)  # Sparse file, real size check.
            return result

        FakeDownloader.result = staticmethod(larger_output)
        self.assert_refused_with(QUOTA_EXCEEDED_MARKER, transfers=1)
        self.assertEqual(self.owner.storage_used_bytes(), 924 * MIB)
        self.assertFalse(self.output_path().exists())


class SubmissionTests(TemporaryMediaTestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        check = mock.patch('download.serializers.check_public_http_url', return_value=(True, None))
        check.start()
        self.addCleanup(check.stop)

    def submit(self, urls):
        with mock.patch('task.tasks.download_audio_task.delay') as delay:
            response = self.client.post('/api/download/', {'urls': urls, 'auto_start': True}, format='json')
        return response, delay

    def test_collection_urls_are_routed_to_subscriptions(self):
        for url in (
            'https://www.youtube.com/playlist?list=PL1',
            'https://www.youtube.com/channel/UC1',
            'https://www.youtube.com/@someone',
            'https://youtube.com/c/someone',
            'https://youtube.com/user/someone',
        ):
            with self.subTest(url):
                response, delay = self.submit([url])
                self.assertEqual(response.status_code, 400, response.content)
                delay.assert_not_called()

    def test_a_watch_url_with_a_list_is_still_one_track(self):
        response, delay = self.submit(['https://www.youtube.com/watch?v=abc&list=PL1'])
        self.assertEqual(response.status_code, 201, response.content)
        delay.assert_called_once()

    def test_request_size_is_bounded(self):
        response, delay = self.submit([f'https://example.test/{index}' for index in range(101)])
        self.assertEqual(response.status_code, 400)
        delay.assert_not_called()

    def test_over_quota_cannot_queue(self):
        make_audio(self.owner, 'FULL', GIGABYTE)
        response, delay = self.submit([URL])
        self.assertEqual(response.status_code, 403)
        delay.assert_not_called()
        self.assertEqual(self.client.get('/api/download/').status_code, 200, 'reading stays allowed')

    def test_admin_can_queue_over_quota(self):
        make_audio(self.owner, 'FULL', GIGABYTE)
        Account.objects.filter(pk=self.owner.pk).update(is_admin=True)
        self.owner.refresh_from_db()
        self.assertEqual(self.submit([URL])[0].status_code, 201)


class LocalFileTests(TemporaryMediaTestCase):
    def upload_file(self):
        return SimpleUploadedFile('song.wav', wav_bytes(), content_type='audio/wav')

    def upload(self):
        request = APIRequestFactory().post('/', {'file': self.upload_file(), 'title': 'T'}, format='multipart')
        force_authenticate(request, user=self.owner)
        return LocalAudioViewSet.as_view({'post': 'create'})(request)

    def test_upload_that_would_exceed_is_refused_and_writes_nothing(self):
        make_audio(self.owner, 'MOST', GIGABYTE - 10)
        response = self.upload()
        self.assertEqual(response.status_code, 403, response.data)
        self.assertFalse(LocalAudio.objects.exists())
        self.assertEqual(list(self.media_root.rglob('song*')), [])

    def test_upload_that_fits_is_accepted(self):
        response = self.upload()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.owner.stored_bytes(), len(wav_bytes()))

    def test_metadata_update_cannot_replace_the_file(self):
        self.assertEqual(self.upload().status_code, 201)
        local = LocalAudio.objects.get(owner=self.owner)
        original = local.file.name
        replacement = SimpleUploadedFile('evil.exe', b'x' * 2048, content_type='application/octet-stream')
        request = APIRequestFactory().patch('/', {'file': replacement, 'title': 'Renamed'}, format='multipart')
        force_authenticate(request, user=self.owner)
        response = LocalAudioViewSet.as_view({'patch': 'partial_update'})(request, pk=local.pk)
        self.assertEqual(response.status_code, 200, response.data)
        local.refresh_from_db()
        self.assertEqual(local.file.name, original)
        self.assertEqual(local.title, 'Renamed')
        self.assertEqual(local.file_size, len(wav_bytes()))


class SubscriptionLimitTests(TemporaryMediaTestCase):
    CHANNEL_METADATA = {
        'channel_id': 'UC_new', 'channel_name': 'N', 'channel_description': '', 'channel_thumbnail': '',
        'subscriber_count': 0, 'video_count': 0,
    }
    PLAYLIST_METADATA = {
        'title': 'P', 'description': '', 'channel_name': 'C', 'channel_id': 'UC', 'thumbnail_url': '', 'item_count': 0,
    }

    def test_channel_limit_holds_when_the_task_runs(self):
        Account.objects.filter(pk=self.owner.pk).update(max_channels=1)
        Channel.objects.create(owner=self.owner, channel_id='UC_old', channel_name='O')
        with mock.patch('common.src.youtube_metadata.get_channel_metadata', return_value=self.CHANNEL_METADATA), \
                mock.patch('task.tasks.download_channel_task.delay') as delay:
            message = subscribe_to_channel(self.owner.pk, 'UC_new')
        self.assertIn('limit', message)
        self.assertFalse(Channel.objects.filter(channel_id='UC_new').exists())
        delay.assert_not_called()

    def test_playlist_limit_holds_when_the_task_runs(self):
        Account.objects.filter(pk=self.owner.pk).update(max_playlists=1)
        Playlist.objects.create(owner=self.owner, playlist_id='PL_old', title='O')
        with mock.patch('common.src.youtube_metadata.get_playlist_metadata', return_value=self.PLAYLIST_METADATA), \
                mock.patch('task.tasks.download_playlist_task.delay') as delay:
            message = subscribe_to_playlist(self.owner.pk, 'https://www.youtube.com/playlist?list=PL_new')
        self.assertIn('limit', message)
        self.assertFalse(Playlist.objects.filter(playlist_id='PL_new').exists())
        delay.assert_not_called()

    def test_subscribing_under_the_limit_still_works(self):
        with mock.patch('common.src.youtube_metadata.get_channel_metadata', return_value=self.CHANNEL_METADATA), \
                mock.patch('task.tasks.download_channel_task.delay') as delay:
            subscribe_to_channel(self.owner.pk, 'UC_new')
        delay.assert_called_once()
        self.assertTrue(Channel.objects.filter(channel_id='UC_new').exists())

    def test_custom_playlist_creation_respects_the_limit(self):
        Account.objects.filter(pk=self.owner.pk).update(max_playlists=0)
        self.owner.refresh_from_db()
        client = APIClient()
        client.force_authenticate(self.owner)
        response = client.post('/api/playlist/', {'title': 'Mine'}, format='json')
        self.assertEqual(response.status_code, 403)


class ReconcileCommandTests(TemporaryMediaTestCase):
    def run_command(self, *args):
        out = StringIO()
        call_command('reconcile_media_sizes', *args, stdout=out)
        return out.getvalue()

    def prepared_row(self, youtube_id='SIZE', stored=0, actual=2048):
        audio = make_audio(self.owner, youtube_id, stored)
        (self.media_root / 'x').mkdir(exist_ok=True)
        (self.media_root / audio.file_path).write_bytes(b'x' * actual)
        return audio

    def last_pk(self, output):
        line = output.splitlines()[-1]
        self.assertTrue(line.startswith('last_pk='), output)
        return line.removeprefix('last_pk=')

    def test_one_row_batches_resume_after_the_last_visited_key(self):
        first = self.prepared_row('FIRST', stored=4, actual=7)
        second = self.prepared_row('SECOND', stored=4, actual=7)
        sizes = Audio.objects.order_by('pk').values_list('file_size', flat=True)

        cursor = self.last_pk(self.run_command('--limit', '1', '--apply'))
        self.assertEqual(cursor, str(first.pk))
        self.assertEqual(list(sizes.all()), [7, 4])

        cursor = self.last_pk(self.run_command('--limit', '1', '--start-after', cursor, '--apply'))
        self.assertEqual(cursor, str(second.pk))
        self.assertEqual(list(sizes.all()), [7, 7])
        self.assertEqual(self.owner.stored_bytes(), 14)
        self.assertEqual(self.last_pk(self.run_command('--limit', '1', '--start-after', cursor)), 'none')

    def test_correct_and_missing_files_advance_the_cursor(self):
        correct = self.prepared_row('CORRECT', stored=7, actual=7)
        missing = make_audio(self.owner, 'MISSING', 77)
        later = self.prepared_row('LATER', stored=4, actual=7)

        cursor = self.last_pk(self.run_command('--limit', '1', '--apply'))
        self.assertEqual(cursor, str(correct.pk))
        output = self.run_command('--limit', '1', '--start-after', cursor, '--apply')
        self.assertIn('1 file(s) missing', output)
        cursor = self.last_pk(output)
        self.assertEqual(cursor, str(missing.pk))

        resumed = self.run_command('--start-after', cursor, '--apply')
        self.assertIn('0 file(s) missing', resumed)
        self.assertEqual(self.last_pk(resumed), str(later.pk))
        missing.refresh_from_db()
        later.refresh_from_db()
        self.assertEqual((missing.file_size, later.file_size), (77, 7))

    def test_dry_run_resumes_without_writing_or_counting_empty_paths(self):
        first = self.prepared_row('FIRST', stored=4, actual=7)
        placeholder = make_audio(self.owner, 'PLACEHOLDER', 0)
        Audio.objects.filter(pk=placeholder.pk).update(file_path='')
        second = self.prepared_row('SECOND', stored=4, actual=7)

        cursor = self.last_pk(self.run_command('--limit', '1'))
        self.assertEqual(cursor, str(first.pk))
        output = self.run_command('--limit', '1', '--start-after', cursor)
        self.assertEqual(self.last_pk(output), str(second.pk))
        self.assertIn('Would update 1 row(s)', output)
        self.assertEqual(self.owner.stored_bytes(), 8)

    def test_dry_run_changes_nothing(self):
        audio = self.prepared_row()
        self.assertIn('Would update 1 row(s)', self.run_command())
        audio.refresh_from_db()
        self.assertEqual(audio.file_size, 0)

    def test_apply_sets_the_size_from_disk_and_is_idempotent(self):
        audio = self.prepared_row()
        self.run_command('--apply')
        audio.refresh_from_db()
        self.assertEqual(audio.file_size, 2048)
        self.assertIn('Updated 0 row(s)', self.run_command('--apply'))

    def test_missing_file_is_reported_and_left_alone(self):
        audio = make_audio(self.owner, 'GONE', 77)
        self.assertIn('1 file(s) missing', self.run_command('--apply'))
        audio.refresh_from_db()
        self.assertEqual(audio.file_size, 77)


NOISE_SECONDS = 10
# FFmpeg writes one more packet once past its limit.
PAST_THE_LIMIT_ALLOWANCE = 64 * 1024


def stereo_noise_opus(folder):
    """Independent white noise in each channel, as Opus: the worst case for FLAC to compress."""
    target = Path(folder) / 'noise.opus'
    noise_inputs = []
    for seed in (1, 2):
        noise_inputs += ['-f', 'lavfi', '-i', f'anoisesrc=d={NOISE_SECONDS}:c=white:r={OPUS_SAMPLE_RATE}:seed={seed}']
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-y', *noise_inputs, '-filter_complex', 'amerge=inputs=2', '-c:a', 'libopus',
         str(target)],
        check=True,
    )
    return target.read_bytes()


class _AudioHandler(BaseHTTPRequestHandler):
    noise = b''

    def log_message(self, *args):
        pass

    def do_GET(self):
        bodies = {'.wav': (wav_bytes(frames=80_000), 'audio/wav'), '.opus': (_AudioHandler.noise, 'audio/ogg')}
        body, content_type = bodies.get(Path(self.path).suffix, (b'<html>no media here</html>', 'text/html'))
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@skipUnless(shutil.which('ffmpeg'), 'Needs FFmpeg')
class RealPipelineTests(TemporaryMediaTestCase):
    """Real yt-dlp, real FFmpeg; a loopback server stands in for the internet."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            _AudioHandler.noise = stereo_noise_opus(folder)
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), _AudioHandler)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base_url = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        for active_patch in (
            mock.patch('common.url_security.check_public_http_url', return_value=(True, None)),
            # The stand-in for the internet is a plain file server, which only this extractor reads.
            mock.patch('common.ytdlp_session.ALLOWED_EXTRACTORS', ['generic']),
            # The loopback server is the stand-in for a public site, for the connection rule too.
            mock.patch('common.ytdlp_session.is_public_ip', return_value=True),
            mock.patch(DISK_USAGE, return_value=PLENTY_OF_DISK),
            mock.patch('task.tasks.link_audio_to_playlists.delay'),
            mock.patch('task.tasks.measure_loudness_task.delay'),
            mock.patch('task.tasks.extract_features_task.delay'),
        ):
            active_patch.start()
            self.addCleanup(active_patch.stop)

    def download(self, path):
        row = DownloadQueue.objects.create(owner=self.owner, url=f'{self.base_url}/{path}')
        try:
            download_audio_task(row.pk)
        except Exception:  # noqa: BLE001 - a genuine failure is re-raised by design; the row records it
            pass
        row.refresh_from_db()
        return row

    def test_real_download_publishes_the_converted_file_at_its_real_size(self):
        row = self.download('track.wav')
        self.assertEqual(row.status, 'completed', row.error_message)
        audio = Audio.objects.get(owner=self.owner)
        path = self.media_root / audio.file_path
        self.assertTrue(audio.file_path.startswith(f'users/{self.owner.pk}/'), audio.file_path)
        self.assertEqual(path.suffix, f'.{audio.audio_format}')
        self.assertEqual(audio.file_size, path.stat().st_size)
        self.assertGreater(audio.file_size, 0)
        self.assertEqual([item for item in path.parent.iterdir() if item != path], [], 'no leftovers')

    def test_real_byte_limit_stops_the_transfer(self):
        with override_settings(MAX_DOWNLOAD_BYTES=1000):
            row = self.download('track.wav')
        self.assertEqual(row.status, 'failed')
        self.assertIn(DOWNLOAD_TOO_LARGE_MARKER, row.error_message)
        self.assertFalse(Audio.objects.exists())

    def test_a_page_with_no_media_never_appears_completed(self):
        row = self.download('page.html')
        self.assertEqual(row.status, 'failed')
        self.assertFalse(Audio.objects.exists())

    def convert_to_flac(self):
        UserConfig.objects.update_or_create(user=self.owner, defaults={'audio_quality': 'best'})

    def test_real_flac_of_worst_case_audio_fits_the_budget_for_its_length(self):
        self.convert_to_flac()

        row = self.download('noise.opus')

        self.assertEqual(row.status, 'completed', row.error_message)
        flac = Audio.objects.get(owner=self.owner)
        self.assertEqual(flac.audio_format, 'flac')
        stereo_noise = {'duration': NOISE_SECONDS, 'asr': OPUS_SAMPLE_RATE, 'audio_channels': STEREO}
        self.assertLessEqual(flac.file_size, storage_service.download_budget(stereo_noise, 'flac').output_bytes)
        self.assertGreater(flac.file_size, NOISE_SECONDS * OLD_RESERVATION_BYTES_PER_SECOND)

    def test_real_conversion_stops_at_its_limit_and_nothing_is_kept(self):
        self.convert_to_flac()
        output_limit = 200_000
        sizes_written = []
        check_the_size = storage_service.validated_file_size

        def record_the_size(file_path, size_limit):
            sizes_written.append((self.media_root / file_path).stat().st_size)
            return check_the_size(file_path, size_limit)

        small = storage_service.DownloadBudget(source_bytes=10 * MIB, output_bytes=output_limit)
        with mock.patch('task.tasks.download_budget', return_value=small), \
                mock.patch('task.tasks.validated_file_size', side_effect=record_the_size):
            row = self.download('noise.opus')

        self.assertEqual(row.status, 'failed')
        self.assertIn(DOWNLOAD_TOO_LARGE_MARKER, row.error_message)
        self.assertEqual(len(sizes_written), 1)
        self.assertLess(sizes_written[0], output_limit + PAST_THE_LIMIT_ALLOWANCE)
        self.assertGreater(uncompressed_bytes(NOISE_SECONDS), 10 * output_limit)
        self.assertFalse(Audio.objects.exists())
        self.assertEqual(list((self.media_root / 'users' / str(self.owner.pk)).iterdir()), [])


@skipUnless(connection.vendor == 'postgresql', 'Row locking cannot be established on SQLite')
class PostgresQuotaConcurrencyTests(TransactionTestCase):
    THREADS = 8

    def setUp(self):
        self.owner = Account.objects.create_user('race_quota', 'race_quota@test.local', 'Racepw_2026!')
        Account.objects.filter(pk=self.owner.pk).update(storage_quota_gb=1, max_channels=1, max_playlists=1)

    def run_together(self, work):
        start = threading.Barrier(self.THREADS)

        def worker(index):
            try:
                start.wait()
                return work(index)
            finally:
                connection.close()

        with ThreadPoolExecutor(self.THREADS) as pool:
            return list(pool.map(worker, range(self.THREADS)))

    def test_concurrent_reservations_cannot_overspend(self):
        rows = [
            DownloadQueue.objects.create(owner=self.owner, url=f'{URL}{index}')
            for index in range(self.THREADS)
        ]
        tokens = [claim_download(row.pk) for row in rows]
        # Each reservation is 40% of the quota, so exactly two fit.
        reservation = int(0.4 * GIGABYTE)

        def reserve(index):
            try:
                return reserve_download(rows[index].pk, self.owner.pk, reservation, claim_token=tokens[index])
            except IngestionRefused:
                return False

        with mock.patch(DISK_USAGE, return_value=PLENTY_OF_DISK):
            outcomes = self.run_together(reserve)
        self.assertEqual(sum(outcomes), 2)
        self.assertLessEqual(self.owner.storage_used_bytes(), GIGABYTE)

    def assert_concurrent_publications(self, size_mib, expected_states, expected_mib):
        make_audio(self.owner, 'PRIOR', 900 * MIB)
        claims = []
        with mock.patch(DISK_USAGE, return_value=PLENTY_OF_DISK):
            for index in range(2):
                row = DownloadQueue.objects.create(owner=self.owner, url=f'{URL}{index}')
                token = claim_download(row.pk)
                self.assertTrue(reserve_download(row.pk, self.owner.pk, 40 * MIB, claim_token=token))
                claims.append((row.pk, token))
        self.assertEqual(self.owner.storage_used_bytes(), 980 * MIB)

        start = threading.Barrier(2, timeout=10)

        def publish(claim):
            queue_id, token = claim
            video_id = f'item{queue_id}'
            info = {'id': video_id, 'title': video_id, 'channel': 'C', 'duration': 1049}
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pid = cursor.fetchone()[0]
                start.wait()  # Both connections ready, before either publication transaction.
                try:
                    self.assertTrue(_publish_download(
                        queue_id, token, info, f'{video_id}.wav', 'wav', size_mib * MIB,
                    ))
                except IngestionRefused as refusal:
                    self.assertIn(QUOTA_EXCEEDED_MARKER, str(refusal))
                    self.assertTrue(fail_claim(queue_id, token, str(refusal)))
                return pid
            finally:
                connection.close()

        with mock.patch('task.tasks.archive_track_artwork'), \
                mock.patch('task.tasks.link_audio_to_playlists.delay'), \
                mock.patch('task.tasks.measure_loudness_task.delay'), \
                mock.patch('task.tasks.extract_features_task.delay'), ThreadPoolExecutor(2) as pool:
            self.assertEqual(len(set(pool.map(publish, claims))), 2)

        rows = list(DownloadQueue.objects.filter(owner=self.owner))
        self.assertCountEqual([row.status for row in rows], expected_states)
        self.assertEqual(self.owner.stored_bytes(), expected_mib * MIB)
        self.assertEqual(self.owner.storage_used_bytes(), expected_mib * MIB)
        for row in rows:
            self.assertEqual((row.claim_token, row.lease_expires_at, row.reserved_bytes), (None, None, 0))
            track = Audio.objects.filter(owner=self.owner, youtube_id=f'item{row.pk}')
            if row.status == 'completed':
                self.assertEqual(track.get().file_size, size_mib * MIB)
            else:
                self.assertIn(QUOTA_EXCEEDED_MARKER, row.error_message)
                self.assertFalse(track.exists())

    def test_two_accounts_reserving_at_once_cannot_both_spend_the_same_free_disk(self):
        stranger = Account.objects.create_user('race_disk', 'race_disk@test.local', 'Racepw_2026!')
        rows = [
            DownloadQueue.objects.create(owner=owner, url=f'{URL}disk{index}')
            for index, owner in enumerate((self.owner, stranger))
        ]
        tokens = [claim_download(row.pk) for row in rows]
        reservation = 100 * MIB
        room_for_one = mock.Mock(free=settings.MIN_FREE_DISK_BYTES + reservation + reservation // 2)
        # Long enough for both to have read the free space if nothing makes them take turns.
        both_read_the_free_space = threading.Barrier(2, timeout=2)

        def free_space(_path):
            try:
                both_read_the_free_space.wait()
            except threading.BrokenBarrierError:
                pass
            return room_for_one

        def reserve(index):
            try:
                return reserve_download(rows[index].pk, rows[index].owner_id, reservation, claim_token=tokens[index])
            except IngestionRefused as refusal:
                return str(refusal)
            finally:
                connection.close()

        with mock.patch(DISK_USAGE, side_effect=free_space), ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(reserve, range(2)))

        self.assertEqual(outcomes.count(True), 1, outcomes)
        self.assertEqual(len([outcome for outcome in outcomes if DISK_FULL_MARKER in str(outcome)]), 1, outcomes)

    def test_concurrent_publications_cannot_overspend(self):
        self.assert_concurrent_publications(70, ['completed', 'failed'], 970)

    def test_concurrent_publications_can_fill_the_quota_exactly(self):
        self.assert_concurrent_publications(62, ['completed', 'completed'], 1024)

    @mock.patch(DISK_USAGE, return_value=PLENTY_OF_DISK)
    def test_reservation_waiting_on_reclaim_leaves_new_estimate_intact(self, _disk):
        row = DownloadQueue.objects.create(owner=self.owner, url=URL)
        old_token = claim_download(row.pk)
        worker_pid = Queue()

        def delayed_reservation():
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    worker_pid.put(cursor.fetchone()[0])
                return reserve_download(row.pk, self.owner.pk, 3 * MIB, claim_token=old_token)
            finally:
                connection.close()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                self.assertTrue(fail_claim(row.pk, old_token, 'interrupted'))
                row.refresh_from_db()
                requeue_for_manual_retry(row)
                new_token = claim_download(row.pk)
                self.assertIsNotNone(new_token)
                DownloadQueue.objects.filter(pk=row.pk).update(reserved_bytes=17 * MIB)

                # Commit only once the old worker is waiting on the uncommitted takeover.
                pending = pool.submit(delayed_reservation)
                pid = worker_pid.get(timeout=5)
                deadline = time.monotonic() + 5
                while True:
                    cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [pid])
                    if cursor.fetchone()[0]:
                        break
                    if pending.done() or time.monotonic() >= deadline:
                        self.fail('The old worker did not wait for the replacement claim')
                    time.sleep(0.01)

            self.assertIs(pending.result(timeout=5), False)
        row.refresh_from_db()
        self.assertEqual(row.claim_token, new_token)
        self.assertEqual(row.reserved_bytes, 17 * MIB)

    def test_concurrent_channel_subscriptions_cannot_exceed_the_limit(self):
        def metadata(channel_id):
            return {
                'channel_id': channel_id, 'channel_name': channel_id, 'channel_description': '',
                'channel_thumbnail': '', 'subscriber_count': 0, 'video_count': 0,
            }

        with mock.patch('common.src.youtube_metadata.get_channel_metadata', side_effect=metadata), \
                mock.patch('task.tasks.download_channel_task.delay'):
            self.run_together(lambda index: subscribe_to_channel(self.owner.pk, f'UC_{index}'))
        self.assertEqual(Channel.objects.filter(owner=self.owner).count(), 1)

    def test_concurrent_playlist_subscriptions_cannot_exceed_the_limit(self):
        metadata = {
            'title': 'P', 'description': '', 'channel_name': 'C', 'channel_id': 'UC', 'thumbnail_url': '', 'item_count': 0,
        }
        with mock.patch('common.src.youtube_metadata.get_playlist_metadata', return_value=metadata), \
                mock.patch('task.tasks.download_playlist_task.delay'):
            self.run_together(
                lambda index: subscribe_to_playlist(self.owner.pk, f'https://www.youtube.com/playlist?list=PL_{index}')
            )
        self.assertEqual(Playlist.objects.filter(owner=self.owner).count(), 1)

    def test_concurrent_custom_playlists_cannot_exceed_the_limit(self):
        def create(index):
            client = APIClient()
            client.force_authenticate(Account.objects.get(pk=self.owner.pk))
            return client.post('/api/playlist/', {'title': f'Mine {index}'}, format='json').status_code

        statuses = self.run_together(create)
        self.assertEqual(Playlist.objects.filter(owner=self.owner).count(), 1, statuses)

    def test_concurrent_uploads_cannot_overspend(self):
        Account.objects.filter(pk=self.owner.pk).update(storage_quota_gb=1)
        size = int(0.4 * GIGABYTE)
        media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_root)

        def upload(index):
            view = LocalAudioViewSet()
            view.request = SimpleNamespace(user=self.owner)
            serializer = mock.Mock()
            serializer.validated_data = {'file': SimpleNamespace(size=size)}

            def save(owner):
                return LocalAudio.objects.create(
                    owner=owner, title=str(index), file=f'{index}.wav', file_size=size, duration=1, audio_format='wav'
                )

            serializer.save.side_effect = save
            try:
                view.perform_create(serializer)
                return True
            except PermissionDenied:
                return False

        self.assertEqual(sum(self.run_together(upload)), 2)
