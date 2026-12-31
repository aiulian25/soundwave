/**
 * Cross-device playback sync: reads the session the server holds for this user so playback
 * can resume elsewhere, and writes this device's state while the user allows it.
 *
 * One session per user and the last write wins; resuming elsewhere takes over.
 */

import { useEffect, useRef, useState, type RefObject } from 'react';
import { getCsrfToken, playbackSyncAPI } from '../api/client';
import { captureAccountRequest } from '../utils/accountRequests';
import type { Audio } from '../types';

const DEVICE_ID_KEY = 'soundwave_device_id';
// Delayed so playback startup is not blocked, and so a burst of changes writes once.
const SYNC_DELAY_MS = 3000;
// Often enough for other devices to show what is playing; the server stops calling a session
// live after LIVE_SESSION_SECONDS (45 s) without a report.
const SYNC_INTERVAL_MS = 15000;
// How often another visible device checks what is playing elsewhere.
const REMOTE_POLL_MS = 15000;
const PLAYBACK_SYNC_PATH = '/api/playback-sync/';
// Must stay within MAX_QUEUE_IDS in backend/audio/serializers_playback_sync.py.
const MAX_SYNCED_QUEUE_IDS = 5000;
// A browser refuses a keepalive request once the bodies of those still in flight pass 64 KiB,
// and the playback position is saved the same way at the same moment. This leaves room for it.
const KEEPALIVE_BODY_BYTES = 60 * 1024;
// The comma between one id and the next in the serialized queue.
const SEPARATOR_BYTES = 1;

export interface PlaybackSession {
  youtube_id: string;
  position: number;
  duration: number;
  is_playing: boolean;
  /** Playing right now on its device, as opposed to a position saved earlier. */
  is_live: boolean;
  volume: number;
  queue_youtube_ids: string[];
  queue_index: number;
  device_id: string;
  device_name: string;
  updated_at: string;
  seconds_since_update: number;
  audio_details: {
    id: number;
    youtube_id: string;
    title: string;
    channel_name: string;
    artist: string;
    album: string;
    duration: number;
    thumbnail_url: string;
    cover_art_url: string;
  } | null;
}

// Helper to check for active session on login
export async function checkPlaybackSession(signal?: AbortSignal): Promise<PlaybackSession | null> {
  try {
    const response = await playbackSyncAPI.getSession(signal);
    if (response.data?.has_session && response.data?.session) {
      return response.data.session;
    }
  } catch (error) {
    // 404 means no session, which is fine
    if (!signal?.aborted && (error as any)?.response?.status !== 404) {
      console.debug('[PlaybackSync] Check session failed:', error);
    }
  }
  return null;
}

type PlaybackAccount = NonNullable<ReturnType<typeof captureAccountRequest>>;

/** The app stays mounted across logins. Only a confirmed preference can start a new read. */
export function usePlaybackResume(owner: string | null, enabled: boolean) {
  const [account, setAccount] = useState<PlaybackAccount | null>(null);
  const [offer, setOffer] = useState<PlaybackSession | null>(null);
  const checkedLogin = useRef<AbortSignal | null>(null);

  useEffect(() => {
    setOffer(null);
    setAccount(null);
    const login = captureAccountRequest();
    if (!login || login.owner !== owner) return;
    // Opting in later starts live sync without reopening the login dialog.
    if (!enabled) {
      checkedLogin.current = login.signal;
      return;
    }

    const controller = new AbortController();
    const signal = AbortSignal.any([login.signal, controller.signal]);
    const isCurrent = () => !signal.aborted && login.isCurrent();
    setAccount({ owner, signal, isCurrent });
    if (checkedLogin.current !== login.signal) {
      void checkPlaybackSession(signal).then(session => {
        if (!isCurrent()) return;
        checkedLogin.current = login.signal;
        if (!session?.audio_details) return;
        // Live playback on a different device belongs in the banner.
        if (!session.is_live || session.device_id === deviceId()) setOffer(session);
      });
    }
    return () => controller.abort();
  }, [owner, enabled]);

  const active = enabled && account?.owner === owner && account.isCurrent() ? account : null;
  return {
    account: active,
    session: active ? offer : null,
    close: () => setOffer(current => current === offer ? null : current),
  };
}

export function deviceId(): string {
  const existing = localStorage.getItem(DEVICE_ID_KEY);
  if (existing) return existing;
  const created = `device_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;
  localStorage.setItem(DEVICE_ID_KEY, created);
  return created;
}

function deviceName(): string {
  const userAgent = navigator.userAgent;
  if (/iPhone/i.test(userAgent)) return 'iPhone';
  if (/iPad/i.test(userAgent)) return 'iPad';
  if (/Android/i.test(userAgent)) return 'Android';
  if (/Mac/i.test(userAgent)) return 'Mac';
  if (/Windows/i.test(userAgent)) return 'Windows';
  if (/Linux/i.test(userAgent)) return 'Linux';
  return 'Web Browser';
}

/** The queue to save: all of it, or a window around the current track when it is too long. */
export function queueToSync(ids: string[], index: number, limit = MAX_SYNCED_QUEUE_IDS): { ids: string[]; index: number } {
  if (ids.length <= limit) return { ids, index };
  const start = Math.max(0, Math.min(index - Math.floor(limit / 2), ids.length - limit));
  return { ids: ids.slice(start, start + limit), index: index - start };
}

const byteLength = (text: string) => new TextEncoder().encode(text).length;

interface QueueReport {
  queue_youtube_ids: string[];
  queue_index: number;
}

/**
 * The report as the body of a keepalive request. One that is too large is never sent at all,
 * so its queue is narrowed around the current track until the whole body fits.
 */
export function keepaliveReportBody<Report extends QueueReport>(report: Report): string {
  const whole = JSON.stringify(report);
  if (byteLength(whole) <= KEEPALIVE_BODY_BYTES) return whole;

  const bytesWithoutQueue = byteLength(JSON.stringify({ ...report, queue_youtube_ids: [] }));
  const largestIdBytes = Math.max(...report.queue_youtube_ids.map((id) => byteLength(JSON.stringify(id)))) + SEPARATOR_BYTES;
  const idsThatFit = Math.floor((KEEPALIVE_BODY_BYTES - bytesWithoutQueue) / largestIdBytes);
  const narrowed = queueToSync(report.queue_youtube_ids, report.queue_index, idsThatFit);
  return JSON.stringify({ ...report, queue_youtube_ids: narrowed.ids, queue_index: narrowed.index });
}

interface PlaybackSyncState {
  enabled: boolean;
  account?: PlaybackAccount | null;
  audio: Audio | null;
  isPlaying: boolean;
  queue: Audio[];
  queueIndex: number;
  volume: number;
  positionRef: RefObject<number>;
}

/** Everything is cancelled by the cleanup, so opting out, logging out or changing track leaves nothing pending. */
export function usePlaybackSyncWriter({ enabled, account, audio, isPlaying, queue, queueIndex, volume, positionRef }: PlaybackSyncState): void {
  const youtubeId = audio?.youtube_id;
  const duration = audio?.duration;

  useEffect(() => {
    if (!enabled || !youtubeId) return undefined;

    // Every report carries the queue: the server replaces the whole session each time.
    const report = (playing: boolean) => {
      const queueIds = queue.map((track) => track.youtube_id).filter(Boolean) as string[];
      // Local-only entries are omitted from the report, including before this occurrence.
      const index = queue.slice(0, queueIndex).filter(track => track.youtube_id).length;
      const saved = queueToSync(queueIds, index);
      return {
        youtube_id: youtubeId,
        position: positionRef.current ?? 0,
        duration,
        is_playing: playing,
        volume,
        queue_youtube_ids: saved.ids,
        queue_index: saved.index,
        device_id: deviceId(),
        device_name: deviceName(),
      };
    };

    const sync = () => {
      if (!navigator.onLine || (account && !account.isCurrent())) return;
      playbackSyncAPI
        .syncPlayback(report(isPlaying), account?.signal)
        .catch((error) => console.debug('[PlaybackSync] Sync failed:', error));
    };

    // Closing the tab says so straight away, rather than leaving other devices to wait out
    // the live window. keepalive lets the request outlive the page.
    const reportStopped = () => {
      if (!isPlaying || (account && !account.isCurrent())) return;
      fetch(PLAYBACK_SYNC_PATH, {
        method: 'POST',
        keepalive: true,
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() ?? '' },
        body: keepaliveReportBody(report(false)),
      }).catch(() => undefined);
    };

    const delayed = setTimeout(sync, SYNC_DELAY_MS);
    const periodic = setInterval(() => {
      if (isPlaying) sync();
    }, SYNC_INTERVAL_MS);
    window.addEventListener('pagehide', reportStopped);

    return () => {
      clearTimeout(delayed);
      clearInterval(periodic);
      window.removeEventListener('pagehide', reportStopped);
    };
  }, [enabled, account, youtubeId, duration, isPlaying, queue, queueIndex, volume, positionRef]);
}

/** What another of this account's devices is playing right now, while this page is visible. */
export function useRemotePlayback(enabled: boolean, account?: PlaybackAccount | null): PlaybackSession | null {
  const [remote, setRemote] = useState<{ session: PlaybackSession; account?: PlaybackAccount | null } | null>(null);

  useEffect(() => {
    if (!enabled) {
      setRemote(null);
      return undefined;
    }

    let cancelled = false;
    const check = async () => {
      if (document.visibilityState !== 'visible' || !navigator.onLine) return;
      if (account && !account.isCurrent()) return;
      const session = await checkPlaybackSession(account?.signal);
      if (cancelled || (account && !account.isCurrent())) return;
      setRemote(session?.is_live && session.device_id !== deviceId() ? { session, account } : null);
    };

    check();
    const periodic = setInterval(check, REMOTE_POLL_MS);
    document.addEventListener('visibilitychange', check);
    return () => {
      cancelled = true;
      clearInterval(periodic);
      document.removeEventListener('visibilitychange', check);
    };
  }, [enabled, account]);

  return enabled && remote && remote.account === account ? remote.session : null;
}

export interface ResumedQueue {
  tracks: Audio[];
  index: number;
  missing: number;
}

/** The saved queue from the server, or just the current track if it cannot be restored. */
export async function loadResumedQueue(current: Audio, signal?: AbortSignal): Promise<ResumedQueue> {
  const onlyCurrent = { tracks: [current], index: 0, missing: 0 };
  try {
    const { data } = await playbackSyncAPI.getQueue(signal);
    if (!data.data?.length || data.index === null) return { ...onlyCurrent, missing: data.missing ?? 0 };
    return { tracks: data.data, index: data.index, missing: data.missing };
  } catch (error) {
    if (!signal?.aborted) console.debug('[PlaybackSync] Could not restore the queue:', error);
    return onlyCurrent;
  }
}
