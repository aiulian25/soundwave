"""The one way this application opens yt-dlp.

yt-dlp rewrites its cookie file in place when it closes, so two downloads sharing the file can
leave it unreadable, and the slower one can put back a session YouTube has already rotated. Each
session therefore works on a private copy, and only the cookies it actually changed go back.

The generic extractor stays out: it fetches any page and follows redirects to wherever they lead,
which the public-address check on the first URL cannot see. Some site extractors accept a URL on
any host too, so every connection a session opens is also held to public addresses, at the
moment it connects: a redirect or a changed DNS answer cannot get past that.

That check sees only connections this process opens. FFmpeg is a separate program, and yt-dlp
by default hands it some streams to fetch by itself, so a session downloads with yt-dlp's own
code, and an FFmpeg started as a downloader anyway is allowed no network protocol at all.
"""

import fcntl
import os
import shutil
import stat
import sys
import tempfile
import threading
from contextlib import contextmanager

import yt_dlp
from yt_dlp.cookies import YoutubeDLCookieJar

from common.url_security import ERROR_MESSAGES, is_public_ip

COOKIES_FILE = os.environ.get('YT_COOKIES_FILE', '/app/cookies.txt')
COOKIES_LOCK_FILE = os.path.join(tempfile.gettempdir(), 'soundwave-cookies.lock')
PRIVATE_COOKIES_PREFIX = 'soundwave-cookies-'
MINIMUM_COOKIE_FILE_BYTES = 100
ALLOWED_EXTRACTORS = ['default', '-generic']
# yt-dlp's built-in downloaders for every protocol that has one, HLS included.
OWN_DOWNLOADERS_ONLY = {'default': 'native'}
# What FFmpeg may open when yt-dlp still starts it to download: local data only, so it stops
# with an error where it would have connected to whatever a manifest names.
FFMPEG_DOWNLOADER_INPUT_ARGUMENTS = {'ffmpeg_i': ['-protocol_whitelist', 'file,crypto,data']}
DOWNLOADER_RULES = {
    'external_downloader': OWN_DOWNLOADERS_ONLY,
    'external_downloader_args': FFMPEG_DOWNLOADER_INPUT_ARGUMENTS,
}
SOCKET_CONNECT_EVENT = 'socket.connect'
# What a refused connection says. It travels inside yt-dlp's own error text, which is how the
# download task recognises it.
INTERNAL_ADDRESS_MESSAGE = ERROR_MESSAGES['internal_address']


class InternalAddressRefused(ConnectionRefusedError):
    """A yt-dlp request tried to connect to an address that is not public."""


_peer_policy = threading.local()


def _refuse_internal_peers(event, arguments):
    """Runs for every audited event in the process, so it leaves at once unless a yt-dlp
    request is being made on this thread."""
    if event != SOCKET_CONNECT_EVENT or not getattr(_peer_policy, 'enforced', False):
        return
    address = arguments[1]
    host = address[0] if isinstance(address, tuple) else address
    # Anything that is not a public IP address is refused: a private one, a host name the
    # socket would resolve by itself, or a local socket path.
    if not is_public_ip(str(host)):
        raise InternalAddressRefused(INTERNAL_ADDRESS_MESSAGE)


# An audit hook sees the address a socket really connects to, whichever of yt-dlp's network
# backends opened it, and it does not depend on yt-dlp's internals, which change with every
# release. Hooks cannot be removed, hence the per-thread switch.
sys.addaudithook(_refuse_internal_peers)


@contextmanager
def _public_peers_only():
    was_enforced = getattr(_peer_policy, 'enforced', False)
    _peer_policy.enforced = True
    try:
        yield
    finally:
        _peer_policy.enforced = was_enforced


def _hold_requests_to_public_peers(client):
    """Every request of this client, redirects included, goes through its `urlopen`, on
    whichever thread makes it. Connections the caller opens between requests are not affected."""
    client_class = type(client)

    def open_url_on_public_peers(request):
        with _public_peers_only():
            return client_class.urlopen(client, request)

    client.urlopen = open_url_on_public_peers


def _shared_cookies_usable():
    try:
        details = os.stat(COOKIES_FILE)
    except OSError:
        return False
    return stat.S_ISREG(details.st_mode) and details.st_size > MINIMUM_COOKIE_FILE_BYTES


@contextmanager
def _cookie_file_lock():
    with open(COOKIES_LOCK_FILE, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _load_cookie_jar(path):
    jar = YoutubeDLCookieJar(path)
    jar.load()
    return jar


def _cookie_values(jar):
    return {(cookie.domain, cookie.path, cookie.name): cookie.value for cookie in jar}


def _publish_changed_cookies(private_path, values_at_start):
    session = _load_cookie_jar(private_path)
    changed = [
        cookie for cookie in session
        if values_at_start.get((cookie.domain, cookie.path, cookie.name)) != cookie.value
    ]
    if not changed:
        return
    with _cookie_file_lock():
        shared = _load_cookie_jar(COOKIES_FILE)
        for cookie in changed:
            shared.set_cookie(cookie)
        # ponytail: in place, not renamed, because cookies.txt is a single-file bind mount that
        # refuses rename; a process killed inside this write can still truncate the file.
        shared.save()


@contextmanager
def _private_cookie_options():
    descriptor, private_path = tempfile.mkstemp(prefix=PRIVATE_COOKIES_PREFIX)
    os.close(descriptor)
    try:
        # Checked under the lock: mid-rewrite the shared file looks too small to hold cookies.
        with _cookie_file_lock():
            has_cookies = _shared_cookies_usable()
            if has_cookies:
                shutil.copyfile(COOKIES_FILE, private_path)
        if not has_cookies:
            yield {}
            return
        values_at_start = _cookie_values(_load_cookie_jar(private_path))
        try:
            yield {'cookiefile': private_path}
        finally:
            _publish_changed_cookies(private_path, values_at_start)
    finally:
        os.unlink(private_path)


@contextmanager
def youtube_session(options):
    """A YoutubeDL client on these options, with the cookie, extractor, downloader and address rules applied."""
    with _private_cookie_options() as cookie_options:
        session_options = {**options, 'allowed_extractors': ALLOWED_EXTRACTORS, **DOWNLOADER_RULES, **cookie_options}
        with yt_dlp.YoutubeDL(session_options) as client:
            _hold_requests_to_public_peers(client)
            yield client
