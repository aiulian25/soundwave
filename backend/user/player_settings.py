"""Validation shared by partial preference edits and backup preflight."""

from user.models import EXTRA_SETTINGS_MAX_BYTES, UserConfig, extra_settings_fit

# EqualizerContext also uses "custom" for unsaved manual adjustments.
BUILTIN_PRESET_IDS = {
    'flat', 'bass-boost', 'treble-boost', 'rock', 'pop', 'jazz', 'classical',
    'electronic', 'hip-hop', 'acoustic', 'vocal', 'loudness',
}


def _valid_gains(value):
    # The comparisons also reject NaN and infinities without converting large integers to floats.
    return (isinstance(value, list) and len(value) == 10
            and all(type(gain) in (int, float) and -12 <= gain <= 12 for gain in value))


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def _equalizer_error(eq):
    if not isinstance(eq, dict):
        return 'equalizer must be an object.'
    if 'enabled' in eq and not isinstance(eq['enabled'], bool):
        return 'equalizer.enabled must be true or false.'
    if 'gains' in eq and not _valid_gains(eq['gains']):
        return 'equalizer.gains must contain ten numbers from -12 to 12.'

    presets = eq.get('customPresets', [])
    if not isinstance(presets, list):
        return 'equalizer.customPresets must be an array.'
    ids = BUILTIN_PRESET_IDS | {'custom'}
    for index, preset in enumerate(presets):
        field = f'equalizer.customPresets[{index}]'
        if not isinstance(preset, dict) or not _nonblank(preset.get('name')):
            return f'{field} needs a nonblank name.'
        if not _nonblank(preset.get('id')) or preset['id'] in ids:
            return f'{field} needs a unique, nonblank preset ID.'
        if 'isCustom' in preset and not isinstance(preset['isCustom'], bool):
            return f'{field}.isCustom must be true or false.'
        if not _valid_gains(preset.get('gains')):
            return f'{field}.gains must contain ten numbers from -12 to 12.'
        ids.add(preset['id'])
    active = eq.get('activePresetId', 'flat')
    if not _nonblank(active) or active not in ids:
        return 'equalizer.activePresetId must identify an available preset.'
    return None


def _extra_error(extras):
    if not extra_settings_fit(extras):
        return f'Extra settings must be an object of at most {EXTRA_SETTINGS_MAX_BYTES // 1024} KB.'
    if 'keep_screen_on' in extras and not isinstance(extras['keep_screen_on'], bool):
        return 'keep_screen_on must be true or false.'
    if 'normalization' in extras:
        normalization = extras['normalization']
        if not isinstance(normalization, dict):
            return 'normalization must be an object.'
        if 'enabled' in normalization and not isinstance(normalization['enabled'], bool):
            return 'normalization.enabled must be true or false.'
        if normalization.get('targetLufs', -14) not in (-14, -16, -18, -23):
            return 'normalization.targetLufs must be -14, -16, -18 or -23.'
    if 'equalizer' in extras:
        return _equalizer_error(extras['equalizer'])
    return None


def player_settings_errors(values):
    """Check only supplied settings. Never normalize or discard extension data on write."""
    errors = {}
    for key, lower, upper in (('volume', 0, 100), ('smart_shuffle_history_size', 5, 50)):
        if key in values and (type(values[key]) is not int or not lower <= values[key] <= upper):
            errors[key] = f'Expected an integer from {lower} to {upper}.'
    step = values.get('seek_duration', 3)
    if type(step) is not int or step not in (3, 5, 10):
        errors['seek_duration'] = 'Expected 3, 5 or 10 seconds.'
    for key in ('shuffle_enabled', 'smart_shuffle_enabled', 'visualizer_enabled', 'visualizer_glow',
                'prefetch_enabled', 'playback_sync_enabled'):
        if key in values and not isinstance(values[key], bool):
            errors[key] = 'Expected true or false.'
    for key in ('repeat_mode', 'audio_quality'):
        if key in values and values[key] not in [choice for choice, _ in UserConfig._meta.get_field(key).choices]:
            errors[key] = 'Unknown choice.'
    if 'extra_settings' in values:
        error = _extra_error(values['extra_settings'])
        if error:
            errors['extra_settings'] = error
    return errors
