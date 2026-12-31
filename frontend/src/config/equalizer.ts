// EQ band frequencies (standard 10-band EQ frequencies)
export const EQ_FREQUENCIES = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];

// EQ band labels for display
export const EQ_LABELS = ['32', '64', '125', '250', '500', '1K', '2K', '4K', '8K', '16K'];

// Gain range in dB
export const MIN_GAIN = -12;
export const MAX_GAIN = 12;

// EQ Preset type
export interface EQPreset {
  id: string;
  name: string;
  gains: number[]; // 10 values, one for each band (-12 to +12 dB)
  isCustom?: boolean;
}

// Built-in presets
export const BUILTIN_PRESETS: EQPreset[] = [
  {
    id: 'flat',
    name: 'Flat',
    gains: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
  },
  {
    id: 'bass-boost',
    name: 'Bass Boost',
    gains: [6, 5, 4, 2, 0, 0, 0, 0, 0, 0],
  },
  {
    id: 'treble-boost',
    name: 'Treble Boost',
    gains: [0, 0, 0, 0, 0, 0, 2, 4, 5, 6],
  },
  {
    id: 'rock',
    name: 'Rock',
    gains: [5, 4, 2, 0, -1, -1, 2, 3, 4, 4],
  },
  {
    id: 'pop',
    name: 'Pop',
    gains: [-1, 1, 3, 4, 3, 0, -1, -1, 1, 2],
  },
  {
    id: 'jazz',
    name: 'Jazz',
    gains: [3, 2, 1, 2, -1, -1, 0, 1, 2, 3],
  },
  {
    id: 'classical',
    name: 'Classical',
    gains: [4, 3, 2, 1, -1, -1, 0, 2, 3, 4],
  },
  {
    id: 'electronic',
    name: 'Electronic',
    gains: [5, 4, 2, 0, -2, -1, 0, 2, 4, 5],
  },
  {
    id: 'hip-hop',
    name: 'Hip-Hop',
    gains: [6, 5, 3, 1, -1, -1, 1, 0, 2, 3],
  },
  {
    id: 'acoustic',
    name: 'Acoustic',
    gains: [3, 2, 1, 1, 2, 1, 2, 2, 3, 2],
  },
  {
    id: 'vocal',
    name: 'Vocal Boost',
    gains: [-2, -1, 0, 2, 4, 4, 3, 1, 0, -1],
  },
  {
    id: 'loudness',
    name: 'Loudness',
    gains: [5, 4, 2, 0, -2, -2, 0, 2, 4, 5],
  },
];

function validGains(value: unknown): value is number[] {
  return Array.isArray(value) && value.length === EQ_FREQUENCIES.length &&
    value.every(gain => Number.isFinite(gain) && gain >= MIN_GAIN && gain <= MAX_GAIN);
}

/** Read legacy data without writing it back. Keep valid presets and unrecognized fields intact. */
export function readEqualizer(value: unknown) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  const eq = { ...value } as Record<string, unknown>;
  if (typeof eq.enabled !== 'boolean') delete eq.enabled;
  if (!validGains(eq.gains)) delete eq.gains;

  const ids = new Set([...BUILTIN_PRESETS.map(preset => preset.id), 'custom']);
  if (Array.isArray(eq.customPresets)) {
    eq.customPresets = eq.customPresets.filter(preset => {
      if (typeof preset?.id !== 'string' || !preset.id.trim() || ids.has(preset.id) ||
          typeof preset.name !== 'string' || !preset.name.trim() || !validGains(preset.gains) ||
          ('isCustom' in preset && typeof preset.isCustom !== 'boolean')) return false;
      ids.add(preset.id);
      return true;
    });
  } else {
    delete eq.customPresets;
  }
  if (typeof eq.activePresetId !== 'string' || !ids.has(eq.activePresetId)) delete eq.activePresetId;
  return eq;
}
