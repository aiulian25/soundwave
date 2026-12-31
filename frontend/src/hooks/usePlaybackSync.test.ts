import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DATA_OWNER_KEY, retireAccountRequests } from '../utils/accountRequests';

const api = vi.hoisted(() => ({ syncPlayback: vi.fn(), getQueue: vi.fn(), getSession: vi.fn() }));
vi.mock('../api/client', () => ({ playbackSyncAPI: api, getCsrfToken: () => 'csrf-token' }));

import {
  deviceId,
  keepaliveReportBody,
  loadResumedQueue,
  queueToSync,
  usePlaybackResume,
  usePlaybackSyncWriter,
  useRemotePlayback,
  type PlaybackSession,
} from './usePlaybackSync';
import type { Audio } from '../types';

const DELAY_MS = 3000;
const INTERVAL_MS = 15000;
const REMOTE_POLL_MS = 15000;
const TRACK = { youtube_id: 'track-one', duration: 100 } as Audio;
const OTHER_TRACK = { youtube_id: 'track-two', duration: 50 } as Audio;
// What browsers allow for the bodies of keepalive requests still in flight.
const KEEPALIVE_LIMIT_BYTES = 64 * 1024;
const QUEUE_LIMIT = 5000;
const YOUTUBE_ID_LENGTH = 11;
const LONGEST_ID_LENGTH = 50;
const bytesOf = (text: string) => new TextEncoder().encode(text).length;
const queueOfIds = (total: number, idLength: number) =>
  Array.from({ length: total }, (_, index) => String(index).padStart(idLength, 'x'));

type WriterProps = Parameters<typeof usePlaybackSyncWriter>[0];

function Writer(props: WriterProps) {
  usePlaybackSyncWriter(props);
  return null;
}

describe('writing playback state', () => {
  let root: Root;
  const positionRef = { current: 42 };
  const baseProps: WriterProps = {
    enabled: true,
    audio: TRACK,
    isPlaying: true,
    queue: [TRACK],
    queueIndex: 0,
    volume: 80,
    positionRef,
  };

  const render = (props: Partial<WriterProps> = {}) =>
    act(() => root.render(createElement(Writer, { ...baseProps, ...props })));
  const advance = (ms: number) => act(() => vi.advanceTimersByTime(ms));

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    vi.useFakeTimers();
    api.syncPlayback.mockReset().mockResolvedValue({});
    root = createRoot(document.createElement('div'));
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
  });

  afterEach(() => {
    act(() => root.unmount());
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('writes once after the delay, with the latest position', () => {
    render();
    positionRef.current = 55;
    advance(DELAY_MS - 1);
    expect(api.syncPlayback).not.toHaveBeenCalled();
    advance(1);
    expect(api.syncPlayback).toHaveBeenCalledOnce();
    expect(api.syncPlayback.mock.calls[0][0]).toMatchObject({ youtube_id: 'track-one', position: 55, is_playing: true });
  });

  it('preserves the selected duplicate after omitting a local-only queue entry', () => {
    render({ queue: [TRACK, { ...TRACK, youtube_id: '' }, TRACK], queueIndex: 2 });
    advance(DELAY_MS);
    expect(api.syncPlayback.mock.calls[0][0]).toMatchObject({
      queue_youtube_ids: ['track-one', 'track-one'], queue_index: 1,
    });
  });

  it('closing the tab reports the stop at once, keeping the queue', () => {
    const sent = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('fetch', sent);
    render({ queue: [TRACK, OTHER_TRACK], queueIndex: 1 });

    act(() => { window.dispatchEvent(new Event('pagehide')); });

    expect(sent).toHaveBeenCalledOnce();
    const [, request] = sent.mock.calls[0];
    expect(request.keepalive).toBe(true);
    expect(request.headers['X-CSRFToken']).toBe('csrf-token');
    expect(JSON.parse(request.body)).toMatchObject({
      is_playing: false,
      queue_youtube_ids: ['track-one', 'track-two'],
      queue_index: 1,
    });
    vi.unstubAllGlobals();
  });

  it('closing the tab with the longest queue still sends a report the browser accepts', () => {
    const sent = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('fetch', sent);
    const queue = queueOfIds(QUEUE_LIMIT, YOUTUBE_ID_LENGTH).map((youtube_id) => ({ youtube_id, duration: 100 }) as Audio);
    const playing = 2600;
    render({ audio: queue[playing], queue, queueIndex: playing });

    act(() => { window.dispatchEvent(new Event('pagehide')); });

    const body = sent.mock.calls[0][1].body as string;
    const report = JSON.parse(body);
    expect(bytesOf(body)).toBeLessThan(KEEPALIVE_LIMIT_BYTES);
    expect(report.is_playing).toBe(false);
    expect(report.queue_youtube_ids[report.queue_index]).toBe(queue[playing].youtube_id);
    vi.unstubAllGlobals();
  });

  it('a regular write still carries the whole queue, up to its limit', () => {
    const queue = queueOfIds(QUEUE_LIMIT, YOUTUBE_ID_LENGTH).map((youtube_id) => ({ youtube_id, duration: 100 }) as Audio);
    render({ audio: queue[0], queue, queueIndex: 0 });

    advance(DELAY_MS);

    expect(api.syncPlayback.mock.calls[0][0].queue_youtube_ids).toHaveLength(QUEUE_LIMIT);
  });

  it('closing a paused tab sends nothing extra', () => {
    const sent = vi.fn();
    vi.stubGlobal('fetch', sent);
    render({ isPlaying: false });

    act(() => { window.dispatchEvent(new Event('pagehide')); });

    expect(sent).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });

  it('keeps writing while playing', () => {
    render();
    advance(DELAY_MS + 2 * INTERVAL_MS);
    expect(api.syncPlayback).toHaveBeenCalledTimes(3);
  });

  it('writes the paused state once, then stops', () => {
    render({ isPlaying: false });
    advance(DELAY_MS + 3 * INTERVAL_MS);
    expect(api.syncPlayback).toHaveBeenCalledOnce();
    expect(api.syncPlayback.mock.calls[0][0].is_playing).toBe(false);
  });

  it('writes nothing at all when disabled, across play, pause and track changes', () => {
    render({ enabled: false });
    render({ enabled: false, isPlaying: false });
    render({ enabled: false, audio: OTHER_TRACK });
    advance(DELAY_MS + 3 * INTERVAL_MS);
    expect(api.syncPlayback).not.toHaveBeenCalled();
  });

  it('opting out cancels a write that was already pending', () => {
    render();
    advance(DELAY_MS - 1);
    render({ enabled: false });
    advance(DELAY_MS + INTERVAL_MS);
    expect(api.syncPlayback).not.toHaveBeenCalled();
  });

  it('a pending pause write is cancelled by opting out', () => {
    render({ isPlaying: false });
    render({ isPlaying: false, enabled: false });
    advance(DELAY_MS * 2);
    expect(api.syncPlayback).not.toHaveBeenCalled();
  });

  it('losing the track, as logout does, cancels everything', () => {
    render();
    render({ audio: null });
    advance(DELAY_MS + INTERVAL_MS);
    expect(api.syncPlayback).not.toHaveBeenCalled();
  });

  it('unmounting cancels everything', () => {
    render();
    act(() => root.unmount());
    root = createRoot(document.createElement('div'));
    advance(DELAY_MS + INTERVAL_MS);
    expect(api.syncPlayback).not.toHaveBeenCalled();
  });

  it('changing track restarts the delay, so only the new track is written', () => {
    render();
    advance(DELAY_MS - 1);
    render({ audio: OTHER_TRACK });
    advance(DELAY_MS);
    expect(api.syncPlayback).toHaveBeenCalledOnce();
    expect(api.syncPlayback.mock.calls[0][0].youtube_id).toBe('track-two');
  });

  it('writes nothing while offline', () => {
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    render();
    advance(DELAY_MS + INTERVAL_MS);
    expect(api.syncPlayback).not.toHaveBeenCalled();
  });

  it('a failed write is not an unhandled error', async () => {
    api.syncPlayback.mockRejectedValue(new Error('network down'));
    render();
    advance(DELAY_MS);
    await act(async () => {
      await Promise.resolve();
    });
    expect(api.syncPlayback).toHaveBeenCalledOnce();
  });
});

describe('the saved queue', () => {
  const ids = (total: number) => Array.from({ length: total }, (_, index) => `id-${index}`);

  it('is sent whole when it fits', () => {
    const queue = ids(100);
    expect(queueToSync(queue, 73)).toEqual({ ids: queue, index: 73 });
  });

  it.each([
    ['near the start', 10],
    ['in the middle', 6000],
    ['near the end', 11999],
  ])('longer than the limit keeps the current track %s', (_label, index) => {
    const queue = ids(12000);
    const saved = queueToSync(queue, index);
    expect(saved.ids).toHaveLength(5000);
    expect(saved.ids[saved.index]).toBe(`id-${index}`);
  });
});

describe('a report sent as the page closes', () => {
  const reportWith = (ids: string[], index: number) => ({
    youtube_id: ids[index], position: 12, duration: 200, is_playing: false, volume: 80,
    queue_youtube_ids: ids, queue_index: index, device_id: 'device_1700000000000_abcdefg', device_name: 'Linux',
  });

  it('is sent as it is when it already fits', () => {
    const report = reportWith(queueOfIds(4000, YOUTUBE_ID_LENGTH), 3999);

    expect(keepaliveReportBody(report)).toBe(JSON.stringify(report));
  });

  it.each([
    ['at the start', 0],
    ['in the middle', 2500],
    ['at the end', QUEUE_LIMIT - 1],
  ])('too large to send is narrowed around the current track %s', (_label, index) => {
    const ids = queueOfIds(QUEUE_LIMIT, LONGEST_ID_LENGTH);

    const body = keepaliveReportBody(reportWith(ids, index));

    const narrowed = JSON.parse(body);
    expect(bytesOf(body)).toBeLessThan(KEEPALIVE_LIMIT_BYTES);
    expect(narrowed.queue_youtube_ids.length).toBeGreaterThan(1000);
    expect(narrowed.queue_youtube_ids[narrowed.queue_index]).toBe(ids[index]);
    expect(narrowed).toMatchObject({ youtube_id: ids[index], position: 12, is_playing: false, volume: 80 });
  });

  it('keeps as many tracks as the limit allows', () => {
    const ids = queueOfIds(QUEUE_LIMIT, YOUTUBE_ID_LENGTH);

    const body = keepaliveReportBody(reportWith(ids, 0));

    expect(JSON.parse(body).queue_youtube_ids.length).toBeGreaterThan(4000);
    expect(bytesOf(body)).toBeGreaterThan(KEEPALIVE_LIMIT_BYTES - 6 * 1024);
  });
});

describe('resuming the queue', () => {
  beforeEach(() => {
    api.getQueue.mockReset();
  });

  it('uses the server order and index, and reports what was unavailable', async () => {
    api.getQueue.mockResolvedValue({ data: { data: [OTHER_TRACK, TRACK], index: 1, missing: 3 } });
    expect(await loadResumedQueue(TRACK)).toEqual({ tracks: [OTHER_TRACK, TRACK], index: 1, missing: 3 });
  });

  it('falls back to the current track if the queue does not contain it', async () => {
    api.getQueue.mockResolvedValue({ data: { data: [OTHER_TRACK], index: null, missing: 0 } });
    expect(await loadResumedQueue(TRACK)).toEqual({ tracks: [TRACK], index: 0, missing: 0 });
  });

  it('still reports missing tracks when nothing could be restored', async () => {
    api.getQueue.mockResolvedValue({ data: { data: [], index: null, missing: 4 } });
    expect(await loadResumedQueue(TRACK)).toEqual({ tracks: [TRACK], index: 0, missing: 4 });
  });

  it('falls back to the current track if the request fails', async () => {
    api.getQueue.mockRejectedValue(new Error('network down'));
    expect(await loadResumedQueue(TRACK)).toEqual({ tracks: [TRACK], index: 0, missing: 0 });
  });
});

describe('the login that owns a resume offer', () => {
  let root: Root;
  let resume: ReturnType<typeof usePlaybackResume>;
  let remote: PlaybackSession | null;
  const response = (title: string, live = false) => ({
    data: { has_session: true, session: {
      audio_details: { title }, is_live: live, device_id: 'elsewhere', device_name: title + ' device',
    } },
  });
  function Probe({ owner, enabled }: { owner: string | null; enabled: boolean }) {
    resume = usePlaybackResume(owner, enabled);
    remote = useRemotePlayback(!!resume.account, resume.account);
    return null;
  }
  const render = (owner: string | null, enabled = true) =>
    act(async () => root.render(createElement(Probe, { owner, enabled })));

  beforeEach(() => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    localStorage.setItem(DATA_OWNER_KEY, '1');
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    api.getSession.mockReset();
    root = createRoot(document.createElement('div'));
  });
  afterEach(() => {
    act(() => root.unmount());
    localStorage.removeItem(DATA_OWNER_KEY);
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('keeps a new offer when the old login returns late, even for the same account ID', async () => {
    let release!: () => void;
    api.getSession.mockReturnValue(new Promise(resolve => { release = () => resolve(response('old')); }));
    await render('1');
    expect(api.getSession).toHaveBeenCalled();
    const first = resume.account!;
    retireAccountRequests();
    await render(null);
    api.getSession.mockResolvedValue(response('new'));
    await render('1');
    expect(resume.session?.audio_details?.title).toBe('new');
    await act(async () => release());
    expect(first.signal.aborted).toBe(true);
    expect(resume.session?.audio_details?.title).toBe('new');
  });

  it('drops live device details and does not poll until the new owner allows it', async () => {
    api.getSession.mockResolvedValue(response('first', true));
    await render('1');
    expect(remote?.device_name).toBe('first device');
    expect(resume.session).toBeNull();
    retireAccountRequests();
    localStorage.setItem(DATA_OWNER_KEY, '2');
    api.getSession.mockClear();
    await render(null);
    await render('1');
    await render('2', false);
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    expect(remote).toBeNull();
    expect(api.getSession).not.toHaveBeenCalled();
    api.getSession.mockResolvedValue(response('second', true));
    await render('2');
    expect(remote?.device_name).toBe('second device');
  });

  it('discards pending responses on opt-out and does not reopen the login dialog on opt-in', async () => {
    let release!: () => void;
    api.getSession.mockReturnValue(new Promise(resolve => { release = () => resolve(response('old')); }));
    await render('1');
    const original = resume.account!;
    await render('1', false);
    api.getSession.mockResolvedValue(response('saved'));
    await render('1');
    await act(async () => release());
    expect(original.isCurrent()).toBe(false);
    expect(resume.account?.isCurrent()).toBe(true);
    expect(resume.session).toBeNull();
    expect(remote).toBeNull();
  });
});

describe('seeing what another device plays', () => {
  let root: Root;
  let seen: PlaybackSession | null;
  const session = (overrides: Partial<PlaybackSession>) =>
    ({ youtube_id: 'track-one', is_live: true, device_id: 'device_elsewhere', device_name: 'Mac', ...overrides }) as PlaybackSession;

  function Watcher({ enabled }: { enabled: boolean }) {
    seen = useRemotePlayback(enabled);
    return null;
  }

  const render = (enabled = true) => act(() => root.render(createElement(Watcher, { enabled })));
  const settle = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });
  const reply = (value: PlaybackSession) => api.getSession.mockResolvedValue({ data: { has_session: true, session: value } });

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    vi.useFakeTimers();
    seen = null;
    api.getSession.mockReset();
    root = createRoot(document.createElement('div'));
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  });

  afterEach(() => {
    act(() => root.unmount());
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('shows a track playing live on another device', async () => {
    reply(session({}));
    render();
    await settle();
    expect(seen?.device_name).toBe('Mac');
  });

  it('ignores this device and anything not playing live', async () => {
    for (const value of [session({ device_id: deviceId() }), session({ is_live: false })]) {
      reply(value);
      render();
      await act(async () => { vi.advanceTimersByTime(REMOTE_POLL_MS); });
      await settle();
      expect(seen).toBeNull();
    }
  });

  it('notices when the other device stops', async () => {
    reply(session({}));
    render();
    await settle();
    reply(session({ is_live: false }));
    await act(async () => { vi.advanceTimersByTime(REMOTE_POLL_MS); });
    await settle();
    expect(seen).toBeNull();
  });

  it('does not ask while the page is hidden or when sync is off', async () => {
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    render();
    await act(async () => { vi.advanceTimersByTime(REMOTE_POLL_MS * 3); });
    render(false);
    await act(async () => { vi.advanceTimersByTime(REMOTE_POLL_MS * 3); });
    expect(api.getSession).not.toHaveBeenCalled();
  });
});
