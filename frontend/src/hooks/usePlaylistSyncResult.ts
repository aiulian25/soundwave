import { useCallback, useEffect, useRef } from 'react';

/** The part of a playlist that says what its last sync did. */
export interface SyncedPlaylist {
  playlist_id: string;
  sync_status: string;
  error_message: string;
  last_refresh: string | null;
  item_count: number;
  remote_total?: number | null;
  downloaded_count: number;
}

/** What a playlist looked like when a sync was accepted: the state a later read is compared with. */
export type AcceptedSyncState = Pick<SyncedPlaylist, 'playlist_id' | 'sync_status' | 'error_message' | 'last_refresh'>;

export type SyncOutcome =
  | { kind: 'succeeded'; downloaded: number; total: number }
  | { kind: 'failed'; error: string }
  | { kind: 'stillRunning' }
  | { kind: 'noResultYet' }
  | { kind: 'checkFailed' };

const SYNC_CHECK_DELAY_MS = 30_000;
const SUCCEEDED_STATUS = 'success';
const FAILED_STATUS = 'failed';
const RUNNING_STATUS = 'syncing';

/**
 * What the request left behind, judged only by what changed since it was accepted. A finished
 * sync moves `last_refresh`; a failure shows as a failed status that was not there before. A
 * playlist that looks the same has no result yet, whatever its last run was.
 */
export function syncOutcome(before: AcceptedSyncState, after: SyncedPlaylist | undefined): SyncOutcome {
  if (!after) return { kind: 'noResultYet' };
  if (after.sync_status === RUNNING_STATUS) return { kind: 'stillRunning' };

  const refreshedSince = after.last_refresh !== before.last_refresh;
  if (after.sync_status === SUCCEEDED_STATUS && refreshedSince) {
    return { kind: 'succeeded', downloaded: after.downloaded_count, total: after.remote_total ?? after.item_count };
  }

  const failureIsNew = before.sync_status !== FAILED_STATUS || before.error_message !== after.error_message;
  if (after.sync_status === FAILED_STATUS && failureIsNew) return { kind: 'failed', error: after.error_message };

  return { kind: 'noResultYet' };
}

/**
 * After a sync is accepted, looks once at fresh data and reports what that sync did. A newer
 * request for the same playlist replaces the pending look, and leaving the page cancels them all.
 */
export function usePlaylistSyncResult<Listed extends SyncedPlaylist>(
  fetchPlaylists: () => Promise<Listed[]>,
  onResult: (playlistId: string, outcome: SyncOutcome, fresh: Listed[] | null) => void,
) {
  const timers = useRef(new Map<string, number>());
  const latest = useRef({ fetchPlaylists, onResult });
  latest.current = { fetchPlaylists, onResult };

  const pageIsOpen = useRef(true);

  useEffect(() => {
    const pending = timers.current;
    pageIsOpen.current = true;
    return () => {
      pageIsOpen.current = false;
      pending.forEach((timer) => window.clearTimeout(timer));
      pending.clear();
    };
  }, []);

  return useCallback((acceptedState: AcceptedSyncState) => {
    const playlistId = acceptedState.playlist_id;
    window.clearTimeout(timers.current.get(playlistId));

    const check = async () => {
      timers.current.delete(playlistId);
      let fresh: Listed[] | null = null;
      try {
        fresh = await latest.current.fetchPlaylists();
      } catch {
        fresh = null;
      }
      if (!pageIsOpen.current) return;
      if (fresh === null) {
        latest.current.onResult(playlistId, { kind: 'checkFailed' }, null);
        return;
      }
      const after = fresh.find((listed) => listed.playlist_id === playlistId);
      latest.current.onResult(playlistId, syncOutcome(acceptedState, after), fresh);
    };
    timers.current.set(playlistId, window.setTimeout(check, SYNC_CHECK_DELAY_MS));
  }, []);
}
