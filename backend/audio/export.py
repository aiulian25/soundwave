"""Shared audio-export core used by single-track export and playlist ZIP export (F13).

Factors the ffmpeg conversion + metadata embedding out of AudioExportView so both the
single-track endpoint and the playlist-export loop run the exact same code path.
"""

import logging
import shutil
import subprocess
import json
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

SUPPORTED_EXPORT_FORMATS = ('mp3', 'flac')

# 'original' keeps the source's own audio untouched when it is already in the target format.
QUALITY_ORIGINAL = 'original'
EXPORT_QUALITIES = ('high', 'medium', 'low', QUALITY_ORIGINAL)

# Something the user asked for that is not in the delivered file.
WARNING_TAGS_FAILED = 'tags_failed'
WARNING_ARTWORK_UNAVAILABLE = 'artwork_unavailable'

# MP3 bitrate per quality tier; FLAC ignores quality and uses a fixed compression level.
_MP3_BITRATE_BY_QUALITY = {'high': '320k', 'medium': '192k', 'low': '128k'}
_DEFAULT_MP3_BITRATE = _MP3_BITRATE_BY_QUALITY['high']
_FLAC_COMPRESSION_LEVEL = '8'
_FFMPEG_TIMEOUT_SECONDS = 300
_ARTWORK_FETCH_TIMEOUT_SECONDS = 10
_MAX_SAFE_TITLE_LENGTH = 100
_MAX_FILENAME_BYTES = 255
_EXPORT_SUMMARY_NAME = 'export-summary.json'
# Upper bounds from the ZIP format, ZIP64 extras included: one stored entry's local header and
# central-directory record (its name counted separately), and the end-of-archive records.
_ZIP_ENTRY_FIXED_BYTES = 124
_ZIP_END_BYTES = 98
# Room kept for the summary: each track adds at most one entry, and a 500-character title stays
# under this even with every character escaped.
_SUMMARY_BYTES_PER_TRACK = 4096
_SUMMARY_BASE_BYTES = 256
OMITTED_TOO_LARGE = 'too_large'


@dataclass(frozen=True)
class ExportedTrack:
    path: Path
    warnings: tuple = ()


class AudioConversionError(Exception):
    """Raised when ffmpeg fails to convert a source file to the target format."""


class ExportSourceUnavailable(Exception):
    """Raised when an Audio has no readable on-disk source file to export."""


def sanitize_export_filename(title, fallback, *, suffix=''):
    """Fit a safe stem and the writer's suffix into one UTF-8 path component."""
    def clean(value):
        normalized = unicodedata.normalize('NFC', value or '')
        return ''.join(c for c in normalized if c.isalnum() or c in ' -_').strip()

    stem = clean(title) or clean(fallback) or 'export'
    budget = _MAX_FILENAME_BYTES - len(suffix.encode('utf-8'))
    encoded = stem[:_MAX_SAFE_TITLE_LENGTH].encode('utf-8')
    # The input is valid UTF-8, so only an incomplete final character can be dropped.
    return encoded[:budget].decode('utf-8', errors='ignore').rstrip() + suffix


def _track_filename(audio, target_format, number=1):
    fallback = f"audio_{audio.youtube_id or audio.id}"
    suffix = f' ({number}).{target_format}' if number > 1 else f'.{target_format}'
    return sanitize_export_filename(audio.title, fallback, suffix=suffix)


def _ffmpeg_codec_args(target_format, quality):
    if target_format == 'mp3':
        bitrate = _MP3_BITRATE_BY_QUALITY.get(quality, _DEFAULT_MP3_BITRATE)
        return ['-vn', '-codec:a', 'libmp3lame', '-b:a', bitrate]
    return ['-vn', '-codec:a', 'flac', '-compression_level', _FLAC_COMPRESSION_LEVEL]


def convert_audio(source_path, target_format, quality, output_path):
    """Write source_path to output_path as target_format at the requested quality.

    A matching source is copied only when that delivers what was asked: on request ('original'),
    or for FLAC, where re-encoding lossless audio changes nothing. Asking for a bitrate always
    re-encodes, so "low" really is low, but no encoding can restore what a lossy source lost.

    Raises AudioConversionError if ffmpeg exits non-zero.
    """
    source_path = Path(source_path)
    output_path = Path(output_path)

    already_target_format = source_path.suffix.lower() == f'.{target_format}'
    copy_is_faithful = quality == QUALITY_ORIGINAL or target_format == 'flac'
    if already_target_format and copy_is_faithful:
        shutil.copy2(source_path, output_path)
        return output_path

    ffmpeg_cmd = ['ffmpeg', '-y', '-i', str(source_path)]
    ffmpeg_cmd.extend(_ffmpeg_codec_args(target_format, quality))
    ffmpeg_cmd.append(str(output_path))

    result = subprocess.run(ffmpeg_cmd, capture_output=True, text=True, timeout=_FFMPEG_TIMEOUT_SECONDS)
    if result.returncode != 0:
        logger.warning("FFmpeg error converting %s -> %s: %s", source_path, target_format, result.stderr)
        raise AudioConversionError(result.stderr)
    return output_path


def _resolve_source_path(audio):
    """Resolve an Audio's on-disk source path, guarding against escaping MEDIA_ROOT."""
    if not audio.file_path:
        raise ExportSourceUnavailable('audio has no file_path')

    media_root = Path(settings.MEDIA_ROOT).resolve()
    source_path = (media_root / audio.file_path).resolve()

    # Path-traversal guard: a poisoned/absolute file_path must not escape MEDIA_ROOT.
    try:
        source_path.relative_to(media_root)
    except ValueError:
        raise ExportSourceUnavailable('source path escapes media root')

    if not source_path.exists():
        raise ExportSourceUnavailable('source file not found on disk')
    return source_path


def _load_lyrics(audio):
    from audio.models_lyrics import Lyrics
    try:
        lyrics_obj = Lyrics.objects.get(audio=audio)
        return lyrics_obj.plain_lyrics, lyrics_obj.synced_lyrics
    except Lyrics.DoesNotExist:
        return None, None
    except Exception as exc:  # noqa: BLE001
        logger.warning("Export: error loading lyrics for %s: %s", audio.youtube_id, exc)
        return None, None


def _artwork_source(audio, artwork_url):
    return artwork_url or audio.cover_art_url or audio.thumbnail_url


def _fetch_cover_art(audio, artwork_url, artwork_id=None):
    # Lazy import avoids an import cycle (audio.views imports this module's export core).
    from audio.views import is_safe_artwork_url
    from audio.artwork_images import InvalidArtworkImage, MAX_ARTWORK_BYTES, decoded_mime_type
    from common.safe_http import FetchRefused, fetch_public_url
    import requests

    from audio.artwork_archive import TRACK, usable_artwork
    from audio.models_artwork import Artwork

    selected = usable_artwork(TRACK, audio, artwork_id=artwork_id, url=None if artwork_id else artwork_url)
    if selected:
        return selected[1]
    if artwork_id:
        return None
    art_url = _artwork_source(audio, artwork_url)
    if not artwork_url and art_url and Artwork.objects.filter(audio=audio, url=art_url, local_path='').exists():
        return None
    if not art_url or not is_safe_artwork_url(art_url):
        return None
    try:
        fetched = fetch_public_url(art_url, MAX_ARTWORK_BYTES, _ARTWORK_FETCH_TIMEOUT_SECONDS)
        decoded_mime_type(fetched.content)
        return fetched.content
    except (FetchRefused, InvalidArtworkImage, requests.RequestException) as exc:
        logger.warning("Export: failed to fetch artwork for %s: %s", audio.youtube_id, exc)
    return None


def export_track_to_file(audio, target_format, quality, output_dir, *,
                         embed_lyrics=True, embed_artwork=True, artwork_url='', artwork_id=None, filename=None):
    """Convert one Audio into output_dir as target_format with metadata embedded.

    Returns the written file with warnings for anything requested that it does not contain.
    Raises ExportSourceUnavailable when the source file is missing, or AudioConversionError
    when ffmpeg fails.
    """
    source_path = _resolve_source_path(audio)

    if not filename:
        filename = _track_filename(audio, target_format)
    output_path = Path(output_dir) / filename

    convert_audio(source_path, target_format, quality, output_path)

    plain_lyrics, synced_lyrics = _load_lyrics(audio) if embed_lyrics else (None, None)
    cover_art_data = _fetch_cover_art(audio, artwork_url, artwork_id) if embed_artwork else None

    warnings = []
    if embed_artwork and (artwork_id or _artwork_source(audio, artwork_url)) and not cover_art_data:
        warnings.append(WARNING_ARTWORK_UNAVAILABLE)

    from audio.tag_writer import write_metadata_to_file
    # Untouched downloads may already have tags absent from the catalog.
    fields = {key: getattr(audio, key) for key in ('artist', 'album', 'year', 'genre', 'track_number')}
    if not audio.metadata_updated:
        fields['artist'] = audio.artist or audio.channel_name
        fields = {key: value for key, value in fields.items() if value}
    tags_written = write_metadata_to_file(
        file_path=str(output_path),
        title=audio.title,
        **fields,
        cover_art_data=cover_art_data,
        lyrics=plain_lyrics,
        synced_lyrics=synced_lyrics,
    )
    if not tags_written:
        warnings.append(WARNING_TAGS_FAILED)
    return ExportedTrack(output_path, tuple(warnings))


@dataclass
class ZipOutcome:
    path: Path
    exported_count: int = 0
    omitted: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def exportable_playlist_tracks(playlist, limit):
    """The playlist's downloaded tracks, in playlist order."""
    tracks = []
    for item in playlist.ordered_items().iterator(chunk_size=64):
        if item.audio.downloaded:
            tracks.append(item.audio)
            if len(tracks) > limit:
                break
    return tracks


def _unique_zip_arcname(audio, target_format, used_names):
    """Build a collision-free, path-safe archive name for this track."""
    counter = 1
    candidate = _track_filename(audio, target_format)
    while candidate in used_names:
        counter += 1
        candidate = _track_filename(audio, target_format, counter)
    used_names.add(candidate)
    return candidate


def _zip_entry_bytes(arcname, data_bytes):
    return _ZIP_ENTRY_FIXED_BYTES + 2 * len(arcname.encode('utf-8')) + data_bytes


def _reserved_zip_bytes(track_count):
    """What the archive needs whatever is added: its end records and room for the summary."""
    summary_bytes = _SUMMARY_BASE_BYTES + track_count * _SUMMARY_BYTES_PER_TRACK
    return _ZIP_END_BYTES + _zip_entry_bytes(_EXPORT_SUMMARY_NAME, summary_bytes)


def write_playlist_zip(tracks, options, work_dir, title, *, still_wanted=None, report_progress=None):
    """Build one ZIP in work_dir, keeping scratch small by removing each track as it is added.

    The file also records anything left out. Stops early, with what it has, if the export stops
    being wanted or the next converted track would take it past the limit; the finished archive,
    summary included, never exceeds EXPORT_MAX_BYTES. An OSError such as a full disk reaches the
    caller.
    """
    work_dir = Path(work_dir)
    tracks_dir = work_dir / 'tracks'
    tracks_dir.mkdir()
    outcome = ZipOutcome(work_dir / sanitize_export_filename(title, 'playlist', suffix='.zip'))
    target_format = options['format']
    used_names = set()
    committed_bytes = _reserved_zip_bytes(len(tracks))

    with zipfile.ZipFile(outcome.path, 'w', zipfile.ZIP_STORED) as archive:
        for done, audio in enumerate(tracks):
            if still_wanted and not still_wanted():
                break

            arcname = _unique_zip_arcname(audio, target_format, used_names)
            try:
                exported = export_track_to_file(
                    audio,
                    target_format,
                    options['quality'],
                    tracks_dir,
                    embed_lyrics=options['embed_lyrics'],
                    embed_artwork=options['embed_artwork'],
                    filename=arcname,
                )
            except (AudioConversionError, ExportSourceUnavailable, subprocess.TimeoutExpired) as error:
                logger.warning("[PlaylistExport] Skipping '%s': %s", audio.title, error)
                outcome.omitted.append({'title': audio.title, 'reason': type(error).__name__})
            else:
                # Measured after conversion and embedding: estimates only decided whether to start.
                entry_bytes = _zip_entry_bytes(arcname, exported.path.stat().st_size)
                if committed_bytes + entry_bytes > settings.EXPORT_MAX_BYTES:
                    outcome.omitted.extend({'title': track.title, 'reason': OMITTED_TOO_LARGE} for track in tracks[done:])
                    break
                archive.write(exported.path, arcname=arcname)
                committed_bytes += entry_bytes
                outcome.exported_count += 1
                if exported.warnings:
                    outcome.warnings.append({'file': arcname, 'warnings': list(exported.warnings)})
            finally:
                (tracks_dir / arcname).unlink(missing_ok=True)
            if report_progress:
                report_progress(done + 1)

        # A partial export says so inside the file too, where it outlives this response.
        if outcome.omitted or outcome.warnings:
            archive.writestr(
                _EXPORT_SUMMARY_NAME,
                json.dumps({'omitted': outcome.omitted, 'warnings': outcome.warnings}, ensure_ascii=False, indent=2),
            )
    return outcome
