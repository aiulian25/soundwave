import { test, expect, Page } from '@playwright/test';

// The API is stubbed, so this exercises the browser side alone and uses no real login:
// logins are rate limited across the whole suite. Workers are blocked so every request
// reaches page.route.
const STUB_ACCOUNT = { id: 1, username: 'stub', email: 'stub@example.test', password_change_required: false };
const PLAYLIST_ID = 'PLstubcounts';
const PLAYLIST = {
  id: 1,
  playlist_id: PLAYLIST_ID,
  title: 'Counted playlist',
  description: '',
  channel_name: 'Someone',
  thumbnail_url: '',
  subscribed: true,
  playlist_type: 'youtube',
  // Local memberships. The labelled total must come from remote_total instead.
  item_count: 40,
  remote_total: 100,
  local_available: 40,
  downloaded_count: 40,
  remote_unavailable_count: 3,
  pending: 7,
  failed: 2,
  progress_percent: 41,
  last_refresh: null,
  sync_status: 'stale',
  status_display: 'Stale',
  error_message: '',
  active: true,
  items: [],
};

async function stubApi(page: Page, getPlaylist: () => { items: unknown[] } = () => PLAYLIST) {
  // This fixture serves the online API even when Chromium has only loopback access.
  await page.addInitScript(() => Object.defineProperty(navigator, 'onLine', { value: true }));
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const url = new URL(route.request().url());
    const json = (body: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

    if (url.pathname === '/api/user/account/') return json(STUB_ACCOUNT);
    if (url.pathname === '/api/user/config/') return json({ extra_settings: {} });
    if (url.pathname === '/api/playlist/') return json({ data: [getPlaylist()], next: null });
    if (url.pathname === `/api/playlist/${PLAYLIST_ID}/`) return json(getPlaylist());
    if (url.pathname === `/api/playlist/${PLAYLIST_ID}/items/`) return json({ data: getPlaylist().items, next: null });
    return json({ data: [] });
  });
}

async function openSignedIn(browser: import('@playwright/test').Browser, path: string) {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  await stubApi(page);
  await page.goto(path);
  return { context, page };
}

test('the playlist page labels remote, local and outstanding counts separately', async ({ browser }) => {
  const { context, page } = await openSignedIn(browser, `/playlists/${PLAYLIST_ID}`);

  const statValue = (label: string) => page.getByText(label, { exact: true }).locator('xpath=following-sibling::*[1]');
  await expect(statValue('Total Tracks')).toHaveText('100');
  await expect(statValue('Downloaded')).toHaveText('40');
  await expect(statValue('Pending')).toHaveText('7');
  await expect(statValue('Failed')).toHaveText('2');
  await expect(statValue('Unavailable on YouTube')).toHaveText('3');
  await expect(page.getByRole('progressbar').first()).toHaveAttribute('aria-valuenow', '41');

  await context.close();
});

test('the playlist card shows local tracks out of the remote total', async ({ browser }) => {
  const { context, page } = await openSignedIn(browser, '/playlists');

  await expect(page.getByText('40/100')).toBeVisible();

  await context.close();
});

test('Play All queues only the available tracks as a restored custom playlist fills in', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  const titles = ['Kept song', 'Re-fetched song'];
  let downloaded = 0;
  await stubApi(page, () => ({
    ...PLAYLIST, playlist_type: 'custom', subscribed: false, remote_total: null, item_count: 2,
    remote_unavailable_count: 0, pending: 0, failed: 0, local_available: downloaded,
    downloaded_count: 2, progress_percent: 100, // stale aggregate, item flags take precedence
    items: titles.map((title, position) => ({
      id: position + 1, position, added_date: '', file_available: position < downloaded,
      audio: {
        id: position + 1, youtube_id: `yt${position}`, title, channel_name: 'Channel', duration: 60,
        file_path: `${position}.wav`,
      },
    })),
  }));
  // Keep media buffering so playback cannot advance while we inspect the real player queue.
  await page.route('**/media/**', () => {});
  await page.goto(`/playlists/${PLAYLIST_ID}`);
  const playAll = page.getByRole('button', { name: 'Play All', exact: true });
  const statValue = (label: string) => page.getByText(label, { exact: true }).locator('xpath=following-sibling::*[1]');
  await expect(page.getByTestId('track-row')).toHaveCount(2);
  await expect(statValue('Downloaded')).toHaveText('0');
  await expect(playAll).toBeDisabled();

  for (downloaded of [1, 2]) {
    await page.reload();
    await expect(statValue('Total Tracks')).toHaveText('2');
    await expect(statValue('Downloaded')).toHaveText(String(downloaded));
    await expect(page.getByText('Not Downloaded', { exact: true })).toHaveCount(2 - downloaded);
    await expect(page.getByRole('button', { name: 'Download to device', exact: true })).toHaveCount(downloaded);
    await expect(playAll).toBeEnabled();
    await playAll.click();
    await page.getByRole('button', { name: /^Queue \(/ }).click();
    await expect(page.getByRole('listitem')).toContainText(titles.slice(0, downloaded));
    await expect(page.getByRole('listitem')).toHaveCount(downloaded);
  }
  await context.close();
});

test('removal while page two is delayed cannot reinsert the last playable track', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  const track = { id: 1, position: 0, added_date: '', file_available: true,
    audio: { id: 1, youtube_id: 'one', title: 'Last song', channel_name: 'Channel', duration: 60, file_path: 'one.wav' } };
  let removed = false;
  let deletes = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const rows = () => removed ? [] : [track];
  await stubApi(page, () => ({ ...PLAYLIST, playlist_type: 'custom', subscribed: false, remote_total: null,
    item_count: rows().length, downloaded_count: rows().length, items: rows(), remote_unavailable_count: 0 }));
  await page.route(url => url.pathname === `/api/playlist/${PLAYLIST_ID}/items/`, async route => {
    const request = route.request();
    if (request.method() === 'DELETE') {
      deletes++;
      removed = true;
      return route.fulfill({ json: {} });
    }
    if (new URL(request.url()).searchParams.get('page') === '2') {
      await gate;
      return route.fulfill({ json: { data: [], next: null } });
    }
    return route.fulfill({ json: { data: rows(), next: removed ? null : 2 } });
  });
  try {
    const pending = page.waitForRequest(r => r.url().includes('items/?page=2'));
    await page.goto(`/playlists/${PLAYLIST_ID}`);
    await pending;
    await page.getByTestId('track-row').getByRole('button', { name: 'More actions' }).click();
    await page.getByTestId('track-remove-from-playlist').click();
    await expect(page.getByTestId('track-row')).toHaveCount(0);
    const finished = page.waitForResponse(r => r.url().includes('items/?page=2'));
    release();
    await finished;
    for (const name of ['Total Tracks', 'Downloaded']) {
      await expect(page.getByText(name, { exact: true }).locator('xpath=following-sibling::*[1]')).toHaveText('0');
    }
    await expect(page.getByTestId('track-row')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Play All', exact: true })).toBeDisabled();
    for (const name of ['Shuffle', 'Export playlist', 'Save All']) {
      await expect(page.getByRole('button', { name, exact: true })).toBeDisabled();
    }
    expect(deletes).toBe(1);
  } finally {
    release();
    await context.close();
  }
});
