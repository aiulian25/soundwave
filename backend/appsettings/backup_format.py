"""Wire format for account definitions. A multipart backup travels as one JSON file."""

import hashlib
import json


class BackupValidationError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


OMISSIONS = ['media', 'local_files', 'user_lyrics', 'listening_history', 'system_smart_playlists']


def encode(data):
    """The bytes measured for export, the checksum and the HTTP response must agree."""
    try:
        return json.dumps(
            data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'),
        ).encode('utf-8')
    except (TypeError, ValueError, RecursionError) as exc:
        raise BackupValidationError('Backup contains a value that cannot be encoded as UTF-8 JSON.') from exc


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BackupValidationError('A JSON field occurs more than once in this backup.')
        result[key] = value
    return result


def decode(raw):
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise BackupValidationError('Expected a valid UTF-8 JSON backup.') from exc


def _parts(section, records, limit, max_bytes):
    """Keep each playlist and its ordered children together. Count wrapper bytes too."""
    number = 1
    part = {'id': f'{section}:{number}', 'records': []}
    used = len(encode(part))
    for record in records:
        size = len(encode(record))
        rows = part['records']
        if rows and (len(rows) >= limit or used + 1 + size > max_bytes):
            yield part
            number += 1
            part = {'id': f'{section}:{number}', 'records': []}
            used = len(encode(part))
            rows = part['records']
        used += size + bool(rows)  # comma between records
        if used > max_bytes:
            raise BackupValidationError(f'A single {section} record exceeds the {max_bytes}-byte part limit.')
        rows.append(record)
    if part['records']:
        yield part


def pack(data, limits, max_bytes, max_parts):
    parts = []
    for section, limit in limits.items():
        records = [data[section]] if section == 'user_config' else data[section]
        for part in _parts(section, records, limit, max_bytes):
            if len(parts) >= max_parts:
                raise BackupValidationError(f'Backup exceeds the limit of {max_parts} parts.')
            parts.append(part)
    bundle = {
        'schema_version': 2, 'app': data['app'], 'exported_at': data['exported_at'],
        'omissions': list(OMISSIONS), 'parts': parts,
    }
    bundle['checksum'] = hashlib.sha256(encode(bundle)).hexdigest()
    return bundle


def unpack(bundle, limits, max_bytes, max_parts):
    """Validate the whole set before exposing a single record to restore."""
    fields = {'schema_version', 'app', 'exported_at', 'omissions', 'parts', 'checksum'}
    if set(bundle) != fields or bundle['omissions'] != OMISSIONS:
        raise BackupValidationError('Invalid multipart backup manifest.')
    parts = bundle['parts']
    if not isinstance(parts, list) or not 1 <= len(parts) <= max_parts:
        raise BackupValidationError(f'Expected between 1 and {max_parts} backup parts.')
    manifest = dict(bundle)
    checksum = manifest.pop('checksum')
    if checksum != hashlib.sha256(encode(manifest)).hexdigest():
        raise BackupValidationError('The backup is incomplete or damaged. Select the original file.')

    sections = {key: [] for key in limits}
    sequence = dict.fromkeys(limits, 0)
    for part in parts:
        if not isinstance(part, dict) or set(part) != {'id', 'records'} or not isinstance(part['id'], str):
            raise BackupValidationError('Invalid backup part.')
        key = part['id'].partition(':')[0]
        if key not in limits or part['id'] != f'{key}:{sequence[key] + 1}':
            raise BackupValidationError('Unknown, missing, repeated or out-of-order backup part.')
        sequence[key] += 1
        rows = part['records']
        if not isinstance(rows, list) or not 1 <= len(rows) <= limits[key] or len(encode(part)) > max_bytes:
            raise BackupValidationError(f'Invalid or oversized {key} part.')
        sections[key].extend(rows)
    if len(sections['user_config']) != 1:
        raise BackupValidationError('Expected one settings record.')
    sections['user_config'] = sections['user_config'][0]
    return sections
