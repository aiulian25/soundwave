"""YouTube hosts and channel identities shared by the API and queued jobs."""

import re
from unicodedata import category
from urllib.parse import unquote, urlsplit


YOUTUBE_WATCH_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'}
CHANNEL_TABS = {
    'about', 'channels', 'community', 'courses', 'featured', 'live', 'membership',
    'playlists', 'podcasts', 'posts', 'releases', 'search', 'shorts', 'store', 'streams', 'videos',
}


def is_channel_id(value):
    return isinstance(value, str) and re.fullmatch(r'UC[A-Za-z0-9_-]{22}', value) is not None


def _channel_route(value):
    url = urlsplit(value)
    if url.scheme not in ('http', 'https') or url.netloc.lower() not in YOUTUBE_WATCH_HOSTS:
        raise ValueError('Invalid YouTube channel URL')

    parts = url.path.removeprefix('/').removesuffix('/').split('/')
    if parts[0].startswith('@'):
        route, name, tail = '@', parts[0][1:], parts[1:]
    elif parts[0] in ('channel', 'c', 'user') and len(parts) >= 2:
        route, name, *tail = parts
    else:
        raise ValueError('Invalid YouTube channel URL')
    if tail and (len(tail) != 1 or tail[0] not in CHANNEL_TABS):
        raise ValueError('Invalid YouTube channel tab')

    # Split first. Encoded separators and invalid UTF-8 must never select a prefix.
    return route, unquote(name, errors='strict')


def parse_channel_reference(value, *, queued=False):
    """Return a stable ID, a complete handle or a route-qualified legacy name.

    The API accepts a URL or ID. Workers also accept already decoded references.
    """
    if is_channel_id(value):
        return value
    if not isinstance(value, str) or not value.isprintable() or ' ' in value:
        raise ValueError('Invalid YouTube channel URL')

    if queued and '://' not in value:
        if value.startswith(('c/', 'user/')):
            route, name = value.split('/', 1)
        else:
            route, name = '@', value.removeprefix('@')
    else:
        route, name = _channel_route(value)

    if route == 'channel':
        if not is_channel_id(name):
            raise ValueError('Invalid YouTube channel ID')
        return name

    if not any(c.isalnum() for c in name) or not all(
        c.isalnum() or c in '._-' or category(c).startswith('M') for c in name
    ):
        raise ValueError('Invalid YouTube channel name')
    if route == '@':
        # The resolver accepts bare handles. Keep @ when dropping it would select an ID.
        return '@' + name if is_channel_id(name) else name
    return f'{route}/{name}'
