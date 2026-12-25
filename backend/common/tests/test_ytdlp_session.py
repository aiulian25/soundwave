"""The cookie and extractor rules every yt-dlp session gets. Synthetic cookies, loopback only."""
import http.server
import os
import shutil
import socket
import stat
import tempfile
import threading
from unittest import mock, skipUnless

import yt_dlp
from django.test import SimpleTestCase
from yt_dlp.cookies import YoutubeDLCookieJar
from yt_dlp.downloader import get_suitable_downloader
from yt_dlp.downloader.external import FFmpegFD
from yt_dlp.networking.exceptions import RequestError

from common import ytdlp_session
from common.url_security import ERROR_MESSAGES
from common.ytdlp_session import InternalAddressRefused, youtube_session
from task.tasks import COOKIES_REFRESH_MARKER, is_permanently_unavailable, mark_cookie_errors

COOKIE_DOMAIN = '.example.test'
COOKIE_COUNT = 1500
PARALLEL_SESSIONS = 2
ROUNDS_PER_SESSION = 15
QUIET = {'quiet': True, 'no_warnings': True}
SESSION_START_WAIT_SECONDS = 0.3


def _cookie_line(name, value):
    return f'{COOKIE_DOMAIN}\tTRUE\t/\tFALSE\t2000000000\t{name}\t{value}\n'


def _set_cookie(client, name, value):
    template = next(iter(client.cookiejar))
    template.name, template.value = name, value
    client.cookiejar.set_cookie(template)


class CookieFileCase(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, 'cookies.txt')
        self._write_cookies(COOKIE_COUNT)
        for name, value in (
            ('COOKIES_FILE', self.path),
            ('COOKIES_LOCK_FILE', os.path.join(folder.name, 'cookies.lock')),
        ):
            patcher = mock.patch.object(ytdlp_session, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write_cookies(self, count):
        with open(self.path, 'w') as cookie_file:
            cookie_file.write('# Netscape HTTP Cookie File\n')
            cookie_file.writelines(_cookie_line(f'SYNTH{i}', f'start{i}') for i in range(count))

    def _shared_values(self):
        jar = YoutubeDLCookieJar(self.path)
        jar.load()
        return {cookie.name: cookie.value for cookie in jar}


class ParallelSessionTests(CookieFileCase):
    def test_parallel_sessions_leave_the_shared_file_readable_and_complete(self):
        failures = []
        start_together = threading.Barrier(PARALLEL_SESSIONS)

        def rotate(worker):
            start_together.wait()
            try:
                for round_number in range(ROUNDS_PER_SESSION):
                    with youtube_session(QUIET) as client:
                        _set_cookie(client, f'ROTATED{worker}', f'round{round_number}')
            except Exception as error:  # the assertion below reports it on the test's own thread
                failures.append(error)

        threads = [threading.Thread(target=rotate, args=(worker,)) for worker in range(PARALLEL_SESSIONS)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]

        self.assertEqual(failures, [])
        values = self._shared_values()
        self.assertEqual(len(values), COOKIE_COUNT + PARALLEL_SESSIONS)
        for worker in range(PARALLEL_SESSIONS):
            self.assertEqual(values[f'ROTATED{worker}'], f'round{ROUNDS_PER_SESSION - 1}')

    def test_a_session_starting_during_another_sessions_save_waits_and_keeps_its_cookies(self):
        finished = threading.Event()
        cookie_counts = []

        def start_session():
            with youtube_session(QUIET) as client:
                cookie_counts.append(len(client.cookiejar))
            finished.set()

        with ytdlp_session._cookie_file_lock():
            complete_file = open(self.path).read()
            open(self.path, 'w').close()
            session = threading.Thread(target=start_session)
            session.start()
            self.assertFalse(finished.wait(SESSION_START_WAIT_SECONDS))
            with open(self.path, 'w') as cookie_file:
                cookie_file.write(complete_file)
        session.join()

        self.assertEqual(cookie_counts, [COOKIE_COUNT])

    def test_a_slow_session_does_not_put_back_a_cookie_that_rotated_meanwhile(self):
        with youtube_session(QUIET) as slow:
            with youtube_session(QUIET) as fast:
                _set_cookie(fast, 'SYNTH1', 'rotated-by-fast')
            _set_cookie(slow, 'SYNTH2', 'rotated-by-slow')

        values = self._shared_values()
        self.assertEqual(values['SYNTH1'], 'rotated-by-fast')
        self.assertEqual(values['SYNTH2'], 'rotated-by-slow')

    def test_a_session_that_changed_nothing_does_not_rewrite_the_file(self):
        before = os.stat(self.path).st_mtime_ns

        with youtube_session(QUIET):
            pass

        self.assertEqual(os.stat(self.path).st_mtime_ns, before)

    def test_a_failed_session_still_keeps_what_youtube_rotated(self):
        with self.assertRaises(RuntimeError):
            with youtube_session(QUIET) as client:
                _set_cookie(client, 'SYNTH3', 'rotated-before-failure')
                raise RuntimeError('download failed')

        self.assertEqual(self._shared_values()['SYNTH3'], 'rotated-before-failure')


class PrivateCopyTests(CookieFileCase):
    def _session_options(self):
        with mock.patch.object(yt_dlp, 'YoutubeDL', wraps=yt_dlp.YoutubeDL) as client_class:
            with youtube_session(QUIET):
                private_path = client_class.call_args.args[0].get('cookiefile')
                private_exists = private_path and os.path.exists(private_path)
                mode = private_path and stat.S_IMODE(os.stat(private_path).st_mode)
        return private_path, private_exists, mode

    def test_the_copy_is_private_and_removed_afterwards(self):
        private_path, private_exists, mode = self._session_options()

        self.assertNotEqual(private_path, self.path)
        self.assertTrue(private_exists)
        self.assertEqual(mode, 0o600)
        self.assertFalse(os.path.exists(private_path))

    def test_no_usable_shared_file_means_no_cookies(self):
        for label, prepare in (
            ('placeholder', lambda: self._write_cookies(0)),
            ('missing', lambda: os.unlink(self.path)),
            ('docker made a directory', lambda: os.mkdir(self.path)),
        ):
            with self.subTest(label):
                prepare()
                self.assertIsNone(self._session_options()[0])

    def test_a_malformed_file_reports_the_cookie_refresh_hint(self):
        with open(self.path, 'w') as cookie_file:
            cookie_file.write('not a cookie file\n' * 20)

        with self.assertRaises(Exception) as caught:
            with youtube_session(QUIET):
                pass

        self.assertTrue(mark_cookie_errors(str(caught.exception)).startswith(COOKIES_REFRESH_MARKER))


class ExtractorConfinementTests(SimpleTestCase):
    """A public URL may redirect anywhere, so the generic extractor must never fetch it."""

    def setUp(self):
        self.requests = requests = []

        class Recorder(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(302)
                self.send_header('Location', '/redirected')
                self.send_header('Content-Length', '0')
                self.end_headers()

            def log_message(self, *arguments):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Recorder)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f'http://127.0.0.1:{server.server_port}/start'

    def test_an_arbitrary_url_is_refused_before_any_request_and_not_retried(self):
        with self.assertRaises(yt_dlp.utils.DownloadError) as caught:
            with youtube_session({**QUIET, 'noplaylist': True}) as client:
                client.extract_info(self.url, download=False)

        self.assertEqual(self.requests, [])
        self.assertTrue(is_permanently_unavailable(str(caught.exception)))

    def test_youtube_links_still_have_their_extractor(self):
        with youtube_session(QUIET) as client:
            suitable = [
                extractor.IE_NAME for extractor in client._ies.values()
                if extractor.suitable('https://www.youtube.com/watch?v=aaaaaaaaaaa')
            ]

        self.assertIn('youtube', suitable)


FIRST_HOST = '127.0.0.1'
INTERNAL_HOST = '127.0.0.2'
# Never connected to: the hook is called directly with it.
A_PUBLIC_ADDRESS = '8.8.8.8'
A_DOCUMENTATION_ONLY_ADDRESS = '203.0.113.7'
A_PRIVATE_ADDRESS = '10.0.0.5'
# A made-up identifier in the shape one of yt-dlp's any-host extractors accepts.
ANY_HOST_EXTRACTOR_PATH = f"/mediasite/Play/{'a' * 32}1d"


class PublicPeerTests(SimpleTestCase):
    """SUS-01: a session connects only to public addresses, on the first request and after a redirect.

    Two loopback servers stand in for a site and for an internal service. Nothing leaves the machine.
    """

    def setUp(self):
        self.internal = self.serve(INTERNAL_HOST, redirect_to=None)
        internal_url = f'http://{INTERNAL_HOST}:{self.internal.server_port}/internal-only'
        self.first = self.serve(FIRST_HOST, redirect_to=internal_url)
        self.first_url = f'http://{FIRST_HOST}:{self.first.server_port}'

    def serve(self, host, redirect_to):
        requests = []

        class Recorder(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(302 if redirect_to else 200)
                if redirect_to:
                    self.send_header('Location', redirect_to)
                self.send_header('Content-Length', '0')
                self.end_headers()

            def log_message(self, *arguments):
                pass

        server = http.server.ThreadingHTTPServer((host, 0), Recorder)
        server.requests = requests
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def treating_the_first_server_as_public(self):
        return mock.patch('common.ytdlp_session.is_public_ip', side_effect=lambda address: address == FIRST_HOST)

    def connect_plainly(self, server):
        socket.create_connection((server.server_address[0], server.server_port), timeout=2).close()

    def test_a_request_to_a_private_address_never_connects(self):
        with youtube_session(QUIET) as client:
            with self.assertRaises(RequestError) as refused:
                client.urlopen(f'{self.first_url}/start')

        self.assertIn(ERROR_MESSAGES['internal_address'], str(refused.exception))
        self.assertEqual(self.first.requests, [])

    def test_a_redirect_to_a_private_address_is_not_followed(self):
        with self.treating_the_first_server_as_public(), youtube_session(QUIET) as client:
            with self.assertRaises(RequestError):
                client.urlopen(f'{self.first_url}/start')

        self.assertEqual(self.first.requests, ['/start'])
        self.assertEqual(self.internal.requests, [])

    def test_an_extractor_that_accepts_any_host_cannot_be_redirected_inside(self):
        with self.treating_the_first_server_as_public(), youtube_session(QUIET) as client:
            with self.assertRaises(yt_dlp.utils.DownloadError):
                client.extract_info(f'{self.first_url}{ANY_HOST_EXTRACTOR_PATH}', download=False)

        self.assertEqual(self.first.requests, [ANY_HOST_EXTRACTOR_PATH])
        self.assertEqual(self.internal.requests, [])

    def test_the_callers_own_connections_are_left_alone(self):
        with youtube_session(QUIET) as client:
            self.connect_plainly(self.internal)
            with self.assertRaises(RequestError):
                client.urlopen(f'{self.first_url}/start')
            self.connect_plainly(self.internal)

        self.connect_plainly(self.internal)

    def test_only_connections_made_during_a_request_on_this_thread_are_judged(self):
        def connecting_to(address):
            return 'socket.connect', (None, (address, 443))

        not_public = (
            A_PRIVATE_ADDRESS, '169.254.169.254', '::1', A_DOCUMENTATION_ONLY_ADDRESS, 'internal.example.test',
        )
        elsewhere = []

        def judge_on_another_thread():
            ytdlp_session._refuse_internal_peers(*connecting_to(A_PRIVATE_ADDRESS))
            elsewhere.append('allowed')

        ytdlp_session._refuse_internal_peers(*connecting_to(A_PRIVATE_ADDRESS))
        with ytdlp_session._public_peers_only():
            ytdlp_session._refuse_internal_peers(*connecting_to(A_PUBLIC_ADDRESS))
            ytdlp_session._refuse_internal_peers('open', ('/etc/hostname', 'r', 0))
            for refused_address in not_public:
                with self.subTest(refused_address), self.assertRaises(InternalAddressRefused):
                    ytdlp_session._refuse_internal_peers(*connecting_to(refused_address))
            other_thread = threading.Thread(target=judge_on_another_thread)
            other_thread.start()
            other_thread.join()

        self.assertEqual(elsewhere, ['allowed'])


HLS_MANIFEST = b'#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nsegment.ts\n#EXT-X-ENDLIST\n'


class _RecordingHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requested_paths.append(self.path)
        self.send_response(200)
        self.send_header('Content-Type', 'application/vnd.apple.mpegurl')
        self.send_header('Content-Length', str(len(HLS_MANIFEST)))
        self.end_headers()
        self.wfile.write(HLS_MANIFEST)

    def log_message(self, *args):
        pass


@skipUnless(shutil.which('ffmpeg'), 'needs FFmpeg, which yt-dlp would start')
class FfmpegDownloaderTests(SimpleTestCase):
    """A stream on an internal address is never fetched, whichever program would do the fetching.

    The loopback server stands in for an internal host: a request reaching it is the failure.
    """

    def setUp(self):
        self.internal_host = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _RecordingHandler)
        self.internal_host.requested_paths = []
        threading.Thread(target=self.internal_host.serve_forever, daemon=True).start()
        self.addCleanup(self.internal_host.server_close)
        self.addCleanup(self.internal_host.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output_path = os.path.join(folder.name, 'stream.mp4')

    def stream(self, protocol):
        port = self.internal_host.server_address[1]
        return {
            'id': 'stream', 'title': 'stream', 'ext': 'mp4', 'protocol': protocol,
            'url': f'http://127.0.0.1:{port}/manifest.m3u8', 'http_headers': {},
        }

    def attempt_download(self, stream, downloader_class=None):
        with youtube_session(QUIET) as client:
            chosen = downloader_class or get_suitable_downloader(stream, client.params)
            try:
                chosen(client, client.params).download(self.output_path, stream)
            except (yt_dlp.utils.YoutubeDLError, OSError):
                pass
        return self.internal_host.requested_paths

    def test_an_hls_stream_ffmpeg_would_fetch_by_default_is_not_fetched(self):
        self.assertEqual(self.attempt_download(self.stream('m3u8')), [])

    def test_a_natively_downloaded_hls_stream_is_not_fetched(self):
        self.assertEqual(self.attempt_download(self.stream('m3u8_native')), [])

    def test_ffmpeg_started_as_the_downloader_anyway_connects_to_nothing(self):
        self.assertEqual(self.attempt_download(self.stream('m3u8'), FFmpegFD), [])

    def test_an_hls_stream_on_an_allowed_address_still_downloads(self):
        with mock.patch('common.ytdlp_session.is_public_ip', return_value=True):
            requested = self.attempt_download(self.stream('m3u8'))

        self.assertEqual(requested, ['/manifest.m3u8', '/segment.ts'])
        self.assertEqual(open(self.output_path, 'rb').read(), HLS_MANIFEST)
