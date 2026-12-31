import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Audio } from '../types';
import { audioCache, AUDIO_CACHE_CONFIG } from './audioCache';
import { apiBackoffs } from './networkQuality';

const ORIGIN = 'https://soundwave.test';

afterEach(() => {
  localStorage.removeItem('soundwave_data_owner');
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
  apiBackoffs.prefetch.reset();
});

describe('pinned audio is read from the cache every time', () => {
  let audioEntries: Set<string>;
  let apiEntries: Set<string>;

  const fakeCache = (entries: Set<string>) => ({
    match: async (key: string) => (entries.has(key) ? {} : undefined),
    keys: async () => [...entries].map((key) => ({ url: `${ORIGIN}${key}` })),
    delete: async (key: string) => entries.delete(key),
  });

  beforeEach(() => {
    audioEntries = new Set(['/api/audio/X/download/']);
    apiEntries = new Set(['/api/audio/X/lyrics/', '/api/audio/Y/lyrics/']);
    vi.stubGlobal('caches', {
      open: async (name: string) => fakeCache(name === 'soundwave-api-v3' ? apiEntries : audioEntries),
    });
  });

  it('notices eviction after a positive answer', async () => {
    expect(await audioCache.isAvailableOffline('X')).toBe(true);

    audioEntries.clear();

    expect(await audioCache.isAvailableOffline('X')).toBe(false);
  });

  it('lists exactly the tracks present', async () => {
    audioEntries.add('/api/audio/Y/download/');
    audioEntries.add('/api/audio/Z/player/');

    expect(await audioCache.pinnedTrackIds()).toEqual(new Set(['X', 'Y']));
  });

  it('forgets one track\'s lyrics response only', async () => {
    localStorage.setItem('soundwave_data_owner', '1');
    await audioCache.forgetLyricsResponse('X');

    expect([...apiEntries]).toEqual(['/api/audio/Y/lyrics/']);
  });

  it('leaves the next owner’s lyrics alone if the cache opens after switching', async () => {
    localStorage.setItem('soundwave_data_owner', '1');
    const pending = audioCache.forgetLyricsResponse('X');
    localStorage.setItem('soundwave_data_owner', '2');
    await pending;
    expect(apiEntries.has('/api/audio/X/lyrics/')).toBe(true);
  });
});

describe('background audio prefetch', () => {
  const track = (youtubeId: string): Audio => ({
    id: youtubeId.charCodeAt(0), youtube_id: youtubeId, title: youtubeId,
    file_path: `${youtubeId}.m4a`, duration: 60, file_size: 100, play_count: 0,
  });
  const prefetch = (id: string) => audioCache.prefetchTrack(track(id), 'high');
  const pinned = vi.fn<() => Promise<Response | undefined>>();
  const stream = vi.fn<() => Promise<Response | undefined>>();
  const post = vi.fn<(_: unknown, ports: MessagePort[]) => void>();

  beforeEach(() => {
    pinned.mockReset().mockResolvedValue(undefined);
    stream.mockReset().mockResolvedValue(undefined);
    post.mockReset().mockImplementation((_, [port]) => port.postMessage({ success: true }));
    vi.stubGlobal('caches', {
      open: async (name: string) => ({ match: name === 'soundwave-audio-v3' ? pinned : stream }),
    });
    vi.stubGlobal('navigator', { onLine: true, serviceWorker: { controller: { postMessage: post } } });
  });

  it.each(['B', 'A'])('bounds simultaneous requests for A and %s and immediately admits a retry', async (second) => {
    let active = 0;
    let peak = 0;
    post.mockImplementation((_, [port]) => {
      peak = Math.max(peak, ++active);
      // Let all same-turn cache misses reach the worker before replying.
      setTimeout(() => {
        active--;
        port.postMessage({ success: true });
      }, 0);
    });

    await Promise.all([prefetch('A'), prefetch(second)]);
    expect(peak).toBeLessThanOrEqual(AUDIO_CACHE_CONFIG.maxConcurrentPrefetch);
    expect(pinned).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledOnce();
    expect(post.mock.calls[0][0]).toEqual({ type: 'PREFETCH_STREAM', url: '/media/A.m4a' });

    await prefetch(second);
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[1][0]).toEqual({ type: 'PREFETCH_STREAM', url: `/media/${second}.m4a` });
  });

  it('releases the slot after a pinned hit or an already cached stream', async () => {
    pinned.mockResolvedValueOnce(new Response('pinned'));
    await prefetch('A');
    expect(stream).not.toHaveBeenCalled();
    stream.mockResolvedValueOnce(new Response('stream'));
    await prefetch('A');
    expect(stream).toHaveBeenCalledOnce();
    expect(post).not.toHaveBeenCalled();

    await prefetch('A');
    expect(post).toHaveBeenCalledOnce();
  });

  it('releases the slot if stream URL resolution rejects', async () => {
    const failure = new Error('offline');
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(failure));
    const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    await audioCache.prefetchTrack({ ...track('A'), file_path: undefined }, 'high');
    expect(logged).toHaveBeenCalledWith(expect.any(String), failure);
    expect(post).not.toHaveBeenCalled();

    await prefetch('A');
    expect(post).toHaveBeenCalledOnce();
  });

  it('respects backoff after a failed worker reply and retries when it expires', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.spyOn(Math, 'random').mockReturnValue(0.5);
    post.mockImplementationOnce((_, [port]) => port.postMessage({ success: false }));
    await prefetch('A');
    await prefetch('B');
    expect(post).toHaveBeenCalledOnce();

    vi.setSystemTime(Date.now() + 5749);
    await prefetch('A');
    expect(post).toHaveBeenCalledOnce();
    vi.setSystemTime(Date.now() + 1);
    await prefetch('A');
    expect(post).toHaveBeenCalledTimes(2);
    expect(apiBackoffs.prefetch.getFailureCount()).toBe(0);
  });
});

describe('stream cache management', () => {
  it('rejects blocked storage rather than reporting an empty cache or a successful clear', async () => {
    vi.stubGlobal('caches', undefined);
    await expect(audioCache.getCacheStats()).rejects.toThrow();
    await expect(audioCache.clearCache()).rejects.toThrow();
  });

  it('propagates rejected reads and deletes and never targets pins', async () => {
    const denied = new Error('denied');
    const remove = vi.fn().mockRejectedValue(denied);
    vi.stubGlobal('caches', { open: vi.fn().mockRejectedValue(denied), delete: remove });
    await expect(audioCache.getCacheStats()).rejects.toBe(denied);
    await expect(audioCache.clearCache()).rejects.toBe(denied);
    expect(remove.mock.calls).toEqual([['soundwave-stream-v1']]);
  });

  it('clears streams idempotently, preserves downloads and distinguishes unknown sizes', async () => {
    const names = new Set(['soundwave-stream-v1', 'soundwave-audio-v3']);
    let length: string | null = null;
    vi.stubGlobal('caches', {
      open: async (name: string) => ({
        keys: async () => names.has(name) ? ['file'] : [],
        match: async () => ({ headers: { get: () => length } }),
      }),
      delete: async (name: string) => names.delete(name),
    });
    expect(await audioCache.getCacheStats()).toEqual({ count: 1, totalSize: null });
    length = '256';
    expect(await audioCache.getCacheStats()).toEqual({ count: 1, totalSize: 256 });
    await audioCache.clearCache();
    await audioCache.clearCache();
    expect([...names]).toEqual(['soundwave-audio-v3']);
    expect(await audioCache.getCacheStats()).toEqual({ count: 0, totalSize: 0 });
  });
});
