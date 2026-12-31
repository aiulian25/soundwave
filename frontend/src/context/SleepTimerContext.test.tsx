import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { SleepTimerProvider, useSleepTimer } from './SleepTimerContext';

let timer: ReturnType<typeof useSleepTimer>;
let root: ReturnType<typeof createRoot>;
const settings = { minutes: 1, songs: 2, fadeOut: true, fadeDuration: 30 };

function Probe() {
  timer = useSleepTimer();
  return null;
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.useFakeTimers();
  root = createRoot(document.createElement('div'));
  act(() => root.render(<SleepTimerProvider><Probe /></SleepTimerProvider>));
});

afterEach(() => {
  act(() => root.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it.each(['songs', 'endOfTrack'] as const)('counts actual endings without a fade in %s', mode => {
  act(() => timer.startTimer({ ...settings, mode }));
  act(() => { vi.advanceTimersByTime(90000); });
  expect(timer.timerState.fadeOut).toBe(false);
  expect(timer.getFadeVolume()).toBe(1);
  if (mode === 'songs') act(() => { expect(timer.onSongEnded()).toBe(false); });
  act(() => { expect(timer.onSongEnded()).toBe(true); });
  expect(timer.timerState.isActive).toBe(false);
  expect(timer.getFadeVolume()).toBe(1);
});

it('restores output and clears the deadline on cancellation', () => {
  act(() => timer.startTimer({ ...settings, mode: 'minutes' }));
  act(() => { vi.advanceTimersByTime(45000); });
  expect(timer.getFadeVolume()).toBeCloseTo(0.75);
  act(() => timer.stopTimer());
  act(() => { vi.advanceTimersByTime(30000); });
  expect(timer.shouldStop()).toBe(false);
  expect(timer.getFadeVolume()).toBe(1);
});
