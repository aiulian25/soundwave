/**
 * Which account the browser's cached data belongs to, and clearing it on every path out
 * of that account: logout, session expiry followed by another sign-in, and other tabs.
 * Imported local files are not touched here; they live in a per-account database.
 */

import { offlineStorage } from './offlineStorage';
import { pwaManager } from './pwa';
import { SUBSCRIPTION_REQUESTS_KEY } from './subscriptionRequests';
import { cookieMarker, DATA_OWNER_KEY, dataOwner, LOGOUT_KEY, pendingLogout, retireAccountRequests } from './accountRequests';

import { releaseAllLocalFileUrls } from './localFileUrls';

function retireAccount() {
  retireAccountRequests();
  releaseAllLocalFileUrls();
}

export { dataOwner, pendingLogout };

export const SUBSCRIPTION_ORDER = {
  playlist: 'soundwave-playlist-order',
  channel: 'soundwave-channel-order',
} as const;
export type SubscriptionOrderKey = typeof SUBSCRIPTION_ORDER[keyof typeof SUBSCRIPTION_ORDER];
export const orderCacheKey = (key: SubscriptionOrderKey, owner: string) => `${key}:${owner}`;

function clearOrders(owner: string | null) {
  for (const key of Object.values(SUBSCRIPTION_ORDER)) {
    localStorage.removeItem(key);
    if (owner) localStorage.removeItem(orderCacheKey(key, owner));
  }
}

export const PLAY_HISTORY_KEY = 'soundwave_play_history';
const ACCOUNT_LOCAL_STORAGE_KEYS = ['soundwave_recent_searches', PLAY_HISTORY_KEY, SUBSCRIPTION_REQUESTS_KEY];
const CLEAR_STEP_TIMEOUT_MS = 5000;

function withinTimeLimit(work: Promise<unknown>): Promise<unknown> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Timed out clearing account data')), CLEAR_STEP_TIMEOUT_MS);
    work.then(resolve, reject).finally(() => clearTimeout(timer));
  });
}

/** The previous account's data may still be readable, so no other account may sign in yet. */
export class BrowserDataNotCleared extends Error {
  constructor() {
    super("The previous account's data could not be cleared from this browser");
    this.name = 'BrowserDataNotCleared';
  }
}

type BeforeClear = (signal: AbortSignal) => Promise<unknown>;

async function runClear(logoutId: string | null, beforeClearing?: BeforeClear): Promise<boolean> {
  // On plain HTTP there are no Web Locks. A peer can finish while this tab
  // waits in the queue, waits for the POST, or clears the previous stores.
  const superseded = () => logoutId !== null && pendingLogout() !== logoutId;
  if (superseded()) return false;
  if (beforeClearing) {
    const controller = new AbortController();
    const stopWatching = watchLogout(() => {
      if (superseded()) controller.abort();
    });
    try {
      await withinTimeLimit(beforeClearing(controller.signal));
    } catch {
      // A timeout must cancel the HTTP request too. Still clear local data.
      controller.abort();
    } finally {
      stopWatching();
    }
    if (superseded()) return false;
  }

  clearOrders(dataOwner());
  ACCOUNT_LOCAL_STORAGE_KEYS.forEach((key) => localStorage.removeItem(key));
  const steps = await Promise.allSettled([
    withinTimeLimit(offlineStorage.clearAllData()),
    withinTimeLimit(pwaManager.clearAccountCaches()),
  ]);

  const failures = steps.filter((step) => step.status === 'rejected');
  if (failures.length > 0) {
    // The owner stays recorded, so the next different account clears again.
    console.error('[AccountData] Clearing was incomplete:', failures);
    return false;
  }
  if (superseded()) return false;
  localStorage.removeItem(DATA_OWNER_KEY);
  return true;
}

let pendingClear: Promise<boolean> = Promise.resolve(true);

/**
 * Every step is time-limited, so this always settles, with or without a service worker.
 * Never rejects: it resolves to whether everything was cleared.
 */
export function clearAccountData(beforeClearing?: BeforeClear): Promise<boolean> {
  retireAccount();
  const id = pendingLogout();
  pendingClear = pendingClear.then(() => runClear(id, beforeClearing));
  return pendingClear;
}

// Independent of the data owner, which is removed even when the POST fails.
// A full localStorage quota must not prevent sign-out. Only in that case use
// a dedicated cookie for the non-secret operation ID and notify sibling tabs.
export const onlyLocalCleanupLeft = (id: string) => id.startsWith('local:');

function storeLogout(id: string | null) {
  if (!cookieMarker()) {
    try {
      if (id) localStorage.setItem(LOGOUT_KEY, id);
      else localStorage.removeItem(LOGOUT_KEY);
      return;
    } catch (error) {
      if (!(error instanceof DOMException && error.name === 'QuotaExceededError')) throw error;
      localStorage.removeItem(LOGOUT_KEY);
    }
  }
  document.cookie = `${LOGOUT_KEY}=${id ?? ''}; Path=/; SameSite=Strict; Max-Age=${id ? 604800 : 0}`;
  if ('BroadcastChannel' in window) {
    const channel = new BroadcastChannel(LOGOUT_KEY);
    channel.postMessage(null);
    channel.close();
  }
}

export function beginLogout(): string {
  retireAccount();
  const current = pendingLogout();
  if (current) return current;
  const id = crypto.getRandomValues(new Uint32Array(4)).join('-');
  storeLogout(id);
  return id;
}

export function watchLogout(onChange: () => void): () => void {
  const retire = () => {
    retireAccount();
    onChange();
  };
  const handleStorage = (event: StorageEvent) => {
    if (event.key === LOGOUT_KEY) retire();
  };
  window.addEventListener('storage', handleStorage);
  const channel = 'BroadcastChannel' in window ? new BroadcastChannel(LOGOUT_KEY) : null;
  if (channel) channel.onmessage = retire;
  return () => {
    window.removeEventListener('storage', handleStorage);
    channel?.close();
  };
}

/** Only the current sign-out may submit a request or lift the browser lock. */
export async function finishLogout(id: string, endSession: (signal: AbortSignal) => Promise<boolean>): Promise<void> {
  const attempt = async () => {
    if (pendingLogout() !== id) return;
    let confirmed = onlyLocalCleanupLeft(id);
    const cleared = await clearAccountData(confirmed ? undefined : async signal => {
      const ended = await endSession(signal);
      if (!signal.aborted) confirmed = ended;
    });
    if (!confirmed || pendingLogout() !== id) return;
    if (cleared) storeLogout(null);
    else if (!onlyLocalCleanupLeft(id)) storeLogout(`local:${id}`);
  };

  // A reconnect can wake every tab. Do not queue retries behind a live request.
  if (navigator.locks) {
    await navigator.locks.request(LOGOUT_KEY, { ifAvailable: true }, lock => lock && attempt());
  } else {
    await attempt();
  }
}

/** For a sign-in whose account is not known: refuses it while another account's data may remain. */
export async function clearAccountDataForSignIn(): Promise<void> {
  const cleared = await clearAccountData();
  if (!cleared) throw new BrowserDataNotCleared();
}

/**
 * Make the browser's data safe for this account before anything reads it.
 *
 * `adoptUnknown` is for a session that was already open: data with no recorded owner
 * predates this tracking and is almost certainly that session's, so an upgrade does not
 * delete its offline downloads. A fresh sign-in has no such assurance.
 *
 * Throws `BrowserDataNotCleared` when the previous data could not be cleared. The previous
 * owner then stays recorded, so the next attempt clears again.
 */
export async function claimBrowserData(accountId: number, { adoptUnknown = false } = {}): Promise<void> {
  await pendingClear;
  if (pendingLogout()) throw new BrowserDataNotCleared();
  // Legacy orders have no trustworthy owner, even on upgrade into an open session.
  clearOrders(null);
  const owner = localStorage.getItem(DATA_OWNER_KEY);
  const claimant = String(accountId);
  if (owner === claimant) return;

  const mayKeepData = owner === null && adoptUnknown;
  if (mayKeepData) {
    // Downloads can be adopted on upgrade, but unowned shuffle history is transient.
    localStorage.removeItem(PLAY_HISTORY_KEY);
  } else {
    await clearAccountDataForSignIn();
  }
  if (pendingLogout()) throw new BrowserDataNotCleared();
  localStorage.setItem(DATA_OWNER_KEY, claimant);
}

/** Calls back when another tab changes the owner, so this tab cannot keep showing the old account. */
export function watchDataOwner(accountId: number | null, onChange: () => void): () => void {
  const expectedOwner = accountId === null ? null : String(accountId);
  const handleStorage = (event: StorageEvent) => {
    if (event.key === DATA_OWNER_KEY && event.newValue !== expectedOwner) {
      retireAccount();
      onChange();
    }
  };
  window.addEventListener('storage', handleStorage);
  return () => window.removeEventListener('storage', handleStorage);
}
