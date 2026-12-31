"""Celery tasks for background processing"""

from celery import shared_task
from kombu.exceptions import OperationalError as BrokerError
from redis.exceptions import RedisError
import yt_dlp
from audio.models import Audio
from audio.radio_features import RADIO_FEEDBACK_RETENTION_DAYS
from channel.models import Channel
from playlist.identifiers import routable_playlist_id
from audio.artwork_archive import archive_track_artwork
from common.subscription_requests import (
    ALREADY_PRESENT, CREATED, LIMIT_REACHED, record_outcome, recording_failure,
)
from common.ytdlp_session import COOKIES_FILE, INTERNAL_ADDRESS_MESSAGE, youtube_session
from audio.storage_service import (
    DOWNLOAD_TOO_LARGE_MARKER,
    KEEP_SOURCE_CODEC,
    IngestionRefused,
    INVALID_OUTPUT_MARKER,
    absolute_media_path,
    download_budget,
    finished_download_path,
    finish_download_workspace,
    media_file_present,
    new_download_workspace,
    owner_download_template,
    refuse_if_over_quota,
    refuse_if_settling_exceeds_quota,
    refuse_unsuitable_source,
    remove_after_commit,
    reserve_download,
    validated_file_size,
)
from download.broker_room import download_message_room
from download.claims import (
    claim_download,
    expired_claims,
    fail_claim,
    keep_claim_alive,
    lock_queue_room,
    locked_claim,
)
from download.cookie_health import COOKIES_FILE_ACCESS_MARKER, COOKIES_REFRESH_MARKER
from download.models import DownloadQueue
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import islice
from django.utils import timezone
from django.conf import settings
from django.db import transaction
from django.db.models import Case, Exists, F, Q, Value, When, Window
from django.db.models.functions import RowNumber
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from importlib.util import find_spec
from pathlib import Path
from uuid import uuid4
import os
import logging

logger = logging.getLogger(__name__)

# Auto-disable invalid channel subscriptions after repeated deterministic failures.
# This does NOT remove local audio files.
INVALID_CHANNEL_FAILURE_THRESHOLD = int(os.environ.get('INVALID_CHANNEL_FAILURE_THRESHOLD', '3'))

# Cache of each YouTube playlist's ordered video-id list. Written by
# download_playlist_task during a sync and read by link_audio_to_playlists so a
# freshly-downloaded track is attached to its playlist(s) WITHOUT re-fetching every
# playlist from YouTube per track. The old behaviour made N downloads x P playlists
# yt-dlp extract_info calls, which triggered rate-limiting. Each committed listing gets
# its own key so an old callback cannot overwrite another scan or a new subscription.
PLAYLIST_YTIDS_CACHE_PREFIX = 'playlist_ytids:'
PLAYLIST_YTIDS_CACHE_TTL = 24 * 60 * 60  # 24h; refreshed on every sync (beat runs ~15m)


def _playlist_video_ids_key(playlist):
    return f'{PLAYLIST_YTIDS_CACHE_PREFIX}{playlist.pk}:{playlist.listing_token}'


def _cache_playlist_video_ids(playlist, ordered_ids):
    """Best-effort cache of a playlist's ordered video-id list for post-download linkage."""
    try:
        cache.set(
            _playlist_video_ids_key(playlist),
            list(ordered_ids),
            PLAYLIST_YTIDS_CACHE_TTL,
        )
    except Exception as exc:  # cache is best-effort — never break a sync over it
        logger.debug('Could not cache playlist video ids for %s: %s', playlist.pk, exc)


# --- Download audio-quality resolution (F1) --------------------------------------
# Maps a user/channel quality tier to the yt-dlp FFmpegExtractAudio postprocessor. The two
# settings use different vocabularies — UserConfig.audio_quality = original/low/medium/high/
# best; Channel.download_quality = auto/original/low/medium/high/ultra — so both, plus a
# 'flac' alias, are normalized here. Unknown/'auto' falls through to 'original'.
#
# YouTube audio is already lossy, so every preset but 'original' re-encodes it: that costs
# CPU and disk and cannot add quality. yt-dlp's codec 'best' keeps the source stream as it
# is and only moves it into its own container (Opus -> .opus, AAC -> .m4a).
_QUALITY_PRESETS = {
    'original': {'preferredcodec': KEEP_SOURCE_CODEC},
    'flac':     {'preferredcodec': 'flac'},
    'best':     {'preferredcodec': 'flac'},
    'ultra':    {'preferredcodec': 'flac'},
    'high':     {'preferredcodec': 'm4a', 'preferredquality': '320'},
    'medium':   {'preferredcodec': 'm4a', 'preferredquality': '192'},
    'low':      {'preferredcodec': 'opus', 'preferredquality': '96'},
}
_DEFAULT_QUALITY = 'original'


def _postprocessor_for_quality(quality):
    """FFmpegExtractAudio options (WITHOUT the 'key') for a quality tier.

    e.g. 'original' -> {'preferredcodec': 'best'}; 'high' -> {'preferredcodec':'m4a','preferredquality':'320'}.
    """
    return dict(_QUALITY_PRESETS.get((quality or '').strip().lower(), _QUALITY_PRESETS[_DEFAULT_QUALITY]))


# yt-dlp gives these to FFmpeg as output options of the audio conversion. -fs stops FFmpeg
# writing once the file reaches the size, so a conversion cannot outgrow its reservation.
_CONVERSION_OUTPUT_OPTIONS = 'extractaudio+ffmpeg_o'
_FFMPEG_SIZE_LIMIT = '-fs'


def _conversion_size_limit(output_bytes):
    return {_CONVERSION_OUTPUT_OPTIONS: [_FFMPEG_SIZE_LIMIT, str(output_bytes)]}


def _stored_format(file_path):
    """Audio.audio_format: what the finished file is, which 'original' only settles on download"""
    return Path(file_path).suffix.lstrip('.').lower()


def _resolve_download_quality(queue_item):
    """Effective quality tier for this download.

    Precedence: the originating channel's `download_quality` (when the item came from a
    channel subscription and that channel isn't 'auto') > the owner's
    `UserConfig.audio_quality` > the default (original, no conversion).
    """
    if queue_item.source_channel_id:
        channel = Channel.objects.filter(
            owner_id=queue_item.owner_id, channel_id=queue_item.source_channel_id,
        ).first()
        if channel and channel.download_quality and channel.download_quality.strip().lower() != 'auto':
            return channel.download_quality
    # Owner's Settings preference (UserConfig is a OneToOne with related_name 'config').
    try:
        cfg_quality = queue_item.owner.config.audio_quality
    except ObjectDoesNotExist:
        cfg_quality = None
    return cfg_quality or _DEFAULT_QUALITY


def measure_loudness_lufs(file_path):
    """Measure integrated loudness (EBU R128 / LUFS) of an audio file via ffmpeg (F9).

    Uses ffmpeg's `loudnorm` analysis pass (JSON output on stderr). Best-effort: returns
    a float LUFS value, or None on any failure/silence. No shell, fixed argv (no injection).
    """
    import subprocess
    import json as _json
    import re as _re

    if not file_path or not os.path.isfile(file_path):
        return None
    try:
        result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-nostats', '-i', file_path,
             '-af', 'loudnorm=print_format=json', '-f', 'null', '-'],
            capture_output=True, text=True, timeout=1800,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning('Loudness measurement failed to run for %s: %s', file_path, exc)
        return None

    # loudnorm prints a flat JSON object (input_i, input_tp, ...) to stderr.
    match = _re.search(r'\{[^{}]*"input_i"[^{}]*\}', result.stderr or '', _re.DOTALL)
    if not match:
        return None
    try:
        value = float(_json.loads(match.group(0)).get('input_i'))
    except (TypeError, ValueError):
        return None
    # Reject NaN / -inf (silent tracks) so we don't store a nonsense value.
    if value != value or value in (float('-inf'), float('inf')):
        return None
    return round(value, 2)


@shared_task(name='audio.measure_loudness')
def measure_loudness_task(audio_id):
    """Measure and store a track's integrated loudness after download (F9)."""
    try:
        audio = Audio.objects.get(id=audio_id)
    except Audio.DoesNotExist:
        return f"Audio {audio_id} no longer exists"
    if not audio.file_path:
        return f"Audio {audio_id} has no file"
    lufs = measure_loudness_lufs(str(absolute_media_path(audio.file_path)))
    if lufs is None:
        return f"Loudness not measured for {audio_id}"
    audio.loudness_lufs = lufs
    audio.save(update_fields=['loudness_lufs'])
    return f"Measured loudness for {audio_id}: {lufs} LUFS"


@shared_task(name='audio.extract_features')
def extract_features_task(audio_id):
    """Compute per-track audio features (tempo/key/energy + 7-dim vector) with librosa (F16).

    Fire-and-forget after download; never blocks it. librosa/numpy are imported lazily so this
    module and the test suite load even when the DSP stack is not installed in the image.
    """
    try:
        audio = Audio.objects.get(id=audio_id)
    except Audio.DoesNotExist:
        return f"Audio {audio_id} no longer exists"
    if not audio.file_path:
        return f"Audio {audio_id} has no file"

    from audio.radio_features import build_feature_vector, energy_from_rms, KEY_NAMES

    try:
        import numpy as np
        import librosa
    except ImportError as exc:
        logger.warning("librosa unavailable, skipping features for %s: %s", audio_id, exc)
        return f"librosa unavailable for {audio_id}"

    source_path = str(Path(settings.MEDIA_ROOT) / audio.file_path)
    try:
        samples, sample_rate = librosa.load(source_path, sr=22050, mono=True, duration=120)
    except Exception as exc:  # noqa: BLE001
        logger.warning("librosa load failed for %s: %s", audio_id, exc)
        return f"librosa load failed for {audio_id}"
    if samples.size == 0:
        return f"Empty audio for {audio_id}"

    rms = float(np.mean(librosa.feature.rms(y=samples)))
    energy = energy_from_rms(rms)
    tempo, _beats = librosa.beat.beat_track(y=samples, sr=sample_rate)
    bpm = float(np.atleast_1d(tempo)[0])
    centroid = float(np.mean(librosa.feature.spectral_centroid(y=samples, sr=sample_rate)))
    zcr = float(np.mean(librosa.feature.zero_crossing_rate(samples)))
    rolloff = float(np.mean(librosa.feature.spectral_rolloff(y=samples, sr=sample_rate)))
    chroma = librosa.feature.chroma_stft(y=samples, sr=sample_rate)
    key_index = int(np.argmax(np.mean(chroma, axis=1)))

    audio.bpm = round(bpm, 2)
    audio.music_key = KEY_NAMES[key_index] if 0 <= key_index < len(KEY_NAMES) else ''
    audio.energy = round(energy, 4)
    audio.feature_vector = [round(v, 5) for v in build_feature_vector(energy, bpm, centroid, zcr, rolloff, key_index)]
    audio.save(update_fields=['bpm', 'music_key', 'energy', 'feature_vector'])
    return f"Extracted features for {audio_id}: key={audio.music_key} bpm={audio.bpm} energy={audio.energy}"


@shared_task
def backfill_missing_features_task(limit=200):
    """Enqueue sonic feature extraction for downloaded tracks that have no feature_vector (F16).

    Extraction otherwise only fires post-download, so a library predating F16 never gets
    vectors and Sonic/Auto-DJ stay on the metadata fallback.

    Skips entirely when the DSP stack is absent: extract_features_task returns early on
    ImportError WITHOUT writing a vector, so those tracks stay in this queryset and every
    run would re-enqueue the same ones forever. find_spec avoids paying librosa's (slow)
    import cost just to test availability.
    """
    if find_spec('librosa') is None:
        logger.warning("librosa unavailable; skipping sonic feature backfill")
        return "librosa unavailable; skipped feature backfill"

    # Count scheduled attempts, including work that crashes before reporting a result.
    eligible = Audio.objects.exclude(file_path='').exclude(file_path__isnull=True).filter(
        feature_vector=[], feature_backfill_attempts__lt=3,
    )
    batch = list(eligible.order_by('feature_backfill_attempts', '-downloaded_date', '-pk')
                 .values_list('pk', 'feature_backfill_attempts')[:limit])
    sent = 0
    for pk, attempts in batch:
        # Concurrent sweeps must not both claim the same attempt.
        row = eligible.filter(pk=pk, feature_backfill_attempts=attempts)
        if not row.update(feature_backfill_attempts=attempts + 1):
            continue
        try:
            extract_features_task.delay(pk)
        except Exception:
            Audio.objects.filter(pk=pk, feature_backfill_attempts=attempts + 1).update(
                feature_backfill_attempts=attempts,
            )
            raise
        sent += 1
    return f"Enqueued {sent} feature extractions"


@shared_task
def prune_radio_feedback_task(days=RADIO_FEEDBACK_RETENTION_DAYS):
    """Delete RadioTrackFeedback rows past the retention window (F16).

    The table gains a row per skip/like and is aggregated on every Auto-DJ next-track via
    high_skip_youtube_ids, so unbounded growth shows up as next-track latency. Nothing
    references this model, so the delete takes Django's fast single-statement path.
    Channel preferences live on RadioSession and are unaffected.
    """
    from audio.models_radio import RadioTrackFeedback

    cutoff = timezone.now() - timedelta(days=days)
    deleted, _ = RadioTrackFeedback.objects.filter(created_at__lt=cutoff).delete()
    return f"Pruned {deleted} radio feedback rows"


# Error patterns that indicate a video is permanently unavailable
# Don't retry these - they won't magically become available
PERMANENT_ERROR_PATTERNS = [
    'video unavailable',
    'private video',
    'copyright',
    'blocked in your country',
    'video has been removed',
    'account associated with this video has been terminated',
    'age-restricted',
    'not available',
    'no longer available',
    'unsupported url',
    'no suitable extractor',
]

# yt-dlp words these with phrases from the list above, but they pass: a rate limit lifts, and
# "format is not available" follows YouTube's bot checks as often as a truly missing format.
TEMPORARY_ERROR_PATTERNS = [
    'requested format is not available',
    'rate-limited',
    'try again later',
]

# Without this yt-dlp ends a playlist early with only a warning when YouTube keeps sending
# incomplete pages, and a short list is indistinguishable from tracks having been removed.
RAISE_ON_INCOMPLETE_LISTING = {'youtube': {'raise_incomplete_data': ['true']}}

POSITION_UPDATE_BATCH_SIZE = 500

INCOMPLETE_SCAN_MESSAGE = (
    'YouTube returned an incomplete list; keeping the last complete playlist until a full scan succeeds'
)

# Failed downloads are re-queued automatically (retry_failed_downloads, playlist syncs) at
# most this many times; a manual retry or a forced playlist sync starts a fresh budget.
MAX_AUTO_RETRIES = 3


UNKNOWN_TITLE = 'Unknown'
# After the soft limit, the time a download has to fail cleanly before it is killed.
DOWNLOAD_TASK_CLEANUP_SECONDS = 60


def title_of(item, fallback=UNKNOWN_TITLE):
    """The title yt-dlp reported, or the fallback; YouTube can report the key with no value."""
    return item.get('title') or fallback


# Titles that yt-dlp returns in extract_flat mode for deleted/private videos
DELETED_VIDEO_TITLES = [
    '[deleted video]',
    '[private video]',
]

# Failures a freshly exported cookies.txt fixes. YouTube's own reason text ("Sign in to
# confirm you're not a bot" / "... your age") also covers cookies it has rotated out;
# 'netscape format' is how yt-dlp and http.cookiejar reject a malformed file. The generic
# "--cookies for the authentication" suffix is deliberately absent: yt-dlp appends it to
# private-video errors too, which new cookies cannot fix.
COOKIES_REFRESH_PATTERNS = [
    'sign in to confirm',
    'netscape format',
]

# Cookies YouTube rotates during a session are written back to cookies.txt; a read-only
# mount or a file the container user cannot open then fails the download.
COOKIES_FILE_ACCESS_PATTERNS = [
    'read-only file system',
    'permission denied',
]


def is_deleted_or_private_entry(entry):
    """Check if a playlist entry is a deleted or private video.
    
    In extract_flat mode, yt-dlp returns these with special titles
    like '[Deleted video]' or '[Private video]'.
    """
    title = (entry.get('title') or '').strip().lower()
    return title in DELETED_VIDEO_TITLES or entry.get('availability') == 'private'


@dataclass(frozen=True)
class RemoteSnapshot:
    """What one flat extraction says about a playlist or channel."""
    entries: list
    is_complete: bool

    @property
    def ordered_ids(self):
        return [entry['id'] for entry in self.entries]

    @property
    def deleted_or_private_ids(self):
        return {entry['id'] for entry in self.entries if is_deleted_or_private_entry(entry)}


def read_remote_snapshot(info):
    """Keep one entry per video, at its first occurrence, and judge whether the list is whole.

    A missing entry or fewer entries than YouTube declares means tracks may simply not have
    been read. More than declared is fine: the declared count leaves out hidden videos.
    """
    raw_entries = info['entries']
    identified = [entry for entry in raw_entries if entry and entry.get('id')]
    first_occurrences = {}
    for entry in identified:
        first_occurrences.setdefault(entry['id'], entry)
    has_unreadable_entries = len(identified) < len(raw_entries)
    is_shorter_than_declared = len(identified) < (info.get('playlist_count') or 0)
    return RemoteSnapshot(
        entries=list(first_occurrences.values()),
        is_complete=not has_unreadable_entries and not is_shorter_than_declared,
    )


def _retire_obsolete_pending_downloads(playlist, positions):
    """A superseded batch must not restart via resume_pending_downloads."""
    from playlist.models import Playlist

    if not playlist.playlist_id:
        return
    obsolete = DownloadQueue.objects.filter(
        owner_id=playlist.owner_id, source_playlist_id=playlist.playlist_id,
        auto_start=True, status='pending',
    ).exclude(youtube_id='').exclude(youtube_id__in=positions)
    remaining = set(obsolete.values_list('youtube_id', flat=True))
    if not remaining:
        return

    # The queue is unique per owner and URL. Keep shared work under a surviving
    # source, rechecking its complete listing under the same lock used by deletion.
    others = Playlist.objects.filter(owner_id=playlist.owner_id, playlist_type='youtube').exclude(pk=playlist.pk)
    for pk, ids in others.values_list('pk', 'remote_video_ids').iterator():
        if remaining.isdisjoint(ids):
            continue
        other = others.select_for_update().filter(pk=pk).first()
        if other is None:
            continue
        shared = remaining.intersection(other.remote_video_ids)
        obsolete.filter(youtube_id__in=shared).update(source_playlist_id=other.playlist_id)
        remaining.difference_update(shared)
        if not remaining:
            return
    obsolete.filter(youtube_id__in=remaining).delete()


def apply_complete_snapshot(playlist, snapshot):
    """Make memberships match a verified scan, all or nothing. Returns how many were detached.

    Only the membership goes: the Audio row and its file stay in the owner's library.
    """
    from playlist.models import PlaylistItem

    positions = {video_id: position for position, video_id in enumerate(snapshot.ordered_ids)}
    deleted_or_private_ids = snapshot.deleted_or_private_ids
    with transaction.atomic():
        memberships = playlist.owned_items().select_related('audio')
        current = [item for item in memberships if item.audio.youtube_id in positions]
        moved = [item for item in current if item.position != positions[item.audio.youtube_id]]
        for item in moved:
            item.position = positions[item.audio.youtube_id]
        PlaylistItem.objects.bulk_update(moved, ['position'], batch_size=POSITION_UPDATE_BATCH_SIZE)
        detached = playlist.detach_for_snapshot(positions)
        _retire_obsolete_pending_downloads(playlist, positions)
        playlist.remote_video_ids = snapshot.ordered_ids
        playlist.item_count = len(positions)
        # Use the same on-disk checks for both sides of obtainable progress.
        playlist.refresh_local_counts()
        held = playlist.owned_items().filter(
            file_available=True, audio__youtube_id__in=deleted_or_private_ids,
        ).order_by().values('audio__youtube_id').distinct().count()
        playlist.remote_unavailable_count = len(deleted_or_private_ids) - held
        playlist.save(update_fields=['remote_video_ids', 'item_count', 'remote_unavailable_count'])
    return detached


def is_permanently_unavailable(error_message):
    """Check if an error message indicates a permanently unavailable video."""
    if not error_message:
        return False
    error_lower = error_message.lower()
    if any(pattern in error_lower for pattern in TEMPORARY_ERROR_PATTERNS):
        return False
    return any(pattern in error_lower for pattern in PERMANENT_ERROR_PATTERNS)


def is_invalid_channel_subscription_error(error_message):
    """Return True when YouTube reports an invalid channel subscription reference.

    These errors are usually deterministic and require fixing channel ID/handle.
    """
    if not error_message:
        return False

    error_lower = error_message.lower()
    has_tab_error = 'youtube:tab' in error_lower
    has_400 = 'http error 400' in error_lower or 'bad request' in error_lower
    missing_channel = 'channel does not exist' in error_lower or 'unable to find' in error_lower
    return (has_tab_error and has_400) or missing_channel


def mark_cookie_errors(error_message):
    """Prefix a marker onto errors whose fix is the cookies.txt file."""
    message = error_message or ''
    message_lower = message.lower()
    cookies_file_inaccessible = COOKIES_FILE.lower() in message_lower and any(
        pattern in message_lower for pattern in COOKIES_FILE_ACCESS_PATTERNS
    )
    if cookies_file_inaccessible:
        return f'{COOKIES_FILE_ACCESS_MARKER} {message}'
    cookies_need_refresh = any(pattern in message_lower for pattern in COOKIES_REFRESH_PATTERNS)
    if cookies_need_refresh:
        return f'{COOKIES_REFRESH_MARKER} {message}'
    return message


def _lock_channel_subscription(channel):
    """Only the latest attempt on this subscription can publish its window or failure."""
    return Channel.objects.select_for_update().filter(
        pk=channel.pk, owner_id=channel.owner_id, channel_id=channel.channel_id,
        refresh_token=channel.refresh_token,
    ).first()


@transaction.atomic
def register_channel_sync_failure(channel, error_message):
    """Record channel sync failure and optionally auto-disable invalid subscriptions."""
    channel = _lock_channel_subscription(channel)
    if channel is None:
        return
    safe_error = mark_cookie_errors(error_message)[:1000]
    channel.refresh_token = None
    channel.sync_status = 'failed'
    channel.error_message = safe_error
    channel.last_failed_sync = timezone.now()
    channel.consecutive_sync_failures += 1

    invalid = is_invalid_channel_subscription_error(safe_error)
    channel.consecutive_invalid_failures = channel.consecutive_invalid_failures + 1 if invalid else 0
    if invalid and channel.consecutive_invalid_failures >= INVALID_CHANNEL_FAILURE_THRESHOLD and channel.subscribed:
        channel.subscribed = False
        channel.auto_download = False
        channel.active = False
        channel.auto_disabled = True
        channel.auto_disabled_reason = (
            'Auto-disabled after repeated invalid channel errors '
            f'({channel.consecutive_invalid_failures} consecutive invalid reports). '
            'Update to a valid channel ID/handle before re-enabling.'
        )
        logger.warning(
            '[ChannelSync] Auto-disabled invalid channel subscription "%s" '
            '(owner: %s, channel_id: %s, failures: %s)',
            channel.channel_name,
            channel.owner.username,
            channel.channel_id,
            channel.consecutive_invalid_failures,
        )

    channel.save(
        update_fields=[
            'refresh_token',
            'sync_status',
            'error_message',
            'last_failed_sync',
            'consecutive_sync_failures',
            'consecutive_invalid_failures',
            'subscribed',
            'auto_download',
            'active',
            'auto_disabled',
            'auto_disabled_reason',
        ]
    )


def permanent_failure_query():
    """Database form of is_permanently_unavailable."""
    error_query = Q()
    for pattern in PERMANENT_ERROR_PATTERNS:
        error_query |= Q(error_message__icontains=pattern)
    for pattern in TEMPORARY_ERROR_PATTERNS:
        error_query &= ~Q(error_message__icontains=pattern)
    return error_query


def get_permanently_unavailable_ids(owner):
    """Get set of youtube_ids that are permanently unavailable for an owner."""
    return set(DownloadQueue.objects.filter(
        owner=owner,
        status='failed',
    ).filter(permanent_failure_query()).values_list('youtube_id', flat=True))


def _download_metadata(info):
    """Normalize optional provider fields before transferring audio."""
    try:
        published = datetime.strptime(info.get('upload_date'), '%Y%m%d')
    except (TypeError, ValueError):
        published = datetime(2023, 1, 1)  # Same fallback as a missing date in older downloads.
    chapters = info.get('chapters')
    fields = {
        'title': title_of(info),
        'description': info.get('description') or '',
        'channel_id': info.get('channel_id') or '',
        'channel_name': info.get('channel') or 'Unknown',
        'thumbnail_url': info.get('thumbnail') or '',
        'published_date': timezone.make_aware(published, timezone.get_default_timezone()),
        'chapters': [
            {'title': c.get('title') or '', 'start': c.get('start_time'), 'end': c.get('end_time')}
            for c in chapters if isinstance(c, dict)
        ] if isinstance(chapters, list) else [],
    }
    for key in ('duration', 'view_count', 'like_count'):
        value = info.get(key) or 0
        maximum = 2**31 if key == 'duration' else 2**63
        fields[key] = int(value) if isinstance(value, (int, float)) and 0 <= value < maximum else 0
    for key in ('title', 'channel_id', 'channel_name', 'thumbnail_url', 'description'):
        limit = Audio._meta.get_field(key).max_length
        if not isinstance(fields[key], str) or '\x00' in fields[key] or (limit and len(fields[key]) > limit):
            raise IngestionRefused(f'{INVALID_OUTPUT_MARKER} Invalid track metadata for {key}.')
    return fields


def _publish_download(queue_id, claim_token, info, file_path, out_ext, file_size, *, metadata=None):
    """Create or repair the Audio row and finish the queue row, all or nothing.

    Returns False without publishing when this worker's claim is gone: the row was cleared,
    cancelled, or its lease expired and someone else took over.
    """
    with transaction.atomic():
        queue_item = locked_claim(queue_id, claim_token)
        if queue_item is None:
            return False

        existing_audio = Audio.objects.select_for_update().filter(
            owner_id=queue_item.owner_id, youtube_id=info['id'],
        ).first()
        replaced_bytes = existing_audio.file_size if existing_audio else 0
        refuse_if_settling_exceeds_quota(queue_item.owner, queue_item, replaced_bytes, file_size)

        # Account backups omit these provider fields. Use the same representation
        # for a restored placeholder as for a newly discovered track.
        if metadata is None:
            metadata = _download_metadata(info)
        audio, created = Audio.objects.get_or_create(
            owner=queue_item.owner,
            youtube_id=info['id'],
            defaults={
                **metadata,
                'file_path': file_path,
                'file_size': file_size,
                'audio_format': out_ext,
            }
        )

        first_file = created or not audio.file_path
        if not created:
            audio.feature_backfill_attempts = 0
            fields = ['file_path', 'file_size', 'audio_format', 'feature_backfill_attempts']
            if first_file:
                for field in ('description', 'chapters', 'view_count', 'like_count'):
                    value = metadata[field]
                    if value and not getattr(audio, field):
                        setattr(audio, field, value)
                        fields.append(field)
            if audio.file_path and audio.file_path != file_path:
                remove_after_commit(audio.file_path)
            audio.file_path = file_path
            audio.file_size = file_size
            audio.audio_format = out_ext
            audio.save(update_fields=fields)

        queue_item.status = 'completed'
        queue_item.completed_date = timezone.now()
        queue_item.youtube_id = info['id']
        queue_item.title = title_of(info, '')
        queue_item.claim_token = None
        queue_item.lease_expires_at = None
        queue_item.reserved_bytes = 0
        queue_item.save()

        # Wait for the outer commit. A failed callback must not suppress the others.
        transaction.on_commit(lambda: archive_track_artwork(audio), robust=True)
        transaction.on_commit(lambda: link_audio_to_playlists.delay(audio.pk, audio.owner_id), robust=True)
        if first_file and audio.loudness_lufs is None:
            transaction.on_commit(lambda: measure_loudness_task.delay(audio.pk), robust=True)
        if first_file and not audio.feature_vector:
            transaction.on_commit(lambda: extract_features_task.delay(audio.pk), robust=True)

    return True


@shared_task(
    soft_time_limit=settings.DOWNLOAD_TASK_SOFT_LIMIT_SECONDS,
    time_limit=settings.DOWNLOAD_TASK_SOFT_LIMIT_SECONDS + DOWNLOAD_TASK_CLEANUP_SECONDS,
)
def download_audio_task(queue_id):
    """Download audio from YouTube - AUDIO ONLY, no video"""
    claim_token = claim_download(queue_id)
    if claim_token is None:
        # Duplicate delivery, or the row was finished, cleared or is being worked on.
        logger.info("download_audio_task: queue item %s is not claimable", queue_id)
        return

    queue_item = DownloadQueue.objects.filter(pk=queue_id).first()
    if queue_item is None:
        return

    workspace = published_path = None
    try:
        # SSRF guard (APP-02), defence-in-depth: re-validate immediately before the
        # fetch so auto-started/retried items, and anything queued before this check
        # existed, cannot make yt-dlp reach an internal/non-routable address.
        from common.url_security import check_public_http_url, message_for
        ok, code = check_public_http_url(queue_item.url)
        if not ok:
            # Stable '[blocked_url]' marker lets the SPA render a localized message.
            fail_claim(queue_id, claim_token, f'[blocked_url] {message_for(code)}')
            logger.warning("Blocked SSRF download attempt for queue %s: %s", queue_id, queue_item.url)
            return

        # Honor the owner's (and originating channel's) audio-quality setting (F1).
        conversion = _postprocessor_for_quality(_resolve_download_quality(queue_item))

        refuse_if_over_quota(queue_item.owner)

        with keep_claim_alive(queue_id, claim_token) as claim_lost:
            def watch_progress(progress):
                if claim_lost.is_set():
                    raise yt_dlp.utils.DownloadCancelled('Download was cancelled')
                # The budget is set from the metadata, before any byte is transferred.
                if (progress.get('downloaded_bytes') or 0) > budget.source_bytes:
                    raise IngestionRefused(f'{DOWNLOAD_TOO_LARGE_MARKER} The download is larger than allowed.')

            workspace = new_download_workspace(queue_item.owner_id, queue_id)
            # yt-dlp options for AUDIO ONLY (no video)
            ydl_opts = {
                'format': 'bestaudio/best',  # Best available source; postprocessor sets the codec
                'postprocessors': [{'key': 'FFmpegExtractAudio', **conversion}],
                'outtmpl': owner_download_template(queue_item.owner_id, workspace),
                'quiet': True,
                'no_warnings': True,
                'extract_audio': True,  # Ensure audio extraction
                'noplaylist': True,
                'progress_hooks': [watch_progress],
            }

            with youtube_session(ydl_opts) as ydl:
                # Metadata first, so nothing is transferred for a source that would be refused.
                source = ydl.extract_info(queue_item.url, download=False)
                refuse_unsuitable_source(source)
                metadata = _download_metadata(source)
                budget = download_budget(source, conversion.get('preferredcodec'), conversion.get('preferredquality'))
                if not reserve_download(queue_id, queue_item.owner_id, budget.reserved_bytes, claim_token=claim_token):
                    logger.info("download_audio_task: claim on %s was lost before transfer", queue_id)
                    return
                # Read when FFmpeg runs, so a limit known only after the metadata still applies.
                ydl.params['postprocessor_args'] = _conversion_size_limit(budget.output_bytes)
                info = ydl.process_ie_result(source, download=True)

        file_path = finished_download_path(info, workspace)
        file_size = validated_file_size(file_path, budget.output_bytes)

        # Do not retire the workspace marker until the guarded pointer swap commits.
        with transaction.atomic(durable=True):
            if not _publish_download(
                queue_id, claim_token, info, file_path, _stored_format(file_path), file_size, metadata=metadata,
            ):
                logger.info("download_audio_task: claim on %s was lost; not publishing", queue_id)
                return
        published_path = file_path

        return f"Downloaded: {info.get('title', 'Unknown')}"

    except IngestionRefused as refusal:
        fail_claim(queue_id, claim_token, str(refusal))
        logger.info("download_audio_task: refused queue item %s: %s", queue_id, refusal)

    except Exception as e:
        # A request this download made was refused at connect time (common.ytdlp_session): the
        # same outcome as the check above, for an address reached by redirect or changed DNS.
        if INTERNAL_ADDRESS_MESSAGE in str(e):
            fail_claim(queue_id, claim_token, f'[blocked_url] {INTERNAL_ADDRESS_MESSAGE}')
            logger.warning("Blocked a connection to an internal address while downloading queue %s", queue_id)
            return
        if fail_claim(queue_id, claim_token, mark_cookie_errors(str(e))):
            raise
        logger.info("download_audio_task: claim on %s was lost during: %s", queue_id, e)
    finally:
        if workspace is not None:
            finish_download_workspace(workspace, published_path)


@shared_task
def download_channel_task(channel_id):
    """Smart sync: Download only NEW audio from channel (not already downloaded)"""
    channel = None
    try:
        with transaction.atomic():
            channel = Channel.objects.select_for_update().filter(pk=channel_id).first()
            if channel is None:
                return f"Channel {channel_id} no longer exists"
            channel.refresh_token = uuid4()
            channel.sync_status = 'syncing'
            channel.error_message = ''
            channel.save(update_fields=['refresh_token', 'sync_status', 'error_message'])
        
        url = f"https://www.youtube.com/channel/{channel.channel_id}/videos"
        
        # Extract flat to get list quickly. sync_depth caps how far back we scan
        # (0 = entire channel history, so playlistend is omitted).
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'extract_flat': True,
            'socket_timeout': 30,
            'extractor_args': RAISE_ON_INCOMPLETE_LISTING,
        }
        if channel.sync_depth and channel.sync_depth > 0:
            ydl_opts['playlistend'] = channel.sync_depth
        sync_depth_label = channel.sync_depth if channel.sync_depth else 'all'
        logger.info(
            '[ChannelSync] Fetching up to %s videos for "%s" (ID: %s)',
            sync_depth_label, channel.channel_name, channel.channel_id,
        )
        try:
            with youtube_session(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                # Apply the depth to provider slots before deduplicating. A lazy
                # listing must finish inside the session, outside the row lock.
                listing = info.get('entries') if info else None
                entries = list(islice(listing, channel.sync_depth or None)) if listing is not None else []
        except Exception as yt_error:
            register_channel_sync_failure(channel, str(yt_error))
            logger.warning('[ChannelSync] YouTube fetch failed for "%s": %s', channel.channel_name, yt_error)
            return 'Failed to fetch channel videos'

        if not entries:
            register_channel_sync_failure(
                channel,
                'Failed to fetch channel videos (YouTube may be rate-limiting or cookies may be needed)'
            )
            logger.warning('[ChannelSync] Empty response for channel "%s" (ID: %s)',
                          channel.channel_name, channel.channel_id)
            return 'Failed to fetch channel videos'

        # playlist_count can describe all 100 videos even when we asked for 25.
        declared = info.get('playlist_count') or 0
        if channel.sync_depth:
            declared = min(declared, channel.sync_depth)
        snapshot = read_remote_snapshot({'entries': entries, 'playlist_count': declared})
        return _apply_channel_listing(channel, snapshot)
    except Exception as e:
        if channel is not None:
            register_channel_sync_failure(channel, str(e))
        raise


def _channel_file_counts(channel, window_ids):
    """Check each channel file once, including older files kept outside the listing."""
    tracks = Audio.objects.filter(owner_id=channel.owner_id, channel_id=channel.channel_id).exclude(file_path='')
    downloaded = available = 0
    for video_id, path in tracks.order_by().values_list('youtube_id', 'file_path').iterator():
        if media_file_present(path):
            downloaded += 1
            if video_id in window_ids:
                available += 1
    return downloaded, available


def _waiting_for_room_note(count):
    return f', {count} waiting for room in the download queue' if count else ''


def _apply_channel_listing(subscription, snapshot):
    with transaction.atomic():
        queue_room = lock_queue_room(subscription.owner)
        channel = _lock_channel_subscription(subscription)
        if channel is None:
            return f"Channel {subscription.pk} no longer exists or sync was superseded"

        # Get list of already downloaded video IDs
        existing_ids = set(Audio.objects.filter(
            owner=channel.owner
        ).values_list('youtube_id', flat=True))
            
        # Get list of permanently unavailable videos (copyright, private, etc.)
        unavailable_ids = get_permanently_unavailable_ids(channel.owner)
            
        queued_urls = set(DownloadQueue.objects.filter(owner=channel.owner).order_by().values_list('url', flat=True))

        # Queue only NEW videos
        new_queue_ids = []
        waiting_for_room = 0
        skipped = 0
        skipped_unavailable = 0
            
        for entry in snapshot.entries:
            video_id = entry['id']
                
            # SMART SYNC: Skip if already downloaded
            if video_id in existing_ids:
                skipped += 1
                continue
                
            # Skip permanently unavailable videos (copyright blocked, private, etc.)
            if video_id in unavailable_ids or is_deleted_or_private_entry(entry):
                skipped_unavailable += 1
                continue
                
            url = f"https://www.youtube.com/watch?v={video_id}"
            if url in queued_urls:
                continue

            # The next sync reads the listing again, so what does not fit now is not lost.
            if len(new_queue_ids) >= queue_room:
                waiting_for_room += 1
                continue

            # This is NEW content
            queue_item, created = DownloadQueue.objects.get_or_create(
                owner=channel.owner,
                url=url,
                defaults={
                    'youtube_id': video_id,
                    'title': title_of(entry),
                    # The label is for display. Never take over an existing URL.
                    'source_channel_id': channel.channel_id,
                    'channel_name': channel.channel_name,
                    'status': 'pending',
                    'auto_start': True
                }
            )
            
            if created:
                new_queue_ids.append(queue_item.pk)

        new_videos = len(new_queue_ids)
        for queue_id in new_queue_ids[:download_message_room()]:
            transaction.on_commit(lambda pk=queue_id: download_audio_task.delay(pk))
            
        # Private entries with IDs still occupy a slot. Only an archived
        # file makes one of those slots playable.
        window_ids = {entry['id'] for entry in snapshot.entries}
        channel.downloaded_count, available = _channel_file_counts(channel, window_ids)
        channel.refresh_token = None
        channel.error_message = ''
        channel.consecutive_sync_failures = 0
        channel.consecutive_invalid_failures = 0
        changed_fields = [
            'refresh_token', 'sync_status', 'downloaded_count', 'error_message',
            'consecutive_sync_failures', 'consecutive_invalid_failures',
        ]
        if snapshot.is_complete and channel.sync_depth == subscription.sync_depth:
            channel.sync_status = 'success'
            channel.window_depth = subscription.sync_depth
            channel.window_total = len(window_ids)
            channel.window_available = available
            changed_fields.extend(['window_depth', 'window_total', 'window_available', 'last_refreshed'])
        else:
            channel.sync_status = 'stale'
        # Only the depth used for this fetch determines whether it was capped.
        if not subscription.sync_depth and snapshot.is_complete:
            channel.video_count = len(snapshot.entries)
            changed_fields.append('video_count')
        channel.save(update_fields=changed_fields)

        room_note = _waiting_for_room_note(waiting_for_room)
        if channel.sync_status == 'stale':
            msg = f"Channel '{channel.channel_name}' sync window unverified, {new_videos} new audio(s) queued"
            return msg + room_note

        if new_videos == 0 and not waiting_for_room:
            msg = f"Channel '{channel.channel_name}' up to date ({skipped} already downloaded"
            if skipped_unavailable > 0:
                msg += f", {skipped_unavailable} unavailable skipped"
            msg += ")"
            return msg
            
        msg = f"Channel '{channel.channel_name}': {new_videos} new audio(s) queued, {skipped} already downloaded"
        if skipped_unavailable > 0:
            msg += f", {skipped_unavailable} unavailable skipped"
        return msg + room_note


def notify_initial_sync(task, subscription):
    """The subscription is saved. Beat also picks up active subscriptions."""
    try:
        return task.delay(subscription.pk)
    except (BrokerError, RedisError, OSError) as error:
        logger.warning("Initial sync deferred for %s %s (%s). Periodic sync will retry.",
                       subscription._meta.label, subscription.pk, type(error).__name__)
        return None


@shared_task(bind=True, name="subscribe_to_playlist")
def subscribe_to_playlist(self, user_id, playlist_url, request_id=None):
    """
    TubeArchivist pattern: Subscribe to playlist and trigger audio download
    Called from API → Creates subscription → Downloads audio (not video)
    """
    with recording_failure(user_id, request_id):
        state, message = _subscribe_to_playlist(user_id, playlist_url)
    record_outcome(user_id, request_id, state)
    return message


def _subscribe_to_playlist(user_id, playlist_url):
    """What happened to the request, and the sentence the task reports."""
    from django.contrib.auth import get_user_model
    from playlist.models import Playlist
    from common.src.youtube_metadata import get_playlist_metadata
    import re
    
    User = get_user_model()
    user = User.objects.get(id=user_id)
    
    # Extract playlist ID from URL
    patterns = [
        r'[?&]list=([a-zA-Z0-9_-]+)',
        r'playlist\?list=([a-zA-Z0-9_-]+)',
    ]
    
    playlist_id = None
    for pattern in patterns:
        match = re.search(pattern, playlist_url)
        if match:
            playlist_id = match.group(1)
            break
    
    if not playlist_id and len(playlist_url) >= 13 and playlist_url.startswith(('PL', 'UU', 'LL', 'RD')):
        playlist_id = playlist_url
    
    if not routable_playlist_id(playlist_id):
        raise ValueError("Invalid playlist URL")
    
    # Check if already subscribed
    if Playlist.objects.filter(owner=user, playlist_id=playlist_id).exists():
        return ALREADY_PRESENT, f"Already subscribed to playlist {playlist_id}"
    
    # Fetch metadata
    metadata = get_playlist_metadata(playlist_id)
    if not metadata:
        raise ValueError("Failed to fetch playlist metadata")
    
    # Create subscription. The lock makes the limit and duplicate checks hold against
    # concurrent requests, which the view's early check cannot do.
    with transaction.atomic():
        account = User.objects.select_for_update().get(id=user_id)
        if Playlist.objects.filter(owner=account, playlist_id=playlist_id).exists():
            return ALREADY_PRESENT, f"Already subscribed to playlist {playlist_id}"
        if not account.can_add_playlist:
            logger.warning('Playlist limit reached for user %s', user_id)
            return LIMIT_REACHED, f"Playlist limit reached ({account.max_playlists})"
        playlist = Playlist.objects.create(
            owner=account,
            playlist_id=playlist_id,
            title=metadata['title'],
            description=metadata['description'],
            channel_name=metadata['channel_name'],
            channel_id=metadata['channel_id'],
            thumbnail_url=metadata['thumbnail_url'],
            item_count=metadata['item_count'],
            playlist_type='youtube',
            subscribed=True,
            auto_download=True,
            sync_status='pending',
        )
    
    message = f"Subscribed to playlist: {metadata['title']}"
    if notify_initial_sync(download_playlist_task, playlist) is None:
        message += " (initial sync deferred)"
    return CREATED, message


@shared_task(bind=True, name="subscribe_to_channel")
def subscribe_to_channel(self, user_id, channel_url, request_id=None):
    """
    TubeArchivist pattern: Subscribe to channel and trigger audio download
    Called from API → Creates subscription → Downloads audio (not video)
    """
    with recording_failure(user_id, request_id):
        state, message = _subscribe_to_channel(user_id, channel_url)
    record_outcome(user_id, request_id, state)
    return message


def _subscribe_to_channel(user_id, channel_url):
    """What happened to the request, and the sentence the task reports."""
    from django.contrib.auth import get_user_model
    from channel.models import Channel
    from common.src.youtube_metadata import get_channel_metadata
    from common.youtube_urls import parse_channel_reference
    
    User = get_user_model()
    user = User.objects.get(id=user_id)
    
    # Jobs queued before the API started sending parsed references still carry URLs.
    reference = parse_channel_reference(channel_url, queued=True)
    metadata = get_channel_metadata(reference)
    if not metadata:
        raise ValueError("Failed to fetch channel metadata")
    
    actual_channel_id = metadata['channel_id']
    
    # Create subscription. The lock makes the limit and duplicate checks hold against
    # concurrent requests, which the view's early check cannot do.
    with transaction.atomic():
        account = User.objects.select_for_update().get(id=user_id)
        if Channel.objects.filter(owner=account, channel_id=actual_channel_id).exists():
            return ALREADY_PRESENT, f"Already subscribed to channel {actual_channel_id}"
        if not account.can_add_channel:
            logger.warning('Channel limit reached for user %s', user_id)
            return LIMIT_REACHED, f"Channel limit reached ({account.max_channels})"
        channel = Channel.objects.create(
            owner=account,
            channel_id=actual_channel_id,
            channel_name=metadata['channel_name'],
            channel_description=metadata['channel_description'],
            channel_thumbnail=metadata['channel_thumbnail'],
            subscriber_count=metadata['subscriber_count'],
            video_count=metadata['video_count'],
            subscribed=True,
            auto_download=True,
            sync_status='pending',
        )
    
    message = f"Subscribed to channel: {metadata['channel_name']}"
    if notify_initial_sync(download_channel_task, channel) is None:
        message += " (initial sync deferred)"
    return CREATED, message


@shared_task(name="update_subscriptions")
def update_subscriptions_task():
    """
    Periodic task: Check ALL subscriptions for NEW audio and queue downloads.
    
    Runs every 15 minutes via Celery Beat (configured in config/celery.py).
    This is the main entry point for automatic YouTube playlist/channel sync.
    
    Flow:
    1. Query all active subscriptions (subscribed=True, auto_download=True)
    2. Dispatch download_playlist_task or download_channel_task for each
    3. Each task fetches metadata from YouTube (extract_flat mode - fast)
    4. Compares with local database to find NEW content
    5. Queues NEW videos for download via download_audio_task
    """
    from playlist.models import Playlist
    from django.utils import timezone as dj_timezone
    
    task_start = dj_timezone.now()
    logger.info('[SyncTask] ===== SYNC CYCLE STARTING =====')
    
    try:
        # Fetch active subscriptions
        playlists = Playlist.objects.filter(subscribed=True, auto_download=True)
        channels = Channel.objects.filter(subscribed=True, auto_download=True)
        
        reports = []
        for label, rows, task in (
            ('playlists', playlists, download_playlist_task),
            ('channels', channels, download_channel_task),
        ):
            attempted = accepted = 0
            for row in rows:
                attempted += 1
                try:
                    task.delay(row.id)
                except Exception as exc:
                    logger.error('[SyncTask] Failed to queue %s ID %s: %s', label, row.id, exc)
                else:
                    accepted += 1
            reports.append(f'{label} attempted={attempted} accepted={accepted} failed={attempted - accepted}')

        summary = ', '.join(reports)
        elapsed = (dj_timezone.now() - task_start).total_seconds()
        logger.info('[SyncTask] Dispatch complete (%s | Elapsed: %.2fs)', summary, elapsed)
        return summary
    except Exception:
        logger.exception('[SyncTask] Sync cycle failed')
        raise


@shared_task
def download_playlist_task(playlist_id, force=False):
    """Smart sync: Download only NEW audio from playlist (not already downloaded).
    
    Strategy (TubeArchivist-inspired):
    1. Use yt-dlp extract_flat (FAST - metadata only, no download)
    2. Get video IDs from YouTube
    3. Compare with local Audio objects
    4. Queue NEW videos for download
    5. Link audio to playlist AFTER download (avoid blocking)
    
    When force=True:
    - Retry previously permanently-unavailable videos
    - Verify existing audio files on disk and re-download missing ones
    """
    from playlist.models import Playlist

    # Reserve this attempt, then let a deletion or another refresh proceed during provider I/O.
    token = uuid4()
    with transaction.atomic():
        playlist = Playlist.objects.select_for_update().filter(pk=playlist_id).first()
        if playlist is None:
            logger.info('[PlaylistSync] Playlist %s no longer exists', playlist_id)
            return f"Playlist {playlist_id} no longer exists"
        # A job queued before the API refused these: leave the list exactly as it is.
        if not playlist.syncs_with_youtube:
            logger.info('[PlaylistSync] Playlist %s was made here and has no YouTube list', playlist_id)
            return f"Playlist {playlist_id} is not a YouTube playlist"
        # Explicit refresh is allowed even when automatic downloads are off.
        subscription = Playlist.objects.filter(
            pk=playlist.pk, owner_id=playlist.owner_id, playlist_id=playlist.playlist_id,
            playlist_type=playlist.playlist_type, subscribed=playlist.subscribed,
            auto_download=playlist.auto_download, active=playlist.active,
        )
        subscription.update(refresh_token=token, sync_status='syncing', error_message='')

    claimed = subscription.filter(refresh_token=token, sync_status='syncing')

    def release_obsolete_attempt():
        # Settings changed during I/O. Never release a newer worker's claim.
        Playlist.objects.filter(pk=playlist_id, refresh_token=token, sync_status='syncing').update(
            sync_status='stale', refresh_token=None,
        )

    def record_failure(message):
        # A rolled-back model instance still has the rejected changes in memory.
        if not claimed.update(sync_status='failed', error_message=message, refresh_token=None):
            release_obsolete_attempt()

    try:
        logger.info('[PlaylistSync] Starting sync for "%s" (owner: %s, force: %s)', 
                    playlist.title, playlist.owner.username, force)
        
        url = f"https://www.youtube.com/playlist?list={playlist.playlist_id}"
        
        # Extract flat to get list quickly without downloading
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'extract_flat': True,
            'socket_timeout': 30,  # Timeout after 30s for YouTube latency
            'extractor_args': RAISE_ON_INCOMPLETE_LISTING,
        }
        
        try:
            with youtube_session(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as yt_error:
            # YouTube may be rate-limiting, down, or blocking our IP/region
            error_msg = f'YouTube fetch failed: {str(yt_error)[:200]}'
            record_failure(error_msg)
            logger.warning('[PlaylistSync] YouTube fetch failed for "%s": %s', playlist.title, yt_error)
            return f"Failed to fetch playlist"
        
        entries = info.get('entries') if info else None
        if not info or not entries:
            record_failure('YouTube returned empty playlist (removed or rate-limited)')
            logger.warning('[PlaylistSync] Empty response for playlist "%s" (ID: %s)', 
                          playlist.title, playlist.playlist_id)
            return f"Failed to fetch playlist items"

        snapshot = read_remote_snapshot(info)
        result = _apply_playlist_listing(claimed, subscription, snapshot, info, force)
        if result is None:
            release_obsolete_attempt()
            return 'Playlist no longer exists or refresh was superseded'
        return result
    except Exception as exc:
        record_failure(str(exc))
        raise


def _apply_playlist_listing(claimed, subscription, snapshot, info, force):
    from playlist.models import PlaylistItem

    with transaction.atomic():
        unlocked = claimed.select_related('owner').first()
        if unlocked is None:
            return None
        queue_room = lock_queue_room(unlocked.owner)
        playlist = claimed.select_for_update().first()
        if playlist is None:
            return None

        # Refresh playlist thumbnail from latest yt-dlp metadata
        # (handles case where thumbnail_url was empty at subscribe time
        #  or never populated during migration)
        new_thumbnail = ''
        if info.get('thumbnails'):
            new_thumbnail = info['thumbnails'][-1].get('url') or ''
        if not new_thumbnail and info.get('thumbnail'):
            new_thumbnail = info.get('thumbnail') or ''
        if new_thumbnail and new_thumbnail != playlist.thumbnail_url:
            playlist.thumbnail_url = new_thumbnail
            logger.info('[PlaylistSync] Refreshed thumbnail for "%s"', playlist.title)

        # Get list of permanently unavailable videos (copyright, private, etc.)
        # When force=True, retry everything including previously unavailable
        unavailable_ids = set() if force else get_permanently_unavailable_ids(playlist.owner)

        # Queue only NEW videos (not already downloaded)
        queue_ids = []
        waiting_for_room = 0
        skipped = 0
        skipped_unavailable = 0
        skipped_deleted = 0
        skipped_retries_exhausted = 0

        for idx, entry in enumerate(snapshot.entries):
            video_id = entry['id']

            # Detect deleted/private videos from YouTube
            # yt-dlp extract_flat returns these with title '[Deleted video]' or '[Private video]'
            entry_is_deleted = is_deleted_or_private_entry(entry)

            # Check if audio already exists
            audio_obj = Audio.objects.filter(
                owner=playlist.owner,
                youtube_id=video_id
            ).first()

            file_needs_repair = False

            # Create PlaylistItem if audio exists but not in playlist yet
            if audio_obj:
                PlaylistItem.objects.get_or_create(
                    playlist=playlist,
                    audio=audio_obj,
                    defaults={'position': idx}
                )
                # When force=True, verify the file actually exists on disk
                # But NEVER delete local files for deleted/private YouTube videos
                if force and not entry_is_deleted:
                    if not audio_obj.file_path or not os.path.isfile(str(absolute_media_path(audio_obj.file_path))):
                        logger.info('Force recheck: no local file for %s', audio_obj.youtube_id)
                        # Keep the row: deleting it would cascade lyrics, history and progress.
                        file_needs_repair = True
                        # Fall through to queue a new download below
                    else:
                        skipped += 1
                        continue
                else:
                    if entry_is_deleted:
                        logger.info('Keeping local copy of deleted/private video: %s (%s)',
                                    audio_obj.title, video_id)
                    skipped += 1
                    continue

            # If video is deleted/private on YouTube and we don't have it locally,
            # skip it entirely — downloading would fail anyway
            if entry_is_deleted:
                skipped_deleted += 1
                logger.debug('Skipping deleted/private video: %s (%s)',
                             entry.get('title', '?'), video_id)
                continue

            # Skip permanently unavailable videos (copyright blocked, private, etc.)
            if video_id in unavailable_ids:
                skipped_unavailable += 1
                continue

            # This is NEW content - add to download queue
            # First check for existing queue item
            existing_queue_item = DownloadQueue.objects.select_for_update().filter(
                owner=playlist.owner,
                youtube_id=video_id
            ).first()
            created = False

            # A restored placeholder must not override an intentional deletion.
            if existing_queue_item and existing_queue_item.status == 'ignored' and (
                not force or (audio_obj and not audio_obj.file_path)
            ):
                skipped_unavailable += 1
                continue

            # Create or get queue item - but skip permanently unavailable videos
            if not existing_queue_item or existing_queue_item.status in ['failed', 'ignored']:
                if existing_queue_item and existing_queue_item.status in ['failed', 'ignored']:
                    # Check if this is a permanent failure - DON'T retry these (unless force=True)
                    if not force and is_permanently_unavailable(existing_queue_item.error_message):
                        skipped_unavailable += 1
                        continue
                    retries_used_up = existing_queue_item.retry_count >= MAX_AUTO_RETRIES
                    if not force and retries_used_up:
                        skipped_retries_exhausted += 1
                        continue
                    # Update existing failed item (temporary failures only). A forced sync is a
                    # manual retry, so it starts a fresh automatic-retry budget.
                    if existing_queue_item.status == 'ignored':
                        existing_queue_item.source_playlist_id = playlist.playlist_id
                        existing_queue_item.source_channel_id = None
                    existing_queue_item.status = 'pending'
                    existing_queue_item.error_message = ''
                    existing_queue_item.retry_count = 0 if force else existing_queue_item.retry_count + 1
                    existing_queue_item.auto_start = True
                    existing_queue_item.save(update_fields=[
                        'status', 'error_message', 'retry_count', 'auto_start', 'source_playlist_id', 'source_channel_id',
                    ])
                    queue_item = existing_queue_item
                    created = True  # Treat as newly created for triggering download
                else:
                    # The next sync reads the listing again, so what does not fit now is not lost.
                    if queue_room <= 0:
                        waiting_for_room += 1
                        continue
                    # Create new item
                    queue_item, created = DownloadQueue.objects.select_for_update().get_or_create(
                        owner=playlist.owner,
                        url=f"https://www.youtube.com/watch?v={video_id}",
                        defaults={
                            'youtube_id': video_id,
                            'title': title_of(entry),
                            'status': 'pending',
                            'auto_start': True,
                            'source_playlist_id': playlist.playlist_id,
                        }
                    )
                    if not created:
                        # get_or_create found existing row by URL — treat it like existing_queue_item
                        existing_queue_item = queue_item
                    else:
                        queue_room -= 1

                if created:
                    queue_ids.append(queue_item.pk)
            if existing_queue_item and not created:
                # Item is already pending, downloading, or completed
                if existing_queue_item.status == 'completed':
                    # Verify the audio actually exists - if not, reset and redownload
                    audio_exists = Audio.objects.filter(
                        owner=playlist.owner,
                        youtube_id=video_id
                    ).exists()

                    if audio_exists and not file_needs_repair:
                        skipped += 1
                    elif queue_room <= 0:
                        waiting_for_room += 1
                    else:
                        queue_room -= 1
                        # Queue shows completed but audio or its file doesn't exist - reset and redownload
                        existing_queue_item.status = 'pending'
                        existing_queue_item.error_message = 'Audio missing, re-downloading'
                        existing_queue_item.auto_start = True
                        existing_queue_item.source_playlist_id = playlist.playlist_id
                        existing_queue_item.source_channel_id = None
                        existing_queue_item.save(update_fields=[
                            'status', 'error_message', 'auto_start', 'source_playlist_id', 'source_channel_id',
                        ])
                        queue_ids.append(existing_queue_item.pk)
                elif existing_queue_item.status == 'pending' and not existing_queue_item.auto_start:
                    # Queued without being started; this subscription wants it.
                    existing_queue_item.auto_start = True
                    existing_queue_item.save(update_fields=['auto_start'])
                    queue_ids.append(existing_queue_item.pk)
                elif existing_queue_item.status == 'pending':
                    # Already wanted. resume_pending_downloads sends it again if its message was
                    # lost; doing so here added a whole backlog to the broker on every sync.
                    skipped += 1
                elif existing_queue_item.status == 'downloading':
                    # Already being downloaded — don't re-dispatch, just skip
                    skipped += 1

        # yt-dlp extract_flat includes [Deleted video] and [Private video] entries, so a
        # complete snapshot keeps locally archived copies of those in the playlist.
        if snapshot.is_complete:
            detached = apply_complete_snapshot(playlist, snapshot)
            if detached:
                logger.info('Detached %d tracks no longer in playlist %s', detached, playlist.title)
            playlist.sync_status = 'success'
        else:
            logger.warning('[PlaylistSync] Incomplete listing for "%s"; not reconciling', playlist.title)
            playlist.sync_status = 'stale'
            playlist.error_message = INCOMPLETE_SCAN_MESSAGE
            playlist.refresh_local_counts()

        playlist.last_refresh = timezone.now()
        previous_key = _playlist_video_ids_key(playlist) if playlist.listing_token else None
        playlist.listing_token = playlist.refresh_token
        playlist.refresh_token = None
        playlist.save(update_fields=[
            'thumbnail_url', 'sync_status', 'error_message', 'last_refresh', 'last_updated',
            'listing_token', 'refresh_token',
        ])
        # A new lookup can still fail. Only a newer commit replaces this listing.
        current = subscription.filter(listing_token=playlist.listing_token)
        _publish_playlist_on_commit(current, playlist, snapshot, queue_ids, previous_key)

        new_videos = len(queue_ids)
        mode = 'Force recheck' if force else 'Sync'

        if new_videos == 0 and not waiting_for_room:
            msg = f"{mode} '{playlist.title}' up to date ({skipped} already downloaded"
            if skipped_deleted > 0:
                msg += f", {skipped_deleted} deleted/private skipped"
            if skipped_unavailable > 0:
                msg += f", {skipped_unavailable} unavailable skipped"
            if skipped_retries_exhausted > 0:
                msg += f", {skipped_retries_exhausted} awaiting manual retry"
            msg += ")"
            return msg

        msg = f"{mode} '{playlist.title}': {new_videos} new audio(s) queued, {skipped} already downloaded"
        msg += _waiting_for_room_note(waiting_for_room)
        if skipped_deleted > 0:
            msg += f", {skipped_deleted} deleted/private skipped"
        if skipped_unavailable > 0:
            msg += f", {skipped_unavailable} unavailable skipped"
        if skipped_retries_exhausted > 0:
            msg += f", {skipped_retries_exhausted} awaiting manual retry"
        return msg
    

def _publish_playlist_on_commit(current, playlist, snapshot, queue_ids, previous_key):
    """Publish only the winning scan. A deleted queue row can never be claimed."""
    def publish_listing():
        if current.exists():
            _cache_playlist_video_ids(playlist, snapshot.ordered_ids)
        if previous_key:
            cache.delete(previous_key)

    # Publish the lookup before any download can finish. A lost broker notification
    # leaves durable pending work for resume_pending_downloads, not a failed scan.
    transaction.on_commit(publish_listing, robust=True)
    for queue_id in queue_ids[:download_message_room()]:
        def notify(queue_id=queue_id):
            pending = DownloadQueue.objects.filter(pk=queue_id, owner_id=playlist.owner_id, status='pending')
            if pending.filter(Exists(current)).exists():
                download_audio_task.delay(queue_id)

        transaction.on_commit(notify, robust=True)


@shared_task
def link_audio_to_playlists(audio_id, user_id):
    """Refresh existing memberships and link a freshly downloaded track to YouTube playlists.

    Membership is resolved from each playlist's cached, yt-dlp-authoritative video-id
    list (populated by download_playlist_task during sync) — NOT by re-fetching every
    playlist from YouTube per track. The old behaviour made N downloads x P playlists
    extract_info calls, which triggered rate-limiting. On a cache miss (playlist not
    synced within the TTL) the track is left for the periodic download_playlist_task sync
    to reconcile, so this task never makes a network call.
    """
    from playlist.models import Playlist, PlaylistItem
    from django.contrib.auth import get_user_model

    try:
        User = get_user_model()
        user = User.objects.get(id=user_id)
        audio = Audio.objects.get(id=audio_id, owner=user)

        owned = Playlist.objects.filter(owner=user).only('playlist_type', 'item_count', 'downloaded_count')
        playlists = owned.filter(playlist_type='youtube')

        # Playlists that already contain this track — one query instead of P.
        already_linked = set(
            PlaylistItem.objects.filter(audio=audio, playlist__owner=user)
            .values_list('playlist_id', flat=True)
        )
        # Restores create memberships before the file exists, including on custom
        # playlists and YouTube playlists whose listing cache has since expired.
        for playlist_id in sorted(already_linked):
            with transaction.atomic():
                current = owned.select_for_update().filter(pk=playlist_id).first()
                if current is None:
                    continue
                # A removal while we waited must not recreate this membership.
                item = current.items.filter(audio=audio).first()
                if item is not None:
                    current.refresh_member(item, created=False)

        linked = 0
        for playlist in playlists.only('pk', 'listing_token'):
            if playlist.id in already_linked:
                continue

            # Resolve membership from the cached id list for this playlist (no yt-dlp).
            # No cache entry (not synced recently) -> skip; the periodic sync will link
            # it later. This is what removes the per-track YouTube fetches.
            cached_ids = cache.get(_playlist_video_ids_key(playlist))
            if not cached_ids or audio.youtube_id not in cached_ids:
                continue

            try:
                position = cached_ids.index(audio.youtube_id)
            except ValueError:
                position = playlist.owned_items().count()

            # A complete refresh may have detached this track since the cache read.
            with transaction.atomic():
                current = playlists.select_for_update().filter(
                    pk=playlist.pk, listing_token=playlist.listing_token,
                ).first()
                if current is None:
                    continue
                item, created = PlaylistItem.objects.get_or_create(
                    playlist=current, audio=audio, defaults={'position': position},
                )
                current.refresh_member(item, created=created)
            if created:
                linked += 1

        return f"Linked audio {audio.youtube_id} to {linked} playlist(s)"
    except Exception as e:
        logger.warning('Failed to link audio %s: %s', audio_id, e)
        return f"Failed to link audio: {str(e)}"


@shared_task
def reset_stuck_downloads():
    """Return interrupted automatic work to the pending sweep regardless of queue age."""
    # Spend one retry as part of revoking the lease. A second sweep cannot
    # charge it again, and broker backpressure cannot lose the work.
    recover = Q(auto_start=True, retry_count__lt=MAX_AUTO_RETRIES)
    count = expired_claims().update(
        status=Case(When(recover, then=Value('pending')), default=Value('failed')),
        retry_count=F('retry_count') + Case(When(recover, then=1), default=0),
        started_date=Case(When(recover, then=None), default=F('started_date')),
        error_message='Download interrupted after the worker stopped responding',
        claim_token=None,
        reserved_bytes=0,
        lease_expires_at=None,
    )

    return f"Reset {count} stuck downloads" if count else "No stuck downloads found"


@shared_task
def retry_failed_downloads():
    """
    Automatically retry failed downloads that still have automatic retries left.
    This ensures downloads continue even when the app was closed. The count lives in
    DownloadQueue.retry_count because download_audio_task overwrites error_message.
    """
    # Get failed downloads from the last 24 hours
    retry_window = timezone.now() - timedelta(hours=24)

    failed_downloads = DownloadQueue.objects.filter(
        status='failed',
        added_date__gte=retry_window,
        retry_count__lt=MAX_AUTO_RETRIES,
    ).exclude(permanent_failure_query())

    retried = 0

    for download in failed_downloads[:20]:  # Limit to 20 per cycle
        # Unsubscribe may have deleted this job since the batch was read. A
        # full save can reinsert it or overwrite a new request for the same URL.
        attempt = download.retry_count + 1
        updated = DownloadQueue.objects.filter(
            pk=download.pk, owner_id=download.owner_id, source_channel_id=download.source_channel_id,
            status='failed', retry_count=download.retry_count,
        ).update(
            retry_count=attempt, status='pending',
            error_message=f'Retry attempt {attempt}: {download.error_message or "Auto-retry"}',
        )
        if not updated:
            continue

        # Trigger the download task
        download_audio_task.delay(download.id)
        retried += 1

    return f"Retried {retried} downloads"


@shared_task
def resume_pending_downloads():
    """
    Start pending downloads: those no message was sent for yet, and those whose message was lost.
    Runs periodically via Celery Beat, topping up the broker to its limit.

    Accounts take turns, so one with a long backlog does not hold up the others.
    """
    stuck_threshold = timezone.now() - timedelta(minutes=10)
    pending_downloads = DownloadQueue.objects.filter(
        status='pending',
        auto_start=True,
    ).filter(
        # Never started, or started more than 10 minutes ago (stuck)
        Q(started_date__isnull=True) | Q(started_date__lt=stuck_threshold)
    ).annotate(
        turn=Window(RowNumber(), partition_by=F('owner'), order_by=[F('added_date').asc(), F('pk').asc()]),
    ).order_by('turn', 'added_date', 'pk')
    
    count = 0
    for queue_id in list(pending_downloads.values_list('pk', flat=True)[:download_message_room()]):
        download_audio_task.delay(queue_id)
        count += 1
    
    return f"Resumed {count} pending downloads"
