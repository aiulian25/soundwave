import { useCallback, useEffect, useRef, useState } from 'react';
import { downloadAPI } from '../api/client';
import { getPollingInterval } from '../utils/networkQuality';
import { fetchCookieHealth, type CookieHealth } from './useCookieHealth';

export interface DownloadItem {
  id: number;
  url: string;
  youtube_id?: string;
  title?: string;
  channel_name?: string;
  status: 'pending' | 'downloading' | 'completed' | 'failed' | 'ignored';
  error_message?: string;
  added_date?: string;
  started_date?: string;
  completed_date?: string;
}

/** Statuses that need the user or a worker; the server's totals for them drive the badge and the polling. */
export const ACTIONABLE_STATUSES = ['downloading', 'pending', 'failed'] as const;
export type ActionableStatus = (typeof ACTIONABLE_STATUSES)[number];
export type ActivityCounts = Record<ActionableStatus | 'completed', number>;

const NO_COUNTS: ActivityCounts = { downloading: 0, pending: 0, failed: 0, completed: 0 };
const FIRST_PAGE_ONLY: Record<ActionableStatus, number> = { downloading: 1, pending: 1, failed: 1 };
const WHOLE_FEED = 'all';
const BASE_POLL_INTERVAL_MS = 3000;
const ACTIVITY_CHANGED_EVENT = 'soundwave:activity-changed';

/** Call after starting work somewhere else (adding a link), so the badge shows it without being opened. */
export const notifyActivityChanged = () => window.dispatchEvent(new Event(ACTIVITY_CHANGED_EVENT));

const hasRunningWork = (counts: ActivityCounts) => counts.pending + counts.downloading > 0;
const canPollNow = () => !document.hidden && navigator.onLine;

async function fetchCounts(): Promise<ActivityCounts> {
  const response = await downloadAPI.status();
  return { ...NO_COUNTS, ...response.data?.counts };
}

/** The first `pageCount` pages of one status, oldest queued first. */
async function fetchStatusRows(status: ActionableStatus, pageCount: number): Promise<DownloadItem[]> {
  const rows: DownloadItem[] = [];
  let offset: number | null = 0;
  for (let page = 0; page < pageCount && offset !== null; page += 1) {
    const response = await downloadAPI.list(status, offset);
    rows.push(...(response.data?.data ?? []));
    offset = response.data?.next_offset ?? null;
  }
  return rows;
}

/**
 * The newest page of the feed, with every actionable status it cuts short replaced by that
 * status's own pages. A queue that fits the feed costs no request beyond the feed and the totals.
 */
async function fetchActivity(pagesWanted: Record<ActionableStatus, number>) {
  const [counts, feedResponse] = await Promise.all([fetchCounts(), downloadAPI.list(WHOLE_FEED)]);
  const feed: DownloadItem[] = feedResponse.data?.data ?? [];
  const cutShort = ACTIONABLE_STATUSES.filter(
    (status) => feed.filter((item) => item.status === status).length < counts[status],
  );
  const ownPages = await Promise.all(cutShort.map((status) => fetchStatusRows(status, pagesWanted[status])));
  const restOfFeed = feed.filter((item) => !cutShort.some((status) => status === item.status));
  return { counts, items: [...ownPages.flat(), ...restOfFeed] };
}

/**
 * Polls the download queue only while `active` (the popover is open) AND there are
 * pending/downloading items, pausing when the tab is hidden or offline, and cleaning
 * up on unmount — so an idle activity center never keeps hitting the API.
 */
export function useActivityCenter(active: boolean) {
  const [items, setItems] = useState<DownloadItem[]>([]);
  const [counts, setCounts] = useState<ActivityCounts>(NO_COUNTS);
  const pagesWantedRef = useRef({ ...FIRST_PAGE_ONLY });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [actionError, setActionError] = useState(false);
  const [acting, setActing] = useState(false);
  const generation = useRef(0);
  const [cookieHealth, setCookieHealth] = useState<CookieHealth | null>(null);
  const timerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  const activeRef = useRef(active);
  activeRef.current = active;

  const stop = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const tick = useCallback(async () => {
    stop();
    const request = ++generation.current;
    if (!activeRef.current || !canPollNow()) {
      setLoading(false);
      setError(true);
      return;
    }
    let latest: Awaited<ReturnType<typeof fetchActivity>> | null = null;
    const latestCookieHealth = fetchCookieHealth();
    try {
      latest = await fetchActivity(pagesWantedRef.current);
    } catch {
      latest = null;
    }
    const cookieState = await latestCookieHealth;
    // Bail if the component unmounted during the request — never setState or reschedule.
    if (!mountedRef.current || request !== generation.current) {
      return;
    }
    setError(latest === null);
    if (cookieState !== null) {
      setCookieHealth(cookieState);
    }
    if (latest !== null) {
      setItems(latest.items);
      setCounts(latest.counts);
    }
    setLoading(false);
    // Keep the loop alive only while it is worth polling.
    if (activeRef.current && canPollNow() && latest !== null && hasRunningWork(latest.counts)) {
      timerRef.current = window.setTimeout(tick, getPollingInterval(BASE_POLL_INTERVAL_MS));
    }
  }, [stop]);

  const start = useCallback(() => {
    setLoading(true);
    tick();
  }, [tick]);

  // Track mounted state so no async continuation setStates or reschedules after unmount.
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stop();
    };
  }, [stop]);

  // One fetch on mount, and one whenever work was started elsewhere, so the badge reflects
  // state without starting the poll loop.
  useEffect(() => {
    const showCurrentCount = () => {
      if (!canPollNow()) {
        return;
      }
      fetchCounts()
        .then((latestCounts) => {
          if (mountedRef.current) {
            setCounts(latestCounts);
          }
        })
        .catch(() => undefined);
      fetchCookieHealth().then((cookieState) => {
        if (mountedRef.current && cookieState !== null) {
          setCookieHealth(cookieState);
        }
      });
    };
    showCurrentCount();
    window.addEventListener(ACTIVITY_CHANGED_EVENT, showCurrentCount);
    return () => window.removeEventListener(ACTIVITY_CHANGED_EVENT, showCurrentCount);
  }, []);

  // Poll while the popover is open; stop and clean up otherwise and on unmount.
  useEffect(() => {
    if (active) {
      start();
    } else {
      stop();
      pagesWantedRef.current = { ...FIRST_PAGE_ONLY };
    }
    return stop;
  }, [active, start, stop]);

  // Pause when backgrounded/offline; resume when foregrounded/online.
  useEffect(() => {
    const resume = () => {
      if (activeRef.current && canPollNow()) {
        start();
      }
    };
    document.addEventListener('visibilitychange', resume);
    window.addEventListener('online', resume);
    const offline = () => {
      stop();
      generation.current++;
      setLoading(false);
      setError(true);
    };
    window.addEventListener('offline', offline);
    return () => {
      document.removeEventListener('visibilitychange', resume);
      window.removeEventListener('online', resume);
      window.removeEventListener('offline', offline);
    };
  }, [start, stop]);

  const mutate = useCallback(async (action: () => Promise<unknown>) => {
    setActing(true);
    setActionError(false);
    try {
      await action();
    } catch {
      if (mountedRef.current) setActionError(true);
    } finally {
      if (mountedRef.current) {
        setActing(false);
        // A failed response can still mean some rows changed.
        if (activeRef.current) start();
        else notifyActivityChanged();
      }
    }
  }, [start]);

  const retry = (id: number) => mutate(() => downloadAPI.retry(id));
  const retryAll = () => mutate(() => downloadAPI.retry());
  const ignore = (id: number) => mutate(() => downloadAPI.ignore(id));
  const ignoreAll = () => mutate(() => downloadAPI.ignore());

  const showMore = useCallback(
    (status: ActionableStatus) => {
      pagesWantedRef.current[status] += 1;
      start();
    },
    [start],
  );

  return { items, counts, loading, error, actionError, acting, cookieHealth, refresh: start, retry, retryAll, ignore, ignoreAll, showMore };
}
