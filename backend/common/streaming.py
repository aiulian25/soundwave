"""
HTTP Range request support for media file streaming
Enables seeking in audio/video files by supporting partial content delivery

Security Features:
- Authentication required for all media access (session, header token, or query token)
- Path normalization to prevent directory traversal
- File validation
- Content-Type header enforcement
- Symlink attack prevention
"""

import os
import re
import logging
import secrets
import time
from dataclasses import dataclass
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.cache import cache
from django.http import StreamingHttpResponse, HttpResponse, Http404, HttpResponseForbidden
from django.utils.http import http_date
from pathlib import Path
from rest_framework.exceptions import AuthenticationFailed
from common.expiring_token import ExpiringTokenAuthentication
from common.rate_limiter import get_client_ip

logger = logging.getLogger(__name__)

# APP-05: short-lived, path-bound signed media ticket. Replaces accepting a
# long-lived auth token in the URL (which leaked into proxy/access logs and
# browser history). The ticket is an HMAC-signed, timestamped token (Django
# signing uses SECRET_KEY) bound to a specific user + media path.
MEDIA_TICKET_SALT = 'soundwave.media-ticket.v1'


def media_ticket_ttl():
    """Ticket lifetime in seconds (default 300s / 5 min)."""
    try:
        return int(getattr(settings, 'MEDIA_TICKET_TTL', 300))
    except (TypeError, ValueError):
        return 300


def make_media_ticket(user, path):
    """Create a signed, expiring ticket authorizing `user` to stream `path`."""
    return signing.dumps(
        {'uid': user.pk, 'p': path},
        salt=MEDIA_TICKET_SALT,
        compress=True,
    )


def resolve_media_ticket(path, ticket):
    """Validate a media ticket for `path`.

    Returns (user, None) when valid, or (None, reason) otherwise. Fails closed on
    expiry, tampering, or a path mismatch (so a ticket for one file cannot be
    replayed against another).
    """
    if not ticket:
        return None, 'Authentication required'
    try:
        data = signing.loads(ticket, salt=MEDIA_TICKET_SALT, max_age=media_ticket_ttl())
    except signing.SignatureExpired:
        return None, 'Media link expired'
    except signing.BadSignature:
        return None, 'Invalid media link'

    if not isinstance(data, dict) or data.get('p') != path:
        return None, 'Media link does not match this file'

    try:
        user = get_user_model().objects.get(pk=data.get('uid'), is_active=True)
    except get_user_model().DoesNotExist:
        return None, 'Invalid media link'
    return user, None


def authenticate_media_request(request, path=None):
    """
    Authenticate a media request using multiple methods:
    1. Django session (cookies — primary path for same-origin browser playback)
    2. Authorization header (Token xxx) — for API clients
    3. Query parameter (?t=<signed ticket>) — short-lived, path-bound ticket for
       browser <audio>/<video> elements that cannot send headers and clients that
       cannot use cookies. Replaces the previous ?token=<long-lived token> (APP-05).

    Returns:
        (user, None) if authenticated
        (None, error_message) if not authenticated
    """
    # Method 1: Session authentication (already handled by SessionMiddleware)
    if request.user.is_authenticated:
        return (request.user, None)

    # Method 2: Authorization header
    auth_header = request.META.get('HTTP_AUTHORIZATION', '')
    if auth_header.startswith('Token '):
        token_key = auth_header[6:]
        # The same check as the API, so a token refused there cannot still stream here.
        try:
            user, _ = ExpiringTokenAuthentication().authenticate_credentials(token_key)
        except AuthenticationFailed as error:
            return (None, str(error.detail))
        return (user, None)

    # Method 3: Short-lived signed media ticket (?t=...), bound to this exact path.
    ticket = request.GET.get('t', '')
    if ticket:
        return resolve_media_ticket(path, ticket)

    return (None, "Authentication required")


def user_can_access_media(user, path):
    """Authorize a user for a specific media `path` (APP-05 media-IDOR hardening).

    `/media/` only ever serves files owned via one of the media models. A user may
    stream a path if they own a record pointing to it (downloaded audio, an uploaded
    local file, or a local cover image). Admins may access anything. Shared downloaded
    files still work because each owner has their own Audio row for the same file_path.
    """
    if getattr(user, 'is_admin', False) or getattr(user, 'is_superuser', False):
        return True
    from audio.models import Audio
    from audio.models_local import LocalAudio, LocalAudioPlaylist
    if Audio.objects.filter(file_path=path, owner=user).exists():
        return True
    if LocalAudio.objects.filter(file=path, owner=user).exists():
        return True
    if LocalAudio.objects.filter(cover_art=path, owner=user).exists():
        return True
    if LocalAudioPlaylist.objects.filter(cover_image=path, owner=user).exists():
        return True
    return False


def range_file_iterator(file_obj, offset=0, chunk_size=8192, length=None):
    """
    Iterator for serving file in chunks with range support
    Efficiently streams large files without loading entire file into memory
    
    Args:
        file_obj: Open file object
        offset: Starting byte position
        chunk_size: Size of each chunk to read
        length: Total bytes to read (None = read to end)
    """
    file_obj.seek(offset)
    remaining = length
    while True:
        if remaining is not None:
            chunk_size = min(chunk_size, remaining)
            if chunk_size == 0:
                break
        data = file_obj.read(chunk_size)
        if not data:
            break
        if remaining is not None:
            remaining -= len(data)
        yield data


def stream_file_iterator(file_obj, offset=0, chunk_size=8192, length=None, on_close=None, on_chunk=None):
    """Iterate file chunks, calling on_chunk before each, and always run cleanup when streaming ends."""
    try:
        for chunk in range_file_iterator(file_obj, offset=offset, chunk_size=chunk_size, length=length):
            if on_chunk:
                on_chunk()
            yield chunk
    finally:
        try:
            file_obj.close()
        except Exception:
            pass
        if on_close:
            try:
                on_close()
            except Exception:
                pass


_STREAM_SLOT_KEY = 'media_stream_slot:{scope}:{index}'
_MIN_STREAM_SLOT_TTL_SECONDS = 30
# How many times per slot lifetime a stream that is still sending renews its slot.
_STREAM_SLOT_RENEWALS_PER_LIFETIME = 3
_STREAM_SLOT_TOKEN_BYTES = 8


@dataclass
class _StreamSlot:
    """One open stream's place in its user's or address's limit; only its owner frees it."""
    key: str
    token: str
    ttl: int
    renewed_at: float


def _acquire_media_stream_slot(request, user):
    """Take a slot for this stream: `(slot, None)`, or `(None, reason)` when the limit is reached.

    Each stream has its own expiring key, renewed while it sends, so a long stream keeps counting
    and an old stream can never release a newer one's place.
    """
    if not getattr(settings, 'MEDIA_RATE_LIMIT_ENABLED', True):
        return None, None

    if user and getattr(user, 'is_authenticated', False):
        limit = max(1, int(getattr(settings, 'MEDIA_MAX_CONCURRENT_STREAMS_USER', 20)))
        scope = f"user:{user.pk}"
    else:
        client_ip = get_client_ip(request) or 'unknown'
        limit = max(1, int(getattr(settings, 'MEDIA_MAX_CONCURRENT_STREAMS_IP', 30)))
        scope = f"ip:{client_ip}"

    ttl = max(_MIN_STREAM_SLOT_TTL_SECONDS, int(getattr(settings, 'MEDIA_STREAM_SLOT_TTL', 300)))
    token = secrets.token_hex(_STREAM_SLOT_TOKEN_BYTES)

    try:
        for index in range(limit):
            key = _STREAM_SLOT_KEY.format(scope=scope, index=index)
            if cache.add(key, token, timeout=ttl):
                return _StreamSlot(key, token, ttl, time.monotonic()), None
        return None, f"Too many concurrent media streams (limit: {limit})"
    except Exception as exc:
        # Fail open if cache is unavailable so playback remains usable.
        logger.warning("Media rate-limit backend unavailable; allowing request: %s", exc)
        return None, None


def _renew_media_stream_slot(slot):
    """Keep a sending stream's slot alive; called per chunk, it reaches the cache only a few times per lifetime."""
    if not slot:
        return
    now = time.monotonic()
    if now - slot.renewed_at < slot.ttl / _STREAM_SLOT_RENEWALS_PER_LIFETIME:
        return
    slot.renewed_at = now
    try:
        if cache.get(slot.key) == slot.token:
            cache.touch(slot.key, slot.ttl)
        else:
            # Expired while this stream was stalled: take the place back if it is still free.
            cache.add(slot.key, slot.token, timeout=slot.ttl)
    except Exception:
        pass


def _release_media_stream_slot(slot):
    """Free this stream's slot, and only if it is still this stream's."""
    if not slot:
        return
    try:
        # ponytail: get-then-delete, not atomic; a slot expiring between the two could free a
        # newer stream's place. Use a Redis compare-and-delete script if that window ever matters.
        if cache.get(slot.key) == slot.token:
            cache.delete(slot.key)
    except Exception:
        pass


def serve_media_with_range(request, path, document_root):
    """
    Serve static media files with HTTP Range request support
    This enables seeking in audio/video files
    
    Security considerations:
    1. Authentication: REQUIRES authenticated user
    2. Path Traversal: Prevents access to files outside document_root
    3. File Validation: Only serves existing files within allowed directory
    4. No Directory Listing: Returns 404 for directories
    
    Args:
        request: Django request object (user must be authenticated)
        path: Relative path to file (validated for security)
        document_root: Absolute path to media root directory
        
    Returns:
        StreamingHttpResponse with proper Range headers for seeking support
        
    HTTP Status Codes:
        200: Full content served
        206: Partial content served (range request)
        403: Forbidden (not authenticated)
        416: Range Not Satisfiable
        404: File not found or access denied
    """
    # SECURITY: Require authentication for all media file access.
    # Supports session cookie, Authorization header token, or a short-lived signed
    # ticket bound to this exact `path` (APP-05).
    user, error = authenticate_media_request(request, path=path)
    if not user:
        logger.warning(f"Unauthenticated media access attempt: {path} - {error}")
        return HttpResponseForbidden(error or "Authentication required")

    # Security: Normalize path and prevent directory traversal attacks
    # Remove any path components that try to navigate up the directory tree
    path = Path(path).as_posix()
    if '..' in path or path.startswith('/') or '\\' in path:
        logger.warning(f"Blocked directory traversal attempt: {path}")
        raise Http404("Invalid path")

    # APP-05: enforce per-user ownership of the requested media path so one tenant
    # cannot stream another tenant's files by guessing the path. (404, not 403, to
    # avoid confirming the file exists.)
    if not user_can_access_media(user, path):
        logger.warning("Blocked cross-tenant media access: user=%s path=%s", getattr(user, 'pk', None), path)
        raise Http404("Media file not found")

    # Build full file path
    full_path = Path(document_root) / path
    
    # Security: Verify the resolved path is still within document_root
    # This prevents symlink attacks and ensures files are in allowed directory
    try:
        full_path = full_path.resolve()
        document_root = Path(document_root).resolve()
        full_path.relative_to(document_root)
    except (ValueError, OSError) as e:
        logger.warning(f"Access denied for path: {path} - {e}")
        raise Http404("Access denied")
    
    # Check if file exists and is a file (not directory)
    if not full_path.exists() or not full_path.is_file():
        logger.debug(f"Media file not found: {path}")
        raise Http404(f"Media file not found: {path}")
    
    # Get file size
    file_size = full_path.stat().st_size

    # Limit concurrent media streaming requests per user/IP to reduce abuse.
    stream_slot, stream_limit_error = _acquire_media_stream_slot(request, user)
    if stream_limit_error:
        logger.warning("Blocked media request for %s: %s", path, stream_limit_error)
        response = HttpResponse(stream_limit_error, status=429)
        response['Retry-After'] = '5'
        return response
    
    # Get Range header
    range_header = request.META.get('HTTP_RANGE', '').strip()
    range_match = re.match(r'bytes=(\d+)-(\d*)', range_header)
    
    # Determine content type
    content_type = 'application/octet-stream'
    ext = full_path.suffix.lower()
    content_types = {
        '.mp3': 'audio/mpeg',
        '.mp4': 'video/mp4',
        '.m4a': 'audio/mp4',
        '.webm': 'video/webm',
        '.ogg': 'audio/ogg',
        '.wav': 'audio/wav',
        '.flac': 'audio/flac',
        '.aac': 'audio/aac',
        '.opus': 'audio/opus',
    }
    content_type = content_types.get(ext, content_type)
    
    # Open file
    try:
        file_obj = open(full_path, 'rb')
    except OSError:
        _release_media_stream_slot(stream_slot)
        raise Http404(f"Media file not found: {path}")
    
    # Handle Range request (for seeking)
    if range_match:
        start = int(range_match.group(1))
        end = range_match.group(2)
        end = int(end) if end else file_size - 1
        
        # Validate range
        if start >= file_size or end >= file_size or start > end:
            file_obj.close()
            _release_media_stream_slot(stream_slot)
            response = HttpResponse(status=416)  # Range Not Satisfiable
            response['Content-Range'] = f'bytes */{file_size}'
            return response
        
        # Calculate content length for this range
        length = end - start + 1
        
        # Create streaming response with partial content
        response = StreamingHttpResponse(
            stream_file_iterator(
                file_obj,
                offset=start,
                length=length,
                on_close=lambda: _release_media_stream_slot(stream_slot),
                on_chunk=lambda: _renew_media_stream_slot(stream_slot),
            ),
            status=206,  # Partial Content
            content_type=content_type,
        )
        response['Content-Length'] = str(length)
        response['Content-Range'] = f'bytes {start}-{end}/{file_size}'
        response['Accept-Ranges'] = 'bytes'
        
    else:
        # Serve entire file
        response = StreamingHttpResponse(
            stream_file_iterator(
                file_obj,
                on_close=lambda: _release_media_stream_slot(stream_slot),
                on_chunk=lambda: _renew_media_stream_slot(stream_slot),
            ),
            content_type=content_type,
        )
        response['Content-Length'] = str(file_size)
        response['Accept-Ranges'] = 'bytes'
    
    # Caching headers. Use `private`: this media is per-user (ownership enforced by
    # user_can_access_media above), so it must NEVER be stored by shared/proxy/CDN
    # caches and served to another tenant. `private` still lets the browser's own HTTP
    # cache — and the Service Worker Cache Storage, which is independent of
    # Cache-Control — cache it for seek/offline performance.
    response['Cache-Control'] = 'private, max-age=3600'
    response['Last-Modified'] = http_date(full_path.stat().st_mtime)
    
    # Add Content-Disposition for download fallback
    response['Content-Disposition'] = f'inline; filename="{full_path.name}"'
    
    # iOS Safari specific headers for better audio streaming
    response['X-Content-Type-Options'] = 'nosniff'

    # APP-11: no wildcard CORS here. Same-origin playback (the SPA + Service Worker)
    # needs no CORS headers. Any legitimate cross-origin use is handled centrally by
    # corsheaders, which reflects only CORS_ALLOWED_ORIGINS (never "*" with creds).
    return response
