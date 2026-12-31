import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { syncOutcome, usePlaylistSyncResult, type SyncedPlaylist } from './usePlaylistSyncResult';

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const PLAYLIST_ID = 'PL_checked';
const OTHER_ID = 'PL_other';
const EARLIER = '2026-01-01T10:00:00Z';
const LATER = '2026-01-01T10:05:00Z';
const CHECK_DELAY_MS = 30_000;

const playlist = (overrides: Partial<SyncedPlaylist> = {}): SyncedPlaylist => ({
  playlist_id: PLAYLIST_ID,
  sync_status: 'success',
  error_message: '',
  last_refresh: EARLIER,
  item_count: 10,
  downloaded_count: 7,
  ...overrides,
});

describe('what a sync left behind', () => {
  it('is a success only when the playlist was refreshed after the request', () => {
    const before = playlist({ sync_status: 'failed', error_message: 'old error' });
    const after = playlist({ last_refresh: LATER, downloaded_count: 9, remote_total: 12 });

    expect(syncOutcome(before, after)).toEqual({ kind: 'succeeded', downloaded: 9, total: 12 });
  });

  it('counts tracks the way the card does when YouTube gave no total', () => {
    expect(syncOutcome(playlist(), playlist({ last_refresh: LATER }))).toEqual({
      kind: 'succeeded',
      downloaded: 7,
      total: 10,
    });
  });

  it('is a failure when a playlist that was fine now reports one', () => {
    const after = playlist({ sync_status: 'failed', error_message: 'new error' });

    expect(syncOutcome(playlist(), after)).toEqual({ kind: 'failed', error: 'new error' });
  });

  it('is a failure when the reported error is not the one from before', () => {
    const before = playlist({ sync_status: 'failed', error_message: 'old error' });
    const after = playlist({ sync_status: 'failed', error_message: 'new error' });

    expect(syncOutcome(before, after)).toEqual({ kind: 'failed', error: 'new error' });
  });

  it.each([
    ['an earlier success', playlist(), playlist()],
    [
      'an earlier failure with the same error',
      playlist({ sync_status: 'failed', error_message: 'old error' }),
      playlist({ sync_status: 'failed', error_message: 'old error' }),
    ],
    ['a playlist that is no longer listed', playlist(), undefined],
  ])('claims nothing from %s that has not changed', (_, before, after) => {
    expect(syncOutcome(before, after)).toEqual({ kind: 'noResultYet' });
  });

  it('says the work is still running while it is', () => {
    expect(syncOutcome(playlist(), playlist({ sync_status: 'syncing' }))).toEqual({ kind: 'stillRunning' });
  });
});

describe('checking a sync after the wait', () => {
  let root: Root | null = null;
  let schedule: ReturnType<typeof usePlaylistSyncResult>;
  const fetchPlaylists = vi.fn();
  const onResult = vi.fn();

  function Page() {
    schedule = usePlaylistSyncResult(fetchPlaylists, onResult);
    return null;
  }
  const mount = () =>
    act(async () => {
      root = createRoot(document.createElement('div'));
      root.render(createElement(Page));
    });
  const unmount = () =>
    act(async () => {
      root?.unmount();
      root = null;
    });
  const wait = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });

  beforeEach(async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    fetchPlaylists.mockReset();
    onResult.mockReset();
    await mount();
  });

  afterEach(async () => {
    await unmount();
    vi.useRealTimers();
  });

  it('reads fresh data once the wait is over, and not before', async () => {
    const fresh = [playlist({ sync_status: 'failed', error_message: 'new error' })];
    fetchPlaylists.mockResolvedValue(fresh);
    schedule(playlist());

    await wait(CHECK_DELAY_MS - 1);
    expect(fetchPlaylists).not.toHaveBeenCalled();
    await wait(1);

    expect(onResult.mock.calls).toEqual([[PLAYLIST_ID, { kind: 'failed', error: 'new error' }, fresh]]);
  });

  it('reports that it could not check when the fresh data cannot be read', async () => {
    fetchPlaylists.mockRejectedValue(new Error('offline'));
    schedule(playlist());

    await wait(CHECK_DELAY_MS);

    expect(onResult.mock.calls).toEqual([[PLAYLIST_ID, { kind: 'checkFailed' }, null]]);
  });

  it('lets a newer request for the same playlist replace the older check', async () => {
    fetchPlaylists.mockResolvedValue([playlist({ last_refresh: LATER })]);
    schedule(playlist());
    await wait(CHECK_DELAY_MS / 2);
    schedule(playlist());

    await wait(CHECK_DELAY_MS / 2);
    expect(onResult).not.toHaveBeenCalled();
    await wait(CHECK_DELAY_MS / 2);

    expect(onResult).toHaveBeenCalledTimes(1);
  });

  it('checks two playlists independently', async () => {
    fetchPlaylists.mockResolvedValue([
      playlist({ last_refresh: LATER }),
      playlist({ playlist_id: OTHER_ID, sync_status: 'syncing' }),
    ]);
    schedule(playlist());
    schedule(playlist({ playlist_id: OTHER_ID }));

    await wait(CHECK_DELAY_MS);

    expect(onResult.mock.calls.map(([id, outcome]) => [id, outcome.kind])).toEqual([
      [PLAYLIST_ID, 'succeeded'],
      [OTHER_ID, 'stillRunning'],
    ]);
  });

  it('checks nothing after the page is left', async () => {
    schedule(playlist());
    await unmount();

    await wait(CHECK_DELAY_MS);

    expect(fetchPlaylists).not.toHaveBeenCalled();
    expect(onResult).not.toHaveBeenCalled();
  });
});
