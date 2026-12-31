import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsProvider, useSettings } from '../context/SettingsContext';
import type { Audio } from '../types';
import Player from './Player';
import { audioAPI } from '../api/client';

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('../api/client', () => ({ default: http, audioAPI: { get: vi.fn(), getPlayer: async () => ({ data: {} }) } }));
vi.mock('../utils/offlineStorage', () => ({ offlineStorage: {} }));
vi.mock('../utils/pwa', () => ({ pwaManager: {} }));
vi.mock('../utils/audioCache', () => ({ audioCache: {} }));
vi.mock('../hooks/useStreamUrl', () => ({ useStreamUrl: () => ({ loadingStream: true, streamUrl: '' }) }));
vi.mock('../context/AchievementNotificationContext', () => ({ useAchievementNotification: () => ({}) }));
vi.mock('../context/RadioContext', () => ({ useRadio: () => ({}) }));
vi.mock('../context/EqualizerContext', () => ({ useEqualizer: () => ({ enabled: false }) }));
vi.mock('../context/SleepTimerContext', () => ({
  useSleepTimer: () => ({ timerState: {}, getFadeVolume: () => 1, shouldStop: () => false }),
}));
vi.mock('./EqualizerDialog', () => ({ default: () => null }));
vi.mock('./WaveformSeekBar', () => ({ default: () => null }));

const track = { id: 1, title: 'Local file', duration: 60 } as Audio;
function ReadyPlayer() {
  const { confirmedSettings } = useSettings();
  return confirmedSettings ? <Player audio={track} isPlaying={false} setIsPlaying={vi.fn()} /> : null;
}

describe('player volume writes across account changes', () => {
  let host: HTMLElement;
  let root: Root;

  beforeEach(async () => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.useFakeTimers();
    localStorage.setItem('soundwave_data_owner', '1');
    const config = { volume: 80, visualizer_enabled: false };
    http.get.mockResolvedValue({ data: config });
    http.post.mockImplementation((_, edit) => Promise.resolve({ data: { config: { ...config, ...edit } } }));
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
    await act(async () => root.render(<SettingsProvider><ReadyPlayer /></SettingsProvider>));
  });

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    localStorage.clear();
    vi.clearAllMocks();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  function lowerVolume() {
    const slider = host.querySelector<HTMLInputElement>('input[type="range"]')!;
    act(() => { slider.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageDown', bubbles: true })); });
    return slider.valueAsNumber;
  }

  it('keeps confirmed split chapters over an older detail read and ignores other tracks', async () => {
    let finish!: () => void;
    vi.mocked(audioAPI.get).mockImplementationOnce(() => new Promise(resolve => {
      finish = () => resolve({ data: { chapters: [] } } as Awaited<ReturnType<typeof audioAPI.get>>);
    }));
    const mix = { ...track, id: 2, youtube_id: 'mix' };
    await act(async () => root.render(
      <SettingsProvider><Player audio={mix} isPlaying={false} setIsPlaying={vi.fn()} /></SettingsProvider>,
    ));
    const chapters = [{ title: 'First', start: 0, end: 30 }, { title: 'Next', start: 30, end: 60 }];
    const split = (id: number) => act(() => {
      window.dispatchEvent(new CustomEvent('soundwave:track-split', { detail: { ...mix, id, chapters } }));
    });
    split(3);
    expect(host.textContent).not.toContain('player.chapters.title (2)');
    split(2);
    await act(async () => finish());
    expect(host.textContent).toContain('player.chapters.title (2)');
  });

  it('saves only the last volume after 300 ms for the same account', async () => {
    expect(lowerVolume()).toBe(70);
    vi.advanceTimersByTime(200);
    expect(lowerVolume()).toBe(60);
    vi.advanceTimersByTime(299);
    expect(http.post).not.toHaveBeenCalled();
    await act(async () => { vi.advanceTimersByTime(1); });
    expect(http.post).toHaveBeenCalledOnce();
    expect(http.post).toHaveBeenCalledWith('/user/config/', { volume: 60 });
  });

  it('cancels a queued change on player unmount even if the settings provider survives', async () => {
    expect(lowerVolume()).toBe(70);
    vi.advanceTimersByTime(299);
    act(() => root.render(<SettingsProvider>{null}</SettingsProvider>));
    await act(async () => { vi.advanceTimersByTime(300); });
    expect(http.post).not.toHaveBeenCalled();
  });

  it.each([['soundwave_data_owner', '2'], ['soundwave_pending_logout', 'logout']])(
    'drops a queued change when %s changes before React unmounts the player',
    async (key, value) => {
      expect(lowerVolume()).toBe(70);
      localStorage.setItem(key, value);
      await act(async () => { vi.advanceTimersByTime(300); });
      expect(http.post).not.toHaveBeenCalled();
    },
  );
});
