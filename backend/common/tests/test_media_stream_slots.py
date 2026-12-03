"""AUD-06: the concurrent-stream limit counts streams that are really open, however long they last.

Run: python manage.py test common.tests.test_media_stream_slots --settings=config.settings_test
"""
import shutil
import uuid
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from audio.models import Audio
from common.streaming import make_media_ticket
from user.models import Account

MEDIA_FILE_NAME = 'long-song.m4a'
STREAM_CHUNK_BYTES = 8192
FILE_CHUNKS = 16
SLOT_LIFETIME_SECONDS = 30
# Less than a third of the lifetime: a stream that keeps sending renews before it can expire.
SENDING_STEP_SECONDS = 8
START_OF_TIME = 1_000_000.0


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
