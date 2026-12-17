"""Online counterpart of the cached media tests in serviceWorkerRange.test.ts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from audio.models import Audio
from user.models import Account


RANGES = json.loads((Path(__file__).parent / 'fixtures/media_ranges.json').read_text(encoding='utf-8'))


class MediaRangeTests(TestCase):
    def setUp(self):
        owner = Account.objects.create_user('listener', 'listener@example.test')
        self.client.force_login(owner)
        root = Path(settings.MEDIA_ROOT).resolve()
        root.mkdir(parents=True, exist_ok=True)
        folder = TemporaryDirectory(dir=root)
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / 'song.m4a'
        path = self.file.relative_to(root).as_posix()
        self.url = f'/media/{path}'
        Audio.objects.create(
            owner=owner, youtube_id='RANGE', title='Song', channel_id='UC', channel_name='Channel',
            duration=1, file_path=path, file_size=10, published_date=timezone.now(),
        )

    def check_range(self, header, status, body, content_range):
        headers = {} if header is None else {'HTTP_RANGE': header}
        response = self.client.get(self.url, **headers)
        actual = b''.join(response.streaming_content) if response.streaming else response.content
        self.assertEqual(response.status_code, status)
        self.assertEqual(actual, body.encode('ascii'))
        self.assertEqual(response.get('Content-Range'), content_range)
        self.assertEqual(response.get('Content-Length'), str(len(actual)))
        self.assertEqual(response.get('Accept-Ranges'), 'bytes')
        if status != 416:
            self.assertTrue(response.streaming)
            self.assertEqual(response['Content-Type'], 'audio/mp4')
            self.assertIn('private', response['Cache-Control'])

    def test_shared_media_ranges(self):
        for group in RANGES:
            self.file.write_bytes(group['source'].encode('ascii'))
            for case in group['cases']:
                with self.subTest(size=len(group['source']), header=case['range']):
                    self.check_range(case['range'], case['status'], case['body'], case['contentRange'])

    def test_offsets_longer_than_the_integer_conversion_limit(self):
        self.file.write_bytes(b'0123456789')
        huge = '9' * 5000
        padding = '0' * 5000
        self.check_range(f'bytes=7-{huge}', 206, '789', 'bytes 7-9/10')
        self.check_range(f'bytes={padding}7-9', 206, '789', 'bytes 7-9/10')
        self.check_range(f'bytes={huge}-', 416, '', 'bytes */10')
        self.check_range(f'bytes=-{huge}', 206, '0123456789', 'bytes 0-9/10')

    def test_range_does_not_reveal_another_owners_file_or_size(self):
        self.file.write_bytes(b'0123456789')
        self.client.force_login(Account.objects.create_user('other', 'other@example.test'))
        for header in ('bytes=7-15', 'bytes=10-'):
            response = self.client.get(self.url, HTTP_RANGE=header)
            self.assertEqual(response.status_code, 404)
            self.assertNotIn('Content-Range', response)

    def test_partial_response_streams_only_the_requested_bytes_across_chunks(self):
        payload = bytes(range(256)) * 100
        self.file.write_bytes(payload)
        response = self.client.get(self.url, HTTP_RANGE='bytes=11-20000')
        self.assertEqual(response.status_code, 206)
        chunks = list(response.streaming_content)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(b''.join(chunks), payload[11:20001])
        self.assertEqual(response['Content-Length'], '19990')
