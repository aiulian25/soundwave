"""
Write metadata tags to audio files using mutagen
Supports MP3 (ID3), M4A/MP4 (MP4Tags), OGG, FLAC, etc.
"""

from io import BytesIO
from PIL import Image
import logging
import os
import requests
from pathlib import Path
from typing import Optional
from django.conf import settings

from audio.artwork_images import InvalidArtworkImage, MAX_ARTWORK_BYTES, decoded_mime_type
from audio.lrc import parse_lrc
from common.safe_http import FetchRefused, fetch_public_url


logger = logging.getLogger(__name__)

try:
    from mutagen.mp3 import MP3
    from mutagen.wave import WAVE
    from mutagen.mp4 import MP4, MP4Cover
    from mutagen.oggopus import OggOpus
    from mutagen.oggvorbis import OggVorbis
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import ID3, TIT2, TPE1, TALB, TDRC, TCON, TRCK, APIC, USLT, SYLT, Encoding
    MUTAGEN_AVAILABLE = True
except ImportError:
    MUTAGEN_AVAILABLE = False
    logger.warning("mutagen not available, cannot write audio tags")

ARTWORK_FETCH_DEADLINE_SECONDS = 10

# Allowed URL prefixes for artwork download (SSRF protection)
ALLOWED_ARTWORK_URL_PREFIXES = (
    'https://i.ytimg.com/',           # YouTube thumbnails
    'https://i3.ytimg.com/',          # YouTube thumbnails alt
    'https://i9.ytimg.com/',          # YouTube thumbnails alt
    'https://img.youtube.com/',       # YouTube thumbnails
    'https://coverartarchive.org/',   # MusicBrainz Cover Art Archive
    'http://coverartarchive.org/',    # MusicBrainz Cover Art Archive (HTTP)
    'https://assets.fanart.tv/',      # Fanart.tv
    'https://lastfm.freetls.fastly.net/',  # Last.fm images
)


def _is_safe_artwork_url(url: str) -> bool:
    """Validate URL is from a trusted source to prevent SSRF attacks"""
    if not url:
        return False
    return any(url.startswith(prefix) for prefix in ALLOWED_ARTWORK_URL_PREFIXES)


def download_cover_art(url: str) -> Optional[bytes]:
    """Download cover art image from URL (with SSRF protection)"""
    # SSRF protection: validate URL is from allowed sources
    if not _is_safe_artwork_url(url):
        return None
    
    try:
        fetched = fetch_public_url(url, MAX_ARTWORK_BYTES, ARTWORK_FETCH_DEADLINE_SECONDS)
        decoded_mime_type(fetched.content)
        return fetched.content
    except (FetchRefused, InvalidArtworkImage, requests.RequestException):
        return None  # Don't expose error details


def parse_lrc_to_synced_lyrics(lrc_text: str) -> list:
    """
    Parse LRC format text to a list of (time_ms, text) tuples for SYLT tag.
    
    Args:
        lrc_text: LRC formatted lyrics string
        
    Returns:
        List of (text, time_ms) tuples
    """
    return [(event.text, event.time_ms) for event in parse_lrc(lrc_text)]


_OMITTED = object()


def _write_fields(tags, keys, values):
    """An omitted argument preserves a tag. An explicit blank or null removes it."""
    for key, value in zip(keys, values):
        if value is _OMITTED:
            continue
        if value is None or value == '':
            if key in tags:
                del tags[key]
        elif key == 'trkn':
            tags[key] = [(value, 0)]
        else:
            tags[key] = [str(value)]


_COMMENT_KEYS = ('title', 'artist', 'album', 'date', 'genre', 'tracknumber')


def write_metadata_to_file(
    file_path: str,
    title=_OMITTED,
    artist=_OMITTED,
    album=_OMITTED,
    year=_OMITTED,
    genre=_OMITTED,
    track_number=_OMITTED,
    cover_art_url: Optional[str] = None,
    cover_art_data: Optional[bytes] = None,
    lyrics: Optional[str] = None,
    synced_lyrics: Optional[str] = None,
) -> bool:
    """
    Write metadata tags to an audio file.
    
    Args:
        file_path: Relative path to the audio file (from MEDIA_ROOT)
        title: Song title
        artist: Artist name
        album: Album name
        year: Release year
        genre: Music genre
        track_number: Track number on album
        cover_art_url: URL to download cover art from
        cover_art_data: Raw cover art bytes (takes precedence over URL)
        lyrics: Plain text lyrics (USLT tag)
        synced_lyrics: LRC formatted synced lyrics (SYLT tag for MP3)
        
    Returns:
        True if successful, False otherwise
    """
    if not MUTAGEN_AVAILABLE:
        logger.warning("mutagen not available")
        return False
    
    # Build full path - handle both relative and absolute paths
    if os.path.isabs(file_path):
        full_path = Path(file_path)
    else:
        full_path = Path(settings.MEDIA_ROOT) / file_path
    
    if not full_path.exists():
        logger.warning("File not found: %s", full_path)
        return False
    
    # Get file extension
    ext = full_path.suffix.lower()
    
    # Get cover art data
    cover_data = cover_art_data
    if not cover_data and cover_art_url:
        cover_data = download_cover_art(cover_art_url)
    
    try:
        if ext in ('.mp3', '.wav'):
            return _write_id3_tags(full_path, title, artist, album, year, genre, track_number, cover_data, lyrics, synced_lyrics)
        elif ext in ['.m4a', '.mp4', '.aac']:
            return _write_mp4_tags(full_path, title, artist, album, year, genre, track_number, cover_data, lyrics)
        elif ext == '.ogg':
            return _write_ogg_tags(OggVorbis(full_path), title, artist, album, year, genre, track_number, lyrics)
        elif ext == '.opus':
            return _write_ogg_tags(OggOpus(full_path), title, artist, album, year, genre, track_number, lyrics)
        elif ext == '.flac':
            return _write_flac_tags(full_path, title, artist, album, year, genre, track_number, cover_data, lyrics, synced_lyrics)
        else:
            logger.warning("Unsupported format: %s", ext)
            return False
    except Exception as e:
        logger.warning("Error writing tags to %s: %s", full_path, e)
        return False


def _write_id3_tags(
    file_path: Path,
    title: Optional[str],
    artist: Optional[str],
    album: Optional[str],
    year: Optional[int],
    genre: Optional[str],
    track_number: Optional[int],
    cover_data: Optional[bytes],
    lyrics: Optional[str] = None,
    synced_lyrics: Optional[str] = None,
) -> bool:
    audio = WAVE(file_path) if file_path.suffix.lower() == '.wav' else MP3(file_path)
    if audio.tags is None:
        audio.add_tags()
    for frame, value in zip((TIT2, TPE1, TALB, TDRC, TCON, TRCK),
                            (title, artist, album, year, genre, track_number)):
        if value is _OMITTED:
            continue
        audio.tags.delall(frame.__name__)
        if value is not None and value != '':
            audio.tags.add(frame(encoding=3, text=str(value)))

    if cover_data:
        mime_type = decoded_mime_type(cover_data)
        for old in audio.tags.getall('APIC'):
            if old.type == 3:
                del audio.tags[old.HashKey]
        audio.tags.add(APIC(
            encoding=3,
            mime=mime_type,
            type=3,  # Cover (front)
            desc='Cover',
            data=cover_data
        ))
    
    # Add plain lyrics (USLT)
    if lyrics:
        audio.tags.add(USLT(
            encoding=Encoding.UTF8,
            lang='eng',
            desc='Lyrics',
            text=lyrics
        ))
    
    # Add synced lyrics (SYLT) - LRC embedded
    if synced_lyrics:
        synced_data = parse_lrc_to_synced_lyrics(synced_lyrics)
        if synced_data:
            audio.tags.add(SYLT(
                encoding=Encoding.UTF8,
                lang='eng',
                format=2,  # milliseconds
                type=1,    # lyrics
                desc='SyncedLyrics',
                text=synced_data
            ))
    
    audio.save(file_path)
    logger.info("Written MP3 tags to %s", file_path)
    return True


def _write_mp4_tags(
    file_path: Path,
    title: Optional[str],
    artist: Optional[str],
    album: Optional[str],
    year: Optional[int],
    genre: Optional[str],
    track_number: Optional[int],
    cover_data: Optional[bytes],
    lyrics: Optional[str] = None,
) -> bool:
    """Write MP4/M4A tags"""
    audio = MP4(file_path)
    
    _write_fields(audio, ('©nam', '©ART', '©alb', '©day', '©gen', 'trkn'), (title, artist, album, year, genre, track_number))
    if lyrics:
        audio['\xa9lyr'] = [lyrics]
    
    # Add cover art
    if cover_data:
        mime = decoded_mime_type(cover_data)
        if mime == 'image/webp':
            with Image.open(BytesIO(cover_data)) as image:
                converted = BytesIO()
                image.save(converted, format='PNG')
                cover_data = converted.getvalue()
            mime = 'image/png'
        img_format = MP4Cover.FORMAT_PNG if mime == 'image/png' else MP4Cover.FORMAT_JPEG
        audio['covr'] = [MP4Cover(cover_data, imageformat=img_format)]
    
    audio.save()
    logger.info("Written MP4 tags to %s", file_path)
    return True


def _write_ogg_tags(
    audio,
    title: Optional[str],
    artist: Optional[str],
    album: Optional[str],
    year: Optional[int],
    genre: Optional[str],
    track_number: Optional[int],
    lyrics: Optional[str] = None,
) -> bool:
    """Write Vorbis comments to an opened Ogg file; Vorbis and Opus share the comment format"""
    _write_fields(audio, _COMMENT_KEYS, (title, artist, album, year, genre, track_number))
    if lyrics:
        audio['lyrics'] = [lyrics]
    
    audio.save()
    logger.info("Written OGG tags to %s", audio.filename)
    return True


def _write_flac_tags(
    file_path: Path,
    title: Optional[str],
    artist: Optional[str],
    album: Optional[str],
    year: Optional[int],
    genre: Optional[str],
    track_number: Optional[int],
    cover_data: Optional[bytes],
    lyrics: Optional[str] = None,
    synced_lyrics: Optional[str] = None,
) -> bool:
    """Write tags to FLAC file"""
    audio = FLAC(file_path)
    
    _write_fields(audio, _COMMENT_KEYS, (title, artist, album, year, genre, track_number))
    if lyrics:
        audio['lyrics'] = [lyrics]
    
    # Add synced lyrics as LRC in a custom tag
    if synced_lyrics:
        audio['syncedlyrics'] = [synced_lyrics]
    
    # Add cover art
    if cover_data:
        # Clear existing pictures
        audio.clear_pictures()
        
        picture = Picture()
        picture.type = 3  # Cover (front)
        picture.desc = 'Cover'
        picture.data = cover_data
        
        picture.mime = decoded_mime_type(cover_data)
        audio.add_picture(picture)
    
    audio.save()
    logger.info("Written FLAC tags to %s", file_path)
    return True
