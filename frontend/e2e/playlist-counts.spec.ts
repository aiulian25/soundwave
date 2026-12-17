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
    downloaded_count: downloaded, progress_percent: downloaded * 50,
    items: titles.map((title, position) => ({
      id: position + 1, position, added_date: '',
      audio: {
        id: position + 1, youtube_id: `yt${position}`, title, channel_name: 'Channel', duration: 60,
        file_path: position < downloaded ? `${position}.wav` : '',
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
    await expect(playAll).toBeEnabled();
    await playAll.click();
    await page.getByRole('button', { name: /^Queue \(/ }).click();
    await expect(page.getByRole('listitem')).toContainText(titles.slice(0, downloaded));
    await expect(page.getByRole('listitem')).toHaveCount(downloaded);
  }
  await context.close();
});
