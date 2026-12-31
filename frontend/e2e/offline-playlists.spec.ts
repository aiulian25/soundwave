import { readFile } from 'node:fs/promises';
import { test, expect, Page } from '@playwright/test';

// Stub the API at context level so requests from the worker also use fixtures.
// IndexedDB and Cache Storage are the browser's real ones.
const STUB_ACCOUNT = { id: 1, username: 'stub', email: 'stub@example.test', password_change_required: false };
const AUDIO_CACHE = 'soundwave-audio-v3';
const API_CACHE = 'soundwave-api-v3';
const TRACK = {
  id: 1, youtube_id: 'stubLyrics', title: 'Lyric track', channel_name: 'x', duration: 60, file_path: 'a.m4a',
  thumbnail_url: '/img/icons/icon-192x192.png',
};
const SUGGESTION = {
  id: 5, track_name: 'Lyric track', artist_name: 'x', plain_lyrics: 'applied words', synced_lyrics: '', instrumental: false, language: 'en', duration: 60,
};
const PARTIAL_PLAYLIST_ID = 'PLpartial';
const partialItem = (id: string) => ({
  id, position: 0, added_date: '2026-01-01T00:00:00Z', audio: { ...TRACK, id, youtube_id: id, title: `Track ${id}` },
});
const PARTIAL_PLAYLIST = {
  id: 2, playlist_id: PARTIAL_PLAYLIST_ID, title: 'Partly saved', description: '', channel_name: 'x', thumbnail_url: '',
  subscribed: true, playlist_type: 'youtube', item_count: 2, remote_total: 2, downloaded_count: 2, progress_percent: 100,
  last_refresh: null, sync_status: 'success', status_display: 'Success', error_message: '', active: true,
  items: [partialItem('X'), partialItem('Y')],
};
const lyricsResponse = (words: string) => ({
  audio_id: TRACK.youtube_id, audio_title: TRACK.title, plain_lyrics: words, synced_lyrics: '', is_instrumental: false,
  source: 'manual', language: 'en', has_lyrics: true, is_synced: false, display_lyrics: words,
  fetch_attempted: true, fetch_attempts: 1, last_error: '',
});

async function stubApi(page: Page) {
  await page.context().route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    const json = (body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

    if (url.pathname === '/api/user/account/') return json(STUB_ACCOUNT);
    if (url.pathname === '/api/stats/record/') return json({}, 503); // Keep unsent plays pending.
    if (url.pathname === '/api/user/config/') return json({ extra_settings: {} });
    if (url.pathname === '/api/audio/list/') return json({ data: [TRACK], next: null });
    if (url.pathname.endsWith('/lyrics/fetch/')) return json(lyricsResponse('new words'));
    if (url.pathname.endsWith('/lyrics/apply/')) return json(lyricsResponse('applied words'));
    if (url.pathname.endsWith('/lyrics/upload/')) return json(lyricsResponse('uploaded words'));
    if (url.pathname.endsWith('/lyrics/suggestions/')) return json({ suggestions: [SUGGESTION] });
    if (url.pathname === `/api/playlist/${PARTIAL_PLAYLIST_ID}/`) return json(PARTIAL_PLAYLIST);
    if (url.pathname === `/api/playlist/${PARTIAL_PLAYLIST_ID}/items/`) return json({ data: PARTIAL_PLAYLIST.items, next: null });
    if (url.pathname.endsWith('/lyrics/') && method === 'GET') return json(lyricsResponse('old words'));
    if (url.pathname.endsWith('/lyrics/') && method === 'DELETE') return route.fulfill({ status: 204 });
    return json({ data: [] });
  });
}

const pendingWork = {
  draft: { youtube_id: 'Y', base_revision: 'original', lines: [{ timeMs: 250, text: 'Unsent edit' }] },
  play: {
    event_id: 'df1b60f8-75d3-4f99-b5d0-b26a2509c455', occurred_at: '2026-01-01T00:00:00Z',
    owner: String(STUB_ACCOUNT.id), youtube_id: 'Y', duration_listened: 45, completed: false,
  },
};

function savePlaylistsAndPin(page: Page, playlists: unknown[], pinnedTrackIds: string[], pending?: typeof pendingWork) {
  return page.evaluate(async ({ saved, pinned, cacheName, pending }) => {
    const cache = await caches.open(cacheName);
    for (const id of pinned) {
      await cache.put(`/api/audio/${id}/download/`, new Response('audio'));
    }
    const db: IDBDatabase = await new Promise((resolve, reject) => {
      const opening = indexedDB.open('soundwave-offline');
      opening.onsuccess = () => resolve(opening.result);
      opening.onerror = () => reject(opening.error);
    });
    const stores = pending ? ['playlists', 'lyricsTimingDrafts', 'listeningOutbox'] : ['playlists'];
    const tx = db.transaction(stores, 'readwrite');
    saved.forEach((playlist) => tx.objectStore('playlists').put(playlist));
    if (pending) {
      tx.objectStore('lyricsTimingDrafts').put(pending.draft);
      tx.objectStore('listeningOutbox').put(pending.play);
    }
    await new Promise<void>((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onabort = () => reject(tx.error);
    });
    db.close();
  }, { saved: playlists, pinned: pinnedTrackIds, cacheName: AUDIO_CACHE, pending });
}

const storedLyrics = (page: Page, youtubeId: string) => page.evaluate(async (id) => {
  const db: IDBDatabase = await new Promise((resolve, reject) => {
    const opening = indexedDB.open('soundwave-offline');
    opening.onsuccess = () => resolve(opening.result);
    opening.onerror = () => reject(opening.error);
  });
  const row: any = await new Promise((resolve) => {
    const reading = db.transaction('lyrics').objectStore('lyrics').get(id);
    reading.onsuccess = () => resolve(reading.result);
  });
  db.close();
  return row?.plain_lyrics ?? null;
}, youtubeId);

const preserved = { drafts: [pendingWork.draft], plays: [pendingWork.play] };

async function prepareCleanup(page: Page) {
  await stubApi(page);
  await page.goto('/offline');
  await expect(page.getByText('Offline Storage')).toBeVisible();
  await page.waitForFunction(() => !!navigator.serviceWorker.controller);
  const playlist = (id: number, title: string, tracks: string[]) => ({
    id, title, playlist_id: `PL${id}`, items: tracks.map(partialItem), offline: true, lastSync: Date.now(),
  });
  await savePlaylistsAndPin(page, [
    playlist(1, 'First mix', ['X', 'Y']),
    playlist(2, 'Second mix', ['Y', 'Z']),
    playlist(3, 'Last mix', ['W']),
  ], ['X', 'Y', 'Z', 'W', 'unrelated'], pendingWork);
  await page.getByRole('button', { name: 'Refresh', exact: true }).click();
  await expect(page.getByText('First mix')).toBeVisible();
}

const cleanupState = (page: Page) => page.evaluate(async (cacheName) => {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const opening = indexedDB.open('soundwave-offline');
    opening.onsuccess = () => resolve(opening.result);
    opening.onerror = () => reject(opening.error);
  });
  const tx = db.transaction(['playlists', 'lyricsTimingDrafts', 'listeningOutbox']);
  const playlists = tx.objectStore('playlists').getAllKeys();
  const drafts = tx.objectStore('lyricsTimingDrafts').getAll();
  const plays = tx.objectStore('listeningOutbox').getAll();
  await new Promise<void>((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onabort = () => reject(tx.error);
  });
  db.close();
  const keys = await (await caches.open(cacheName)).keys();
  const pins = keys.map((key) => new URL(key.url).pathname.split('/')[3]).sort();
  return { playlists: playlists.result, drafts: drafts.result, plays: plays.result, pins };
}, AUDIO_CACHE);

test('Download to device delivers the file and only Make Available Offline keeps audio', async ({ page }) => {
  await stubApi(page);
  const audio = Buffer.from('0123456789');
  await page.context().route('**/api/audio/*/download/', route =>
    route.fulfill({ contentType: 'audio/mpeg', body: audio }));
  await page.context().route('**/api/audio/*/export/', route =>
    route.fulfill({ json: { title: 'Track', artist: 'Artist', current_format: 'mp3', artwork_sources: [] } }));
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'onLine', { get: () => true });
  });
  await page.goto(`/playlists/${PARTIAL_PLAYLIST_ID}`);
  await page.waitForFunction(() => !!navigator.serviceWorker.controller);
  await page.getByRole('button', { name: 'Download to device' }).first().click();
  const exportDialog = page.getByRole('dialog');
  await exportDialog.getByRole('radio', { name: /Original/ }).check();
  const [download] = await Promise.all([
    page.waitForEvent('download', { timeout: 15_000 }),
    exportDialog.getByRole('button', { name: 'Export as MP3' }).click(),
  ]);
  expect(await download.failure()).toBeNull();
  expect(await readFile(await download.path())).toEqual(audio);
  expect(await cleanupState(page)).toMatchObject({ playlists: [], pins: [] });

  await page.getByRole('button', { name: 'Make Available Offline' }).click();
  await expect(page.getByText('2 tracks cached and available without internet')).toBeVisible();
  expect(await cleanupState(page)).toMatchObject({ playlists: [PARTIAL_PLAYLIST.id], pins: ['X', 'Y'] });
  await page.goto('/offline');
  await expect(page.getByText('Saved audio · 20 Bytes')).toBeVisible();
  await expect(page.getByRole('button', { name: /Review files outside playlists/ })).toHaveCount(0);
});

test('review keeps old downloads by default and removes only the confirmed file', async ({ page }) => {
  await prepareCleanup(page);
  await page.evaluate(async (cacheName) => {
    const cache = await caches.open(cacheName);
    const request = new Request('/api/v1/audio/old/download/?source=device', { headers: { Accept: 'audio/mpeg' } });
    await cache.put(request, new Response('old', {
      headers: { Vary: 'Accept', 'Content-Length': '3', 'Content-Disposition': "attachment; filename*=utf-8''Caf%C3%A9.mp3" },
    }));
  }, API_CACHE);
  await page.getByRole('button', { name: 'Refresh', exact: true }).click();
  await expect(page.getByText('Saved audio · 28 Bytes')).toBeVisible();
  const review = page.getByRole('button', { name: 'Review files outside playlists (2)' });
  await review.click();
  const old = page.locator('li', { hasText: 'Café.mp3' });
  await expect(old).toContainText('3 Bytes');
  const unrelated = page.locator('li', { hasText: 'unrelated' });
  await expect(unrelated).toContainText('5 Bytes');
  const dialog = page.getByRole('dialog');
  await unrelated.getByRole('button', { name: 'Remove' }).click();
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(dialog).toBeHidden();
  expect((await cleanupState(page)).pins).toEqual(['W', 'X', 'Y', 'Z', 'unrelated']);

  await unrelated.getByRole('button', { name: 'Remove' }).click();
  await dialog.getByRole('button', { name: 'Remove' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText('Saved audio · 23 Bytes')).toBeVisible();
  expect(await cleanupState(page)).toEqual({ ...preserved, playlists: [1, 2, 3], pins: ['W', 'X', 'Y', 'Z'] });
  await old.getByRole('button', { name: 'Remove' }).click();
  await dialog.getByRole('button', { name: 'Remove' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText('Saved audio · 20 Bytes')).toBeVisible();
  await expect(page.getByRole('button', { name: /Review files outside playlists/ })).toHaveCount(0);
});

test('review protects a track during a save in another tab and rechecks ownership after it commits', async ({ page, context }) => {
  await stubApi(page);
  await page.goto('/offline');
  await page.waitForFunction(() => !!navigator.serviceWorker.controller);
  await savePlaylistsAndPin(page, [], ['X']);
  await page.getByRole('button', { name: 'Refresh', exact: true }).click();
  await page.getByRole('button', { name: 'Review files outside playlists (1)' }).click();
  const removeX = async () => {
    await page.getByRole('button', { name: 'Remove', exact: true }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Remove' }).click();
    await expect(page.getByRole('dialog')).toBeHidden();
  };

  // The worker reuses X, then waits for Y before the page can record the playlist.
  const saving = await context.newPage();
  await saving.addInitScript(() => Object.defineProperty(navigator, 'onLine', { get: () => true }));
  let finishTrack!: () => void;
  const pending = new Promise<void>(resolve => { finishTrack = resolve; });
  const trackRequested = context.waitForEvent('request', request => request.url().endsWith('/api/audio/Y/download/'));
  await context.route('**/api/audio/Y/download/', async route => {
    await pending;
    await route.fulfill({ contentType: 'audio/mpeg', body: 'audio' });
  });
  try {
    await saving.goto(`/playlists/${PARTIAL_PLAYLIST_ID}`);
    await saving.getByRole('button', { name: 'Make Available Offline' }).click();
    await trackRequested;
    await removeX();
    await expect(page.getByText(/The file was kept/)).toBeVisible();
    expect(await cleanupState(page)).toMatchObject({ playlists: [], pins: ['X'] });
  } finally {
    finishTrack();
  }
  await expect(saving.getByText('2 tracks cached and available without internet')).toBeVisible();
  await removeX();
  await expect(page.getByText(PARTIAL_PLAYLIST.title)).toBeVisible();
  await expect(page.getByRole('button', { name: /Review files outside playlists/ })).toHaveCount(0);
  expect(await cleanupState(page)).toMatchObject({ playlists: [PARTIAL_PLAYLIST.id], pins: ['X', 'Y'] });
});

test('playlist cleanup preserves pending work until the account changes', async ({ page }) => {
  await prepareCleanup(page);
  await expect(page.getByText('Saved audio · 25 Bytes')).toBeVisible();
  const dialog = page.getByRole('dialog');
  await page.locator('li', { hasText: 'First mix' }).getByRole('button', { name: 'Delete' }).click();
  await dialog.getByRole('button', { name: 'Remove' }).click();
  await expect(dialog).toBeHidden();
  expect(await cleanupState(page)).toEqual({ ...preserved, playlists: [2, 3], pins: ['W', 'Y', 'Z', 'unrelated'] });
  await expect(page.getByText('Saved audio · 20 Bytes')).toBeVisible();

  await page.getByRole('button', { name: 'Clear All', exact: true }).click();
  await expect(dialog).toContainText('Your unsent lyric timing edits and plays will be kept.');
  await dialog.getByRole('button', { name: 'Clear All' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText('No playlists cached for offline use')).toBeVisible();
  await expect(page.getByText('Saved audio · 5 Bytes')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Review files outside playlists (1)' })).toBeVisible();
  expect(await cleanupState(page)).toEqual({ ...preserved, playlists: [], pins: ['unrelated'] });

  await page.context().route('**/api/user/account/', (route) => route.fulfill({ json: { ...STUB_ACCOUNT, id: 2 } }));
  await page.reload();
  await expect.poll(() => page.evaluate(() => localStorage.getItem('soundwave_data_owner'))).toBe('2');
  expect(await cleanupState(page)).toEqual({ playlists: [], drafts: [], plays: [], pins: [] });
});

test('playlist cleanup stops on partial failure, shows real availability and can retry', async ({ page, context }) => {
  await prepareCleanup(page);
  // Fail one real deletion once. The other track on the second playlist can still be removed.
  await context.serviceWorkers()[0].evaluate(() => {
    const remove = Cache.prototype.delete;
    Cache.prototype.delete = async function (key, options) {
      if (key === '/api/audio/Y/download/') {
        Cache.prototype.delete = remove;
        throw new Error('Simulated cache write failure');
      }
      return remove.call(this, key, options);
    };
  });
  const dialog = page.getByRole('dialog');
  await page.getByRole('button', { name: 'Clear All', exact: true }).click();
  await dialog.getByRole('button', { name: 'Clear All' }).click();
  await expect(dialog.getByRole('alert')).toContainText('Try again');
  await expect(page.getByText('First mix')).toHaveCount(0);
  await expect(page.getByText('1 of 2 tracks playable offline')).toBeVisible();
  expect(await cleanupState(page)).toEqual({ ...preserved, playlists: [2, 3], pins: ['W', 'Y', 'unrelated'] });

  await dialog.getByRole('button', { name: 'Try again' }).click();
  await expect(dialog).toBeHidden();
  expect(await cleanupState(page)).toEqual({ ...preserved, playlists: [], pins: ['unrelated'] });
});

test.describe('playlist cleanup without a worker', () => {
  test.use({ serviceWorkers: 'block' });

  test('explains the scope in Romanian and lets the user cancel after a refusal', async ({ page }) => {
    await stubApi(page);
    await page.addInitScript(() => localStorage.setItem('soundwave_language', 'ro'));
    await page.goto('/offline');
    await expect(page.getByText('Stocare offline')).toBeVisible();
    await savePlaylistsAndPin(page, [{ ...PARTIAL_PLAYLIST, offline: true, lastSync: Date.now() }], ['Y'], pendingWork);
    await page.getByRole('button', { name: 'Actualizează', exact: true }).click();
    await page.getByRole('button', { name: 'Șterge tot' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('Se păstrează modificările de sincronizare a versurilor și redările');
    await dialog.getByRole('button', { name: 'Șterge tot' }).click();
    await expect(dialog.getByRole('alert')).toContainText('Încearcă din nou');
    await dialog.getByRole('button', { name: 'Anulează' }).click();
    await expect(dialog).toBeHidden();
    expect(await cleanupState(page)).toEqual({ ...preserved, playlists: [PARTIAL_PLAYLIST.id], pins: ['Y'] });
  });
});

test('the offline page follows the bytes across reloads and eviction', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  await stubApi(page);
  await page.goto('/offline');
  await expect(page.getByText('Offline Storage')).toBeVisible({ timeout: 20_000 });

  const item = (id: string) => ({ id, position: 0, audio: { youtube_id: id, title: id } });
  await savePlaylistsAndPin(page, [{
    id: 1, playlist_id: 'PLwhole', title: 'Saved playlist', channel_name: 'x', item_count: 2,
    downloaded_count: 2, items: [item('X'), item('Y')], offline: true, lastSync: Date.now(),
  }], ['X', 'Y']);

  await page.reload();
  await expect(page.getByText('2 tracks', { exact: true })).toBeVisible();

  await page.evaluate(async (cacheName) => {
    const cache = await caches.open(cacheName);
    await cache.delete('/api/audio/Y/download/');
  }, AUDIO_CACHE);
  await page.reload();

  await expect(page.getByText('1 of 2 tracks playable offline')).toBeVisible();

  await context.close();
});

test('a partly saved playlist says so and offers the missing tracks', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  await stubApi(page);
  await page.goto('/offline');
  await expect(page.getByText('Offline Storage')).toBeVisible({ timeout: 20_000 });
  await savePlaylistsAndPin(page, [{ ...PARTIAL_PLAYLIST, offline: true, lastSync: Date.now() }], ['X']);

  await page.goto(`/playlists/${PARTIAL_PLAYLIST_ID}`);

  await expect(page.getByText('1 tracks are available offline, 1 are missing')).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole('button', { name: 'Download missing' })).toBeVisible();
  await expect(page.getByText('Partly cached')).toBeVisible();

  await context.close();
});

test('changing or deleting lyrics changes the offline copies', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  await stubApi(page);
  await page.goto('/library');
  await page.getByText(TRACK.title).first().click();
  await expect(page.getByTestId('player-playpause')).toBeVisible({ timeout: 20_000 });

  const lyricsUrl = `/api/audio/${TRACK.youtube_id}/lyrics/`;
  await page.evaluate(async ([cacheName, url]) => {
    const cache = await caches.open(cacheName);
    await cache.put(url, new Response('{"plain_lyrics":"old words"}'));
  }, [API_CACHE, lyricsUrl] as const);
  const storedResponseExists = () => page.evaluate(async ([cacheName, url]) => {
    const cache = await caches.open(cacheName);
    return Boolean(await cache.match(url));
  }, [API_CACHE, lyricsUrl] as const);

  await page.getByTitle('Click to toggle lyrics').first().click();
  await expect.poll(() => storedLyrics(page, TRACK.youtube_id)).toBe('old words');

  await page.getByTitle('Refresh lyrics').click();
  await expect.poll(() => storedLyrics(page, TRACK.youtube_id)).toBe('new words');
  expect(await storedResponseExists()).toBe(false);

  await page.getByTitle('Find Different Lyrics').click();
  await page.getByRole('button', { name: 'Use' }).first().click();
  await expect.poll(() => storedLyrics(page, TRACK.youtube_id)).toBe('applied words');

  await page.setInputFiles('input[type="file"]', {
    name: 'words.lrc', mimeType: 'text/plain', buffer: Buffer.from('[00:01.00]uploaded words'),
  });
  await expect.poll(() => storedLyrics(page, TRACK.youtube_id)).toBe('uploaded words');

  await page.evaluate(async ([cacheName, url]) => {
    const cache = await caches.open(cacheName);
    await cache.put(url, new Response('{"plain_lyrics":"new words"}'));
  }, [API_CACHE, lyricsUrl] as const);
  await page.getByTitle('Find Different Lyrics').click();
  await page.getByRole('button', { name: 'Clear & Search' }).click();
  await expect.poll(() => storedLyrics(page, TRACK.youtube_id)).toBeNull();
  expect(await storedResponseExists()).toBe(false);

  await context.close();
});

test.describe('lyrics across sign-ins', () => {
  test.use({ serviceWorkers: 'block' });

  test('a legacy lyrics row without an owner is unavailable offline', async ({ page, context }) => {
    await stubApi(page);
    await page.goto('/library');
    await page.getByText(TRACK.title).first().click();
    await page.evaluate(async record => {
      const db = await new Promise<IDBDatabase>((resolve, reject) => {
        const request = indexedDB.open('soundwave-offline');
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      const tx = db.transaction('lyrics', 'readwrite');
      tx.objectStore('lyrics').put(record);
      await new Promise<void>((resolve, reject) => {
        tx.oncomplete = () => resolve();
        tx.onabort = () => reject(tx.error);
      });
      db.close();
    }, { youtube_id: TRACK.youtube_id, ...lyricsResponse('unclaimed words') });
    expect(await storedLyrics(page, TRACK.youtube_id)).toBe('unclaimed words');
    await context.setOffline(true);
    await page.getByTitle('Click to toggle lyrics').first().click();
    await expect(page.getByText('Lyrics not available offline')).toBeVisible();
    await expect(page.getByText('unclaimed words')).toHaveCount(0);
  });

  for (const operation of ['read', 'delete']) {
    test(`a late lyrics ${operation} cannot change the next account’s offline copy`, async ({ page, context }) => {
      await stubApi(page);
      const url = `/api/audio/${TRACK.youtube_id}/lyrics/`;
      const second = { ...STUB_ACCOUNT, id: 2, username: 'second' };
      await page.route('**/api/user/logout/', route => route.fulfill({ json: { message: 'Logged out successfully' } }));
      await page.route('**/api/user/login/', route => route.fulfill({ json: { user: second } }));
      const downloads: string[] = [];
      page.on('download', file => downloads.push(file.suggestedFilename()));
      const open = async () => {
        await page.getByText(TRACK.title).first().click();
        await page.getByTitle('Click to toggle lyrics').first().click();
      };
      await page.goto('/library');
      const started = await page.evaluate(() => performance.timeOrigin);

      let release!: () => void;
      const held = new Promise<void>(resolve => { release = resolve; });
      const waitForOldResponse = async (endpoint: string, action: () => Promise<void>) => {
        const [request] = await Promise.all([page.waitForRequest(r => r.url().endsWith(endpoint)), action()]);
        // A canceled request has no response. Otherwise wait until its complete body arrives.
        return async () => (await request.response())?.finished();
      };
      let attachment: (() => Promise<unknown>) | undefined;
      try {
        if (operation === 'delete') {
          await open();
          await expect.poll(() => storedLyrics(page, TRACK.youtube_id)).toBe('old words');
          await page.route('**/lyrics/download/**', async route => {
            await held;
            await route.fulfill({ contentType: 'text/plain', body: 'first account attachment' });
          });
          await page.getByTitle('Download lyrics').click();
          attachment = await waitForOldResponse('download/?type=txt', () => page.getByText('Download .TXT (plain)').click());
          await page.getByTitle('Find Different Lyrics').click();
        }
        await page.route('**' + url, async route => {
          await held;
          if (operation === 'delete') await route.fulfill({ status: 204 });
          else await route.fulfill({ json: lyricsResponse('first account words') });
        }, { times: 1 });
        const reply = await waitForOldResponse(url, operation === 'read' ? open
          : () => page.getByRole('button', { name: 'Clear & Search' }).click());

        await page.getByTestId('topbar-logout').click();
        await page.getByTestId('login-username').fill(second.username);
        await page.route('**/api/user/account/', route => route.fulfill({ json: second }));
        await page.route('**' + url, route => route.fulfill({ json: lyricsResponse('second account words') }));
        await page.getByTestId('login-password').fill('sample');
        await page.getByTestId('login-submit').click();
        await page.getByRole('button', { name: 'Library', exact: true }).click();
        expect(await page.evaluate(() => localStorage.getItem('soundwave_data_owner'))).toBe(String(second.id));
        await open();
        await expect.poll(() => storedLyrics(page, TRACK.youtube_id)).toBe('second account words');
        await page.getByTitle('Refresh lyrics').locator('..').getByRole('button', { name: 'Close', exact: true }).click();

        release();
        await Promise.all([reply(), attachment?.()]);
        await context.setOffline(true);
        await page.route('**' + url, route => route.abort());
        await page.getByTitle('Click to toggle lyrics').first().click();
        expect(await storedLyrics(page, TRACK.youtube_id)).toBe('second account words');
        await expect(page.getByText('second account words')).toBeVisible();
        await expect(page.getByText('first account words')).toHaveCount(0);
        expect(downloads).toEqual([]);
        expect(await page.evaluate(() => performance.timeOrigin)).toBe(started);
      } finally {
        release();
      }
    });
  }
});

for (const kind of ['custom', 'legacy'] as const) {
  test(`offline ${kind} playlist keeps verified progress and reloads on reconnect`, async ({ browser }) => {
    const context = await browser.newContext({ serviceWorkers: 'block' });
    const page = await context.newPage();
    await stubApi(page);
    const online = { ...PARTIAL_PLAYLIST, playlist_type: kind === 'custom' ? 'custom' : 'youtube' };
    await page.route('**/api/playlist/', route => route.fulfill({ json: { data: [online] } }));
    await page.route('**/api/playlist/PLpartial/', route => route.fulfill({ json: online }));
    await page.goto('/playlists');
    await expect(page.getByText('Partly saved', { exact: true })).toBeVisible();
    await savePlaylistsAndPin(page, [{ ...online, playlist_type: kind === 'custom' ? 'custom' : undefined,
      offline: true, lastSync: Date.now() }], ['X']);
    await context.setOffline(true);
    await expect(page.getByText('1/2', { exact: true })).toBeVisible();
    await expect(page.getByText('50%', { exact: true })).toBeVisible();
    await expect(page.locator('[aria-label="Sync playlist"],[aria-label="Force recheck missing files"]')).toHaveCount(0);
    await context.setOffline(false);
    await page.goto('/playlists/PLpartial');
    await expect(page.getByTestId('track-row')).toHaveCount(2);
    await context.setOffline(true);
    await expect(page.getByTestId('track-row')).toHaveCount(1);
    await expect(page.getByRole('progressbar').first()).toHaveAttribute('aria-valuenow', '50');
    const recheck = page.getByRole('button', { name: 'Force Recheck', exact: true });
    await expect(recheck).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Play All' })).toBeEnabled();
    await context.setOffline(false);
    await expect(page.getByTestId('track-row')).toHaveCount(2);
    await expect(recheck).toHaveCount(kind === 'custom' ? 0 : 1);
    expect(await cleanupState(page)).toMatchObject({ playlists: [2], pins: ['X'] });
    await context.close();
  });
}

test('saving a custom playlist records its type in the offline manifest', async ({ page }) => {
  await stubApi(page);
  await page.context().route('**/api/playlist/PLpartial/', route =>
    route.fulfill({ json: { ...PARTIAL_PLAYLIST, playlist_type: 'custom', subscribed: false } }));
  await page.context().route('**/api/audio/*/download/', route =>
    route.fulfill({ contentType: 'audio/mpeg', body: Buffer.from('fixture') }));
  await page.goto('/playlists/PLpartial');
  await page.waitForFunction(() => !!navigator.serviceWorker.controller);
  await page.getByRole('button', { name: 'Make Available Offline' }).click();
  await expect(page.getByText('2 tracks cached and available without internet')).toBeVisible();
  expect(await page.evaluate(async () => {
    const db = await new Promise<IDBDatabase>((resolve, reject) => {
      const open = indexedDB.open('soundwave-offline');
      open.onsuccess = () => resolve(open.result);
      open.onerror = () => reject(open.error);
    });
    const read = db.transaction('playlists').objectStore('playlists').get(2);
    return new Promise<string>((resolve, reject) => {
      read.onsuccess = () => { db.close(); resolve(read.result.playlist_type); };
      read.onerror = () => reject(read.error);
    });
  })).toBe('custom');
});

for (const problem of ['refused', 'failed', 'cancel'] as const) {
  test(`initial worker ${problem} leaves offline save recoverable`, async ({ page }) => {
    await stubApi(page);
    await page.context().route('**/api/audio/*/download/', route =>
      route.fulfill({ contentType: 'audio/mpeg', body: Buffer.from('audio') }));
    await page.addInitScript(problem => {
      Object.defineProperty(navigator, 'onLine', { value: true });
      const sw = navigator.serviceWorker;
      const register = sw.register.bind(sw);
      Object.defineProperty(sw, 'register', { value: async () => {
        if (problem === 'refused') throw new Error('registration refused');
        const installing = Object.assign(new EventTarget(), { state: 'installing' });
        window.addEventListener('fail-install', () => {
          installing.state = 'redundant';
          installing.dispatchEvent(new Event('statechange'));
        });
        window.addEventListener('activate-real-worker', () => void register('/service-worker.js'));
        return Object.assign(new EventTarget(), { installing, active: null });
      } });
    }, problem);
    await page.goto(`/playlists/${PARTIAL_PLAYLIST_ID}`);
    const save = page.getByRole('button', { name: 'Make Available Offline' });
    await expect(save).toBeVisible();
    if (problem !== 'refused') {
      await save.click();
      const cancel = page.getByRole('button', { name: 'Cancel', exact: true });
      await expect(cancel).toBeVisible();
      if (problem === 'cancel') {
        await cancel.click();
        await expect(page.getByText('Offline download canceled')).toBeVisible();
      } else {
        await page.evaluate(() => window.dispatchEvent(new Event('fail-install')));
      }
    }
    if (problem !== 'cancel') {
      await expect(page.getByText(/Offline saving is unavailable/)).toBeVisible();
      await expect(save).toBeDisabled();
    }
    await expect.poll(() => page.evaluate(async () => (await navigator.locks.query()).held
      ?.some(lock => lock.name === 'soundwave-offline-playlist-save'))).toBe(false);
    if (problem === 'refused') return;
    await page.evaluate(() => window.dispatchEvent(new Event('activate-real-worker')));
    await page.waitForFunction(() => !!navigator.serviceWorker.controller);
    await expect(save).toBeEnabled();
    expect(await cleanupState(page)).toMatchObject({ playlists: [], pins: [] });
    await save.click();
    await expect(page.getByText('2 tracks cached and available without internet')).toBeVisible();
    expect(await cleanupState(page)).toMatchObject({ playlists: [PARTIAL_PLAYLIST.id], pins: ['X', 'Y'] });
  });
}

for (const cancel of [false, true]) {
  test(`ordinary removal preserves another tab's ${cancel ? 'canceled' : 'completed'} save`, async ({ page, context }) => {
    await stubApi(page);
    await page.goto('/offline');
    await page.waitForFunction(() => !!navigator.serviceWorker.controller);
    const mix = (id: number, track: string) => ({
      id, title: 'Mix ' + track, playlist_id: 'old' + id, items: [partialItem(track)], offline: true, lastSync: Date.now(),
    });
    await savePlaylistsAndPin(page, [mix(1, 'X'), mix(3, 'Z')], ['X', 'Z'], pendingWork);
    await page.getByRole('button', { name: 'Refresh', exact: true }).click();
    const saving = await context.newPage();
    let release!: () => void;
    const held = new Promise<void>(resolve => { release = resolve; });
    const requested = context.waitForEvent('request', request => request.url().endsWith('/api/audio/Y/download/'));
    await context.route('**/api/audio/Y/download/', async route => {
      await held;
      await route.fulfill({ contentType: 'audio/mpeg', body: 'audio' });
    });
    const remove = async (title: string) => {
      await page.locator('li', { has: page.getByText(title, { exact: true }) })
        .getByRole('button', { name: 'Delete', exact: true }).click();
      await page.getByRole('dialog').getByRole('button', { name: 'Remove', exact: true }).click();
    };
    try {
      await saving.goto(`/playlists/${PARTIAL_PLAYLIST_ID}`);
      await saving.getByRole('button', { name: 'Make Available Offline' }).click();
      await requested;
      await remove('Mix X');
      await expect(page.getByText(/Offline files are busy/)).toBeVisible();
      expect(await cleanupState(page)).toEqual({ ...preserved, playlists: [1, 3], pins: ['X', 'Z'] });
      if (cancel) await saving.getByRole('button', { name: 'Cancel', exact: true }).click();
    } finally {
      release();
    }
    await expect(saving.getByText(cancel ? /1 tracks cached, 1 failed/ : /2 tracks cached and available/)).toBeVisible();
    await remove('Mix X');
    await expect(page.getByText('Mix X', { exact: true })).toHaveCount(0);
    await remove('Mix Z');
    await expect(page.getByText('Mix Z', { exact: true })).toHaveCount(0);
    expect(await cleanupState(page)).toEqual({ ...preserved, playlists: [2], pins: cancel ? ['X'] : ['X', 'Y'] });
  });
}

test('ordinary removal without Web Locks leaves the playlist and pins intact', async ({ page }) => {
  await page.addInitScript(() => Object.defineProperty(navigator, 'locks', { value: undefined }));
  await prepareCleanup(page);
  await page.locator('li', { has: page.getByText('First mix', { exact: true }) })
    .getByRole('button', { name: 'Delete', exact: true }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Remove', exact: true }).click();
  await expect(page.getByText(/cannot coordinate removal across tabs/)).toBeVisible();
  expect(await cleanupState(page)).toEqual({ ...preserved, playlists: [1, 2, 3], pins: ['W', 'X', 'Y', 'Z', 'unrelated'] });
});

for (const language of ['en', 'ro']) {
  test(`localized worker progress and single removal heading in ${language}`, async ({ page, context }) => {
    const ro = language === 'ro';
    await stubApi(page);
    await page.addInitScript(lng => localStorage.setItem('soundwave_language', lng), language);
    let release!: () => void;
    const held = new Promise<void>(resolve => { release = resolve; });
    await context.route('**/api/audio/*/download/', async route => {
      await held;
      await route.fulfill({ contentType: 'audio/mpeg', body: 'fixture' });
    });
    await page.goto('/playlists/PLpartial');
    await page.waitForFunction(() => !!navigator.serviceWorker.controller);
    await page.getByRole('button', { name: ro ? 'Fă disponibil offline' : 'Make Available Offline' }).click();
    try {
      await expect(page.getByText(ro ? 'Melodia 1/2 (1/3)' : 'Track 1/2 (1/3)')).toBeVisible();
    } finally {
      release();
    }
    await expect(page.getByText(ro ? '2 melodii în cache și disponibile fără internet'
      : '2 tracks cached and available without internet')).toBeVisible();
    await page.goto('/offline');
    await page.locator('li', { hasText: 'Partly saved' })
      .getByRole('button', { name: ro ? 'Șterge' : 'Delete', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByRole('heading')).toHaveText([ro ? 'Elimini playlistul offline?' : 'Remove Offline Playlist?']);
    await dialog.getByRole('button', { name: ro ? 'Elimină' : 'Remove', exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(page.getByText('Partly saved', { exact: true })).toHaveCount(0);
  });
}
