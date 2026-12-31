import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { DATA_OWNER_KEY, retireAccountRequests } from '../utils/accountRequests';
import { audioCache } from '../utils/audioCache';
import { useIntelligentPrefetch } from './useIntelligentPrefetch';

let root: Root;
const requests: string[] = [];
function Probe({ ids, enabled, accountId }: { ids: string; enabled: boolean; accountId: number }) {
  const queue = [...ids].map(title => ({
    id: title.charCodeAt(0), youtube_id: title, title, duration: 60, file_size: 10, play_count: 0,
  }));
  useIntelligentPrefetch({ enabled, accountId, queue, currentIndex: 0, currentAudio: queue[0], isPlaying: true });
  return null;
}
function render(ids: string, enabled = true, accountId = 1) {
  localStorage.setItem(DATA_OWNER_KEY, String(accountId));
  act(() => root.render(<Probe {...{ ids, enabled, accountId }} />));
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('navigator', { onLine: true, connection: { downlink: 12 } });
  root = createRoot(document.createElement('div'));
  requests.length = 0;
  vi.spyOn(audioCache, 'init').mockResolvedValue(undefined);
  vi.spyOn(audioCache, 'prefetchTrack').mockImplementation(async track => { requests.push(track.title); });
});
afterEach(() => {
  act(() => root.unmount());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  localStorage.removeItem(DATA_OWNER_KEY);
});

it('replaces a cancelled timer at index zero without rescheduling equivalent queues', async () => {
  render('ABC');
  await vi.advanceTimersByTimeAsync(1000);
  render('XYZ');
  await vi.advanceTimersByTimeAsync(1500);
  render('XYZ');
  expect(requests).toEqual([]);
  await vi.advanceTimersByTimeAsync(500);
  render('XYZ');
  await vi.advanceTimersByTimeAsync(2000);
  expect(requests).toEqual(['Y', 'Z']);
});

it('rearms after disable and cancels on unmount', async () => {
  render('ABC');
  render('ABC', false);
  await vi.advanceTimersByTimeAsync(2000);
  expect(requests).toEqual([]);
  render('ABC');
  await vi.advanceTimersByTimeAsync(2000);
  render('DEF');
  act(() => root.render(null));
  await vi.advanceTimersByTimeAsync(2000);
  expect(requests).toEqual(['B', 'C']);
});

it('retires work between requests and schedules the same queue for the next owner', async () => {
  vi.mocked(audioCache.prefetchTrack).mockImplementationOnce(async () => retireAccountRequests());
  render('ABC');
  await vi.advanceTimersByTimeAsync(2000);
  expect(requests).toEqual([]);
  render('ABC', true, 2);
  await vi.advanceTimersByTimeAsync(2000);
  expect(requests).toEqual(['B', 'C']);
});
