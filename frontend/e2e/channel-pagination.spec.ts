import { test, expect, type Page, type Route } from '@playwright/test';
import { track } from './audioFixture';

test.use({ serviceWorkers: 'block' });

const CHANNEL = 'UC_pages';
const library = Array.from({ length: 101 }, (_, i) => ({
  ...track(i + 1, `yt${String(i + 1).padStart(3, '0')}`, 60), has_multiple_chapters: i === 0,
}));
const titles = library.map(item => item.title);

async function openChannel(page: Page, query = '') {
  const tracks = [...library];
  const server = { pages: [] as number[], failLast: false, hold: false, held: [] as Route[] };
  await page.addInitScript(() => Object.defineProperty(navigator, 'onLine', { value: true }));
  // Keep the player on its initial selection while inspecting the queue.
  await page.route('**/media/**', () => {});
  await page.route(url => url.pathname.startsWith('/api/'), route => {
    const { pathname, searchParams } = new URL(route.request().url());
    const reply = (json: object) => route.fulfill({ json });
    if (pathname === '/api/user/account/') return reply({ id: 1, username: 'stub', password_change_required: false });
    if (pathname === '/api/user/config/') return reply({ extra_settings: {}, playback_sync_enabled: false });
    if (pathname === `/api/channel/${CHANNEL}/`) {
      const channel = {
        id: 1, channel_id: CHANNEL, channel_name: 'Paged channel', subscriber_count: 5,
        sync_depth: 50, sync_status: 'success', status_display: 'Success',
        downloaded_count: tracks.length, audio_count: tracks.length,
      };
      if (!searchParams.has('page')) return reply({ ...channel, audio_files: tracks });
      server.pages.push(Number(searchParams.get('page')));
      const highlighted_audio = tracks.slice(50).find(item => item.youtube_id === searchParams.get('highlight'));
      return reply({
        ...channel, audio_version: 2, audio_files: tracks.slice(0, 50), highlighted_audio, page: 1, page_size: 50, next: 2,
      });
    }
    if (pathname === '/api/audio/list/') {
      const number = Number(searchParams.get('page'));
      server.pages.push(number);
      if (searchParams.get('channel') !== CHANNEL || searchParams.get('compact') !== 'true') {
        return route.fulfill({ status: 400 });
      }
      if (server.hold) {
        server.held.push(route);
        return;
      }
      if (server.failLast && number === 3) return route.fulfill({ status: 503 });
      return reply({
        data: tracks.slice((number - 1) * 50, number * 50), page: number, page_size: 50,
        count: tracks.length, next: number * 50 < tracks.length ? number + 1 : null,
      });
    }
    if (pathname === '/api/audio/yt001/' && route.request().method() === 'DELETE') {
      tracks.shift();
      return reply({});
    }
    const current = tracks.find(item => pathname === `/api/audio/${item.youtube_id}/`);
    if (current) return reply(current);
    return reply({ data: [], next: null });
  });
  await page.goto(`/channels/${CHANNEL}${query}`);
  await expect(page.getByTestId('track-row').first()).toBeVisible();
  expect(server.pages).toEqual([1]);
  return server;
}

test('the channel opens with one page and appends only the requested rows', async ({ page }) => {
  const server = await openChannel(page);
  const rows = page.getByTestId('track-row');
  const more = page.getByRole('button', { name: 'Load more' });
  await expect(page.getByText('101 tracks', { exact: true })).toBeVisible();
  await expect(rows).toHaveCount(50);
  await more.click();
  await expect(rows).toHaveCount(100);
  expect(server.pages).toEqual([1, 2]);
  await more.click();
  await expect(rows).toHaveCount(101);
  await expect(rows).toContainText(titles);
  await expect(more).toHaveCount(0);
  expect(server.pages).toEqual([1, 2, 3]);
});

test('Play All never starts a partial queue after a failed page and retries in full order', async ({ page }) => {
  const server = await openChannel(page);
  const playAll = page.getByRole('button', { name: 'Play All', exact: true });
  server.failLast = true;
  await playAll.click();
  await expect(page.getByRole('alert')).toBeVisible();
  expect(server.pages).toEqual([1, 2, 3]);
  await expect(page.getByTestId('player-playpause')).toHaveCount(0);

  server.failLast = false;
  await playAll.click();
  await expect(page.getByTestId('track-row')).toHaveCount(50);
  await page.getByRole('button', { name: /^Queue \(/ }).click();
  await expect(page.getByRole('listitem')).toHaveCount(101);
  await expect(page.getByRole('listitem')).toContainText(titles);
  expect(server.pages.filter(number => number === 1)).toHaveLength(1);
});

test('playing a row on the second page queues the entire channel at that position', async ({ page }) => {
  const server = await openChannel(page);
  await page.getByRole('button', { name: 'Load more' }).click();
  await page.getByTestId('track-row').nth(50).click();
  await page.getByRole('button', { name: /^Queue \(/ }).click();
  // The drawer lists Now Playing, Up Next, then Previously Played.
  await expect(page.getByRole('listitem')).toHaveCount(101);
  await expect(page.getByRole('listitem')).toContainText([...titles.slice(50), ...titles.slice(0, 50)]);
  expect(server.pages).toEqual([1, 2, 3]);
});

test('compact rows keep chapter actions and deleting a track resets the page boundary', async ({ page }) => {
  const server = await openChannel(page);
  const rows = page.getByTestId('track-row');
  await rows.first().getByRole('button', { name: 'More actions' }).click();
  await expect(page.getByRole('menuitem', { name: 'Split into tracks' })).toBeVisible();
  await page.getByTestId('track-delete').click();
  await page.getByTestId('confirm-dialog-confirm').click();
  await expect(rows.first()).toContainText(titles[1]);
  await page.getByRole('button', { name: 'Load more' }).click();
  await expect(rows).toHaveCount(100);
  await expect(rows).toContainText(titles.slice(1));
  expect(server.pages).toEqual([1, 1, 2]);
});

test('a link to a later track highlights it without loading the intervening pages or duplicating it', async ({ page }) => {
  const server = await openChannel(page, '?highlight=yt101');
  const target = page.getByTestId('track-row').filter({ hasText: titles[100] });
  await expect(target).toBeInViewport();
  expect(server.pages).toEqual([1]);
  await target.click();
  await page.getByRole('button', { name: /^Queue \(/ }).click();
  await expect(page.getByRole('listitem')).toHaveCount(101);
  await expect(page.getByRole('listitem').first()).toContainText(titles[100]);
  expect(server.pages).toEqual([1, 2, 3]);
});

test('a pending highlight cannot reopen the channel after navigating away', async ({ page }) => {
  await page.clock.install();
  const server = await openChannel(page, '?highlight=yt001');
  await expect(page.getByTestId('track-row').first()).toHaveClass(/highlight-track/);
  await page.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(page).toHaveURL(/\/channels$/);
  await page.clock.runFor(4000);
  await expect(page).toHaveURL(/\/channels$/);
  expect(server.pages).toEqual([1]);
});

test('channel Download All rechecks ownership when a file arrives before the storage event', async ({ page }) => {
  const server = await openChannel(page);
  const files: Route[] = [];
  const downloads: string[] = [];
  page.on('download', file => downloads.push(file.suggestedFilename()));
  await page.route('**/api/audio/*/download/', route => { files.push(route); });
  await page.getByRole('button', { name: 'Download All' }).click();
  await expect.poll(() => files.length).toBe(1);
  expect(server.pages).toEqual([1, 2, 3]);
  const notice = page.getByText('Downloading 101 tracks to your device');
  await expect(notice).toBeVisible();

  // A same-tab write models a peer's new owner already visible before notification.
  await page.evaluate(() => localStorage.setItem('soundwave_data_owner', '2'));
  await files[0].fulfill({ contentType: 'audio/mpeg', body: 'ID3' });
  await expect(notice).toBeHidden();
  expect(downloads).toEqual([]);
  expect(files).toHaveLength(1);
});

test('leaving the channel aborts queue preparation and prevents late playback', async ({ page }) => {
  const server = await openChannel(page);
  server.hold = true;
  await page.getByRole('button', { name: 'Play All', exact: true }).click();
  await expect.poll(() => server.held.length).toBe(1);
  const pending = server.held[0];
  const failed = page.waitForEvent('requestfailed', request => request === pending.request());
  await page.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(page).toHaveURL(/\/channels$/);
  await failed;
  await pending.fulfill({ json: { data: library.slice(50), page: 2, count: library.length, next: null } }).catch(() => undefined);
  await expect(page.getByTestId('player-playpause')).toHaveCount(0);
  expect(server.pages).toEqual([1, 2]);
});
