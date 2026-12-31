import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('../api/client', () => ({ default: http }));

import { useUserSettings } from './useUserSettings';

describe('user settings', () => {
  let root: Root;
  let latest: ReturnType<typeof useUserSettings>;

  function Probe() {
    latest = useUserSettings();
    return null;
  }

  const mount = async () => {
    await act(async () => {
      root.render(createElement(Probe));
    });
  };

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    http.get.mockReset();
    http.post.mockReset();
    root = createRoot(document.createElement('div'));
  });

  afterEach(() => {
    act(() => root.unmount());
    localStorage.removeItem('soundwave_data_owner');
  });

  it('holds all writes through a failed restore refresh and rejects stale callbacks', async () => {
    localStorage.setItem('soundwave_data_owner', '1');
    http.get.mockResolvedValueOnce({ data: { extra_settings: {} } });
    await mount();
    const oldSave = latest.saveSettings;
    http.get.mockRejectedValueOnce(new Error('offline'));
    await act(async () => { await latest.loadSettings(true); });
    expect(latest.restorePending).toBe(true);
    await act(async () => {
      expect(await latest.saveSettings({ theme: 'dark' })).toBe(false);
      expect(await latest.updateExtraSetting('keep_screen_on', true)).toBe(false);
    });
    http.get.mockResolvedValueOnce({ data: { extra_settings: { restored: true }, playback_sync_enabled: true } });
    await act(async () => { await latest.loadSettings(true); });
    expect(latest.restorePending).toBe(false);
    expect(await oldSave({ extra_settings: {} })).toBe(false);
    expect(http.post).not.toHaveBeenCalled();
  });

  it('never merges the previous subscription order into an edit while new settings are pending or unavailable', async () => {
    localStorage.setItem('soundwave_data_owner', '1');
    http.get.mockResolvedValue({ data: { extra_settings: { 'soundwave-channel-order': ['private'] } } });
    await mount();
    const editAsFirst = latest.updateExtraSetting;
    localStorage.setItem('soundwave_data_owner', '2');
    let reject!: (reason: Error) => void;
    http.get.mockReturnValueOnce(new Promise((_, fail) => { reject = fail; }));
    await act(async () => { void latest.loadSettings(); });
    await act(async () => {
      expect(await latest.updateExtraSetting('keep_screen_on', true)).toBe(false);
      reject(new Error('offline'));
    });
    await act(async () => {
      expect(await latest.updateExtraSetting('keep_screen_on', true)).toBe(false);
      expect(await editAsFirst('soundwave-channel-order', ['private'])).toBe(false);
    });
    expect(http.post).not.toHaveBeenCalled();
  });

  it('ignores an older settings response even after returning to the same account', async () => {
    localStorage.setItem('soundwave_data_owner', '1');
    let resolve!: (value: unknown) => void;
    http.get.mockReturnValueOnce(new Promise(done => { resolve = done; }));
    await mount();
    for (const owner of ['2', '1']) {
      localStorage.setItem('soundwave_data_owner', owner);
      http.get.mockResolvedValueOnce({ data: { extra_settings: { 'soundwave-playlist-order': [owner] } } });
      await act(async () => { await latest.loadSettings(); });
    }
    await act(async () => resolve({ data: { extra_settings: { 'soundwave-playlist-order': ['obsolete'] } } }));
    expect(latest.getExtraSetting('soundwave-playlist-order')).toEqual(['1']);
  });

  it.each(['success', 'failure'])('ignores a late save %s after a different account loads', async outcome => {
    localStorage.setItem('soundwave_data_owner', '1');
    http.get.mockResolvedValueOnce({ data: { extra_settings: {} } });
    await mount();
    let finish!: () => void;
    http.post.mockReturnValueOnce(new Promise((resolve, reject) => {
      finish = () => outcome === 'failure' ? reject(new Error('offline'))
        : resolve({ data: { config: { extra_settings: { 'soundwave-playlist-order': ['private'] } } } });
    }));
    await act(async () => { void latest.updateExtraSetting('soundwave-playlist-order', ['private']); });
    expect(http.post).toHaveBeenCalledOnce();
    localStorage.setItem('soundwave_data_owner', '2');
    http.get.mockResolvedValueOnce({ data: { extra_settings: { 'soundwave-channel-order': ['second'] } } });
    await act(async () => { await latest.loadSettings(); });
    await act(async () => finish());
    expect(latest.settings.extra_settings).toEqual({ 'soundwave-channel-order': ['second'] });
    expect(http.get).toHaveBeenCalledTimes(2);
  });

  it('is off while the real value is still loading, even though the default is on', async () => {
    let answer = (_value: unknown) => undefined as void;
    http.get.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    await mount();
    expect(latest.settings.playback_sync_enabled).toBe(true);
    expect(latest.playbackSyncEnabled).toBe(false);
    await act(async () => answer({ data: { playback_sync_enabled: true, extra_settings: {} } }));
    expect(latest.playbackSyncEnabled).toBe(true);
  });

  it('follows an opted-out account', async () => {
    http.get.mockResolvedValue({ data: { playback_sync_enabled: false, extra_settings: {} } });
    await mount();
    expect(latest.playbackSyncEnabled).toBe(false);
    expect(latest.settings.playback_sync_enabled).toBe(false);
  });

  it('waits for a confirmed opt-in, but stops immediately on opt-out', async () => {
    localStorage.setItem('soundwave_data_owner', '1');
    http.get.mockResolvedValue({ data: { playback_sync_enabled: false } });
    await mount();
    for (const enabled of [true, false]) {
      let confirm!: () => void;
      http.post.mockReturnValueOnce(new Promise(resolve => {
        confirm = () => resolve({ data: { config: { playback_sync_enabled: enabled } } });
      }));
      await act(async () => { void latest.updateSetting('playback_sync_enabled', enabled); });
      expect(latest.settings.playback_sync_enabled).toBe(enabled);
      expect(latest.playbackSyncEnabled).toBe(false);
      await act(async () => confirm());
      expect(latest.playbackSyncEnabled).toBe(enabled);
    }
  });

  it('stays off when settings cannot be loaded', async () => {
    http.get.mockRejectedValue(new Error('not signed in'));
    await mount();
    expect(latest.playbackSyncEnabled).toBe(false);
  });

  it('a field the server omits keeps its default instead of becoming undefined', async () => {
    http.get.mockResolvedValue({ data: { theme: 'dark' } });
    await mount();
    expect(latest.settings.playback_sync_enabled).toBe(true);
    expect(latest.settings.extra_settings).toEqual({});
  });

  it('saving keeps the same merged shape and turning it off takes effect', async () => {
    http.get.mockResolvedValue({ data: { playback_sync_enabled: true, extra_settings: {} } });
    http.post.mockResolvedValue({ data: { config: { playback_sync_enabled: false } } });
    await mount();
    await act(async () => {
      await latest.updateSetting('playback_sync_enabled', false);
    });
    expect(http.post).toHaveBeenCalledWith('/user/config/', { playback_sync_enabled: false });
    expect(latest.playbackSyncEnabled).toBe(false);
    expect(latest.settings.extra_settings).toEqual({});
  });

  it('a failed save puts the real value back', async () => {
    http.get.mockResolvedValue({ data: { playback_sync_enabled: true, extra_settings: {} } });
    http.post.mockRejectedValue(new Error('network down'));
    await mount();
    await act(async () => {
      await latest.updateSetting('playback_sync_enabled', false);
    });
    expect(latest.playbackSyncEnabled).toBe(true);
  });
});
