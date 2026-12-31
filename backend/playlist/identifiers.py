"""Ordinary playlist keys must survive both URL routing and backup restore."""
import re


def routable_playlist_id(value):
    return (
        isinstance(value, str)
        and value not in {'smart', 'containing'}
        and re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value) is not None
    )
