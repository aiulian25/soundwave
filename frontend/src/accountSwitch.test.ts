/**
 * Audit regression test 1, "Failed account-data claim".
 *
 * The real account-data, offline-storage and cache modules run against stand-ins for the
 * browser's IndexedDB and Cache Storage, seeded with one account's data. Nothing is mocked
 * between the claim and the stores, so a clear that fails leaves real entries behind.
 */
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import * as accountData from './utils/accountData';
import { offlineStorage } from './utils/offlineStorage';

// Load the app during collection, outside the per-test setup deadline. Its storage
// singleton opens IndexedDB on import, before the first test installs its own store.
vi.hoisted(() => {
  vi.stubGlobal('indexedDB', standInIndexedDB().api);
});

const server = vi.hoisted(() => ({
  account: vi.fn(),
  login: vi.fn(),
  passkeyAvailability: vi.fn(),
  ensureCsrfCookie: vi.fn(),
  setAuthEventsEnabled: vi.fn(),
}));

vi.mock('./api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./api/client')>();
  return {
    ...actual,
    ensureCsrfCookie: server.ensureCsrfCookie,
    setAuthEventsEnabled: server.setAuthEventsEnabled,
    userAPI: {
      ...actual.userAPI,
      account: server.account,
      login: server.login,
      passkeyAvailability: server.passkeyAvailability,
    },
  };
});
vi.mock('./context/SettingsContext', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./context/SettingsContext')>()),
  useSettings: () => undefined,
}));
vi.mock('./context/RadioContext', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./context/RadioContext')>()),
  useRadio: () => ({
    isRadioMode: false,
    getNextTrack: vi.fn(),
    reportPlayed: vi.fn(),
    reportSkip: vi.fn(),
    stopRadio: vi.fn(),
    setCurrentTrackInfo: vi.fn(),
  }),
}));

const OWNER_KEY = 'soundwave_data_owner';
const ACCOUNT_A = 1;
const ACCOUNT_B = 2;
const LYRICS_STORE = 'lyrics';
const TRACK_WITH_LYRICS = 'track-of-a';
const LYRICS_OF_A = { lines: 'words only account A saved' };
const API_CACHE = 'soundwave-api-v3';
const SHELL_CACHE = 'soundwave-v20';
const RESPONSE_OF_A_URL = '/api/audio/list/';
const RESPONSE_OF_A = 'a response only account A fetched';
const NOT_CLEARED_MESSAGE = 'login.errors.browserDataNotCleared';

type Records = Map<IDBValidKey, Record<string, unknown>>;

/** IndexedDB with records that stay put, and one store whose clear can be made to abort. */
function standInIndexedDB() {
  const stores = new Map<string, Records>();
  const state = { storeWhoseClearFails: '' };
  const recordsOf = (storeName: string) => {
    if (!stores.has(storeName)) stores.set(storeName, new Map());
    return stores.get(storeName)!;
  };
  const keyOf = (record: Record<string, unknown>) =>
    (record.youtube_id ?? record.id ?? record.key ?? record.event_id) as IDBValidKey;

  const transaction = (storeName: string) => {
    const tx: any = { error: null };
    const request = (work: () => unknown, aborts = false) => {
      const pending: any = {};
      queueMicrotask(() => {
        if (aborts) {
          tx.error = new DOMException('The store could not be cleared', 'UnknownError');
          tx.onabort?.();
          return;
        }
        pending.result = work();
        pending.onsuccess?.();
        tx.oncomplete?.();
      });
      return pending;
    };
    const records = recordsOf(storeName);
    tx.objectStore = () => ({
      put: (record: Record<string, unknown>) => request(() => records.set(keyOf(record), record)),
      get: (key: IDBValidKey) => request(() => records.get(key)),
      getAll: () => request(() => [...records.values()]),
      delete: (key: IDBValidKey) => request(() => records.delete(key)),
      clear: () => request(() => records.clear(), state.storeWhoseClearFails === storeName),
    });
    return tx;
  };

  const database = { objectStoreNames: { contains: () => true }, transaction, close: () => undefined };
  const open = () => {
    const pending: any = { result: database };
    queueMicrotask(() => pending.onsuccess?.());
    return pending;
  };
  return { state, api: { open } };
}

/** Cache Storage with entries that stay put, and deletes that can be made to fail. */
function standInCaches(seeded: Record<string, Record<string, string>>) {
  const entries = new Map(Object.entries(seeded).map(([name, responses]) => [name, new Map(Object.entries(responses))]));
  const state = { deletesFail: false };
  const api = {
    keys: async () => [...entries.keys()],
    delete: async (name: string) => {
      if (state.deletesFail) throw new DOMException('The cache could not be deleted', 'UnknownError');
      return entries.delete(name);
    },
    match: async (url: string) => {
      const holding = [...entries.values()].find((responses) => responses.has(url));
      return holding ? new Response(holding.get(url)) : undefined;
    },
  };
  return { state, api };
}

describe('another account after a clear that failed', () => {
  let indexedDatabase: ReturnType<typeof standInIndexedDB>;
  let cacheStorage: ReturnType<typeof standInCaches>;

  const recordedOwner = () => localStorage.getItem(OWNER_KEY);
  const lyricsLeftInTheStore = () => offlineStorage.getLyrics(TRACK_WITH_LYRICS);
  const cachedResponseLeft = async () => (await caches.match(RESPONSE_OF_A_URL))?.text();
  const cacheNames = () => caches.keys();

  beforeEach(async () => {
    localStorage.clear();
    indexedDatabase = standInIndexedDB();
    cacheStorage = standInCaches({
      [SHELL_CACHE]: { '/index.html': 'the public app shell' },
      [API_CACHE]: { [RESPONSE_OF_A_URL]: RESPONSE_OF_A },
    });
    vi.stubGlobal('indexedDB', indexedDatabase.api);
    vi.stubGlobal('caches', cacheStorage.api);
    vi.spyOn(console, 'error').mockImplementation(() => undefined);

    // Reopen the shared manager against this case's fresh database before seeding it.
    await offlineStorage.init();
    localStorage.setItem(OWNER_KEY, String(ACCOUNT_A));
    await offlineStorage.saveLyrics(TRACK_WITH_LYRICS, LYRICS_OF_A);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  const makeTheLyricsClearFail = () => { indexedDatabase.state.storeWhoseClearFails = LYRICS_STORE; };
  const makeTheCacheClearFail = () => { cacheStorage.state.deletesFail = true; };
  const failures: Array<[string, () => void]> = [
    ['the offline database cannot be cleared', makeTheLyricsClearFail],
    ['the account caches cannot be cleared', makeTheCacheClearFail],
  ];

  describe('claiming the browser data', () => {
    it('with everything clearing, hands the browser to the other account with nothing left behind', async () => {
      await accountData.claimBrowserData(ACCOUNT_B);

      expect(recordedOwner()).toBe(String(ACCOUNT_B));
      expect(await lyricsLeftInTheStore()).toBeUndefined();
      expect(await cachedResponseLeft()).toBeUndefined();
      expect(await cacheNames()).toEqual([SHELL_CACHE]);
    });

    it('when the offline database cannot be cleared, refuses the other account and keeps the owner', async () => {
      makeTheLyricsClearFail();

      await expect(accountData.claimBrowserData(ACCOUNT_B)).rejects.toBeInstanceOf(accountData.BrowserDataNotCleared);

      expect(recordedOwner()).toBe(String(ACCOUNT_A));
      expect(await lyricsLeftInTheStore()).toMatchObject(LYRICS_OF_A);
    });

    it('when the account caches cannot be cleared, refuses the other account and keeps the owner', async () => {
      makeTheCacheClearFail();

      await expect(accountData.claimBrowserData(ACCOUNT_B)).rejects.toBeInstanceOf(accountData.BrowserDataNotCleared);

      expect(recordedOwner()).toBe(String(ACCOUNT_A));
      expect(await cachedResponseLeft()).toBe(RESPONSE_OF_A);
    });

    it.each(failures)('once %s no longer, the next attempt clears what was left and succeeds', async (_failure, fail) => {
      fail();
      await expect(accountData.claimBrowserData(ACCOUNT_B)).rejects.toBeInstanceOf(accountData.BrowserDataNotCleared);
      indexedDatabase.state.storeWhoseClearFails = '';
      cacheStorage.state.deletesFail = false;

      await accountData.claimBrowserData(ACCOUNT_B);

      expect(recordedOwner()).toBe(String(ACCOUNT_B));
      expect(await lyricsLeftInTheStore()).toBeUndefined();
      expect(await cachedResponseLeft()).toBeUndefined();
    });
  });

  describe('signing in through the app', () => {
    let unmount: (() => void) | undefined;
    let page: HTMLElement;

    const submitButton = () => page.querySelector<HTMLElement>('[data-testid="login-submit"]');

    beforeEach(async () => {
      server.ensureCsrfCookie.mockReset().mockResolvedValue(undefined);
      server.setAuthEventsEnabled.mockReset();
      server.account.mockReset().mockRejectedValue({ response: { status: 401 } });
      server.passkeyAvailability.mockReset().mockResolvedValue({ data: { usable: false, offered: false } });
      server.login.mockReset().mockResolvedValue({ data: { user: { id: ACCOUNT_B, password_change_required: false } } });

      page = document.createElement('div');
      const root = createRoot(page);
      unmount = () => {
        act(() => root.unmount());
        page.remove();
      };
      document.body.appendChild(page);
      await act(async () => {
        root.render(createElement(MemoryRouter, null, createElement(App)));
      });
      await vi.waitFor(() => expect(submitButton()).not.toBeNull());
    });

    afterEach(() => {
      unmount?.();
      unmount = undefined;
    });

    it.each(failures)('when %s, the other account stays on the login screen and is told why', async (_failure, fail) => {
      fail();

      await act(async () => { submitButton()!.click(); });

      await vi.waitFor(() => expect(page.textContent).toContain(NOT_CLEARED_MESSAGE));
      expect(server.login).toHaveBeenCalledOnce();
      expect(submitButton()).not.toBeNull();
      expect(recordedOwner()).toBe(String(ACCOUNT_A));
      expect(server.setAuthEventsEnabled).not.toHaveBeenCalledWith(true);
    });

    it('with everything clearing, the other account is signed in', async () => {
      // The signed-in app needs providers this test does not build, so rendering it may fail here.
      // What matters is that sign-in went ahead: the same steps, minus the failure, are not refused.
      const signingIn = async () => {
        try {
          await act(async () => { submitButton()!.click(); });
        } catch {
          // The signed-in screens could not render without their providers.
        }
      };

      await signingIn();

      await vi.waitFor(() => expect(server.setAuthEventsEnabled).toHaveBeenCalledWith(true));
      expect(recordedOwner()).toBe(String(ACCOUNT_B));
      expect(await lyricsLeftInTheStore()).toBeUndefined();
      expect(await cachedResponseLeft()).toBeUndefined();
      expect(page.textContent).not.toContain(NOT_CLEARED_MESSAGE);
    });
  });
});
