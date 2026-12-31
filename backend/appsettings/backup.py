"""Library backup & restore (F14).

Exports the requesting user's library DEFINITION (which tracks/playlists/smart rules/
channel subs they have, plus preferences) as a versioned JSON bundle, and restores it
into an account. Media blobs are never included — audio re-downloads from youtube_id.

Security invariants:
  - ownership is ALWAYS request.user; owner/user ids in the JSON are ignored.
  - restore is idempotent (get_or_create on natural keys), wrapped in a transaction.
  - envelope is version- and shape-validated; per-entity counts are capped so a crafted
    backup cannot mass-create rows or flood the download queue.
"""

import logging
import re

from django.db import DataError, models, transaction
from django.db.models import Prefetch
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from kombu.exceptions import OperationalError as BrokerError
from redis import RedisError

from common.media_files import available_media_path
from appsettings import backup_format
from appsettings.backup_format import BackupValidationError

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
APP_NAME = 'soundwave'

# Small definitions stay readable by v1 clients. Multipart and legacy recovery
# allow twice the v1 counts, with independent byte and part ceilings.
MAX_AUDIO = 5000
MAX_PLAYLISTS = 500
MAX_PLAYLIST_ITEMS = 20000
MAX_SMART_PLAYLISTS = 200
MAX_RULES_PER_SMART = 50
MAX_CHANNELS = 1000
MAX_PART_BYTES = 5 * 1024 * 1024
MAX_BACKUP_BYTES = 20 * 1024 * 1024
MAX_PARTS = 32
MAX_DOWNLOAD_ENQUEUE = 2 * MAX_AUDIO


def _section_limits():
    return {
        'audio': MAX_AUDIO, 'playlists': MAX_PLAYLISTS, 'smart_playlists': MAX_SMART_PLAYLISTS,
        'channels': MAX_CHANNELS, 'user_config': 1,
    }


_ALLOWED_TOP_LEVEL_KEYS = {
    'schema_version', 'app', 'exported_at',
    'audio', 'playlists', 'smart_playlists', 'channels', 'user_config',
}

# youtube_id / channel_id / playlist_id charset — guards values before they reach a URL.
# fullmatch (below) anchors the whole string, so a trailing newline is rejected.
_NATURAL_KEY_PATTERN = re.compile(r'[A-Za-z0-9_-]{1,100}')

_USER_CONFIG_FIELDS = [
    'theme', 'volume', 'repeat_mode', 'shuffle_enabled', 'smart_shuffle_enabled',
    'smart_shuffle_history_size', 'visualizer_theme', 'visualizer_enabled',
    'visualizer_glow', 'seek_duration', 'audio_quality', 'items_per_page',
    'playback_sync_enabled', 'prefetch_enabled', 'extra_settings',
]
# Restore coerces UserConfig by type so a malformed backup can't corrupt config or
# raise on save; anything of the wrong type is skipped.
_USER_CONFIG_INT_FIELDS = {'volume', 'smart_shuffle_history_size', 'seek_duration', 'items_per_page'}
_USER_CONFIG_BOOL_FIELDS = {
    'shuffle_enabled', 'smart_shuffle_enabled', 'visualizer_enabled', 'visualizer_glow',
    'playback_sync_enabled', 'prefetch_enabled',
}
_USER_CONFIG_STR_FIELDS = {'theme', 'repeat_mode', 'visualizer_theme', 'audio_quality'}

# Restored channel sync depth must obey the same allow-list as F6 (bounds sync fan-out).
_ALLOWED_SYNC_DEPTHS = (0, 25, 50, 100, 200)


UNSTORABLE_VALUE_MESSAGE = 'Invalid backup: a value is too long or out of range. Nothing was restored.'


def _iso(value):
    return value.isoformat() if value else None


def _as_str(value):
    return value if isinstance(value, str) else ''


def _as_int(value, default):
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _as_rating(value):
    from audio.models import HIGHEST_RATING, UNRATED
    stars = _as_int(value, UNRATED)
    return stars if UNRATED <= stars <= HIGHEST_RATING else UNRATED


def _as_optional_int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _as_datetime(value):
    if not isinstance(value, str):
        return None
    try:
        return parse_datetime(value)
    except ValueError:
        return None


def _valid_natural_key(value):
    return isinstance(value, str) and bool(_NATURAL_KEY_PATTERN.fullmatch(value))


def _as_list(value):
    return value if isinstance(value, list) else []


def _clamp_sync_depth(value):
    depth = _as_int(value, 50)
    return depth if depth in _ALLOWED_SYNC_DEPTHS else 50


# --------------------------------------------------------------------------- build

def build_backup(user):
    """Produce either a compatible v1 definition or a self-contained multipart file."""
    from audio.models import Audio
    from playlist.models import Playlist, PlaylistItem
    from playlist.models_smart import SmartPlaylist, SmartPlaylistRule
    from channel.models import Channel

    items = PlaylistItem.objects.filter(playlist__owner=user)
    if items.count() > 2 * MAX_PLAYLIST_ITEMS:
        raise BackupValidationError(f'Backup exceeds {2 * MAX_PLAYLIST_ITEMS} playlist items.')
    # Bound rows before loading related data. The API breaks position ties by ID.
    playlists = Playlist.objects.filter(owner=user).prefetch_related(Prefetch(
        'items', queryset=items.select_related('audio').only(
            'playlist_id', 'position', 'audio__owner_id', 'audio__youtube_id',
        ).order_by('position', 'id'),
    ))
    smart = SmartPlaylist.objects.filter(owner=user, is_system=False).prefetch_related(Prefetch(
        'rules', to_attr='backup_rules',
        queryset=SmartPlaylistRule.objects.order_by('order', 'id')[:2 * MAX_RULES_PER_SMART + 1],
    ))
    sources = {
        'audio': (Audio.objects.filter(owner=user).defer('description', 'chapters', 'feature_vector'), _serialize_audio),
        'playlists': (playlists, _serialize_playlist),
        'smart_playlists': (smart, _serialize_smart),
        'channels': (Channel.objects.filter(owner=user), _serialize_channel),
    }
    data = {
        'schema_version': SCHEMA_VERSION, 'app': APP_NAME, 'exported_at': timezone.now().isoformat(),
        'user_config': _serialize_user_config(user),
    }
    limits = _section_limits()
    used = len(backup_format.encode(data))
    for key, (query, serialize) in sources.items():
        limit = 2 * limits[key]
        if query.count() > limit:
            raise BackupValidationError(f'Backup exceeds {limit} {key} records.')
        data[key] = []
        for row in query.order_by('pk')[:limit + 1].iterator(chunk_size=100):
            record = serialize(row)
            used += len(backup_format.encode(record))
            check_file_size(used)
            data[key].append(record)

    # Run the same preflight as restore, including validation of the actual rules.
    _, multipart, warnings = _validate_envelope(data, recover_legacy=True)
    if warnings:
        raise BackupValidationError('Cannot export this library without losing data. ' + ' '.join(warnings))
    if multipart:
        data = backup_format.pack(data, limits, MAX_PART_BYTES, MAX_PARTS)
        check_file_size(len(backup_format.encode(data)))
    return data


def library_counts(user):
    """Lightweight manifest of what a backup would contain (for the list endpoint)."""
    from audio.models import Audio
    from playlist.models import Playlist
    from playlist.models_smart import SmartPlaylist
    from channel.models import Channel

    return {
        'audio': Audio.objects.filter(owner=user).count(),
        'playlists': Playlist.objects.filter(owner=user).count(),
        'smart_playlists': SmartPlaylist.objects.filter(owner=user, is_system=False).count(),
        'channels': Channel.objects.filter(owner=user).count(),
        'favorites': Audio.objects.filter(owner=user, is_favorite=True).count(),
    }


def _serialize_audio(audio):
    # Lean, definition-only entry: identity + display + user-state. Heavy/derivable fields
    # (description, chapters, counts, enrichment) are re-populated by the download task.
    return {
        'youtube_id': audio.youtube_id,
        'title': audio.title,
        'channel_id': audio.channel_id,
        'channel_name': audio.channel_name,
        'duration': audio.duration,
        'published_date': _iso(audio.published_date),
        'thumbnail_url': audio.thumbnail_url,
        'artist': audio.artist,
        'album': audio.album,
        'year': audio.year,
        'genre': audio.genre,
        'track_number': audio.track_number,
        'is_favorite': audio.is_favorite,
        'rating': audio.rating,
        'play_count': audio.play_count,
        'last_played': _iso(audio.last_played),
    }


def _serialize_playlist(playlist):
    items = []
    for item in playlist.items.all():
        if item.audio.owner_id != playlist.owner_id:
            raise BackupValidationError('A playlist contains a track outside this library.')
        items.append({'youtube_id': item.audio.youtube_id, 'position': item.position})
    return {
        'playlist_id': playlist.playlist_id,
        'title': playlist.title,
        'description': playlist.description,
        'playlist_type': playlist.playlist_type,
        'channel_id': playlist.channel_id,
        'channel_name': playlist.channel_name,
        'subscribed': playlist.subscribed,
        'thumbnail_url': playlist.thumbnail_url,
        'auto_download': playlist.auto_download,
        'items': items,
    }


def _serialize_smart(smart_playlist):
    return {
        'name': smart_playlist.name,
        'description': smart_playlist.description,
        'icon': smart_playlist.icon,
        'color': smart_playlist.color,
        'match_mode': smart_playlist.match_mode,
        'order_by': smart_playlist.order_by,
        'limit': smart_playlist.limit,
        'is_system': smart_playlist.is_system,
        'preset_type': smart_playlist.preset_type,
        'rules': [
            {'field': rule.field, 'operator': rule.operator, 'value': rule.value, 'value_2': rule.value_2}
            for rule in smart_playlist.backup_rules
        ],
    }


def _serialize_channel(channel):
    return {
        'channel_id': channel.channel_id,
        'channel_name': channel.channel_name,
        'channel_description': channel.channel_description,
        'channel_thumbnail': channel.channel_thumbnail,
        'subscribed': channel.subscribed,
        'auto_download': channel.auto_download,
        'active': channel.active,
        'auto_disabled': channel.auto_disabled,
        'auto_disabled_reason': channel.auto_disabled_reason,
        'download_quality': channel.download_quality,
        'sync_depth': channel.sync_depth,
    }


def _serialize_user_config(user):
    from user.models import UserConfig
    config = UserConfig.objects.filter(user=user).first() or UserConfig(user=user)
    return {field: getattr(config, field) for field in _USER_CONFIG_FIELDS}


# ------------------------------------------------------------------------- restore

def check_file_size(size):
    if size > MAX_BACKUP_BYTES:
        raise BackupValidationError(f'Backup exceeds the {MAX_BACKUP_BYTES}-byte file limit.', status_code=413)


def _records(data, key):
    records = data.get(key, [])
    if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
        raise BackupValidationError(f'Invalid backup: "{key}" must be a list of objects.')
    return records


def _unique_keys(rows, field, max_length):
    keys = set()
    for row in rows:
        key = row.get(field)
        if not _valid_natural_key(key) or len(key) > max_length or key in keys:
            raise BackupValidationError(f'Invalid or duplicate {field} in backup.')
        keys.add(key)
    return keys


def _check_storage(model, rows):
    """Catch lossy casts and PostgreSQL column limits even when exporting from SQLite."""
    fields = {field.name: field for field in model._meta.fields if not field.primary_key}
    for row in rows:
        for key, value in row.items():
            field = fields.get(key)
            if field is None or (value is None and field.null):
                continue
            if isinstance(field, models.BooleanField) and type(value) is not bool:
                raise BackupValidationError(f'Expected true or false for {key}.')
            if isinstance(field, models.IntegerField) and (type(value) is not int or not -(2**31) <= value < 2**31):
                raise BackupValidationError(UNSTORABLE_VALUE_MESSAGE)
            if isinstance(field, (models.CharField, models.TextField)):
                if not isinstance(value, str) or '\x00' in value or (field.max_length and len(value) > field.max_length):
                    raise BackupValidationError(UNSTORABLE_VALUE_MESSAGE)


def _smart_definition(entry):
    """Never trim, coerce or discard part of a rule set to make it pass validation."""
    from playlist.serializers_smart import SmartPlaylistDefinitionSerializer

    serializer = SmartPlaylistDefinitionSerializer(data=entry)
    if not serializer.is_valid():
        raise BackupValidationError('Invalid smart playlist or rule. Repair the definition before retrying.')
    for field, value in serializer.validated_data.items():
        if entry.get(field) != value:
            raise BackupValidationError(f'Restoring this smart playlist would change its {field}.')
    return serializer


RESTORE_WARNINGS = {
    'systemPlaylists': 'System smart playlists are managed by the destination and will be skipped.',
    'invalidChannels': 'Channels with invalid IDs will be skipped.',
    'playlistType': 'Playlists without a type will use YouTube.',
    'channelQuality': 'Channels without a download quality will use automatic quality.',
    'syncDepth': 'Unsupported channel sync depths will be set to 50.',
    'ratings': 'Invalid ratings will be treated as unrated.',
    'dates': 'Invalid track dates will use the default values.',
    'settings': 'Unrecognized or incorrectly typed settings will be skipped.',
    'existingTracks': 'Existing tracks keep their metadata and ratings. Missing favorites and ratings are added.',
    'existingChannels': 'Existing channels will keep their settings.',
    'pauseInfo': 'This backup lacks pause information for some unsubscribed channels. New copies stay off and unlisted but use channel slots. See the backup guide for recovery.',
    'existingRules': 'Existing smart playlists with matching names will keep their current rules.',
    'existingPlaylists': 'Existing playlists keep their settings and positions. Only missing tracks are added.',
    'largeLegacy': 'Keep the original. Large legacy records may exceed the limits for a new export.',
}


def _validate_records(data):
    """Check references and fidelity across all parts, including the legacy merge policies."""
    from audio.models import Audio
    from channel.models import Channel
    from playlist.models import Playlist, PlaylistItem
    from user.models import UserConfig
    from user.player_settings import player_settings_errors

    warnings = set()
    audio = data['audio']
    _check_storage(Audio, audio)
    _check_storage(Playlist, data['playlists'])
    track_ids = _unique_keys(audio, 'youtube_id', 50)
    _unique_keys(data['playlists'], 'playlist_id', 100)
    for playlist in data['playlists']:
        items = _records(playlist, 'items')
        if not _unique_keys(items, 'youtube_id', 50) <= track_ids:
            raise BackupValidationError('A playlist refers to a track missing from the backup.')
        _check_storage(PlaylistItem, items)

    names = set()
    for smart in data['smart_playlists']:
        if type(smart.get('is_system', False)) is not bool:
            raise BackupValidationError('Invalid system smart playlist flag.')
        if smart.get('is_system'):
            warnings.add(RESTORE_WARNINGS['systemPlaylists'])
            continue
        _smart_definition(smart)
        if smart['name'] in names:
            raise BackupValidationError('Duplicate smart playlist name in backup.')
        names.add(smart['name'])

    channels = [row for row in data['channels'] if _valid_natural_key(row.get('channel_id'))]
    if len(channels) != len(data['channels']):
        warnings.add(RESTORE_WARNINGS['invalidChannels'])
    _check_storage(Channel, channels)
    _unique_keys(channels, 'channel_id', 50)
    for channel in channels:
        if channel.get('auto_disabled'):
            # Missing subscription flags default to enabled in older definitions.
            if channel.get('subscribed', True) or channel.get('auto_download', True) or channel.get('active'):
                raise BackupValidationError('A paused channel must be inactive with subscription and auto-download off.')
        elif channel.get('auto_disabled_reason'):
            raise BackupValidationError('A channel pause reason requires an explicit auto-disabled flag.')
    if any(p.get('playlist_type', 'youtube') == '' for p in data['playlists']):
        warnings.add(RESTORE_WARNINGS['playlistType'])
    if any(c.get('download_quality', 'auto') == '' for c in channels):
        warnings.add(RESTORE_WARNINGS['channelQuality'])
    if any(_clamp_sync_depth(c.get('sync_depth')) != c.get('sync_depth', 50) for c in channels):
        warnings.add(RESTORE_WARNINGS['syncDepth'])
    if any(_as_rating(a.get('rating')) != a.get('rating', 0) for a in audio):
        warnings.add(RESTORE_WARNINGS['ratings'])
    if any(a.get(key) is not None and _as_datetime(a[key]) is None
           for a in audio for key in ('published_date', 'last_played')):
        warnings.add(RESTORE_WARNINGS['dates'])
    config = data.get('user_config', {})
    valid_config = _config_values(config) if isinstance(config, dict) else {}
    _check_storage(UserConfig, [valid_config])
    # Keep the v1 skip policy for fields of the wrong type. Every value that
    # could actually be written must pass the same checks as a preference edit.
    errors = player_settings_errors(valid_config)
    if errors:
        field, message = next(iter(errors.items()))
        raise BackupValidationError(f'Invalid user_config.{field}. {message}')
    if valid_config != config:
        warnings.add(RESTORE_WARNINGS['settings'])
    return sorted(warnings)


def _validate_envelope(data, *, recover_legacy=False, raw_size=0):
    """Return checked sections, whether v1 limits were exceeded, and legacy warnings."""
    if not isinstance(data, dict) or data.get('app') != APP_NAME:
        raise BackupValidationError('This file is not a SoundWave backup.')
    version = data.get('schema_version')
    if type(version) is not int or version not in (SCHEMA_VERSION, 2):
        raise BackupValidationError('Unsupported backup version (expected 1 or 2).')
    size = max(raw_size, len(backup_format.encode(data)))
    check_file_size(size)
    limits = _section_limits()
    if version == 2:
        data = backup_format.unpack(data, limits, MAX_PART_BYTES, MAX_PARTS)
    elif set(data) - _ALLOWED_TOP_LEVEL_KEYS:
        raise BackupValidationError('Unknown fields in backup.')

    sections = {key: _records(data, key) for key in limits if key != 'user_config'}
    if 'user_config' in data:
        sections['user_config'] = data['user_config']
    scale = 2 if version == 2 or recover_legacy else 1
    counts = [(key, len(sections[key]), limit) for key, limit in limits.items() if key != 'user_config']
    item_count = sum(len(_records(p, 'items')) for p in sections['playlists'])
    rule_count = max((len(_records(s, 'rules')) for s in sections['smart_playlists']), default=0)
    counts.extend([('playlist items', item_count, MAX_PLAYLIST_ITEMS),
                   ('rules per smart playlist', rule_count, MAX_RULES_PER_SMART)])
    oversized = size > MAX_PART_BYTES
    for label, count, limit in counts:
        if count > limit * scale:
            raise BackupValidationError(f'Backup has too many {label} (limit {limit * scale}).')
        oversized = oversized or count > limit
    if oversized and scale == 1:
        raise BackupValidationError('This v1 file exceeds 5 MiB. Use Settings to recover it.', status_code=413)
    warnings = _validate_records(sections)
    if version == 2 and warnings:
        raise BackupValidationError(' '.join(warnings))
    return sections, oversized, warnings


def restore_backup(request, data, dry_run=False, *, recover_legacy=False, raw_size=0):
    """Validate every part before previewing or applying one owner-scoped definition."""
    sections, oversized, warnings = _validate_envelope(data, recover_legacy=recover_legacy, raw_size=raw_size)
    from playlist.identifiers import routable_playlist_id
    if any(not routable_playlist_id(row['playlist_id']) for row in sections['playlists']):
        raise BackupValidationError('Reserved playlist ID. Recover the source playlist IDs before restoring.')
    args = (sections['audio'], sections['playlists'], sections['smart_playlists'], sections['channels'])
    if dry_run:
        summary = _preview(request.user, *args)
        if summary['audio_new'] < summary['audio_total']:
            warnings.append(RESTORE_WARNINGS['existingTracks'])
        if summary['channels_new'] < summary['channels_total']:
            warnings.append(RESTORE_WARNINGS['existingChannels'])
        # Older v1 and v2 exports cannot distinguish a pause from an ordinary unsubscribe.
        if any(
            _valid_natural_key(c.get('channel_id')) and c.get('subscribed') is False and 'auto_disabled' not in c
            for c in sections['channels']
        ):
            warnings.append(
                RESTORE_WARNINGS['pauseInfo']
            )
        if summary['smart_playlists_new'] < summary['smart_playlists_total']:
            warnings.append(RESTORE_WARNINGS['existingRules'])
        if summary['playlists_new'] < summary['playlists_total']:
            warnings.append(RESTORE_WARNINGS['existingPlaylists'])
        if data['schema_version'] == 1 and oversized:
            warnings.append(RESTORE_WARNINGS['largeLegacy'])
        codes = {message: code for code, message in RESTORE_WARNINGS.items()}
        summary['warning_codes'] = [codes[message] for message in warnings]
        summary.update(warnings=warnings, legacy_recovery=data['schema_version'] == 1 and oversized)
        return summary
    return _apply(request, *args, sections.get('user_config'))


def _admit_restore(user, audio_list, playlist_list, channel_list, *, lock=False):
    """Preview checks current room. Apply repeats the check under the subscription writers' account lock."""
    from channel.models import Channel
    from playlist.models import Playlist

    counts = {}
    for kind, model, entries, limit in (
        ('channel', Channel, channel_list, user.max_channels),
        ('playlist', Playlist, playlist_list, user.max_playlists),
    ):
        key = f'{kind}_id'
        incoming = {entry[key] for entry in entries if _valid_natural_key(entry.get(key))}
        # Account limits count all regular rows, including paused channels and custom playlists.
        existing = set()
        if incoming:
            existing = set(model.objects.filter(owner=user).order_by().values_list(key, flat=True))
        needed = len(incoming - existing)
        available = max(0, limit - len(existing))
        if needed > available:
            slots = 'slot' if needed == 1 else 'slots'
            raise BackupValidationError(
                f'{kind.capitalize()} limit reached. This restore needs {needed} additional {kind} {slots}. '
                f'The destination has room for {available} more (limit {limit}).',
                status_code=403,
            )
        counts[f'{kind}s_total'] = len(incoming)
        counts[f'{kind}s_new'] = needed
    return counts, _admitted_download_plan(user, audio_list, lock=lock)


def _preview(user, audio_list, playlist_list, smart_list, channel_list):
    # Apply the SAME validity predicates the restore functions use, so the preview the
    # user confirms matches what apply will actually create.
    from audio.models import Audio
    from playlist.models_smart import SmartPlaylist

    subscriptions, plan = _admit_restore(user, audio_list, playlist_list, channel_list)
    backup_audio_ids = {a.get('youtube_id') for a in audio_list if isinstance(a, dict) and _valid_natural_key(a.get('youtube_id'))}
    valid_smart = [
        s for s in smart_list
        if isinstance(s, dict) and not s.get('is_system')
        and isinstance(s.get('name'), str) and s.get('name').strip()
    ]

    existing_audio_ids = set(Audio.objects.filter(owner=user).values_list('youtube_id', flat=True))
    existing_smart_names = set(SmartPlaylist.objects.filter(owner=user).values_list('name', flat=True))

    return {
        'audio_total': len(backup_audio_ids),
        'audio_new': len(backup_audio_ids - existing_audio_ids),
        **subscriptions,
        'smart_playlists_total': len(valid_smart),
        'smart_playlists_new': len([s for s in valid_smart if s.get('name') not in existing_smart_names]),
        'downloads_to_enqueue': len(plan),
    }


def _apply(request, audio_list, playlist_list, smart_list, channel_list, user_config):
    from user.models import Account

    summary = {
        'channels_created': 0,
        'audio_created': 0,
        'playlists_created': 0,
        'playlist_items_created': 0,
        'smart_playlists_created': 0,
    }

    try:
        with transaction.atomic():
            # Serialize imports with one another and with publication for this account.
            user = Account.objects.select_for_update(no_key=True).get(pk=request.user.pk)
            _, plan = _admit_restore(user, audio_list, playlist_list, channel_list, lock=True)
            _restore_user_config(user, user_config)
            _restore_channels(user, channel_list, summary)
            audio_map = _restore_audio(user, audio_list, summary)
            _restore_playlists(user, playlist_list, audio_map, summary)
            _restore_smart_playlists(request, smart_list, summary)
            queue_ids = _enqueue_downloads(user, plan)
    except (DataError, OverflowError, UnicodeEncodeError) as error:
        raise BackupValidationError(UNSTORABLE_VALUE_MESSAGE) from error

    # Keep notification errors outside the import error handler. An enclosing transaction
    # can still roll back, in which case Django discards the callback.
    summary.update(downloads_enqueued=len(queue_ids), downloads_dispatched=0, downloads_deferred=len(queue_ids))
    if queue_ids:
        transaction.on_commit(lambda: _notify_downloads(user.pk, queue_ids, summary))
    return summary


def _config_values(config):
    from user.models import extra_settings_fit
    return {
        key: value for key, value in config.items()
        if (key == 'extra_settings' and extra_settings_fit(value))
        or (key in _USER_CONFIG_INT_FIELDS and type(value) is int)
        or (key in _USER_CONFIG_BOOL_FIELDS and isinstance(value, bool))
        or (key in _USER_CONFIG_STR_FIELDS and isinstance(value, str))
    }


def _restore_user_config(user, user_config):
    if not isinstance(user_config, dict):
        return
    from user.models import UserConfig
    config, _ = UserConfig.objects.get_or_create(user=user)
    for field, value in _config_values(user_config).items():
        setattr(config, field, value)
    config.save()


def _restore_channels(user, channel_list, summary):
    from channel.models import Channel
    for entry in channel_list:
        if not isinstance(entry, dict) or not _valid_natural_key(entry.get('channel_id')):
            continue
        paused = entry.get('auto_disabled', False)
        _, created = Channel.objects.get_or_create(
            owner=user,
            channel_id=entry['channel_id'],
            defaults={
                'channel_name': _as_str(entry.get('channel_name')),
                'channel_description': _as_str(entry.get('channel_description')),
                'channel_thumbnail': _as_str(entry.get('channel_thumbnail')),
                'subscribed': bool(entry.get('subscribed', True)),
                'auto_download': bool(entry.get('auto_download', True)),
                'active': entry.get('active', not paused),
                'auto_disabled': paused,
                'auto_disabled_reason': entry.get('auto_disabled_reason', ''),
                'sync_status': 'failed' if paused else 'pending',
                'download_quality': _as_str(entry.get('download_quality')) or 'auto',
                'sync_depth': _clamp_sync_depth(entry.get('sync_depth')),
            },
        )
        if created:
            summary['channels_created'] += 1


def _audio_placeholder_defaults(entry):
    return {
        'title': _as_str(entry.get('title')),
        'channel_id': _as_str(entry.get('channel_id')),
        'channel_name': _as_str(entry.get('channel_name')),
        'duration': _as_int(entry.get('duration'), 0),
        'file_path': '',
        'file_size': 0,
        'thumbnail_url': _as_str(entry.get('thumbnail_url')),
        'published_date': _as_datetime(entry.get('published_date')) or timezone.now(),
        'artist': _as_str(entry.get('artist')),
        'album': _as_str(entry.get('album')),
        'year': _as_optional_int(entry.get('year')),
        'genre': _as_str(entry.get('genre')),
        'track_number': _as_optional_int(entry.get('track_number')),
        'is_favorite': bool(entry.get('is_favorite')),
        'rating': _as_rating(entry.get('rating')),
        'play_count': _as_int(entry.get('play_count'), 0),
        'last_played': _as_datetime(entry.get('last_played')),
    }


def _keep_marks_from_backup(audio_obj, entry):
    """A track already here gains the backup's favourite and stars; its own are never taken away."""
    audio_obj.is_favorite = audio_obj.is_favorite or bool(entry.get('is_favorite'))
    audio_obj.rating = audio_obj.rating or _as_rating(entry.get('rating'))
    audio_obj.save(update_fields=['is_favorite', 'rating'])


def _restore_audio(user, audio_list, summary):
    from audio.models import Audio
    audio_map = {}
    for entry in audio_list:
        if not isinstance(entry, dict) or not _valid_natural_key(entry.get('youtube_id')):
            continue
        youtube_id = entry['youtube_id']
        audio_obj, created = Audio.objects.get_or_create(
            owner=user,
            youtube_id=youtube_id,
            defaults=_audio_placeholder_defaults(entry),
        )
        if created:
            summary['audio_created'] += 1
        else:
            _keep_marks_from_backup(audio_obj, entry)
        audio_map[youtube_id] = audio_obj
    return audio_map


def _restore_playlists(user, playlist_list, audio_map, summary):
    from playlist.models import Playlist, PlaylistItem
    for entry in playlist_list:
        if not isinstance(entry, dict) or not _valid_natural_key(entry.get('playlist_id')):
            continue
        playlist, created = Playlist.objects.get_or_create(
            owner=user,
            playlist_id=entry['playlist_id'],
            defaults={
                'title': _as_str(entry.get('title')),
                'description': _as_str(entry.get('description')),
                'playlist_type': _as_str(entry.get('playlist_type')) or 'youtube',
                'channel_id': _as_str(entry.get('channel_id')),
                'channel_name': _as_str(entry.get('channel_name')),
                'subscribed': bool(entry.get('subscribed', False)),
                'thumbnail_url': _as_str(entry.get('thumbnail_url')),
                'auto_download': bool(entry.get('auto_download', False)),
            },
        )
        if created:
            summary['playlists_created'] += 1

        for item in _as_list(entry.get('items')):
            if not isinstance(item, dict) or not _valid_natural_key(item.get('youtube_id')):
                continue
            audio_obj = audio_map[item['youtube_id']]
            _, item_created = PlaylistItem.objects.get_or_create(
                playlist=playlist,
                audio=audio_obj,
                defaults={'position': _as_int(item.get('position'), 0)},
            )
            if item_created:
                summary['playlist_items_created'] += 1

        # Even an unchanged membership can already have a file in this library.
        transaction.on_commit(lambda pk=playlist.pk: Playlist.recount(pk, user.pk), robust=True)


def _restore_smart_playlists(request, smart_list, summary):
    from playlist.models_smart import SmartPlaylist

    user = request.user
    existing_names = set(SmartPlaylist.objects.filter(owner=user).values_list('name', flat=True))
    for entry in smart_list:
        if entry.get('is_system') or entry['name'] in existing_names:
            continue
        _smart_definition(entry).save(owner=user)
        existing_names.add(entry['name'])
        summary['smart_playlists_created'] += 1


def _download_plan(user, audio_list, *, lock=False, missing_only=False):
    """Match both video IDs and manual links that have not acquired an ID yet."""
    from audio.models import Audio
    from download.models import DownloadQueue
    from task.tasks import is_deleted_or_private_entry, is_permanently_unavailable

    candidates = {
        entry['youtube_id']: entry for entry in audio_list
        if _valid_natural_key(entry['youtube_id']) and not is_deleted_or_private_entry(entry)
    }
    existing = Audio.objects.filter(owner=user, youtube_id__in=candidates)
    for audio in existing.values('youtube_id', 'file_path', 'title'):
        if available_media_path(audio['file_path']) or is_deleted_or_private_entry(audio):
            candidates.pop(audio['youtube_id'])

    urls = {f'https://www.youtube.com/watch?v={video}': video for video in candidates}
    queued = DownloadQueue.objects.filter(owner=user).filter(
        models.Q(youtube_id__in=candidates) | models.Q(url__in=urls)
    ).order_by('pk')
    if lock:
        queued = queued.select_for_update()
    restart = {}
    for row in queued:
        video = urls.get(row.url, row.youtube_id)
        if (missing_only or row.status not in ('failed', 'completed')
                or is_deleted_or_private_entry({'title': row.title})
                or is_permanently_unavailable(row.error_message)):
            candidates.pop(video, None)
        else:
            restart[video] = row
    return [(entry, restart.get(video)) for video, entry in candidates.items()][:MAX_DOWNLOAD_ENQUEUE]


def _admitted_download_plan(user, audio_list, *, lock=False):
    """Preview and apply must price exactly the jobs selected by the restore rules."""
    from download.claims import QueueLimitReached, require_queue_room

    plan = _download_plan(user, audio_list, lock=lock)
    try:
        require_queue_room(user, (row for _, row in plan))
    except QueueLimitReached as refusal:
        raise BackupValidationError(str(refusal), status_code=403) from refusal
    return plan


def _enqueue_downloads(user, plan):
    """Save all eligible work inside the caller's transaction without contacting the broker."""
    from download.models import DownloadQueue

    queue_ids = []
    for entry, row in plan:
        video = entry['youtube_id']
        if row is None:
            row, created = DownloadQueue.objects.get_or_create(
                owner=user, url=f'https://www.youtube.com/watch?v={video}',
                defaults={
                    'youtube_id': video, 'title': entry.get('title', ''),
                    'channel_name': entry.get('channel_name', ''), 'auto_start': True,
                },
            )
            if not created:
                continue
        else:
            # A retry must be eligible for the pending sweep even if the last attempt was recent.
            row.status = 'pending'
            row.auto_start = True
            row.started_date = row.completed_date = None
            row.source_channel_id = None
            row.source_playlist_id = ''
            row.save(update_fields=[
                'status', 'auto_start', 'started_date', 'completed_date', 'source_channel_id', 'source_playlist_id',
            ])
        queue_ids.append(row.pk)
    return queue_ids


def _notify_downloads(owner_id, queue_ids, summary):
    from download.broker_room import download_message_room
    from download.models import DownloadQueue
    from task.tasks import download_audio_task

    pending = DownloadQueue.objects.filter(pk__in=queue_ids, owner_id=owner_id, status='pending', auto_start=True)
    pending_ids = set(pending.values_list('pk', flat=True))
    summary['downloads_deferred'] = len(pending_ids)
    message_room = download_message_room()
    for queue_id in queue_ids:
        if queue_id not in pending_ids:
            continue
        if summary['downloads_dispatched'] >= message_room:
            break
        try:
            download_audio_task.delay(queue_id)
        except (BrokerError, RedisError, OSError) as error:
            # Stop after the first outage. Beat resumes pending work without blocking a large import.
            logger.warning(
                'Restore deferred %d download notifications (%s)', summary['downloads_deferred'], type(error).__name__,
            )
            break
        summary['downloads_dispatched'] += 1
        summary['downloads_deferred'] -= 1


def reconcile_restore_downloads(owner_id, *, apply=False, include_deferred=False):
    """Fill gaps from interrupted restores. Leave every existing queue decision alone."""
    from audio.models import Audio
    from download.claims import queue_room
    from user.models import Account

    last_pk = 0
    count = 0
    deferred = 0
    while True:
        with transaction.atomic():
            owners = Account.objects.filter(pk=owner_id)
            if apply:
                owners = owners.select_for_update(no_key=True)
            owner = owners.first()
            if owner is None:
                break
            tracks = Audio.objects.filter(owner=owner, pk__gt=last_pk, file_path='').order_by('pk')
            if apply:
                tracks = tracks.select_for_update()
            batch = list(tracks.values('pk', 'youtube_id', 'title', 'channel_name')[:500])
            if not batch:
                break
            plan = _download_plan(owner, batch, lock=apply, missing_only=True)
            # Every missing job costs one slot. A dry run must also spend the slots
            # from earlier batches, which only a real run can see in the database.
            room = queue_room(owner)
            if not apply:
                room = max(0, room - count)
            if len(plan) > room:
                deferred += len(plan) - room
                plan = plan[:room]
            # The normal pending sweep delivers these jobs even when the broker is offline now.
            count += len(_enqueue_downloads(owner, plan)) if apply else len(plan)
            last_pk = batch[-1]['pk']
    return (count, deferred) if include_deferred else count
