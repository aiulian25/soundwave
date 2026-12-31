import { test, expect, Page } from '@playwright/test';
import { silentWav } from './audioFixture';
import { E2E_PASSWORD, E2E_SECOND_USERNAME, E2E_USERNAME, login } from './helpers';

const IMPORTED_TITLE = 'a-private-import';
const LEGACY_TITLE = 'Unclaimed Legacy Track';
const ACCOUNT_API = '/api/user/account/';
const SENSITIVE_API = '/api/user/api-keys/';
const LEGACY_DB = 'SoundWaveLocalAudio';
const LEGACY_STORE = 'audioFiles';

async function selectFile(page: Page, title: string, seconds: number) {
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: 'Select Files' }).click();
  await (await chooser).setFiles({ name: `${title}.wav`, mimeType: 'audio/wav', buffer: silentWav(seconds) });
  await expect(page.getByText(title).first()).toBeVisible({ timeout: 20_000 });
}

async function importFile(page: Page) {
  await page.goto('/local-files');
  await selectFile(page, IMPORTED_TITLE, 0.1);
}

/** Text of a response in Cache Storage, or null when no cache holds it. */
const cachedBody = (page: Page, path: string) =>
  page.evaluate(async (url) => {
    // ignoreVary: otherwise a differing request header would read as "not cached" and let
    // the absence checks below pass for the wrong reason.
    const cached = await caches.match(url, { ignoreVary: true });
    return cached ? cached.text() : null;
  }, path);

/** Fetch through the controlling service worker, so the response lands in its cache. */
async function fetchThroughWorker(page: Page, path: string) {
  await page.evaluate(async (url) => {
    await navigator.serviceWorker.ready;
    await fetch(url, { credentials: 'include' });
  }, path);
}

async function reloadUnderWorker(page: Page) {
  await page.evaluate(() => navigator.serviceWorker.ready);
  await page.reload();
  await expect.poll(() => page.evaluate(() => !!navigator.serviceWorker.controller)).toBe(true);
}

const seedLegacyImport = (page: Page) =>
  page.evaluate(
    ([name, store, title]) =>
      new Promise<void>((resolve, reject) => {
        const request = indexedDB.open(name, 1);
        request.onupgradeneeded = () => request.result.createObjectStore(store, { keyPath: 'id' });
        request.onerror = () => reject(request.error);
        request.onsuccess = () => {
          const transaction = request.result.transaction([store], 'readwrite');
          transaction.objectStore(store).put({
            id: 'legacy-1', title, artist: 'Nobody', album: '', year: null, genre: '', duration: 1,
            fileName: 'legacy.wav', fileSize: 1, mimeType: 'audio/wav', addedDate: new Date(), playCount: 0,
          });
          transaction.oncomplete = () => {
            request.result.close();
            resolve();
          };
        };
      }),
    [LEGACY_DB, LEGACY_STORE, LEGACY_TITLE],
  );

const logoutButton = (page: Page) => page.getByTestId('topbar-logout');
const LOGOUT_API = '**/api/user/logout/';

test('an expired resume dialog cannot follow the next account or delete its session', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  const title = 'First listener private track';
  const device = 'First listener private device';
  const requests: string[] = [];
  const first = { id: 1, username: 'first' };
  const second = { id: 2, username: 'second' };
  let user = first;
  try {
    // Keep both sessions in one document without using the suite's shared login quota.
    await page.route(url => url.pathname.startsWith('/api/'), route => {
      const path = new URL(route.request().url()).pathname;
      if (path === ACCOUNT_API) return route.fulfill({ json: user });
      if (path === '/api/user/logout/') return route.fulfill({ json: { message: 'Logged out successfully' } });
      if (path === '/api/user/login/') {
        user = second;
        return route.fulfill({ json: { user } });
      }
      if (path === '/api/user/config/') {
        return route.fulfill({ json: { extra_settings: {}, playback_sync_enabled: user === first } });
      }
      if (!path.startsWith('/api/playback-sync/')) return route.fulfill({ json: { data: [], next: null } });
      const method = route.request().method();
      if (user === second || method === 'DELETE') requests.push(method);
      if (user === second || method !== 'GET') return route.fulfill({ json: { has_session: false } });
      return route.fulfill({ json: { has_session: true, session: {
        youtube_id: 'first', position: 30, device_name: device, seconds_since_update: 60, is_live: false,
        audio_details: { id: 1, youtube_id: 'first', title, duration: 100 },
      } } });
    });
    await page.goto('/');
    const origin = await page.evaluate(() => performance.timeOrigin);
    const dialog = page.getByRole('dialog', { name: 'Continue Listening?' });
    await expect(dialog).toContainText(title);
    await expect(dialog).toContainText(device);
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('auth-required')));
    await expect(page.getByTestId('login-username')).toBeVisible();

    await page.getByTestId('login-username').fill(second.username);
    await page.getByTestId('login-password').fill('sample');
    await page.getByTestId('login-submit').click();
    await expect(logoutButton(page)).toBeVisible();
    await page.waitForLoadState('networkidle');
    expect(await page.evaluate(() => localStorage.getItem('soundwave_data_owner'))).toBe(String(second.id));
    expect(await page.evaluate(() => performance.timeOrigin)).toBe(origin);
    const visible = await page.locator('body').innerText();
    // Exercise the stale action too, with any DELETE intercepted before it reaches the server.
    if (await dialog.isVisible()) await dialog.getByRole('button', { name: 'Not Now' }).click();
    await expect(dialog).toHaveCount(0);
    expect.soft(visible).not.toContain(title);
    expect.soft(visible).not.toContain(device);
    expect(requests).toEqual([]);
  } finally {
    await context.close();
  }
});

test('unconfirmed logout locks both tabs through reload and reconnect without losing imports', async ({ page, context }) => {
  await login(page);
  await expect(logoutButton(page)).toBeVisible();
  await reloadUnderWorker(page);
  await importFile(page);
  await page.evaluate(() => { document.cookie = 'other_app=keep; path=/'; });
  const other = await context.newPage();
  await other.goto('/');
  await expect(logoutButton(other)).toBeVisible();

  let attempts = 0;
  await context.route(LOGOUT_API, route => {
    attempts++;
    return route.abort();
  });
  await logoutButton(page).click();
  const checkLocked = async (tab: Page) => {
    await expect(tab.getByTestId('logout-pending')).toContainText('session may still be active');
    await expect(tab.getByTestId('login-submit')).toHaveCount(0);
    await expect(logoutButton(tab)).toHaveCount(0);
    await expect(tab.getByText(IMPORTED_TITLE)).toHaveCount(0);
  };
  await checkLocked(page);
  await checkLocked(other);
  await expect(page.getByTestId('logout-retry')).toBeEnabled();
  // The API client shares cookies and bypasses the service worker's account cache.
  expect((await page.request.get(ACCOUNT_API)).status()).toBe(200);
  expect(await page.evaluate(() => document.cookie)).toContain('other_app=keep');
  await expect.poll(() => cachedBody(page, ACCOUNT_API)).toBeNull();
  const beforeReload = attempts;
  await page.reload();
  await checkLocked(page);
  await expect.poll(() => attempts).toBe(beforeReload + 1);
  await expect(page.getByTestId('logout-retry')).toBeEnabled();

  await context.setOffline(true);
  await context.unroute(LOGOUT_API);
  const confirmed = context.waitForEvent('response', response => response.url().endsWith('/api/user/logout/'));
  await context.setOffline(false);
  expect((await confirmed).status()).toBe(200);
  for (const tab of [page, other]) await expect(tab.getByTestId('login-submit')).toBeVisible();
  expect((await page.request.get(ACCOUNT_API)).status()).toBe(401);
  expect(await page.evaluate(() => document.cookie)).toContain('other_app=keep');

  await login(page);
  await expect(logoutButton(page)).toBeVisible();
  await expect(logoutButton(other)).toBeVisible();
  await other.evaluate(() => window.dispatchEvent(new Event('online')));
  await page.goto('/local-files');
  await expect(page.getByText(IMPORTED_TITLE).first()).toBeVisible();
  // A surviving title alone would miss a lost file payload.
  const bytes = await page.evaluate(async ([name, store]) => {
    const read = <T,>(request: IDBRequest<T>) => new Promise<T>((resolve, reject) => {
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    const db = await read(indexedDB.open(`${name}-account-${localStorage.getItem('soundwave_data_owner')}`));
    try {
      const [entry] = await read(db.transaction(store).objectStore(store).getAll());
      return Array.from(new Uint8Array(await entry.file.arrayBuffer()));
    } finally {
      db.close();
    }
  }, [LEGACY_DB, LEGACY_STORE]);
  expect(Buffer.from(bytes)).toEqual(silentWav(0.1));
  expect((await page.request.get(ACCOUNT_API)).status()).toBe(200);
});

test('a timed-out logout can be retried after the server has already ended the session', async ({ page }) => {
  await login(page);
  await expect(logoutButton(page)).toBeVisible();
  // Deliver the POST to Django but withhold its response from the app.
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  await page.route(LOGOUT_API, async route => {
    const response = await route.fetch();
    expect(response.status()).toBe(200);
    await held;
    await route.abort();
  }, { times: 1 });
  try {
    await logoutButton(page).click();
    await expect(page.getByTestId('logout-pending')).toBeVisible();
    await expect(page.getByTestId('logout-retry')).toBeEnabled({ timeout: 12_000 });
    expect((await page.request.get(ACCOUNT_API)).status()).toBe(401);
  } finally {
    release();
  }
  await page.route(LOGOUT_API, route => route.fulfill({ status: 403, json: { detail: 'CSRF Failed' } }), { times: 1 });
  await page.getByTestId('logout-retry').click();
  await expect(page.getByTestId('logout-retry')).toBeEnabled();
  await expect(page.getByTestId('login-submit')).toHaveCount(0);
  const retry = page.waitForResponse(LOGOUT_API);
  await page.getByTestId('logout-retry').click();
  expect((await retry).status()).toBe(401);
  await expect(page.getByTestId('login-submit')).toBeVisible();
});

test('a full local storage quota still locks both tabs and keeps the retry across reload', async ({ page, context }) => {
  await login(page);
  await expect(logoutButton(page)).toBeVisible();
  const peer = await context.newPage();
  await peer.goto('/');
  await expect(logoutButton(peer)).toBeVisible();
  await page.evaluate(() => {
    const write = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      if (key === 'soundwave_pending_logout') throw new DOMException('Full', 'QuotaExceededError');
      write.call(this, key, value);
    };
  });
  await context.route(LOGOUT_API, route => route.abort());
  await logoutButton(page).click();
  for (const tab of [page, peer]) await expect(tab.getByTestId('logout-pending')).toBeVisible();
  await expect(page.getByTestId('logout-retry')).toBeEnabled();
  await peer.reload();
  await expect(peer.getByTestId('logout-retry')).toBeEnabled();
  await context.unroute(LOGOUT_API);
  await peer.getByTestId('logout-retry').click();
  for (const tab of [page, peer]) await expect(tab.getByTestId('login-submit')).toBeVisible();
  expect((await page.request.get(ACCOUNT_API)).status()).toBe(401);
  expect((await context.cookies()).some(cookie => cookie.name === 'soundwave_pending_logout')).toBe(false);
});

// One flow on purpose: logins are rate limited to 10 a minute across the whole suite.
test('accounts sharing a browser cannot see each other, and logout always finishes', async ({
  page,
  context,
  browser,
}) => {
  await test.step('A imports a file and fills the caches', async () => {
    await login(page, E2E_USERNAME);
    await reloadUnderWorker(page);
    await importFile(page);
    await fetchThroughWorker(page, ACCOUNT_API);
    await fetchThroughWorker(page, SENSITIVE_API);
    await expect.poll(() => cachedBody(page, ACCOUNT_API)).toContain(E2E_USERNAME);
    expect(await cachedBody(page, SENSITIVE_API)).toBeNull();
  });
  const accountACookies = await context.cookies();

  await test.step('A session expires without a logout, then B signs in', async () => {
    await context.clearCookies();
    await login(page, E2E_SECOND_USERNAME);
    await expect.poll(async () => (await cachedBody(page, ACCOUNT_API)) ?? '').not.toContain(`"${E2E_USERNAME}"`);
    await page.goto('/local-files');
    await expect(page.getByRole('button', { name: 'Select Files' })).toBeVisible();
    await expect(page.getByText(IMPORTED_TITLE)).toHaveCount(0);
  });
  const accountBCookies = await context.cookies();

  await test.step('old imports are only added after someone explicitly claims them', async () => {
    await seedLegacyImport(page);
    await page.reload();
    await expect(page.getByTestId('local-files-unclaimed')).toBeVisible();
    await expect(page.getByText(LEGACY_TITLE)).toHaveCount(0);
    await page.getByTestId('local-files-claim').click();
    await expect(page.getByText(LEGACY_TITLE).first()).toBeVisible();
    await page.reload();
    await expect(page.getByText(LEGACY_TITLE).first()).toBeVisible();
    await expect(page.getByTestId('local-files-unclaimed')).toHaveCount(0);
  });

  await test.step('returning to A brings back only A imports', async () => {
    await context.clearCookies();
    await context.addCookies(accountACookies);
    await page.goto('/local-files');
    await expect(page.getByText(IMPORTED_TITLE).first()).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText(LEGACY_TITLE)).toHaveCount(0);
  });

  await test.step('logout finishes with no service worker at all', async () => {
    const storageState = await context.storageState();
    const blockedContext = await browser.newContext({ serviceWorkers: 'block', storageState });
    const blockedPage = await blockedContext.newPage();
    await blockedPage.goto('/');
    await logoutButton(blockedPage).click();
    await expect(blockedPage.getByTestId('login-submit')).toBeVisible({ timeout: 5_000 });
    await blockedContext.close();
  });

  await test.step('logging out in one tab signs the other tab out', async () => {
    await context.clearCookies();
    await context.addCookies(accountBCookies);
    await page.goto('/');
    await expect(logoutButton(page)).toBeVisible();
    const otherTab = await context.newPage();
    await otherTab.goto('/');
    await expect(logoutButton(otherTab)).toBeVisible();
    await logoutButton(page).click();
    await expect(page.getByTestId('login-submit')).toBeVisible({ timeout: 10_000 });
    await expect(otherTab.getByTestId('login-submit')).toBeVisible({ timeout: 15_000 });
    expect(await cachedBody(page, ACCOUNT_API)).toBeNull();
  });
});

// Stay in one document. Navigating to sign in again would reset the very providers under test.
test('playback history, equalizer presets and sleep timers stay with their account', async ({ page, context }) => {
  const config = '/api/user/config/';
  const preset = 'Private bass ' + Date.now();
  const button = (name: string) => page.getByRole('button', { name, exact: true });
  const eq = page.getByRole('button', { name: /^Equalizer/ });
  const selection = page.getByRole('dialog').getByRole('combobox');
  const audio = page.locator('audio');
  const history = () => page.evaluate(() => JSON.parse(localStorage.getItem('soundwave_play_history') ?? '[]') as (number | string)[]);
  // Independently obtain the queue's IDs from this owner's imported files, in key order.
  const localIds = () => page.evaluate(async ([name, store]) => {
    const read = <T,>(request: IDBRequest<T>) => new Promise<T>((resolve, reject) => {
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    const db = await read(indexedDB.open(`${name}-account-${localStorage.getItem('soundwave_data_owner')}`));
    try {
      const keys = await read(db.transaction(store).objectStore(store).getAllKeys());
      return keys.map(key => `local:${String(key)}`);
    } finally {
      db.close();
    }
  }, [LEGACY_DB, LEGACY_STORE]);
  const extras = async () => (await (await page.request.get(config)).json()).extra_settings;
  const save = async (action: () => Promise<void>) => {
    const [saved] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith(config) && r.request().method() === 'POST'
        && !!r.request().postDataJSON().extra_settings?.equalizer),
      action(),
    ]);
    expect(saved.status()).toBe(200);
  };
  const playing = (previous = '') => expect.poll(() => audio.evaluate((el: HTMLAudioElement, old) =>
    el.currentSrc !== old && el.currentTime > 0 && !el.paused, previous)).toBe(true);
  const playFirst = async () => {
    await page.getByTestId('track-row').first().click();
    await playing();
  };

  await login(page);
  const started = await page.evaluate(() => performance.timeOrigin);
  const switchTo = async (username: string) => {
    await logoutButton(page).click();
    await page.getByTestId('login-username').fill(username);
    await page.getByTestId('login-password').fill(E2E_PASSWORD);
    await page.getByTestId('login-submit').click();
    await expect(logoutButton(page)).toBeVisible();
    expect(await page.evaluate(() => performance.timeOrigin)).toBe(started);
    expect((await (await page.request.get(ACCOUNT_API)).json()).username).toBe(username);
  };
  // Both seeded accounts are shared with other specs. Undo only our extra settings after each turn.
  const restore = async (username: string, original: unknown) => {
    expect((await (await page.request.get(ACCOUNT_API)).json()).username).toBe(username);
    const csrf = (await context.cookies()).find(cookie => cookie.name === 'csrftoken')!;
    const response = await page.request.post(config, {
      headers: { 'X-CSRFToken': csrf.value, Origin: new URL(page.url()).origin },
      data: { extra_settings: original },
    });
    expect(response.status()).toBe(200);
  };
  const originalA = await extras();
  try {
    await button('Local Files').click();
    await selectFile(page, IMPORTED_TITLE, 60);
    const [trackA] = await localIds();
    await playFirst();
    await expect.poll(history).toEqual([trackA]);
    await eq.click();
    await selection.click();
    await save(() => page.getByRole('option', { name: 'Bass Boost' }).click());
    await button('Save as Custom Preset').click();
    await page.getByLabel('Preset Name').fill(preset);
    await save(() => button('Save').click());
    await expect(selection).toHaveText(preset);
    const savedA = (await extras()).equalizer;
    expect(savedA.customPresets).toContainEqual(expect.objectContaining({ id: savedA.activePresetId, name: preset }));
    await page.getByRole('dialog').getByRole('button', { name: 'Close' }).click();
    await button('Sleep timer').click();
    await button('This Track').click();
    await button('Start Sleep Timer').click();
    await expect(button('Sleep timer active')).toBeVisible();

    const writes: string[] = [];
    page.on('request', request => {
      if (request.url().endsWith(config) && request.method() === 'POST') writes.push(request.postData() ?? '');
    });
    await switchTo(E2E_SECOND_USERNAME);
    const originalB = await extras();
    try {
      await button('Local Files').click();
      await selectFile(page, 'second-account-one', 60);
      await selectFile(page, 'second-account-two', 60);
      await expect(page.getByText(IMPORTED_TITLE)).toHaveCount(0);
      const tracksB = await localIds();
      expect(tracksB).toHaveLength(2);
      expect(tracksB).not.toContain(trackA);
      await playFirst();
      await expect.poll(history).toEqual([tracksB[0]]);
      await expect(button('Sleep timer')).toBeVisible();
      const source = await audio.evaluate((el: HTMLAudioElement) => {
        const current = el.currentSrc;
        el.currentTime = el.duration - 0.25;
        return current;
      });
      await playing(source);
      await expect.poll(history).toEqual(tracksB);
      await eq.click();
      await expect(selection).not.toHaveText(preset);
      await selection.click();
      await expect(page.getByRole('option', { name: preset })).toHaveCount(0);
      await save(() => page.getByRole('option', { name: 'Jazz' }).click());
      const savedB = await extras();
      expect(savedB.equalizer.activePresetId).toBe('jazz');
      expect(writes.some(body => JSON.parse(body).extra_settings?.equalizer?.activePresetId === 'jazz')).toBe(true);
      for (const value of [preset, savedA.activePresetId, String(trackA)]) {
        expect(JSON.stringify([writes, savedB])).not.toContain(value);
      }
      await page.getByRole('dialog').getByRole('button', { name: 'Close' }).click();
    } finally {
      await restore(E2E_SECOND_USERNAME, originalB);
      await switchTo(E2E_USERNAME);
    }

    await button('Local Files').click();
    await expect(page.getByText(IMPORTED_TITLE).first()).toBeVisible();
    await playFirst();
    await expect.poll(history).toEqual([trackA]);
    await expect(button('Sleep timer')).toBeVisible();
    await eq.click();
    await expect(selection).toHaveText(preset);
    await expect(page.getByRole('dialog').getByRole('slider').first()).toHaveValue('6');
  } finally {
    await restore(E2E_USERNAME, originalA);
  }
});
