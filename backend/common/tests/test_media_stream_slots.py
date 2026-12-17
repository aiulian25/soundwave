"""AUD-06: the concurrent-stream limit counts streams that are really open, however long they last.

Run: python manage.py test common.tests.test_media_stream_slots --settings=config.settings_test
"""
import shutil
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.http import Http404
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from audio.models import Audio
from common import streaming
from common.streaming import make_media_ticket
from user.models import Account

MEDIA_FILE_NAME = 'long-song.m4a'
STREAM_CHUNK_BYTES = 8192
FILE_CHUNKS = 16
SLOT_LIFETIME_SECONDS = 30
# Less than a third of the lifetime: a stream that keeps sending renews before it can expire.
SENDING_STEP_SECONDS = 8
START_OF_TIME = 1_000_000.0


@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'stream-close'}},
    MEDIA_RATE_LIMIT_ENABLED=True,
    MEDIA_MAX_CONCURRENT_STREAMS_USER=1,
    MEDIA_STREAM_SLOT_TTL=SLOT_LIFETIME_SECONDS,
)
class MediaResponseCloseTests(SimpleTestCase):
    """Drive the response directly so test-client cleanup cannot mask a leaked slot."""

    def setUp(self):
        cache.clear()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / MEDIA_FILE_NAME
        self.file.write_bytes(b'x' * (2 * STREAM_CHUNK_BYTES))
        self.request = RequestFactory().get(f'/media/{MEDIA_FILE_NAME}')
        self.request.user = SimpleNamespace(pk=1, is_authenticated=True, is_admin=True)

    def serve(self, header=''):
        self.request.META['HTTP_RANGE'] = header
        return streaming.serve_media_with_range(self.request, self.file.name, self.file.parent)

    def assert_available(self):
        response = self.serve()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response), self.file.read_bytes())
        response.close()

    def test_unread_close_frees_only_its_own_place(self):
        first = self.serve()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(self.serve().status_code, 429)
        first.close()
        successor = self.serve()
        self.assertEqual(successor.status_code, 200)
        first.close()
        self.assertEqual(self.serve().status_code, 429)
        successor.close()
        self.assert_available()

    def test_full_and_range_responses_clean_up_once_before_or_after_reading(self):
        for header, status in (('', 200), ('bytes=1-', 206)):
            for mode in ('unread', 'one chunk', 'EOF'):
                with self.subTest(header=header, mode=mode), self.file.open('rb') as source:
                    cache.clear()
                    with mock.patch.object(streaming, 'open', return_value=source), mock.patch.object(
                        streaming, '_release_media_stream_slot', wraps=streaming._release_media_stream_slot,
                    ) as release:
                        response = self.serve(header)
                        self.assertEqual(response.status_code, status)
                        if mode == 'one chunk':
                            self.assertEqual(len(next(iter(response))), STREAM_CHUNK_BYTES)
                        elif mode == 'EOF':
                            self.assertEqual(len(b''.join(response)), int(response['Content-Length']))
                            self.assertTrue(source.closed)
                            release.assert_called_once()
                        response.close()
                        response.close()
                        self.assertTrue(source.closed)
                        release.assert_called_once()
                    self.assert_available()

    def test_setup_failures_release_the_slot(self):
        with mock.patch.object(streaming, 'open', side_effect=OSError), self.assertRaises(Http404):
            self.serve()
        self.assert_available()
        self.assertEqual(self.serve('bytes=99999-').status_code, 416)
        self.assert_available()
        with self.file.open('rb') as source, mock.patch.object(streaming, 'open', return_value=source):
            with mock.patch.object(streaming, 'http_date', side_effect=ValueError), self.assertRaises(ValueError):
                self.serve()
            self.assertTrue(source.closed)
        self.assert_available()

    def test_read_error_propagates_after_cleanup(self):
        with self.file.open('rb') as source, mock.patch.object(streaming, 'open', return_value=source):
            response = self.serve('bytes=1-')
            with mock.patch.object(source, 'read', side_effect=OSError('read failed')):
                with self.assertRaisesRegex(OSError, 'read failed'):
                    next(iter(response))
            self.assertTrue(source.closed)
        self.assert_available()
        response.close()

    @override_settings(CACHES={'default': {
        'BACKEND': 'django.core.cache.backends.redis.RedisCache',
        'LOCATION': 'redis://unused.invalid/1',
        'KEY_PREFIX': 'soundwave',
        'VERSION': 7,
    }})
    @mock.patch('django.core.cache.backends.redis.RedisCacheClient.get_client')
    def test_redis_close_sends_the_original_key_and_owner_in_one_command(self, get_client):
        # Exercise Django's real key transformation and serialization up to the Redis client.
        client = get_client.return_value
        client.set.return_value = True
        response = self.serve()
        self.assertEqual(response.status_code, 200)
        key, owner = client.set.call_args.args
        client.reset_mock()
        client.eval.return_value = 0  # The slot expired and another stream took it.
        response.close()
        self.assertEqual(client.method_calls, [mock.call.eval(mock.ANY, 1, key, owner, 0)])


class MediaStreamSlotTests(TestCase):
    def setUp(self):
        # The media route keeps the MEDIA_ROOT it was loaded with, so the file goes there, in a
        # folder of its own that is removed afterwards.
        folder = f'stream-slots-{uuid.uuid4().hex}'
        self.media_path = f'{folder}/{MEDIA_FILE_NAME}'
        (Path(settings.MEDIA_ROOT) / folder).mkdir(parents=True)
        self.addCleanup(shutil.rmtree, Path(settings.MEDIA_ROOT) / folder)
        (Path(settings.MEDIA_ROOT) / self.media_path).write_bytes(b'\0' * STREAM_CHUNK_BYTES * FILE_CHUNKS)
        overrides = override_settings(
            CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'stream-slots'}},
            MEDIA_RATE_LIMIT_ENABLED=True,
            MEDIA_MAX_CONCURRENT_STREAMS_USER=1,
            MEDIA_STREAM_SLOT_TTL=SLOT_LIFETIME_SECONDS,
        )
        overrides.enable()
        self.addCleanup(overrides.disable)
        cache.clear()
        self.now = START_OF_TIME
        for clock in ('time.time', 'time.monotonic'):
            patcher = mock.patch(clock, side_effect=lambda: self.now)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.user = Account.objects.create_user('stream_slots', 'stream_slots@test.local', 'Streampw_2026!')
        Audio.objects.create(
            owner=self.user, youtube_id='SLOT_TRACK', title='Long song', channel_id='UC', channel_name='C',
            duration=600, file_path=self.media_path, file_size=STREAM_CHUNK_BYTES * FILE_CHUNKS,
            published_date=timezone.now(),
        )

    def open_stream(self):
        """A request for the file; when it is allowed, its first chunk has been sent, as for a playing track."""
        response = Client().get(f'/media/{self.media_path}', {'t': make_media_ticket(self.user, self.media_path)})
        if response.status_code == 200:
            response.chunks = iter(response.streaming_content)
            next(response.chunks)
        return response

    def wait(self, seconds):
        self.now += seconds

    def finish(self, response):
        """The stream runs to its end. Ending, rather than closing it here, lets the test client finish
        the request its own way, which leaves the test's database connection open."""
        for _chunk in response.chunks:
            pass

    def test_a_second_stream_over_the_limit_is_refused(self):
        first = self.open_stream()

        self.assertEqual(first.status_code, 200)
        self.assertEqual(self.open_stream().status_code, 429)
        self.finish(first)

    def test_a_finished_stream_frees_its_place(self):
        first = self.open_stream()
        self.finish(first)

        second = self.open_stream()

        self.assertEqual(second.status_code, 200)
        self.finish(second)

    def test_a_stream_still_sending_after_the_slot_lifetime_keeps_its_place(self):
        long_stream = self.open_stream()
        for _ in range(4):
            self.wait(SENDING_STEP_SECONDS)
            next(long_stream.chunks)

        self.assertGreater(self.now - START_OF_TIME, SLOT_LIFETIME_SECONDS)
        self.assertEqual(self.open_stream().status_code, 429)
        self.finish(long_stream)

    def test_an_old_stream_ending_never_frees_a_newer_streams_place(self):
        stalled = self.open_stream()
        self.wait(SLOT_LIFETIME_SECONDS + 1)
        newer = self.open_stream()
        self.assertEqual(newer.status_code, 200)

        self.finish(stalled)

        self.assertEqual(self.open_stream().status_code, 429)
        self.finish(newer)

    def test_resuming_a_stalled_stream_does_not_extend_the_successors_lease(self):
        stalled = self.open_stream()
        self.wait(SLOT_LIFETIME_SECONDS + 1)
        successor = self.open_stream()
        self.wait(SENDING_STEP_SECONDS)
        next(stalled.chunks)
        self.assertEqual(self.open_stream().status_code, 429)
        self.wait(SLOT_LIFETIME_SECONDS - SENDING_STEP_SECONDS + 1)
        fresh = self.open_stream()
        self.assertEqual(fresh.status_code, 200)
        self.finish(stalled)
        self.finish(successor)
        self.assertEqual(self.open_stream().status_code, 429)
        self.finish(fresh)

    def test_resuming_a_stalled_stream_reclaims_a_vacant_slot(self):
        stalled = self.open_stream()
        self.wait(SLOT_LIFETIME_SECONDS + 1)
        next(stalled.chunks)
        self.assertEqual(self.open_stream().status_code, 429)
        self.finish(stalled)
        fresh = self.open_stream()
        self.assertEqual(fresh.status_code, 200)
        self.finish(fresh)
