/**
 * Custom hook for managing user settings with backend persistence
 */

import { useState, useEffect, useCallback, useRef } from 'react';
import api from '../api/client';
import { DEFAULT_VISUALIZER_THEME, getVisualizerTheme } from '../config/visualizerThemes';
import { readEqualizer } from '../config/equalizer';
import { dataOwner, pendingLogout } from '../utils/accountData';

export type AudioQuality = 'original' | 'low' | 'medium' | 'high' | 'best';

export interface UserSettings {
  theme: string;
  volume: number;
  repeat_mode: 'none' | 'one' | 'all';
  shuffle_enabled: boolean;
  smart_shuffle_enabled: boolean;
  smart_shuffle_history_size: number;
  audio_quality: AudioQuality;
  // Visualizer settings
  visualizer_theme: string;
  visualizer_enabled: boolean;
  visualizer_glow: boolean;
  // Playback settings
  seek_duration: 3 | 5 | 10;
  // Prefetch/caching settings
  prefetch_enabled: boolean;
  // Cross-device sync - can be disabled to reduce battery/data usage
  playback_sync_enabled: boolean;
  extra_settings: Record<string, any>;
  updated_at?: string;
}

const DEFAULT_SETTINGS: UserSettings = {
  theme: 'dark',
  volume: 80,
  repeat_mode: 'none',
  shuffle_enabled: false,
  smart_shuffle_enabled: true,
  smart_shuffle_history_size: 10,
  audio_quality: 'original',
  visualizer_theme: DEFAULT_VISUALIZER_THEME,
  visualizer_enabled: true,
  visualizer_glow: true,
  // Playback defaults
  seek_duration: 3,
  // Prefetch defaults
  prefetch_enabled: true,
  // Cross-device sync - enabled by default for seamless experience
  playback_sync_enabled: true,
  extra_settings: {},
};

const isObject = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);

/** Old rows can predate validation. Recover each field independently without saving on load. */
function withDefaults(fromServer: Partial<UserSettings>): UserSettings {
  const result = { ...DEFAULT_SETTINGS, ...fromServer };
  result.visualizer_theme = getVisualizerTheme(result.visualizer_theme).id;
  if (!Number.isInteger(result.volume) || result.volume < 0 || result.volume > 100) {
    result.volume = DEFAULT_SETTINGS.volume;
  }
  const history = result.smart_shuffle_history_size;
  if (!Number.isInteger(history) || history < 5 || history > 50) {
    result.smart_shuffle_history_size = DEFAULT_SETTINGS.smart_shuffle_history_size;
  }
  if (![3, 5, 10].includes(result.seek_duration)) result.seek_duration = DEFAULT_SETTINGS.seek_duration;
  if (!['none', 'one', 'all'].includes(result.repeat_mode)) result.repeat_mode = DEFAULT_SETTINGS.repeat_mode;
  for (const key of ['shuffle_enabled', 'smart_shuffle_enabled', 'visualizer_enabled', 'visualizer_glow', 'prefetch_enabled'] as const) {
    if (typeof result[key] !== 'boolean') result[key] = DEFAULT_SETTINGS[key];
  }
  if (typeof result.playback_sync_enabled !== 'boolean') result.playback_sync_enabled = false;

  const extras = isObject(result.extra_settings) ? { ...result.extra_settings } : {};
  if ('equalizer' in extras) extras.equalizer = readEqualizer(extras.equalizer);
  if (typeof extras.keep_screen_on !== 'boolean') delete extras.keep_screen_on;
  if (isObject(extras.normalization)) {
    const normalization = { ...extras.normalization };
    if (typeof normalization.enabled !== 'boolean') delete normalization.enabled;
    if (typeof normalization.targetLufs !== 'number' || ![-14, -16, -18, -23].includes(normalization.targetLufs)) {
      delete normalization.targetLufs;
    }
    extras.normalization = normalization;
  } else {
    delete extras.normalization;
  }
  result.extra_settings = extras;
  return result;
}

type SettingsLoad = { owner: string | null; revision: number };
export type ConfirmedSettings = SettingsLoad & { extras: UserSettings['extra_settings'] };
type LoadedSettings = ConfirmedSettings & { playbackSync: boolean };

export const useUserSettings = () => {
  const [settings, setSettings] = useState<UserSettings>(DEFAULT_SETTINGS);
  const [restorePending, setRestorePending] = useState(false);
  const [loaded, setLoaded] = useState<LoadedSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // The provider stays mounted across sign-ins, including a return to the same owner.
  const revision = useRef(0);
  const settingsOwner = useRef<string | null>(null);
  const invalidateRequests = useCallback(() => { revision.current++; }, []);
  const isCurrent = useCallback((request: SettingsLoad) =>
    request.revision === revision.current && request.owner === dataOwner() && !pendingLogout(), []);

  const clearSettings = useCallback(() => {
    invalidateRequests();
    settingsOwner.current = null;
    setRestorePending(false);
    setLoaded(null);
    setSettings(DEFAULT_SETTINGS);
    setError(null);
    setLoading(false);
  }, [invalidateRequests]);

  // Load settings from backend
  const loadSettings = useCallback(async (afterRestore = false) => {
    invalidateRequests();
    const request = { owner: dataOwner(), revision: revision.current };
    // Hide the last account's preferences without changing volume on a same-account refresh.
    if (settingsOwner.current !== request.owner) setSettings(DEFAULT_SETTINGS);
    if (afterRestore || settingsOwner.current !== request.owner) setRestorePending(afterRestore);
    settingsOwner.current = request.owner;
    setLoaded(null);
    try {
      setLoading(true);
      setError(null);
      const response = await api.get('/user/config/');
      if (!isCurrent(request)) return null;
      if (afterRestore && !isObject(response.data?.extra_settings)) {
        throw new Error('Missing restored preferences');
      }
      const config = withDefaults(response.data);
      setRestorePending(false);
      setSettings(config);
      setLoaded({ ...request, extras: config.extra_settings, playbackSync: config.playback_sync_enabled });
      return config;
    } catch (err: any) {
      if (!isCurrent(request)) return null;
      console.error('Failed to load user settings:', err);
      setError(err?.message || 'Failed to load settings');
      if (!afterRestore) setSettings(DEFAULT_SETTINGS);
      return null;
    } finally {
      if (request.revision === revision.current) setLoading(false);
    }
  }, [invalidateRequests, isCurrent]);

  // Save settings to backend
  const saveSettings = useCallback(async (newSettings: Partial<UserSettings>, reloadOnFailure = false) => {
    if (!loaded || !isCurrent(loaded)) return false;
    const request = loaded;
    try {
      const response = await api.post('/user/config/', newSettings);
      if (!isCurrent(request)) return false;
      const config = withDefaults(response.data.config);
      setSettings(config);
      setLoaded(previous => previous && {
        ...previous, extras: config.extra_settings, playbackSync: config.playback_sync_enabled,
      });
      return true;
    } catch (err: any) {
      if (!isCurrent(request)) return false;
      console.error('Failed to save user settings:', err);
      setError(err?.message || 'Failed to save settings');
      if (reloadOnFailure) await loadSettings();
      return false;
    }
  }, [loaded, isCurrent, loadSettings]);

  // Update a single setting
  const updateSetting = useCallback(async <K extends keyof UserSettings>(
    key: K,
    value: UserSettings[K]
  ) => {
    // A delayed control can still hold the previous login's callback.
    if (!loaded || !isCurrent(loaded)) return false;
    // Optimistic update
    setSettings((prev) => withDefaults({ ...prev, [key]: value }));
    
    return saveSettings({ [key]: value }, true);
  }, [loaded, isCurrent, saveSettings]);

  // Update extra setting (nested in extra_settings object)
  const updateExtraSetting = useCallback(async (key: string, value: any) => {
    // Every edit sends all extra settings, including both subscription orders.
    if (!loaded?.owner || !isCurrent(loaded)) return false;
    // Player controls know only their own fields. Keep extensions from newer clients.
    const previous = settings.extra_settings[key];
    const next = (key === 'equalizer' || key === 'normalization') && isObject(previous) && isObject(value)
      ? { ...previous, ...value } : value;
    const newExtraSettings = { ...settings.extra_settings, [key]: next };
    return await updateSetting('extra_settings', newExtraSettings);
  }, [loaded, isCurrent, settings.extra_settings, updateSetting]);

  // Get extra setting
  const getExtraSetting = useCallback((key: string, defaultValue: any = null) => {
    return settings.extra_settings[key] ?? defaultValue;
  }, [settings.extra_settings]);

  useEffect(() => {
    void loadSettings();
    return invalidateRequests;
  }, [loadSettings, invalidateRequests]);

  return {
    settings,
    // Stop immediately on opt-out, but wait for confirmation before starting sync.
    playbackSyncEnabled: !!loaded?.playbackSync && settings.playback_sync_enabled,
    confirmedSettings: loaded,
    restorePending,
    loading,
    error,
    updateSetting,
    updateExtraSetting,
    getExtraSetting,
    saveSettings,
    loadSettings,
    clearSettings,
  };
};
