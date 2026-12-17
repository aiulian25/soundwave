import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Audio } from '../types';
import { usePlaybackProgressSaving } from './usePlaybackProgressSaving';

const updateProgress = vi.hoisted(() => vi.fn());
vi.mock('../api/client', () => ({ audioAPI: { updateProgress }, getCsrfToken: () => 'token' }));

const track = { id: 1, youtube_id: 'final' } as Audio;
const other = { id: 2, youtube_id: 'next' } as Audio;

describe('saving progress for Continue Listening', () => {
  let root: Root;
  let element: HTMLAudioElement;
  let save: ReturnType<typeof usePlaybackProgressSaving>;
  const audioRef = { current: null as HTMLAudioElement | null };
  const currentTimeRef = { current: 0 };
  const keepalive = vi.fn();

  function Player({ audio, isPlaying }: { audio: Audio, isPlaying: boolean }) {
    save = usePlaybackProgressSaving({ audio, isPlaying, audioRef, currentTimeRef });
    return null;
  }

  const render = (isPlaying: boolean, audio = track) =>
    act(() => root.render(createElement(Player, { audio, isPlaying })));
  const detach = () => {
    audioRef.current = null;
    act(() => root.render(null));
  };

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    root = createRoot(document.createElement('div'));
    element = document.createElement('audio');
    audioRef.current = element;
    currentTimeRef.current = 0;
    vi.useFakeTimers();
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
    updateProgress.mockReset().mockResolvedValue({});
    vi.stubGlobal('fetch', keepalive.mockReset().mockResolvedValue({}));
    render(true);
  });

  afterEach(() => {
    act(() => root.unmount());
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('does not reopen a finished 120-second track after the element detaches', async () => {
    currentTimeRef.current = element.currentTime = 120;
    await save(true);
    detach();
    expect(updateProgress).toHaveBeenCalledWith('final', expect.objectContaining({ position: 120, completed: true }));
    expect(keepalive).not.toHaveBeenCalled();
  });

  it('blocks pause, timer and cleanup even before the completion response arrives', async () => {
    let resolve!: () => void;
    updateProgress.mockReturnValueOnce(new Promise<void>(done => { resolve = done; }));
    currentTimeRef.current = element.currentTime = 120;
    const finished = save(true);
    render(false);
    element.currentTime = 45;
    element.dispatchEvent(new Event('seeked'));
    render(true);
    act(() => vi.advanceTimersByTime(90_000));
    detach();
    resolve();
    await finished;
    expect(updateProgress).toHaveBeenCalledTimes(1);
    expect(keepalive).not.toHaveBeenCalled();
  });

  it('orders a backward seek and detached navigation after an unfinished pause', () => {
    element.currentTime = 80;
    render(false);
    render(true);
    currentTimeRef.current = element.currentTime = 21.8;
    detach();
    const [, pause] = updateProgress.mock.calls[0];
    expect(pause).toMatchObject({ position: 80, completed: false });
    expect(keepalive).toHaveBeenCalledTimes(1);
    const [url, request] = keepalive.mock.calls[0];
    expect(url).toBe('/api/audio/final/progress/');
    expect(request).toMatchObject({ keepalive: true, credentials: 'include', headers: { 'X-CSRFToken': 'token' } });
    const last = JSON.parse(request.body);
    expect(last).toMatchObject({ position: 21, completed: false, writer_id: pause.writer_id, play_number: pause.play_number });
    expect(last.sequence).toBeGreaterThan(pause.sequence);
  });

  it('a late response cannot suppress a save at the same position in a new track', async () => {
    let resolve!: () => void;
    updateProgress.mockReturnValueOnce(new Promise<void>(done => { resolve = done; }));
    element.currentTime = 42;
    const old = save();
    render(true, other);
    resolve();
    await old;
    element.currentTime = 42;
    render(false, other);
    expect(updateProgress).toHaveBeenLastCalledWith('next', expect.objectContaining({ position: 42, completed: false }));
  });

  it('a late completion response cannot delay the first periodic save of a replay', async () => {
    let resolve!: () => void;
    updateProgress.mockReturnValueOnce(new Promise<void>(done => { resolve = done; }));
    element.currentTime = 120;
    const finished = save(true);
    element.currentTime = 0;
    element.dispatchEvent(new Event('play'));
    resolve();
    await finished;
    element.currentTime = 30;
    act(() => vi.advanceTimersByTime(30_000));
    expect(updateProgress).toHaveBeenCalledTimes(2);
    expect(updateProgress).toHaveBeenLastCalledWith('final', expect.objectContaining({ position: 30, completed: false }));
  });

  it('still skips short and offline navigation saves', () => {
    currentTimeRef.current = element.currentTime = 10;
    render(false);
    render(true, other);
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    currentTimeRef.current = element.currentTime = 90;
    render(false, other);
    detach();
    expect(updateProgress).not.toHaveBeenCalled();
    expect(keepalive).not.toHaveBeenCalled();
  });
});
