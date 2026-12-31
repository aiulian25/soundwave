import { act, createElement, createRef } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Audio } from '../types';

const playback = vi.hoisted(() => ({
  visualizerOn: false,
  equalizerOn: false,
  normalization: { enabled: true, targetLufs: -14 } as { enabled: boolean; targetLufs: number },
  // One array kept across renders, as the equalizer context keeps a restored preset.
  equalizerGains: Array(10).fill(0) as number[],
}));

vi.mock('../context/EqualizerContext', () => ({
  useEqualizer: () => ({ enabled: playback.equalizerOn, gains: playback.equalizerGains }),
}));
vi.mock('../context/SettingsContext', () => ({
  useSettings: () => ({
    settings: { visualizer_enabled: playback.visualizerOn, extra_settings: playback.normalization },
    getExtraSetting: (key: string, fallback: unknown) => (key === 'normalization' ? playback.normalization : fallback),
  }),
}));
vi.mock('../utils/wakeLock', () => ({ requestWakeLock: vi.fn().mockResolvedValue(undefined), releaseWakeLock: vi.fn() }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { currentTrackLoudness, usePlayerAudioGraph } = await import('./usePlayerAudioGraph');

const SIX_DB_UP = 1.99526;
const TWELVE_DB_UP = 3.98107;
const UNITY = 1;
const MEASURED_LUFS = -20;
const TRACK = { id: 1, youtube_id: 'track_one01', title: 'One' } as Audio;
const OTHER_TRACK = { id: 2, youtube_id: 'track_two02', title: 'Two' } as Audio;

/** Web Audio as far as the hook uses it, recording the gain the player asks for. */
const audioContexts: FakeAudioContext[] = [];
class FakeAudioContext {
  state = 'running';
  currentTime = 0;
  destination = {};
  requestedGain = UNITY;
  filters: Array<{ gain: { value: number } }> = [];

  constructor() {
    audioContexts.push(this);
  }

  node() {
    return { connect: vi.fn(), disconnect: vi.fn(), gain: { value: 0 }, frequency: { value: 0 }, Q: { value: 0 } };
  }

  createMediaElementSource = () => this.node();
  createBiquadFilter = () => {
    const filter = this.node();
    this.filters.push(filter);
    return filter;
  };
  createAnalyser = () => ({ ...this.node(), frequencyBinCount: 32 });
  createGain = () => ({
    ...this.node(),
    gain: {
      value: UNITY,
      setTargetAtTime: (gain: number) => {
        this.requestedGain = gain;
      },
    },
  });
  close = () => Promise.resolve();
}

describe('loudness normalization in the player', () => {
  let root: Root;
  const audioRef = createRef<HTMLAudioElement>();
  const playerContainerRef = createRef<HTMLDivElement>();

  function Player({ audio, loudnessLufs }: { audio: Audio; loudnessLufs: number | null | undefined }) {
    usePlayerAudioGraph({
      audioRef, playerContainerRef, audio, loudnessLufs, streamUrl: `/media/${audio.id}`, loadingStream: false, isPlaying: true,
    });
    return createElement('audio', { ref: audioRef });
  }
  const render = (audio: Audio, loudnessLufs: number | null | undefined) =>
    act(async () => {
      root.render(createElement(Player, { audio, loudnessLufs }));
    });
  /** The graph is built a moment after playback starts, not during the render that asks for it. */
  const letTheGraphBuild = () =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(200);
    });
  const play = async (audio: Audio, loudnessLufs: number | null | undefined) => {
    await render(audio, loudnessLufs);
    await letTheGraphBuild();
  };
  const requestedGain = () => audioContexts[0].requestedGain;

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    vi.stubGlobal('AudioContext', FakeAudioContext);
    vi.stubGlobal('requestIdleCallback', (work: () => void) => setTimeout(work, 0));
    audioContexts.length = 0;
    Object.assign(playback, {
      visualizerOn: false,
      equalizerOn: false,
      normalization: { enabled: true, targetLufs: -14 },
      equalizerGains: Array(10).fill(0),
    });
    root = createRoot(document.createElement('div'));
  });

  afterEach(() => {
    act(() => root.unmount());
    vi.useRealTimers();
  });

  it('closes the graph and releases the playback lock on actual unmount', async () => {
    const { releaseWakeLock, requestWakeLock } = await import('../utils/wakeLock');
    vi.mocked(requestWakeLock).mockClear();
    await play(TRACK, MEASURED_LUFS);
    expect(requestWakeLock).toHaveBeenCalled();
    const close = vi.spyOn(audioContexts[0], 'close');
    vi.mocked(releaseWakeLock).mockClear();
    act(() => root.render(null));
    expect(close).toHaveBeenCalledOnce();
    expect(releaseWakeLock).toHaveBeenCalledOnce();
  });

  it('raises a quiet track to the target with the equalizer and visualizer both off', async () => {
    await play(TRACK, MEASURED_LUFS);

    expect(audioContexts.length).toBe(1);
    expect(requestedGain()).toBeCloseTo(SIX_DB_UP, 4);
  });

  it.each([
    ['normalization is off', { enabled: false, targetLufs: -14 }, MEASURED_LUFS],
    ['the track was never measured', { enabled: true, targetLufs: -14 }, null],
    ['the track is already at the target', { enabled: true, targetLufs: -14 }, -14],
  ])('leaves playback on the native path when %s', async (_, normalization, loudnessLufs) => {
    playback.normalization = normalization;

    await play(TRACK, loudnessLufs);

    expect(audioContexts.length).toBe(0);
  });

  it('applies a loudness reading that arrives after the track has started', async () => {
    await play(TRACK, undefined);
    expect(audioContexts.length).toBe(0);

    await play(TRACK, MEASURED_LUFS);

    expect(audioContexts.length).toBe(1);
    expect(requestedGain()).toBeCloseTo(SIX_DB_UP, 4);
  });

  it('returns to unity for an unmeasured track that follows a normalized one', async () => {
    await play(TRACK, MEASURED_LUFS);

    await play(OTHER_TRACK, null);

    expect(audioContexts.length).toBe(1);
    expect(requestedGain()).toBe(UNITY);
  });

  it('never raises a track by more than twelve decibels', async () => {
    await play(TRACK, -60);

    expect(requestedGain()).toBeCloseTo(TWELVE_DB_UP, 4);
  });

  it('still normalizes on a graph the equalizer built', async () => {
    playback.equalizerOn = true;

    await play(TRACK, MEASURED_LUFS);

    expect(audioContexts.length).toBe(1);
    expect(requestedGain()).toBeCloseTo(SIX_DB_UP, 4);
  });
});

describe('the equalizer in the player', () => {
  let root: Root;
  const audioRef = createRef<HTMLAudioElement>();
  const playerContainerRef = createRef<HTMLDivElement>();
  const SAVED_PRESET = [6, 5, 4, 3, 2, 1, 0, -1, -2, -3];
  const EDITED_PRESET = [1, 1, 2, 2, 3, 3, 4, 4, 5, 5];
  const FLAT = Array(10).fill(0);

  function Player({ audio }: { audio: Audio }) {
    usePlayerAudioGraph({
      audioRef, playerContainerRef, audio, loudnessLufs: null, streamUrl: `/media/${audio.id}`, loadingStream: false, isPlaying: true,
    });
    return createElement('audio', { ref: audioRef });
  }
  const render = (audio: Audio = TRACK) =>
    act(async () => {
      root.render(createElement(Player, { audio }));
    });
  const letTheGraphBuild = () =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(200);
    });
  const filterGains = () => audioContexts[0].filters.map((filter) => filter.gain.value);

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    vi.stubGlobal('AudioContext', FakeAudioContext);
    vi.stubGlobal('requestIdleCallback', (work: () => void) => setTimeout(work, 0));
    audioContexts.length = 0;
    Object.assign(playback, {
      visualizerOn: false,
      equalizerOn: true,
      normalization: { enabled: false, targetLufs: -14 },
      equalizerGains: SAVED_PRESET,
    });
    root = createRoot(document.createElement('div'));
  });

  afterEach(() => {
    act(() => root.unmount());
    vi.useRealTimers();
  });

  it('applies a restored preset to all ten filters without any edit', async () => {
    await render();
    await letTheGraphBuild();

    expect(filterGains()).toEqual(SAVED_PRESET);
  });

  it('uses the latest gains when they are edited before the filters exist', async () => {
    await render();
    playback.equalizerGains = EDITED_PRESET;
    await render();
    await letTheGraphBuild();

    expect(filterGains()).toEqual(EDITED_PRESET);
  });

  it('goes flat when switched off and back to the preset when switched on again', async () => {
    await render();
    await letTheGraphBuild();

    playback.equalizerOn = false;
    await render();
    expect(filterGains()).toEqual(FLAT);

    playback.equalizerOn = true;
    await render();
    expect(filterGains()).toEqual(SAVED_PRESET);
  });

  it('keeps one set of filters across track changes', async () => {
    await render(TRACK);
    await letTheGraphBuild();

    await render(OTHER_TRACK);
    await letTheGraphBuild();

    expect(audioContexts.length).toBe(1);
    expect(filterGains()).toEqual(SAVED_PRESET);
  });
});

describe('which loudness belongs to the playing track', () => {
  it('prefers the details fetched for this track over the list copy', () => {
    const details = { youtube_id: TRACK.youtube_id, loudness_lufs: MEASURED_LUFS };

    expect(currentTrackLoudness(TRACK, details)).toBe(MEASURED_LUFS);
  });

  it('ignores details that were fetched for another track', () => {
    const details = { youtube_id: OTHER_TRACK.youtube_id, loudness_lufs: MEASURED_LUFS };

    expect(currentTrackLoudness({ ...TRACK, loudness_lufs: -9 }, details)).toBe(-9);
    expect(currentTrackLoudness(TRACK, details)).toBeUndefined();
  });

  it('uses the list copy until details arrive', () => {
    expect(currentTrackLoudness({ ...TRACK, loudness_lufs: -9 }, null)).toBe(-9);
  });
});
