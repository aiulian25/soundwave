import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Audio } from '../types';
import { audioCache, AUDIO_CACHE_CONFIG } from './audioCache';
import { apiBackoffs } from './networkQuality';

const ORIGIN = 'https://soundwave.test';

afterEach(() => {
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
    await audioCache.forgetLyricsResponse('X');

    expect([...apiEntries]).toEqual(['/api/audio/Y/lyrics/']);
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
    post.mockImplementationOnce((_, [port]) => port.postMessage({ success: false }));
    await prefetch('A');
    await prefetch('B');
    expect(post).toHaveBeenCalledOnce();

    vi.setSystemTime(Date.now() + 5000);
    await prefetch('A');
    expect(post).toHaveBeenCalledTimes(2);
    expect(apiBackoffs.prefetch.getFailureCount()).toBe(0);
  });
});
