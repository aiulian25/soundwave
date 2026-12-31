import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Audio } from '../types';
import { audioCache } from './audioCache';

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function select(letters: string, {
  index = 0, shuffle = true, draw = 0, connection = {}, online = true,
} = {}) {
  const queue = Array.from(letters, (title): Audio => ({
    id: title.charCodeAt(0), youtube_id: title, title, duration: 60, file_size: 100, play_count: 0,
  }));
  Object.freeze(queue);
  vi.stubGlobal('navigator', { onLine: online, connection: { downlink: 12, ...connection } });
  const prefetch = vi.spyOn(audioCache, 'prefetchTrack').mockResolvedValue(undefined);
  // A synchronous retry loop would block the test runner's own timeout.
  const random = vi.spyOn(Math, 'random').mockReturnValueOnce(draw).mockImplementation(() => {
    throw new Error('Shuffle prefetch retried the random draw');
  });

  await audioCache.prefetchUpcoming(queue, index, shuffle);
  return {
    tracks: prefetch.mock.calls.map(([track]) => track.title).join(''),
    priorities: prefetch.mock.calls.map(([, priority]) => priority),
    draws: random.mock.calls.length,
  };
}

describe('shuffle prefetch selection', () => {
  it.each(['ABCABC', 'AAAAAA'])('keeps the next three positions of %s when no extra track qualifies', async queue => {
    expect(await select(queue)).toEqual({
      tracks: queue.slice(1, 4), priorities: ['high', 'normal', 'low'], draws: 0,
    });
  });

  it('adds the only eligible sixth track once', async () => {
    expect(await select('ABCABD')).toEqual({
      tracks: 'BCAD', priorities: ['high', 'normal', 'low', 'low'], draws: 1,
    });
  });

  it.each([[0, 'CDDA'], [0.99, 'CDDE']] as const)('samples eligible positions on either side at %s', async (draw, tracks) => {
    expect(await select('ABCDDE', { index: 1, draw })).toMatchObject({ tracks, draws: 1 });
  });

  it.each([
    ['last position', 'ABCDEF', { index: 5 }, ''],
    ['short queue', 'ABCDE', {}, 'BCD'],
    ['shuffle off', 'ABCDEF', { shuffle: false }, 'BCD'],
    ['good network', 'ABCDEF', { connection: { downlink: 5 } }, 'BC'],
    ['moderate network', 'ABCDEF', { connection: { effectiveType: '3g' } }, 'B'],
    ['poor network', 'ABCDEF', { connection: { effectiveType: '2g' } }, ''],
    ['save-data', 'ABCDEF', { connection: { saveData: true } }, ''],
    ['offline', 'ABCDEF', { online: false }, ''],
  ] as const)('preserves normal limits with %s', async (_, queue, options, tracks) => {
    expect(await select(queue, options)).toMatchObject({ tracks, draws: 0 });
  });
});

it('removes the legacy blob store once without touching account imports', async () => {
  const deleteDatabase = vi.fn();
  vi.stubGlobal('indexedDB', { deleteDatabase });
  await audioCache.init();
  await audioCache.init();
  expect(deleteDatabase.mock.calls).toEqual([['soundwave-audio-cache']]);
});
