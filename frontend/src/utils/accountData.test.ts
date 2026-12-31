import { localFileUrl, releaseAllLocalFileUrls } from './localFileUrls';
import type { LocalAudioFile } from './localAudioDB';
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { captureAccountRequest } from './accountRequests';

const mocks = vi.hoisted(() => ({
  clearAllData: vi.fn(),
  clearAccountCaches: vi.fn(),
}));

vi.mock('./offlineStorage', () => ({ offlineStorage: { clearAllData: mocks.clearAllData } }));
vi.mock('./pwa', () => ({ pwaManager: { clearAccountCaches: mocks.clearAccountCaches } }));

import {
  beginLogout,
  BrowserDataNotCleared,
  claimBrowserData,
  clearAccountData,
  clearAccountDataForSignIn,
  finishLogout,
  onlyLocalCleanupLeft,
  pendingLogout,
  watchDataOwner,
  watchLogout,
} from './accountData';

const OWNER_KEY = 'soundwave_data_owner';
const RECENT_SEARCHES_KEY = 'soundwave_recent_searches';
const ACCOUNT_A = 1;
const ACCOUNT_B = 2;

describe('account data ownership', () => {
  beforeEach(() => {
    localStorage.clear();
    mocks.clearAllData.mockReset().mockResolvedValue(undefined);
    mocks.clearAccountCaches.mockReset().mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it.each(['logout', 'expiry', 'peer'])('releases the local queue once on %s and recreates it on replay', async reason => {
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    const revoke = vi.fn();
    let serial = 0;
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => `blob:test/${serial++}`;
      static revokeObjectURL = revoke;
    });
    const file = { id: 'one', file: new Blob(['sample']) } as LocalAudioFile;
    const first = localFileUrl(file);
    const second = localFileUrl({ ...file, id: 'two' });
    const stop = watchDataOwner(ACCOUNT_A, vi.fn());
    try {
      await claimBrowserData(ACCOUNT_A);
      expect(localFileUrl(file)).toBe(first);
      expect(revoke).not.toHaveBeenCalled();
      if (reason === 'logout') {
        const id = beginLogout();
        expect(revoke).toHaveBeenCalledTimes(2);
        await finishLogout(id, async () => true);
      } else if (reason === 'peer') {
        window.dispatchEvent(new StorageEvent('storage', { key: OWNER_KEY, newValue: '2' }));
      } else {
        await claimBrowserData(ACCOUNT_B);
      }
      expect(revoke.mock.calls).toEqual([[first], [second]]);
      await claimBrowserData(ACCOUNT_A);
      expect(localFileUrl(file)).not.toBe(first);
    } finally {
      stop();
      releaseAllLocalFileUrls();
    }
  });

  it('keeps data when the same account returns', async () => {
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    await claimBrowserData(ACCOUNT_A);
    expect(mocks.clearAccountCaches).not.toHaveBeenCalled();
  });

  it.each([null, '1'])('discards unowned sort keys on upgrade with previous owner %s', async owner => {
    if (owner) localStorage.setItem(OWNER_KEY, owner);
    localStorage.setItem('soundwave-channel-order', '["unclaimed"]');
    localStorage.setItem('soundwave-playlist-order', '["unclaimed"]');
    localStorage.setItem('soundwave-playlist-order:1', '["mine"]');
    await claimBrowserData(ACCOUNT_A, { adoptUnknown: true });
    expect(localStorage.getItem('soundwave-channel-order')).toBeNull();
    expect(localStorage.getItem('soundwave-playlist-order')).toBeNull();
    expect(localStorage.getItem('soundwave-playlist-order:1')).toBe('["mine"]');
    expect(mocks.clearAllData).not.toHaveBeenCalled();
  });

  it('clears legacy and departing account orders without clearing unrelated storage', async () => {
    localStorage.setItem(OWNER_KEY, '1');
    const keys = ['soundwave-playlist-order', 'soundwave-channel-order'];
    for (const key of keys) {
      localStorage.setItem(key, '["unclaimed"]');
      localStorage.setItem(key + ':1', '["private"]');
    }
    localStorage.setItem('another-app-order', 'keep');
    await claimBrowserData(ACCOUNT_B);
    for (const key of keys) {
      expect(localStorage.getItem(key)).toBeNull();
      expect(localStorage.getItem(key + ':1')).toBeNull();
    }
    expect(localStorage.getItem('another-app-order')).toBe('keep');
  });

  it('clears data before another account can read it, including after a session expiry', async () => {
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    localStorage.setItem(RECENT_SEARCHES_KEY, '["a private search"]');
    await claimBrowserData(ACCOUNT_B);
    expect(mocks.clearAllData).toHaveBeenCalledOnce();
    expect(mocks.clearAccountCaches).toHaveBeenCalledOnce();
    expect(localStorage.getItem(RECENT_SEARCHES_KEY)).toBeNull();
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_B));
  });

  it('adopts data with no recorded owner for an already open session, so upgrading keeps downloads', async () => {
    await claimBrowserData(ACCOUNT_A, { adoptUnknown: true });
    expect(mocks.clearAccountCaches).not.toHaveBeenCalled();
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_A));
  });

  it('does not adopt a known owner, even for an open session', async () => {
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    await claimBrowserData(ACCOUNT_B, { adoptUnknown: true });
    expect(mocks.clearAccountCaches).toHaveBeenCalledOnce();
  });

  it('clears unowned data on a fresh sign-in', async () => {
    await claimBrowserData(ACCOUNT_A);
    expect(mocks.clearAccountCaches).toHaveBeenCalledOnce();
  });

  it('forgets the owner once clearing succeeds', async () => {
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    await clearAccountData();
    expect(localStorage.getItem(OWNER_KEY)).toBeNull();
  });

  it('ends the server session before clearing', async () => {
    const order: string[] = [];
    mocks.clearAccountCaches.mockImplementation(async () => order.push('caches'));
    await clearAccountData(async () => order.push('server'));
    expect(order).toEqual(['server', 'caches']);
  });

  describe('sign-out confirmation', () => {
    it('locks immediately, clears local data on failure and refuses a cached session across a reload', async () => {
      localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
      localStorage.setItem(RECENT_SEARCHES_KEY, 'private');
      const id = beginLogout();
      expect(pendingLogout()).toBe(id);
      await finishLogout(id, async () => false);
      expect(localStorage.getItem(OWNER_KEY)).toBeNull();
      expect(localStorage.getItem(RECENT_SEARCHES_KEY)).toBeNull();
      expect(mocks.clearAllData).toHaveBeenCalledOnce();
      expect(mocks.clearAccountCaches).toHaveBeenCalledOnce();
      vi.resetModules();
      const reloaded = await import('./accountData');
      expect(reloaded.pendingLogout()).toBe(id);
      await expect(reloaded.claimBrowserData(ACCOUNT_A, { adoptUnknown: true })).rejects.toThrow();
      await reloaded.finishLogout(id, async () => true);
      expect(pendingLogout()).toBeNull();
    });

    it('aborts a hung request and ignores its late success after another attempt', async () => {
      vi.useFakeTimers();
      let resolve!: (result: boolean) => void;
      const delayed = new Promise<boolean>(done => { resolve = done; });
      const request = vi.fn((_signal: AbortSignal) => delayed);
      const id = beginLogout();
      const first = finishLogout(id, request);
      await vi.runAllTimersAsync();
      await first;
      expect(request.mock.calls[0][0].aborted).toBe(true);
      expect(pendingLogout()).toBe(id);
      expect(mocks.clearAllData).toHaveBeenCalledOnce();
      await finishLogout(id, async () => false);
      resolve(true);
      await vi.runAllTimersAsync();
      expect(pendingLogout()).toBe(id);
    });

    it('ignores an old reconnect after sign-in, including a later sign-out of the same user', async () => {
      const id = beginLogout();
      await finishLogout(id, async () => true);
      await claimBrowserData(ACCOUNT_A);
      const staleRequest = vi.fn(async () => true);
      await finishLogout(id, staleRequest);
      expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_A));
      const next = beginLogout();
      expect(next).not.toBe(id);
      await finishLogout(id, staleRequest);
      expect(staleRequest).not.toHaveBeenCalled();
      expect(pendingLogout()).toBe(next);
    });

    it('cancels a retry in a tab without Web Locks when another tab finishes and signs in', async () => {
      vi.stubGlobal('navigator', { locks: undefined });
      const id = beginLogout();
      let release!: () => void;
      const request = vi.fn((_signal: AbortSignal) => new Promise<boolean>(resolve => {
        release = () => resolve(true);
      }));
      const old = finishLogout(id, request);
      await vi.waitFor(() => expect(request).toHaveBeenCalledOnce());
      localStorage.removeItem('soundwave_pending_logout');
      window.dispatchEvent(new StorageEvent('storage', { key: 'soundwave_pending_logout', newValue: null }));
      localStorage.setItem(OWNER_KEY, String(ACCOUNT_B));
      localStorage.setItem(RECENT_SEARCHES_KEY, 'new account');
      release();
      await old;
      expect(request.mock.calls[0][0].aborted).toBe(true);
      expect(mocks.clearAllData).not.toHaveBeenCalled();
      expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_B));
      expect(localStorage.getItem(RECENT_SEARCHES_KEY)).toBe('new account');
    });

    it('retries only the local clear after the server has confirmed', async () => {
      mocks.clearAccountCaches.mockRejectedValueOnce(new Error('cache unavailable'));
      const request = vi.fn(async () => true);
      await finishLogout(beginLogout(), request);
      const remaining = pendingLogout()!;
      expect(onlyLocalCleanupLeft(remaining)).toBe(true);
      await finishLogout(remaining, request);
      expect(pendingLogout()).toBeNull();
      expect(request).toHaveBeenCalledOnce();
    });
  });

  it('settles when a step never finishes, and keeps the owner so the next account clears again', async () => {
    vi.useFakeTimers();
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    mocks.clearAccountCaches.mockReturnValue(new Promise(() => undefined));
    const finished = clearAccountData(() => new Promise(() => undefined));
    await vi.runAllTimersAsync();
    await finished;
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_A));
  });

  it('refuses another account when clearing fails, and clears again on the next attempt', async () => {
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    mocks.clearAllData.mockRejectedValueOnce(new Error('synthetic storage failure'));

    await expect(claimBrowserData(ACCOUNT_B)).rejects.toBeInstanceOf(BrowserDataNotCleared);
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_A));

    await claimBrowserData(ACCOUNT_B);
    expect(mocks.clearAllData).toHaveBeenCalledTimes(2);
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_B));
  });

  it('refuses another account when clearing times out', async () => {
    vi.useFakeTimers();
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    mocks.clearAccountCaches.mockReturnValue(new Promise(() => undefined));

    const refused = expect(claimBrowserData(ACCOUNT_B)).rejects.toBeInstanceOf(BrowserDataNotCleared);
    await vi.runAllTimersAsync();
    await refused;
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_A));
  });

  it('refuses a sign-in whose account is unknown when clearing fails', async () => {
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    mocks.clearAccountCaches.mockRejectedValueOnce(new Error('synthetic cache failure'));

    await expect(clearAccountDataForSignIn()).rejects.toBeInstanceOf(BrowserDataNotCleared);
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_A));
  });

  it('a sign-in waits for a clear that is still running', async () => {
    let finishClearing = () => undefined as void;
    mocks.clearAccountCaches.mockReturnValueOnce(new Promise<void>((resolve) => { finishClearing = resolve; }));
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    const clearing = clearAccountData();
    const claiming = claimBrowserData(ACCOUNT_B);
    await Promise.resolve();
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_A));
    finishClearing();
    await clearing;
    await claiming;
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_B));
  });

  it('the same account signing back in during its own logout stays recorded as owner', async () => {
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    const clearing = clearAccountData();
    await claimBrowserData(ACCOUNT_A);
    await clearing;
    expect(localStorage.getItem(OWNER_KEY)).toBe(String(ACCOUNT_A));
  });

  describe('other tabs', () => {
    const storageEvent = (key: string, newValue: string | null) =>
      window.dispatchEvent(new StorageEvent('storage', { key, newValue }));

    it.each(['soundwave_pending_logout', OWNER_KEY])('cancels old work on a peer change to %s even after the same user returns', key => {
      localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
      const earlier = captureAccountRequest()!;
      const stop = key === OWNER_KEY ? watchDataOwner(ACCOUNT_A, vi.fn()) : watchLogout(vi.fn());
      expect(earlier.isCurrent()).toBe(true);
      storageEvent(key, key === OWNER_KEY ? null : 'attempt');
      stop();
      expect(earlier.signal.aborted).toBe(true);
      expect(earlier.isCurrent()).toBe(false);
      expect(captureAccountRequest()?.isCurrent()).toBe(true);
    });

    it('locks on the pending marker even before the data owner is removed', () => {
      const changes = vi.fn();
      const stop = watchLogout(changes);
      storageEvent('soundwave_pending_logout', 'attempt');
      storageEvent(OWNER_KEY, null);
      storageEvent('soundwave_pending_logout', null);
      stop();
      storageEvent('soundwave_pending_logout', 'another');
      expect(changes).toHaveBeenCalledTimes(2);
    });

    it('reacts to a sign-out or a different account, and to nothing else', () => {
      const onChange = vi.fn();
      const stop = watchDataOwner(ACCOUNT_A, onChange);

      storageEvent(OWNER_KEY, String(ACCOUNT_A));
      storageEvent('themeMode', 'dark');
      expect(onChange).not.toHaveBeenCalled();

      storageEvent(OWNER_KEY, null);
      storageEvent(OWNER_KEY, String(ACCOUNT_B));
      expect(onChange).toHaveBeenCalledTimes(2);

      stop();
      storageEvent(OWNER_KEY, null);
      expect(onChange).toHaveBeenCalledTimes(2);
    });

    it('a signed-out tab follows a sign-in elsewhere', () => {
      const onChange = vi.fn();
      const stop = watchDataOwner(null, onChange);
      storageEvent(OWNER_KEY, String(ACCOUNT_A));
      expect(onChange).toHaveBeenCalledOnce();
      stop();
    });
  });
});
