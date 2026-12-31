import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EqualizerProvider, useEqualizer } from '../context/EqualizerContext';
import { SettingsProvider, useSettings } from '../context/SettingsContext';
import { claimBrowserData, clearAccountData } from '../utils/accountData';
import { useSmartShuffle } from './useSmartShuffle';

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('../api/client', () => ({ default: http }));
vi.mock('../utils/offlineStorage', () => ({ offlineStorage: { clearAllData: async () => {} } }));
vi.mock('../utils/pwa', () => ({ pwaManager: { clearAccountCaches: async () => {} } }));

const historyKey = 'soundwave_play_history';
const preset = { id: 'only-a', name: 'Private bass', gains: [5, 4, 3, 2, 1, 0, 0, 0, 0, 0], isCustom: true };
const first = {
  volume: 22,
  extra_settings: {
    equalizer: { enabled: false, activePresetId: preset.id, gains: preset.gains, customPresets: [preset] },
  },
};
const second = { volume: 56, extra_settings: { anotherPreference: true } };

describe('playback state in a shared tab', () => {
  let root: Root;
  let config: ReturnType<typeof useSettings>;
  let eq: ReturnType<typeof useEqualizer>;
  let shuffle: ReturnType<typeof useSmartShuffle>;

  function Probe({ accountId }: { accountId: number | null }) {
    config = useSettings();
    eq = useEqualizer();
    shuffle = useSmartShuffle({ accountId, historySize: 5 });
    return null;
  }

  // Keep even the EQ mounted to exercise config replacements independently of App's remount.
  const render = (accountId: number | null) => act(async () => root.render(
    <SettingsProvider><EqualizerProvider><Probe accountId={accountId} /></EqualizerProvider></SettingsProvider>,
  ));

  beforeEach(() => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    localStorage.clear();
    root = createRoot(document.createElement('div'));
    http.get.mockReset().mockResolvedValue({ data: first });
    http.post.mockReset().mockImplementation(async (_, edit) => ({ data: { config: { ...second, ...edit } } }));
  });

  afterEach(() => {
    act(() => root.unmount());
    localStorage.clear();
    vi.unstubAllGlobals();
  });

  it('restores only claimed history and never writes the previous IDs back after logout', async () => {
    await claimBrowserData(1);
    localStorage.setItem(historyKey, '[10,11]');
    await render(null);
    expect(shuffle.playHistory).toEqual([]);
    await render(1);
    expect(shuffle.playHistory).toEqual([10, 11]);
    act(() => shuffle.addToHistory(10));
    expect(localStorage.getItem(historyKey)).toBe('[11,10]');
    const old = shuffle;
    await clearAccountData();
    await render(null);
    expect(shuffle.playHistory).toEqual([]);
    expect(localStorage.getItem(historyKey)).toBeNull();
    await claimBrowserData(2);
    await render(2);
    act(() => shuffle.addToHistory(21));
    act(() => old.addToHistory(12));
    act(() => old.clearHistory());
    expect(shuffle.playHistory).toEqual([21]);
    expect(localStorage.getItem(historyKey)).toBe('[21]');
  });

  it('drops unowned legacy history even when adopting an existing session', async () => {
    localStorage.setItem(historyKey, '[9001]');
    await claimBrowserData(2, { adoptUnknown: true });
    await render(2);
    expect(shuffle.playHistory).toEqual([]);
    expect(localStorage.getItem(historyKey)).toBeNull();
  });

  it('does not replay A’s EQ or volume during a delayed B load or merge it into B’s edit', async () => {
    await claimBrowserData(1);
    await render(1);
    expect(eq.customPresets).toEqual([preset]);
    const previous = eq;
    await claimBrowserData(2);
    let finish!: () => void;
    http.get.mockReturnValueOnce(new Promise(resolve => { finish = () => resolve({ data: second }); }));
    await act(async () => { void config.loadSettings(); });
    expect(config.settings.volume).toBe(80);
    expect(eq.customPresets).toEqual([]);
    expect(eq.gains).toEqual(Array(10).fill(0));
    await act(async () => eq.selectPreset('rock'));
    await act(async () => finish());
    expect(config.settings.volume).toBe(56);
    await act(async () => previous.saveCustomPreset('late edit'));
    expect(http.post).not.toHaveBeenCalled();
    await act(async () => eq.selectPreset('jazz'));
    expect(http.post).toHaveBeenCalledOnce();
    expect(http.post).toHaveBeenCalledWith('/user/config/', { extra_settings: {
      anotherPreference: true,
      equalizer: { enabled: true, activePresetId: 'jazz', customPresets: [], gains: eq.gains },
    } });
    expect(eq.gains).not.toEqual(preset.gains);
  });

  it('uses the server replacement on save and resets missing EQ fields on reload', async () => {
    await claimBrowserData(1);
    await render(1);
    expect(eq.enabled).toBe(false);
    const gains = Array(10).fill(1);
    http.post.mockResolvedValueOnce({ data: { config: { extra_settings: { equalizer: { gains } } } } });
    await act(async () => { await config.updateSetting('volume', 33); });
    expect(eq.enabled).toBe(true);
    expect(eq.customPresets).toEqual([]);
    expect(eq.gains).toEqual(gains);
    await act(async () => { await config.loadSettings(); });
    expect(eq.activePresetId).toBe(preset.id);
    http.get.mockResolvedValueOnce({ data: second });
    await act(async () => { await config.loadSettings(); });
    expect(eq.activePresetId).toBe('flat');
    expect(eq.customPresets).toEqual([]);
    expect(eq.gains).toEqual(Array(10).fill(0));
  });

  it('loads usable player defaults without writing back malformed saved settings', async () => {
    await claimBrowserData(1);
    http.get.mockResolvedValueOnce({ data: {
      volume: 101, smart_shuffle_history_size: 4, seek_duration: 7, shuffle_enabled: true,
      extra_settings: { equalizer: { enabled: 'no', activePresetId: {}, customPresets: {} } },
    } });
    await render(1);
    expect(config.settings).toMatchObject({
      volume: 80, smart_shuffle_history_size: 10, seek_duration: 3, shuffle_enabled: true,
    });
    expect(eq).toMatchObject({ enabled: true, activePresetId: 'flat', customPresets: [], gains: Array(10).fill(0) });
    expect(http.post).not.toHaveBeenCalled();
  });

  it.each([
    { gains: '0123456789' },
    { gains: Array(9).fill(1) },
    { gains: [...Array(9).fill(1), 12.1] },
    { gains: [...Array(9).fill(1), NaN] },
    { gains: [...Array(9).fill(1), Infinity] },
  ])('falls back to flat for invalid gains $gains without turning EQ back on', async ({ gains }) => {
    await claimBrowserData(1);
    http.get.mockResolvedValueOnce({ data: { extra_settings: { equalizer: { enabled: false, gains } } } });
    await render(1);
    expect(eq.enabled).toBe(false);
    expect(eq.gains).toEqual(Array(10).fill(0));
    expect(http.post).not.toHaveBeenCalled();
  });

  it('keeps usable presets and extension keys when the listener explicitly resets the EQ', async () => {
    await claimBrowserData(1);
    const valid = { id: 'mix', name: 'Mix', gains: [-12, 12, ...Array(8).fill(0.5)], color: 'amber' };
    const extras = { 'soundwave-channel-order': ['a', 'b'], future: { version: 2 } };
    const equalizer = {
      gains: valid.gains, activePresetId: valid.id, display: { compact: true },
      customPresets: [
        null, preset, { id: 'bad', name: {}, gains: preset.gains }, valid, { ...preset, id: 'short', gains: [5] },
      ],
    };
    http.get.mockResolvedValueOnce({ data: { extra_settings: { ...extras, equalizer } } });
    await render(1);
    expect(eq.customPresets).toMatchObject([preset, valid]);
    expect(eq.activePresetId).toBe(valid.id);
    expect(eq.gains).toEqual(valid.gains);
    expect(http.post).not.toHaveBeenCalled();
    await act(async () => eq.resetToFlat());
    expect(http.post).toHaveBeenCalledOnce();
    expect(http.post.mock.calls[0][1]).toMatchObject({ extra_settings: {
      ...extras, equalizer: {
        display: equalizer.display, enabled: true, activePresetId: 'flat',
        gains: Array(10).fill(0), customPresets: [preset, valid],
      },
    } });
  });

  it('uses safe values when an unrelated save returns malformed legacy preferences', async () => {
    await claimBrowserData(1);
    await render(1);
    http.post.mockResolvedValueOnce({ data: { config: {
      volume: -1, seek_duration: 5, smart_shuffle_history_size: 51,
      extra_settings: { equalizer: { gains: 'abcdefghij', customPresets: {} } },
    } } });
    await act(async () => { await config.updateSetting('repeat_mode', 'one'); });
    expect(config.settings).toMatchObject({ volume: 80, smart_shuffle_history_size: 10, seek_duration: 5 });
    expect(eq.gains).toEqual(Array(10).fill(0));
    expect(eq.customPresets).toEqual([]);
    expect(http.post).toHaveBeenCalledOnce();
    expect(http.post).toHaveBeenCalledWith('/user/config/', { repeat_mode: 'one' });
  });

  it('keeps valid boundaries and nested extensions when repairing normalization', async () => {
    await claimBrowserData(1);
    http.get.mockResolvedValueOnce({ data: {
      volume: 0, seek_duration: 10, smart_shuffle_history_size: 50, playback_sync_enabled: 'false',
      extra_settings: {
        normalization: { enabled: 'on', targetLufs: 200, units: 'LUFS' }, keep_screen_on: 'false',
        equalizer: { activePresetId: 'missing', customPresets: [preset, preset, { ...preset, id: 'rock' }] },
      },
    } });
    await render(1);
    expect(config.settings).toMatchObject({ volume: 0, seek_duration: 10, smart_shuffle_history_size: 50 });
    expect(config.playbackSyncEnabled).toBe(false);
    expect(config.getExtraSetting('keep_screen_on', false)).toBe(false);
    expect(config.getExtraSetting('normalization')).toEqual({ units: 'LUFS' });
    expect(eq.activePresetId).toBe('flat');
    expect(eq.customPresets).toEqual([preset]);
    await act(async () => { await config.updateExtraSetting('normalization', { enabled: true, targetLufs: -18 }); });
    expect(http.post.mock.calls[0][1].extra_settings).toEqual({
      normalization: { enabled: true, targetLufs: -18, units: 'LUFS' },
      equalizer: { customPresets: [preset] },
    });
  });

  it('holds the same owner’s volume through refresh and rejects callbacks from the earlier load', async () => {
    await claimBrowserData(1);
    await render(1);
    const previous = config;
    let finish!: () => void;
    http.get.mockReturnValueOnce(new Promise(resolve => { finish = () => resolve({ data: first }); }));
    await act(async () => { void config.loadSettings(); });
    expect(config.settings.volume).toBe(22);
    await act(async () => finish());
    await act(async () => { await previous.updateSetting('volume', 95); });
    expect(http.post).not.toHaveBeenCalled();
    expect(config.settings.volume).toBe(22);
  });

  it('discards a late EQ save even after A signs back in', async () => {
    await claimBrowserData(1);
    await render(1);
    let finish!: () => void;
    http.post.mockReturnValueOnce(new Promise(resolve => {
      finish = () => resolve({ data: { config: first } });
    }));
    await act(async () => eq.setEnabled(true));
    expect(eq.enabled).toBe(true);
    expect(http.post).toHaveBeenCalledOnce();
    for (const owner of [2, 1]) {
      await claimBrowserData(owner);
      await render(owner);
      http.get.mockResolvedValueOnce({ data: { volume: 30 + owner, extra_settings: {} } });
      await act(async () => { await config.loadSettings(); });
    }
    await act(async () => finish());
    expect(config.settings.volume).toBe(31);
    expect(eq.activePresetId).toBe('flat');
    expect(eq.customPresets).toEqual([]);
  });
});
