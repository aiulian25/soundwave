"""SW-018: exports stay inside their budget, never /tmp, and clean up after themselves.

Run: python manage.py test audio.tests.test_export_limits --settings=config.settings_test
"""
import errno
import json
import os
import tempfile
import threading
import time
import uuid
import zipfile
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from queue import Queue
from unittest import mock, skipUnless

from django.core.cache import cache
from django.core.signals import request_finished
from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from audio.export import ExportedTrack, ExportSourceUnavailable, write_playlist_zip
from audio.export_limits import (
    JOB_SLOT,
    SYNC_SLOT,
    ExportRefused,
    estimated_export_bytes,
    new_scratch_dir,
    refuse_if_no_room,
    removable_orphan_dirs,
    remove_scratch_dir,
    take_slot,
    release_slot,
)
from audio.models import Audio
from audio.models_export import (
    STATUS_CANCELED,
    STATUS_EXPIRED,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_READY,
    STATUS_RUNNING,
    ExportJob,
)
from audio.tasks import _run_export, build_playlist_export, sweep_export_scratch
from playlist.models import Playlist, PlaylistItem
from user.models import Account

DiskUsage = namedtuple('DiskUsage', 'total used free')
PLENTY = DiskUsage(10 ** 13, 0, 10 ** 13)
MEGABYTE = 1024 ** 2
OPTIONS = {'format': 'mp3', 'quality': 'high', 'embed_lyrics': True, 'embed_artwork': True}


def fake_export(audio, target_format, quality, output_dir, *, filename=None, **options):
    written = Path(output_dir) / (filename or f'{audio.youtube_id}.{target_format}')
    written.write_bytes(b'audio-' + audio.youtube_id.encode())
    return ExportedTrack(written)


def export_with_real_sizes(sizes):
    """An exporter whose output for each track is `sizes[youtube_id]` bytes, whatever was estimated."""
    def export(audio, target_format, quality, output_dir, *, filename=None, **options):
        written = Path(output_dir) / (filename or f'{audio.youtube_id}.{target_format}')
        written.write_bytes(b'\0' * sizes[audio.youtube_id])
        return ExportedTrack(written)
    return export


class ExportFixtures:
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.scratch = Path(work.name) / 'scratch'
        self.media = Path(work.name) / 'media'
        self.media.mkdir()
        overrides = override_settings(
            EXPORT_SCRATCH_DIR=str(self.scratch), MEDIA_ROOT=str(self.media),
            EXPORT_MAX_BYTES=100 * MEGABYTE, EXPORT_MIN_FREE_BYTES=10 * MEGABYTE,
            EXPORT_SYNC_MAX_BYTES=10 * MEGABYTE, EXPORT_MAX_SYNC=2,
        )
        overrides.enable()
        self.addCleanup(overrides.disable)
        disk = mock.patch('audio.export_limits.shutil.disk_usage', return_value=PLENTY)
        self.disk_usage = disk.start()
        self.addCleanup(disk.stop)
        exporter = mock.patch('audio.export.export_track_to_file', side_effect=fake_export)
        self.exporter = exporter.start()
        self.addCleanup(exporter.stop)

        self.owner = Account.objects.create_user('lim_u', 'lim_u@test.local', 'Limitpw_2026!')
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def _track(self, youtube_id='LIM_1', duration=60, owner=None):
        (self.media / f'{youtube_id}.m4a').write_bytes(b'source')
        return Audio.objects.create(
            owner=owner or self.owner, youtube_id=youtube_id, title=f'Track {youtube_id}', channel_id='UC',
            channel_name='Chan', duration=duration, file_path=f'{youtube_id}.m4a', file_size=6,
            published_date=timezone.now(),
        )

    def _playlist(self, *tracks, owner=None):
        playlist = Playlist.objects.create(owner=owner or self.owner, playlist_id=f'PL{uuid.uuid4().hex[:8]}', title='Mix')
        for position, track in enumerate(tracks):
            PlaylistItem.objects.create(playlist=playlist, audio=track, position=position)
        return playlist

    def _big_playlist(self):
        # 60 seconds at 320k is 2.4 MB, so five tracks pass the 10 MB synchronous limit.
        return self._playlist(*[self._track(f'BIG_{index}', duration=60) for index in range(5)])

    def _scratch_contents(self):
        return list(self.scratch.iterdir()) if self.scratch.exists() else []

    def _job(self, playlist, **fields):
        return ExportJob.objects.create(owner=playlist.owner, playlist=playlist, options=OPTIONS, **fields)


class ExportTestCase(ExportFixtures, TestCase):
    pass


class EstimateTests(ExportTestCase):
    def test_estimates_follow_format_and_quality(self):
        track = self._track(duration=100)

        self.assertEqual(estimated_export_bytes([track], 'mp3', 'low'), 1_600_000)
        self.assertEqual(estimated_export_bytes([track], 'mp3', 'high'), 4_000_000)
        self.assertEqual(estimated_export_bytes([track], 'flac', 'high'), 17_640_000)

    def test_a_copy_is_estimated_from_the_file_itself(self):
        track = self._track(duration=100)
        track.file_path = 'x.mp3'
        track.file_size = 1234

        self.assertEqual(estimated_export_bytes([track], 'mp3', 'original'), 1234)
        self.assertEqual(estimated_export_bytes([track], 'mp3', 'low'), 1_600_000)

    def test_estimates_add_up(self):
        tracks = [self._track(f'SUM_{index}', duration=100) for index in range(3)]

        self.assertEqual(estimated_export_bytes(tracks, 'mp3', 'low'), 4_800_000)


class RoomTests(ExportTestCase):
    def test_too_large_is_refused(self):
        with self.assertRaises(ExportRefused) as refused:
            refuse_if_no_room(101 * MEGABYTE)
        self.assertEqual(refused.exception.status, 413)

    def test_not_enough_free_space_is_refused(self):
        self.disk_usage.return_value = DiskUsage(0, 0, 15 * MEGABYTE)

        with self.assertRaises(ExportRefused) as refused:
            refuse_if_no_room(6 * MEGABYTE)
        self.assertEqual(refused.exception.status, 507)

    def test_enough_free_space_passes(self):
        self.disk_usage.return_value = DiskUsage(0, 0, 15 * MEGABYTE)

        refuse_if_no_room(5 * MEGABYTE)

    def test_free_space_is_measured_on_the_scratch_folder_not_tmp(self):
        refuse_if_no_room(1)

        self.disk_usage.assert_called_with(self.scratch)


class SlotTests(ExportTestCase):
    def test_capacity_is_respected_and_released_slots_return(self):
        first = take_slot(SYNC_SLOT, 2, 60)
        second = take_slot(SYNC_SLOT, 2, 60)

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNone(take_slot(SYNC_SLOT, 2, 60))

        release_slot(first)
        self.assertIsNotNone(take_slot(SYNC_SLOT, 2, 60))

    def test_job_and_request_slots_are_separate(self):
        take_slot(SYNC_SLOT, 1, 60)

        self.assertIsNotNone(take_slot(JOB_SLOT, 1, 60))


class ScratchSafetyTests(ExportTestCase):
    def test_failed_marker_write_removes_new_directory(self):
        with mock.patch('common.scratch.Signer.sign', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaises(OSError):
                new_scratch_dir()
        self.assertEqual(self._scratch_contents(), [])

    def test_a_different_installation_cannot_claim_an_old_workspace(self):
        with override_settings(SECRET_KEY=uuid.uuid4().hex):
            foreign = new_scratch_dir()
        self.assertNotIn(foreign, removable_orphan_dirs(set(), now=time.time() + 7 * 3600))
        self.assertFalse(remove_scratch_dir(foreign))
        self.assertTrue(foreign.is_dir())

    def test_a_matching_name_without_its_own_regular_marker_is_insufficient(self):
        for damage in ('missing', 'invalid', 'copied', 'symlink', 'hardlink'):
            with self.subTest(damage=damage):
                work = new_scratch_dir()
                archive = work / 'archive.zip'
                archive.write_bytes(b'keep')
                marker = work / '.soundwave-owner'
                original = marker.rename(self.scratch / damage)
                if damage == 'invalid':
                    marker.write_bytes(b'wrong')
                elif damage == 'copied':
                    marker.write_bytes((new_scratch_dir() / marker.name).read_bytes())
                elif damage == 'symlink':
                    marker.symlink_to(original)
                elif damage == 'hardlink':
                    marker.hardlink_to(original)

                self.assertNotIn(work, removable_orphan_dirs(set(), now=time.time() + 7 * 3600))
                self.assertFalse(remove_scratch_dir(work))
                self.assertEqual(archive.read_bytes(), b'keep')

    def test_unexpected_links_in_managed_work_prevent_removal(self):
        work = new_scratch_dir()
        source = self.media / 'original'
        source.write_bytes(b'media')
        tracks = work / 'tracks'
        tracks.symlink_to(self.media, target_is_directory=True)
        self.assertFalse(remove_scratch_dir(work))
        self.assertTrue(tracks.is_symlink())
        self.assertEqual(source.read_bytes(), b'media')

    def test_a_path_inside_the_root_is_not_proof_of_ownership(self):
        foreign = self.scratch / 'unrelated'
        foreign.mkdir(parents=True)
        sentinel = foreign / 'keep'
        sentinel.write_bytes(b'private')

        self.assertFalse(remove_scratch_dir(foreign))
        self.assertEqual(sentinel.read_bytes(), b'private')

    def test_replacing_a_candidate_with_a_link_does_not_redirect_cleanup(self):
        candidate = new_scratch_dir()
        old = time.time() - 7 * 3600
        os.utime(candidate, (old, old))
        self.assertIn(candidate, removable_orphan_dirs(set()))
        live = new_scratch_dir()
        sentinel = live / 'active.zip'
        sentinel.write_bytes(b'still needed')
        candidate.rename(self.scratch / 'moved')
        candidate.symlink_to(live, target_is_directory=True)

        self.assertFalse(remove_scratch_dir(candidate))
        self.assertTrue(candidate.is_symlink())
        self.assertEqual(sentinel.read_bytes(), b'still needed')

    def test_linked_scratch_root_cannot_authorize_removal(self):
        work = new_scratch_dir()
        moved = self.scratch.rename(self.scratch.with_name('other'))
        self.scratch.symlink_to(moved, target_is_directory=True)

        self.assertFalse(remove_scratch_dir(work))
        self.assertEqual(removable_orphan_dirs(set(), now=time.time() + 7 * 3600), [])
        self.assertTrue(work.is_dir())

    def test_removal_refuses_anything_outside_scratch(self):
        source = self.media / 'precious.m4a'
        source.write_bytes(b'source')

        remove_scratch_dir(self.media)
        remove_scratch_dir(self.scratch)

        self.assertTrue(source.exists())

    def test_removal_follows_no_path_escape(self):
        source = self.media / 'precious.m4a'
        source.write_bytes(b'source')
        self.scratch.mkdir()

        remove_scratch_dir(self.scratch / '..' / 'media')

        self.assertTrue(source.exists())


class SingleExportTests(ExportTestCase):
    def setUp(self):
        super().setUp()
        self.track = self._track()
        self.url = f'/api/audio/{self.track.youtube_id}/export/'

    def test_missing_output_and_refused_open_free_capacity(self):
        def absent(*args, **kwargs):
            return ExportedTrack(args[3] / 'absent.mp3')

        for failure in (mock.patch('audio.export.export_track_to_file', side_effect=absent),
                        mock.patch('audio.export_limits.open', side_effect=PermissionError, create=True)):
            with failure:
                response = self.client.post(self.url, {'format': 'mp3'}, format='json')
                self.assertEqual(response.status_code, 500)
            self.assertEqual(self._scratch_contents(), [])
            retry = self.client.post(self.url, {'format': 'mp3'}, format='json')
            self.assertEqual(retry.status_code, 200)
            self.assertTrue(b''.join(retry.streaming_content))

    def test_streams_from_disk_and_cleans_up_when_finished(self):
        response = self.client.post(self.url, {'format': 'mp3'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.streaming)
        self.assertEqual(len(self._scratch_contents()), 1)
        self.assertEqual(b''.join(response.streaming_content), b'audio-LIM_1')
        self.assertEqual(self._scratch_contents(), [])

    def test_cleans_up_when_the_client_goes_away_mid_download(self):
        response = self.client.post(self.url, {'format': 'mp3'}, format='json')

        # As the test client does: closing would otherwise end the test's database connection.
        request_finished.disconnect(close_old_connections)
        self.addCleanup(request_finished.connect, close_old_connections)
        response.close()

        self.assertEqual(self._scratch_contents(), [])
        self.assertIsNotNone(take_slot(SYNC_SLOT, 1, 60))

    def test_failed_conversion_cleans_up_and_is_not_a_success(self):
        self.exporter.side_effect = subprocess_timeout()

        response = self.client.post(self.url, {'format': 'mp3'}, format='json')

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self._scratch_contents(), [])
        self.assertIsNotNone(take_slot(SYNC_SLOT, 1, 60))

    def test_unexpected_failure_still_cleans_up(self):
        self.exporter.side_effect = RuntimeError('boom')
        client = APIClient(raise_request_exception=False)
        client.force_authenticate(self.owner)

        self.assertEqual(client.post(self.url, {'format': 'mp3'}, format='json').status_code, 500)

        self.assertEqual(self._scratch_contents(), [])

    def test_missing_source_is_not_found(self):
        self.exporter.side_effect = ExportSourceUnavailable('gone')

        self.assertEqual(self.client.post(self.url, {'format': 'mp3'}, format='json').status_code, 404)
        self.assertEqual(self._scratch_contents(), [])

    def test_too_large_is_refused_before_any_work(self):
        self.track.duration = 10 ** 6
        self.track.save()

        response = self.client.post(self.url, {'format': 'flac'}, format='json')

        self.assertEqual(response.status_code, 413)
        self.exporter.assert_not_called()

    def test_busy_server_is_refused_before_any_work(self):
        take_slot(SYNC_SLOT, 2, 60)
        take_slot(SYNC_SLOT, 2, 60)

        response = self.client.post(self.url, {'format': 'mp3'}, format='json')

        self.assertEqual(response.status_code, 429)
        self.exporter.assert_not_called()

    def test_source_file_is_never_touched(self):
        source = self.media / self.track.file_path

        response = self.client.post(self.url, {'format': 'mp3'}, format='json')
        b''.join(response.streaming_content)

        self.assertEqual(source.read_bytes(), b'source')


def subprocess_timeout():
    import subprocess
    return subprocess.TimeoutExpired(cmd='ffmpeg', timeout=1)


class PlaylistRouteTests(ExportTestCase):
    def _post(self, playlist, **body):
        return self.client.post(f'/api/playlist/{playlist.playlist_id}/export/', body, format='json')

    @override_settings(EXPORT_MAX_SYNC=1)
    def test_allocation_and_open_failure_allow_immediate_retry(self):
        playlist = self._playlist(self._track())
        for failure, status in (
            (mock.patch('audio.export_limits.new_scratch_dir', side_effect=OSError(errno.ENOSPC, 'full')), 507),
            (mock.patch('audio.export_limits.open', side_effect=PermissionError, create=True), 500),
            (mock.patch('audio.export_limits.ScratchFileResponse', side_effect=OSError()), 500),
        ):
            with failure:
                response = self._post(playlist)
                self.assertEqual(response.status_code, status)
            self.assertEqual(self._scratch_contents(), [])
            retry = self._post(playlist)
            self.assertEqual(retry.status_code, 200)
            self.assertTrue(b''.join(retry.streaming_content))

    @override_settings(EXPORT_MAX_SYNC=1)
    def test_late_close_leaves_successor_reservations(self):
        playlist = self._playlist(self._track())
        first = self._post(playlist)
        self.assertEqual(first.status_code, 200)
        cache.clear()  # simulate expiry in this disposable cache
        second = self._post(playlist)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(b''.join(first.streaming_content))
        self.assertIsNone(take_slot(SYNC_SLOT, 1, 60))
        self.assertFalse(self._personal_lock_is_free())
        self.assertTrue(b''.join(second.streaming_content))
        self.assertEqual(self._scratch_contents(), [])

    def _legacy_foreign_item(self, playlist, duration=60):
        other = Account.objects.create_user('other', 'other@test.local')
        track = self._track('FOREIGN', owner=other, duration=duration)
        (self.media / track.file_path).write_bytes(b'other!')
        # Simulate a pre-existing row, independent of current form and save validation.
        PlaylistItem.objects.bulk_create([PlaylistItem(playlist=playlist, audio=track, position=1)])

    def _assert_owned_export(self, archive_path):
        with zipfile.ZipFile(archive_path) as archive:
            self.assertEqual(archive.namelist(), ['Track OWNED.mp3'])
            self.assertEqual(archive.read('Track OWNED.mp3'), b'audio-OWNED')
        self.assertEqual((self.media / 'OWNED.m4a').read_bytes(), b'source')
        self.assertEqual((self.media / 'FOREIGN.m4a').read_bytes(), b'other!')

    def test_foreign_only_membership_is_empty_for_export(self):
        playlist = self._playlist()
        self._legacy_foreign_item(playlist)

        response = self._post(playlist)

        self.assertEqual(response.status_code, 400)
        self.assertIn('no downloaded tracks', response.json()['error'])
        self.assertFalse(ExportJob.objects.exists())
        self.exporter.assert_not_called()
        self.assertEqual((self.media / 'FOREIGN.m4a').read_bytes(), b'other!')

    def test_foreign_member_does_not_consume_track_or_byte_limits(self):
        playlist = self._playlist(self._track('OWNED'))
        self._legacy_foreign_item(playlist, duration=10 ** 6)

        with mock.patch('playlist.views.MAX_EXPORT_TRACKS', 1):
            response = self._post(playlist)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['X-Export-Omitted'], '0')
        self._assert_owned_export(BytesIO(b''.join(response.streaming_content)))

    @override_settings(EXPORT_SYNC_MAX_BYTES=1)
    def test_queued_export_rechecks_membership_when_work_starts(self):
        playlist = self._playlist(self._track('OWNED'))
        with mock.patch('audio.tasks.build_playlist_export.delay'), self.captureOnCommitCallbacks(execute=True):
            response = self._post(playlist)
        self.assertEqual(response.status_code, 202)
        self._legacy_foreign_item(playlist)

        build_playlist_export.apply(args=[response.data['job_id']]).get()

        job = ExportJob.objects.get(pk=response.data['job_id'])
        self.assertEqual((job.status, job.tracks_total, job.tracks_done), (STATUS_READY, 1, 1))
        self._assert_owned_export(Path(job.scratch_dir, job.file_name))

    @override_settings(EXPORT_SYNC_MAX_BYTES=1)
    def test_queued_export_cannot_follow_a_playlist_to_another_owner(self):
        playlist = self._playlist(self._track('OWNED'))
        with mock.patch('audio.tasks.build_playlist_export.delay'), self.captureOnCommitCallbacks(execute=True):
            response = self._post(playlist)
        self.assertEqual(response.status_code, 202)
        playlist.items.all().delete()
        playlist.owner = Account.objects.create_user('other', 'other@test.local')
        playlist.save(update_fields=['owner'])
        PlaylistItem.objects.create(playlist=playlist, audio=self._track('NEW', owner=playlist.owner))

        build_playlist_export.apply(args=[response.data['job_id']]).get()

        job = ExportJob.objects.get(pk=response.data['job_id'])
        self.assertEqual(job.status, STATUS_FAILED)
        self.assertFalse(job.file_name)
        self.exporter.assert_not_called()
        for name in ('OWNED', 'NEW'):
            self.assertEqual((self.media / f'{name}.m4a').read_bytes(), b'source')

    def test_small_playlist_stays_synchronous_and_cleans_up(self):
        playlist = self._playlist(self._track('S1'), self._track('S2'))

        response = self._post(playlist)

        self.assertEqual(response.status_code, 200)
        b''.join(response.streaming_content)
        self.assertEqual(self._scratch_contents(), [])
        self.assertFalse(ExportJob.objects.exists())
        self.assertTrue(cache.add(f'playlist_export_lock:{self.owner.id}', True))

    def test_large_playlist_becomes_a_job_and_holds_no_web_thread(self):
        playlist = self._big_playlist()

        with mock.patch('audio.tasks.build_playlist_export.delay') as delay, \
                self.captureOnCommitCallbacks(execute=True):
            response = self._post(playlist)

        self.assertEqual(response.status_code, 202)
        job = ExportJob.objects.get()
        self.assertEqual(response.data['job_id'], str(job.pk))
        self.assertEqual((job.status, job.tracks_total, job.owner), (STATUS_QUEUED, 5, self.owner))
        delay.assert_called_once_with(str(job.pk))
        self.exporter.assert_not_called()

    def test_oversized_playlist_is_refused_outright(self):
        playlist = self._playlist(self._track('HUGE', duration=10 ** 6))

        self.assertEqual(self._post(playlist).status_code, 413)
        self.assertFalse(ExportJob.objects.exists())

    def test_no_room_is_refused(self):
        self.disk_usage.return_value = DiskUsage(0, 0, MEGABYTE)

        self.assertEqual(self._post(self._playlist(self._track())).status_code, 507)

    def test_one_active_job_per_account(self):
        playlist = self._big_playlist()
        self._job(playlist, status=STATUS_RUNNING)

        self.assertEqual(self._post(playlist).status_code, 429)

    def test_busy_server_releases_the_personal_lock(self):
        take_slot(SYNC_SLOT, 2, 60)
        take_slot(SYNC_SLOT, 2, 60)

        self.assertEqual(self._post(self._playlist(self._track())).status_code, 429)
        self.assertTrue(cache.add(f'playlist_export_lock:{self.owner.id}', True))

    def _personal_lock_is_free(self):
        return cache.add(f'playlist_export_lock:{self.owner.id}', True)

    def test_two_simultaneous_large_exports_queue_one_job(self):
        playlist = self._big_playlist()
        create_job = ExportJob.objects.create
        second_request = []

        def create_while_a_second_request_arrives(**fields):
            if not second_request:
                second_request.append(None)
                second_request[0] = self._post(playlist)
            return create_job(**fields)

        with mock.patch('audio.tasks.build_playlist_export.delay'), \
                mock.patch.object(ExportJob.objects, 'create', side_effect=create_while_a_second_request_arrives):
            first_response = self._post(playlist)

        self.assertEqual(first_response.status_code, 202)
        self.assertEqual(second_request[0].status_code, 429)
        self.assertEqual(ExportJob.objects.count(), 1)

    def test_a_large_export_waits_for_one_still_running_in_a_request(self):
        export_running_in_another_request = cache.add(f'playlist_export_lock:{self.owner.id}', True)
        self.assertTrue(export_running_in_another_request)

        response = self._post(self._big_playlist())

        self.assertEqual(response.status_code, 429)
        self.assertFalse(ExportJob.objects.exists())

    def test_queueing_a_job_releases_the_personal_lock(self):
        with mock.patch('audio.tasks.build_playlist_export.delay'):
            self.assertEqual(self._post(self._big_playlist()).status_code, 202)

        self.assertTrue(self._personal_lock_is_free())

    def test_an_active_job_refuses_and_releases_the_personal_lock(self):
        playlist = self._big_playlist()
        self._job(playlist, status=STATUS_RUNNING)

        self.assertEqual(self._post(playlist).status_code, 429)
        self.assertTrue(self._personal_lock_is_free())

    def test_a_failed_admission_releases_the_personal_lock(self):
        failing_create = mock.patch.object(ExportJob.objects, 'create', side_effect=DatabaseError('synthetic'))
        self.client.raise_request_exception = False

        with failing_create:
            self.assertEqual(self._post(self._big_playlist()).status_code, 500)

        self.assertTrue(self._personal_lock_is_free())

    def test_nothing_exported_is_not_a_success(self):
        self.exporter.side_effect = ExportSourceUnavailable('gone')

        self.assertEqual(self._post(self._playlist(self._track())).status_code, 422)
        self.assertEqual(self._scratch_contents(), [])


class ConcurrentExportAdmissionTests(ExportFixtures, TransactionTestCase):
    """Audit regression test 6: two requests in two threads, sharing the cache and the database."""
    # A bound for a request that hangs. A refused request releases the waiting one at once.
    STUCK_REQUEST_SECONDS = 10

    def test_two_large_exports_at_once_queue_one_job_and_throttle_the_other(self):
        playlist = self._big_playlist()
        both_past_the_active_job_check = threading.Barrier(2)
        create_job = ExportJob.objects.create
        statuses = []

        def create_once_the_other_request_is_here_too(**fields):
            try:
                both_past_the_active_job_check.wait(timeout=self.STUCK_REQUEST_SECONDS)
            except threading.BrokenBarrierError:
                pass
            return create_job(**fields)

        def export():
            try:
                client = APIClient()
                client.force_authenticate(self.owner)
                response = client.post(f'/api/playlist/{playlist.playlist_id}/export/', {}, format='json')
                statuses.append(response.status_code)
            finally:
                connections.close_all()
                both_past_the_active_job_check.abort()

        with mock.patch('audio.tasks.build_playlist_export.delay') as delay, \
                mock.patch.object(ExportJob.objects, 'create', side_effect=create_once_the_other_request_is_here_too):
            threads = [threading.Thread(target=export) for _ in range(2)]
            [thread.start() for thread in threads]
            [thread.join() for thread in threads]

        self.assertEqual(sorted(statuses), [202, 429])
        self.assertEqual([job.status for job in ExportJob.objects.filter(owner=self.owner)], [STATUS_QUEUED])
        delay.assert_called_once()


class JobLifecycleTests(ExportTestCase):
    def setUp(self):
        super().setUp()
        self.playlist = self._playlist(self._track('J1'), self._track('J2'))
        self.job = self._job(self.playlist, tracks_total=2)

    def _run(self):
        with self.captureOnCommitCallbacks(execute=True):
            build_playlist_export.apply(args=[str(self.job.pk)]).get()
        self.job.refresh_from_db()

    def test_finishes_ready_with_an_expiry_and_a_real_file(self):
        self._run()

        self.assertEqual(self.job.status, STATUS_READY)
        self.assertEqual(self.job.tracks_done, 2)
        self.assertGreater(self.job.expires_at, timezone.now())
        self.assertGreater(self.job.file_bytes, 0)
        self.assertTrue(Path(self.job.scratch_dir, self.job.file_name).is_file())
        self.assertIsNotNone(take_slot(JOB_SLOT, 1, 60))

    def test_only_one_export_runs_and_another_waits(self):
        take_slot(JOB_SLOT, 1, 60)

        with mock.patch.object(build_playlist_export, 'apply_async') as retry:
            self._run()

        self.assertEqual(self.job.status, STATUS_QUEUED)
        retry.assert_called_once()
        self.exporter.assert_not_called()

    def test_a_canceled_job_stops_waiting(self):
        take_slot(JOB_SLOT, 1, 60)
        ExportJob.objects.filter(pk=self.job.pk).update(status=STATUS_CANCELED)

        with mock.patch.object(build_playlist_export, 'apply_async') as retry:
            self._run()

        retry.assert_not_called()

    def test_runs_only_once(self):
        self._run()
        calls = self.exporter.call_count

        self._run()

        self.assertEqual(self.exporter.call_count, calls)

    def test_cancel_during_the_run_stops_and_frees_the_space(self):
        def cancel_after_first(audio, *args, **kwargs):
            ExportJob.objects.filter(pk=self.job.pk).update(status=STATUS_CANCELED)
            return fake_export(audio, *args, **kwargs)

        self.exporter.side_effect = cancel_after_first

        self._run()

        self.assertEqual(self.job.status, STATUS_CANCELED)
        self.assertEqual(self.exporter.call_count, 1)
        self.assertEqual(self._scratch_contents(), [])
        self.assertEqual(self.job.scratch_dir, '')

    def test_failed_conversions_are_not_completed(self):
        self.exporter.side_effect = ExportSourceUnavailable('gone')

        self._run()

        self.assertEqual(self.job.status, STATUS_FAILED)
        self.assertTrue(self.job.error_message)
        self.assertEqual(self._scratch_contents(), [])

    def test_execution_order_and_added_track_define_progress(self):
        PlaylistItem.objects.filter(playlist=self.playlist, position=0).update(position=4)
        PlaylistItem.objects.create(playlist=self.playlist, audio=self._track('J3'), position=2)
        seen = []

        def observe(*args, **kwargs):
            self.job.refresh_from_db()
            seen.append((args[0].youtube_id, self.job.tracks_done, self.job.tracks_total))
            return fake_export(*args, **kwargs)

        self.exporter.side_effect = observe
        self._run()
        self.assertEqual(seen, [('J2', 0, 3), ('J3', 1, 3), ('J1', 2, 3)])
        self.assertEqual(self.job.tracks_done, 3)

    def test_removed_and_missing_sources_are_excluded(self):
        PlaylistItem.objects.filter(playlist=self.playlist, position=0).delete()
        lost = self._track('LOST')
        PlaylistItem.objects.create(playlist=self.playlist, audio=lost, position=2)
        (self.media / lost.file_path).unlink()
        self._run()
        self.assertEqual((self.job.status, self.job.tracks_done, self.job.tracks_total), (STATUS_READY, 1, 1))
        self.assertEqual(self.exporter.call_args.args[0].youtube_id, 'J2')

    def test_growth_above_count_limit_stops_before_conversion(self):
        for index in range(2, 51):
            PlaylistItem.objects.create(playlist=self.playlist, audio=self._track(f'NEW{index}', duration=1), position=index)
        self._run()
        self.assertEqual(self.job.status, STATUS_FAILED)
        self.exporter.assert_not_called()

    @override_settings(EXPORT_MAX_BYTES=MEGABYTE)
    def test_lower_byte_limit_stops_before_conversion(self):
        self._run()
        self.assertEqual(self.job.status, STATUS_FAILED)
        self.exporter.assert_not_called()

    def test_worker_reserves_space_for_the_largest_temporary_file(self):
        self.disk_usage.return_value = DiskUsage(0, 0, 10 * MEGABYTE + 5000000)
        self._run()
        self.assertEqual(self.job.status, STATUS_FAILED)
        self.assertIn('space', self.job.error_message)
        self.exporter.assert_not_called()

    def test_partial_conversion_removed_before_next_track(self):
        def partial(*args, **kwargs):
            if args[0].youtube_id == 'J1':
                (Path(args[3]) / kwargs['filename']).write_bytes(b'partial')
                raise subprocess_timeout()
            self.assertEqual(list(Path(args[3]).iterdir()), [])
            return fake_export(*args, **kwargs)

        self.exporter.side_effect = partial
        self._run()
        self.assertEqual(self.job.status, STATUS_READY)
        self.assertEqual(self.job.summary['omitted'][0]['title'], 'Track J1')

    def test_allocation_failure_finishes_claimed_job(self):
        with mock.patch('audio.tasks.new_scratch_dir', side_effect=OSError(errno.ENOSPC, 'full')):
            self._run()
        self.assertEqual(self.job.status, STATUS_FAILED)
        self.assertIn('space', self.job.error_message)
        self.assertEqual(self._scratch_contents(), [])
        self.assertIsNotNone(take_slot(JOB_SLOT, 1, 60))

    def test_full_disk_fails_cleanly(self):
        self.exporter.side_effect = OSError(errno.ENOSPC, 'No space left on device')

        self._run()

        self.assertEqual(self.job.status, STATUS_FAILED)
        self.assertIn('space', self.job.error_message)
        self.assertEqual(self._scratch_contents(), [])
        self.assertIsNotNone(take_slot(JOB_SLOT, 1, 60))

    def test_task_time_limit_fails_cleanly(self):
        from celery.exceptions import SoftTimeLimitExceeded
        self.exporter.side_effect = SoftTimeLimitExceeded()

        self._run()

        self.assertEqual(self.job.status, STATUS_FAILED)
        self.assertIn('long', self.job.error_message)
        self.assertEqual(self._scratch_contents(), [])

    def test_growing_past_the_limit_stops_and_says_what_was_left_out(self):
        # Pass the worker estimate, then exceed the cap with the measured output.
        Audio.objects.filter(owner=self.owner).update(duration=10)
        self.exporter.side_effect = export_with_real_sizes({'J1': MEGABYTE, 'J2': MEGABYTE})
        with override_settings(EXPORT_MAX_BYTES=int(1.5 * MEGABYTE)):
            self._run()

        self.assertEqual(self.job.status, STATUS_READY)
        self.assertEqual(self.job.summary['omitted'][0]['reason'], 'too_large')
        self.assertEqual(len(self.job.summary['omitted']), 1)

    def test_a_partial_result_records_what_was_omitted(self):
        def lose_second(audio, *args, **kwargs):
            if audio.youtube_id == 'J2':
                raise ExportSourceUnavailable('gone')
            return fake_export(audio, *args, **kwargs)

        self.exporter.side_effect = lose_second

        self._run()

        self.assertEqual(self.job.status, STATUS_READY)
        self.assertEqual(self.job.summary['omitted'][0]['title'], 'Track J2')

    def test_a_conversion_timeout_omits_that_track_only(self):
        def time_out_second(audio, *args, **kwargs):
            if audio.youtube_id == 'J2':
                raise subprocess_timeout()
            return fake_export(audio, *args, **kwargs)

        self.exporter.side_effect = time_out_second

        self._run()

        self.assertEqual(self.job.status, STATUS_READY)
        self.assertEqual(self.job.summary['omitted'][0]['reason'], 'TimeoutExpired')

    def test_task_names_are_registered_for_the_worker(self):
        from config.celery import app

        self.assertIn('audio.build_playlist_export', app.tasks)
        self.assertEqual(app.conf.beat_schedule['sweep-export-scratch']['task'], 'audio.sweep_export_scratch')
        self.assertIn('audio.sweep_export_scratch', app.tasks)

    def test_time_limit_outlasts_the_workers_default(self):
        self.assertGreater(build_playlist_export.soft_time_limit, 600)
        self.assertGreater(build_playlist_export.time_limit, build_playlist_export.soft_time_limit)


class RealOutputSizeTests(ExportTestCase):
    """AUD-05: the real output, not its estimate, is held to EXPORT_MAX_BYTES."""

    CAP = 3 * MEGABYTE

    def _short_track(self, youtube_id):
        # One second: estimated at a few kilobytes, whatever the conversion really produces.
        return self._track(youtube_id, duration=1)

    def test_the_track_that_would_cross_the_cap_is_left_out_and_the_archive_stays_under_it(self):
        tracks = [self._short_track(youtube_id) for youtube_id in ('FIT_1', 'FIT_2', 'LAST')]
        self.exporter.side_effect = export_with_real_sizes({'FIT_1': MEGABYTE, 'FIT_2': MEGABYTE, 'LAST': 2 * MEGABYTE})
        work_dir = Path(tempfile.mkdtemp(dir=self.media))

        with override_settings(EXPORT_MAX_BYTES=self.CAP):
            outcome = write_playlist_zip(tracks, OPTIONS, work_dir, 'Mix')

        self.assertLessEqual(outcome.path.stat().st_size, self.CAP)
        self.assertEqual(outcome.exported_count, 2)
        self.assertEqual(outcome.omitted, [{'title': 'Track LAST', 'reason': 'too_large'}])
        with zipfile.ZipFile(outcome.path) as archive:
            summary = json.loads(archive.read('export-summary.json'))
        self.assertEqual(summary['omitted'], outcome.omitted)
        self.assertEqual(list((work_dir / 'tracks').iterdir()), [])

    def test_a_job_whose_tracks_were_underestimated_stays_under_the_cap(self):
        playlist = self._playlist(self._short_track('UNDER_1'), self._short_track('UNDER_2'))
        job = self._job(playlist, tracks_total=2)
        self.exporter.side_effect = export_with_real_sizes({'UNDER_1': 2 * MEGABYTE, 'UNDER_2': 2 * MEGABYTE})

        with override_settings(EXPORT_MAX_BYTES=self.CAP):
            build_playlist_export.apply(args=[str(job.pk)])
        job.refresh_from_db()

        self.assertEqual(job.status, STATUS_READY)
        self.assertLessEqual(job.file_bytes, self.CAP)
        self.assertEqual(job.summary['omitted'], [{'title': 'Track UNDER_2', 'reason': 'too_large'}])

    def test_a_single_export_larger_than_its_estimate_is_refused_and_cleaned_up(self):
        converted = self._short_track('GROWN')
        copied = self._short_track('STALE_SIZE')
        copied.file_path = 'STALE_SIZE.mp3'
        copied.save()
        (self.media / 'STALE_SIZE.mp3').write_bytes(b'source')
        cases = {
            'artwork and tags made the file bigger': (converted, {'format': 'mp3', 'quality': 'high'}),
            'a copy whose stored size is out of date': (copied, {'format': 'mp3', 'quality': 'original'}),
        }
        self.exporter.side_effect = export_with_real_sizes({'GROWN': 2 * MEGABYTE, 'STALE_SIZE': 2 * MEGABYTE})

        for case, (track, options) in cases.items():
            with self.subTest(case), override_settings(EXPORT_MAX_BYTES=MEGABYTE):
                response = self.client.post(f'/api/audio/{track.youtube_id}/export/', options, format='json')

                self.assertEqual(response.status_code, 413)
                self.assertEqual(self._scratch_contents(), [])
                self.assertIsNotNone(take_slot(SYNC_SLOT, 2, 60))
                cache.clear()

    def test_a_single_export_within_the_cap_still_streams(self):
        track = self._short_track('FITS')
        self.exporter.side_effect = export_with_real_sizes({'FITS': MEGABYTE})

        with override_settings(EXPORT_MAX_BYTES=MEGABYTE):
            response = self.client.post(f'/api/audio/{track.youtube_id}/export/', {'format': 'mp3'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(b''.join(response.streaming_content)), MEGABYTE)


class JobApiTests(ExportTestCase):
    def setUp(self):
        super().setUp()
        self.playlist = self._playlist(self._track('A1'))
        self.stranger = Account.objects.create_user('lim_s', 'lim_s@test.local', 'Limitpw_2026!')
        self.stranger_client = APIClient()
        self.stranger_client.force_authenticate(self.stranger)

    def _ready_job(self, **fields):
        job = self._job(self.playlist, tracks_total=1)
        build_playlist_export.apply(args=[str(job.pk)])
        job.refresh_from_db()
        if fields:
            ExportJob.objects.filter(pk=job.pk).update(**fields)
            job.refresh_from_db()
        return job

    def test_progress_is_readable_by_the_owner_only(self):
        job = self._job(self.playlist, tracks_total=3, tracks_done=1)

        response = self.client.get(f'/api/export-jobs/{job.pk}/')

        self.assertEqual((response.data['tracks_done'], response.data['tracks_total']), (1, 3))
        self.assertEqual(self.stranger_client.get(f'/api/export-jobs/{job.pk}/').status_code, 404)

    def test_download_streams_for_the_owner_only(self):
        job = self._ready_job()
        url = f'/api/export-jobs/{job.pk}/download/'

        self.assertEqual(self.stranger_client.get(url).status_code, 404)
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.streaming)
        self.assertGreater(len(b''.join(response.streaming_content)), 0)
        self.assertTrue(Path(job.scratch_dir, job.file_name).exists())

    def test_expired_or_unfinished_cannot_be_downloaded(self):
        job = self._ready_job(expires_at=timezone.now() - timedelta(minutes=1))
        running = self._job(self.playlist, status=STATUS_RUNNING)

        self.assertEqual(self.client.get(f'/api/export-jobs/{job.pk}/download/').status_code, 410)
        self.assertEqual(self.client.get(f'/api/export-jobs/{running.pk}/download/').status_code, 410)

    def test_cancel_marks_a_running_job_and_the_stranger_cannot(self):
        job = self._job(self.playlist, status=STATUS_RUNNING)

        self.assertEqual(self.stranger_client.delete(f'/api/export-jobs/{job.pk}/').status_code, 404)
        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_RUNNING)

        self.assertEqual(self.client.delete(f'/api/export-jobs/{job.pk}/').status_code, 204)
        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_CANCELED)

    def test_discarding_a_ready_result_frees_its_space(self):
        job = self._ready_job()

        with self.captureOnCommitCallbacks(execute=True):
            self.client.delete(f'/api/export-jobs/{job.pk}/')

        self.assertEqual(self._scratch_contents(), [])

    def test_listing_shows_this_accounts_current_exports(self):
        ready = self._ready_job()
        self._job(self.playlist, status=STATUS_FAILED)
        other = self._playlist(self._track('OTHER', owner=self.stranger), owner=self.stranger)
        self._job(other, status=STATUS_RUNNING)

        response = self.client.get('/api/export-jobs/', {'playlist': self.playlist.playlist_id})

        self.assertEqual([row['id'] for row in response.data['data']], [str(ready.pk)])
        everything = self.client.get('/api/export-jobs/')
        self.assertEqual([row['id'] for row in everything.data['data']], [str(ready.pk)])


class ExportReconciliationTests(ExportFixtures, TransactionTestCase):
    """Use real commits and a private scratch tree for the API, worker and sweeper."""

    def setUp(self):
        super().setUp()
        self.job = self._job(self._playlist(self._track()), tracks_total=1)
        self.url = f'/api/export-jobs/{self.job.pk}/'

    def _run(self):
        build_playlist_export.apply(args=[str(self.job.pk)]).get()
        self.job.refresh_from_db()

    def _ready_archive(self):
        self._run()
        self.assertEqual(self.job.status, STATUS_READY)
        archive = Path(self.job.scratch_dir, self.job.file_name)
        self.assertTrue(archive.is_file())
        return archive

    def _assert_cleaned(self, status):
        self.job.refresh_from_db()
        self.assertEqual((self.job.status, self.job.scratch_dir), (status, ''))
        self.assertEqual(self._scratch_contents(), [])

    @skipUnless(connection.vendor == 'postgresql', 'Requires concurrent PostgreSQL transactions')
    def test_cancel_waiting_for_publication_discards_the_finished_zip(self):
        pid = Queue()

        def cancel():
            client = APIClient()
            client.force_authenticate(self.owner)
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pid.put(cursor.fetchone()[0])
                return client.delete(self.url).status_code
            finally:
                connection.close()

        self.job.status = STATUS_RUNNING
        self.job.started_at = timezone.now()
        self.job.save()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                _run_export(self.job)
                self.job.refresh_from_db()
                self.assertEqual(self.job.status, STATUS_READY)
                self.assertTrue(Path(self.job.scratch_dir, self.job.file_name).is_file())
                # DELETE still sees running. Commit only once it is waiting on our write.
                pending = pool.submit(cancel)
                cancel_pid = pid.get(timeout=5)
                deadline = time.monotonic() + 5
                while True:
                    cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [cancel_pid])
                    if cursor.fetchone()[0]:
                        break
                    if pending.done() or time.monotonic() >= deadline:
                        self.fail('Cancellation did not overlap with publication')
                    time.sleep(0.01)
            self.assertEqual(pending.result(timeout=5), 204)
        self._assert_cleaned(STATUS_CANCELED)
        self.assertEqual(self.client.delete(self.url).status_code, 204)

    def test_cancel_before_finish_leaves_the_writer_in_control(self):
        def cancel_while_writing(*args, **kwargs):
            self.assertEqual(self.client.delete(self.url).status_code, 204)
            sweep_export_scratch()
            self.job.refresh_from_db()
            self.assertEqual(self.job.status, STATUS_CANCELED)
            self.assertEqual(self._scratch_contents(), [Path(self.job.scratch_dir)])
            return fake_export(*args, **kwargs)

        self.exporter.side_effect = cancel_while_writing
        self._run()
        self.exporter.assert_called_once()
        self._assert_cleaned(STATUS_CANCELED)

    def test_rolled_back_discard_keeps_the_download(self):
        archive = self._ready_archive()
        with transaction.atomic():
            self.assertEqual(self.client.delete(self.url).status_code, 204)
            transaction.set_rollback(True)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, STATUS_READY)
        self.assertTrue(archive.is_file())
        self.assertEqual(b''.join(self.client.get(self.url + 'download/').streaming_content), archive.read_bytes())

    def test_canceled_worker_that_fails_still_releases_its_directory(self):
        def interrupted(*args, **kwargs):
            self.assertEqual(self.client.delete(self.url).status_code, 204)
            raise OSError(errno.ENOSPC, 'Out of space')

        self.exporter.side_effect = interrupted
        self._run()
        self._assert_cleaned(STATUS_CANCELED)

    def test_failed_discard_is_retried_and_a_second_sweep_is_harmless(self):
        archive = self._ready_archive()
        with mock.patch.object(os, 'unlink', side_effect=PermissionError(errno.EACCES, 'busy')):
            self.assertEqual(self.client.delete(self.url).status_code, 204)
        self.job.refresh_from_db()
        self.assertEqual((self.job.status, self.job.scratch_dir), (STATUS_CANCELED, str(archive.parent)))
        self.assertTrue(archive.exists())
        sweep_export_scratch()
        self._assert_cleaned(STATUS_CANCELED)
        sweep_export_scratch()
        self._assert_cleaned(STATUS_CANCELED)

    def test_killed_canceled_writer_is_reclaimed_only_after_its_lease(self):
        work = new_scratch_dir()
        partial = work / 'partial.zip'
        partial.write_bytes(b'unfinished')
        old = timezone.now() - timedelta(hours=8)
        os.utime(work, (old.timestamp(), old.timestamp()))
        jobs = ExportJob.objects.filter(pk=self.job.pk)
        jobs.update(status=STATUS_RUNNING, scratch_dir=str(work), started_at=timezone.now(), created_at=old)
        self.assertEqual(self.client.delete(self.url).status_code, 204)
        sweep_export_scratch()
        self.assertTrue(partial.exists())
        # Past the worker lease, well before the six-hour orphan cleanup.
        jobs.update(started_at=timezone.now() - timedelta(hours=1))
        sweep_export_scratch()
        self._assert_cleaned(STATUS_CANCELED)

    def test_expiry_preserves_the_path_until_removal_succeeds(self):
        archive = self._ready_archive()
        ExportJob.objects.filter(pk=self.job.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        with mock.patch.object(os, 'unlink', side_effect=OSError(errno.EBUSY, 'busy')):
            sweep_export_scratch()
        self.job.refresh_from_db()
        self.assertEqual((self.job.status, self.job.scratch_dir), (STATUS_EXPIRED, str(archive.parent)))
        sweep_export_scratch()
        self._assert_cleaned(STATUS_EXPIRED)

    def test_missing_ready_file_is_gone_on_every_download(self):
        self._ready_archive().unlink()
        for _ in range(2):
            response = self.client.get(self.url + 'download/')
            self.assertEqual(response.status_code, 410)
            self.assertEqual(response.json(), {'error': 'This export is no longer available.'})
        self._assert_cleaned(STATUS_EXPIRED)
        self.assertEqual(self.client.get('/api/export-jobs/').json()['data'], [])

    def test_archive_lost_before_publication_fails_without_leaving_a_running_job(self):
        def lose_archive(*args, **kwargs):
            outcome = write_playlist_zip(*args, **kwargs)
            outcome.path.unlink()
            return outcome

        with mock.patch('audio.tasks.write_playlist_zip', side_effect=lose_archive):
            self._run()
        self._assert_cleaned(STATUS_FAILED)

    def test_cancel_during_download_open_is_not_overwritten_by_expiry(self):
        self._ready_archive()

        def cancel_then_open(*args, **kwargs):
            self.assertEqual(self.client.delete(self.url).status_code, 204)
            return open(*args, **kwargs)

        with mock.patch('audio.views_export.open', side_effect=cancel_then_open):
            self.assertEqual(self.client.get(self.url + 'download/').status_code, 410)
        self._assert_cleaned(STATUS_CANCELED)


class SweepTests(ExportTestCase):
    def setUp(self):
        super().setUp()
        self.playlist = self._playlist(self._track('SW'))

    def _ready_job(self):
        job = self._job(self.playlist, tracks_total=1)
        build_playlist_export.apply(args=[str(job.pk)])
        job.refresh_from_db()
        return job

    def test_expired_results_free_their_space(self):
        job = self._ready_job()
        ExportJob.objects.filter(pk=job.pk).update(expires_at=timezone.now() - timedelta(seconds=1))

        with self.captureOnCommitCallbacks(execute=True):
            sweep_export_scratch()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_EXPIRED)
        self.assertEqual(self._scratch_contents(), [])

    def test_results_within_their_lifetime_stay(self):
        job = self._ready_job()

        sweep_export_scratch()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_READY)
        self.assertEqual(len(self._scratch_contents()), 1)

    def test_jobs_a_dead_worker_left_are_failed_and_freed(self):
        leftover = new_scratch_dir()
        started_long_ago = timezone.now() - timedelta(hours=3)
        job = self._job(self.playlist, status=STATUS_RUNNING, scratch_dir=str(leftover), started_at=started_long_ago)
        ExportJob.objects.filter(pk=job.pk).update(created_at=started_long_ago)

        with self.captureOnCommitCallbacks(execute=True):
            sweep_export_scratch()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_FAILED)
        self.assertFalse(leftover.exists())

    def test_recent_active_jobs_are_left_alone(self):
        job = self._job(self.playlist, status=STATUS_RUNNING)

        sweep_export_scratch()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_RUNNING)

    def _created_ago(self, job, waited):
        ExportJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - waited)

    def _sweep_watching_resends(self):
        with mock.patch('audio.tasks.build_playlist_export.delay') as resend:
            sweep_export_scratch()
        return resend

    def test_a_job_that_waited_long_but_started_recently_keeps_running(self):
        job = self._job(self.playlist, status=STATUS_RUNNING, started_at=timezone.now() - timedelta(minutes=10))
        self._created_ago(job, timedelta(hours=3))

        sweep_export_scratch()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_RUNNING)

    def test_a_queued_job_behind_a_running_export_keeps_waiting(self):
        job = self._job(self.playlist)
        self._created_ago(job, timedelta(hours=3))
        take_slot(JOB_SLOT, 1, 60)

        resend = self._sweep_watching_resends()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_QUEUED)
        resend.assert_not_called()

    def test_a_queued_job_whose_task_was_lost_is_sent_again(self):
        job = self._job(self.playlist)
        self._created_ago(job, timedelta(hours=3))

        resend = self._sweep_watching_resends()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_QUEUED)
        resend.assert_called_once_with(str(job.pk))

    def test_a_recently_queued_job_is_neither_sent_again_nor_failed(self):
        job = self._job(self.playlist)
        self._created_ago(job, timedelta(minutes=5))

        resend = self._sweep_watching_resends()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_QUEUED)
        resend.assert_not_called()

    def test_a_job_still_not_started_after_a_day_is_given_up(self):
        job = self._job(self.playlist)
        self._created_ago(job, timedelta(hours=25))

        resend = self._sweep_watching_resends()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_FAILED)
        self.assertEqual(job.error_message, 'This export waited too long to start.')
        resend.assert_not_called()

    def test_a_job_sent_again_runs_once_the_slot_is_free(self):
        job = self._job(self.playlist)
        self._created_ago(job, timedelta(hours=3))

        with mock.patch('audio.tasks.build_playlist_export.delay',
                        side_effect=lambda job_id: build_playlist_export.apply(args=[job_id])):
            sweep_export_scratch()

        job.refresh_from_db()
        self.assertEqual(job.status, STATUS_READY)

    def test_only_old_unclaimed_managed_work_is_swept(self):
        old = new_scratch_dir()
        recent = new_scratch_dir()
        claimed = new_scratch_dir()
        self._job(self.playlist, status=STATUS_RUNNING, scratch_dir=str(claimed), started_at=timezone.now())
        foreign = self.scratch / 'unrelated'
        foreign.mkdir()
        sentinel = foreign / 'important'
        sentinel.write_bytes(b'keep')
        legacy = self.scratch / 'tmpoldexport'
        legacy.mkdir()
        long_ago = time.time() - 7 * 60 * 60
        for directory in (old, claimed, foreign, legacy):
            os.utime(directory, (long_ago, long_ago))

        sweep_export_scratch()

        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(claimed.exists())
        self.assertTrue(legacy.is_dir())
        self.assertEqual(sentinel.read_bytes(), b'keep')

    def test_a_legacy_ready_result_drains_but_its_unmarked_folder_is_not_reclaimed(self):
        legacy = self.scratch / 'tmpoldexport'
        legacy.mkdir(parents=True)
        archive = legacy / 'mix.zip'
        archive.write_bytes(b'old zip')
        job = self._job(
            self.playlist, status=STATUS_READY, scratch_dir=str(legacy), file_name=archive.name,
            expires_at=timezone.now() + timedelta(minutes=10),
        )
        url = f'/api/export-jobs/{job.pk}/download/'
        sweep_export_scratch()
        self.assertEqual(b''.join(self.client.get(url).streaming_content), b'old zip')

        ExportJob.objects.filter(pk=job.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        with self.captureOnCommitCallbacks(execute=True):
            sweep_export_scratch()
        self.assertEqual(self.client.get(url).status_code, 410)
        self.assertEqual(archive.read_bytes(), b'old zip')
        archive.unlink()
        legacy.rmdir()
        with self.captureOnCommitCallbacks(execute=True):
            sweep_export_scratch()
        job.refresh_from_db()
        self.assertEqual(job.scratch_dir, '')

    def test_orphans_are_rechecked_for_recent_changes_and_new_claims(self):
        claimed = new_scratch_dir()
        refreshed = new_scratch_dir()
        old = time.time() - 7 * 3600
        for path in (claimed, refreshed):
            os.utime(path, (old, old))

        def claim_after_snapshot(known_dirs):
            candidates = removable_orphan_dirs(known_dirs)
            self.assertCountEqual(candidates, [claimed, refreshed])
            self._job(self.playlist, status=STATUS_RUNNING, scratch_dir=str(claimed), started_at=timezone.now())
            (refreshed / 'new.zip').write_bytes(b'new')
            return candidates

        with mock.patch('audio.tasks.removable_orphan_dirs', side_effect=claim_after_snapshot):
            sweep_export_scratch()
        self.assertTrue(claimed.exists())
        self.assertTrue(refreshed.exists())

    def test_an_expired_row_cannot_discard_another_jobs_workspace(self):
        ready = self._ready_job()
        self._job(self.playlist, status=STATUS_EXPIRED, scratch_dir=ready.scratch_dir)
        with self.captureOnCommitCallbacks(execute=True):
            sweep_export_scratch()
        self.assertTrue(Path(ready.scratch_dir, ready.file_name).is_file())

    def test_sweep_never_touches_source_media(self):
        source = self.media / 'SW.m4a'
        job = self._job(self.playlist, status=STATUS_RUNNING, scratch_dir=str(self.media))
        ExportJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(hours=3))

        sweep_export_scratch()

        self.assertTrue(source.exists())
