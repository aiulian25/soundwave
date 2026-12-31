"""Shared local media availability and response metadata."""
from pathlib import Path

from django.conf import settings


def available_media_path(path, root=None):
    if not path or '..' in path or path.startswith('/') or '\\' in path:
        return None
    try:
        root = Path(settings.MEDIA_ROOT if root is None else root).resolve()
        target = (root / path).resolve()
        if target.is_relative_to(root) and target.is_file():
            return target
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def media_content_type(path, *, attachment=False):
    extension = path.suffix.lower()
    if extension in ('.mp4', '.webm'):
        return ('audio/' if attachment else 'video/') + extension[1:]
    return {
        '.mp3': 'audio/mpeg',
        '.m4a': 'audio/mp4',
        '.ogg': 'audio/ogg',
        '.wav': 'audio/wav',
        '.flac': 'audio/flac',
        '.aac': 'audio/aac',
        '.opus': 'audio/opus',
    }.get(extension, 'audio/mpeg' if attachment else 'application/octet-stream')
