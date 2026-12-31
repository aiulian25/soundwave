import { signedInSuite, type OpenSignedInContext } from './signedInTest';
import { expect, Page } from '@playwright/test';
import { SW_PINNED_AUDIO_CACHE } from './helpers';

// Getting around should take no thought: the main places one tap away on a phone, one button
// for one thing, and nothing lost by a stray tap. Sign-in is rate limited, so the file signs in
// once and every test reuses that session.
const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 800 };

const test = signedInSuite();

async function signedInPage(signedInContext: OpenSignedInContext, viewport: { width: number; height: number }, path = '/'): Promise<Page> {
  const context = await signedInContext(viewport);
  const page = await context.newPage();
  await page.addLocatorHandler(page.getByRole('dialog', { name: 'Continue Listening?' }), async (dialog) => {
    await dialog.getByRole('button', { name: 'Not Now' }).click();
  });
  await page.goto(path);
  await expect(page.getByTestId('add-music')).toBeVisible({ timeout: 20_000 });
  return page;
}

test('on a phone the four main places are one tap away', async ({ signedInContext }) => {
  const page = await signedInPage(signedInContext, PHONE);
  const bottomBar = page.getByTestId('bottom-nav');

  await expect(bottomBar.getByRole('button')).toHaveText(['Home', 'Search', 'Library', 'Playlists']);
  await bottomBar.getByRole('button', { name: 'Library' }).click();
  await expect(page).toHaveURL(/\/library$/);
  await expect(page.getByRole('heading', { name: 'Library' })).toBeVisible();

  await bottomBar.getByRole('button', { name: 'Playlists' }).click();
  await expect(page).toHaveURL(/\/playlists$/);
  const pageScrollsSideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(pageScrollsSideways).toBe(false);
});

test('on a wide screen the sidebar does that job and the bottom bar is gone', async ({ signedInContext }) => {
  const page = await signedInPage(signedInContext, DESKTOP);

  await expect(page.getByTestId('bottom-nav')).toBeHidden();
  for (const group of ['Listen', 'Sources', 'More']) {
    await expect(page.getByRole('list', { name: group })).toBeVisible();
  }
  await expect(page.getByRole('list', { name: 'Listen' }).getByRole('button')).toHaveText([
    'Home', 'Search', 'Library', 'Favorites', 'Playlists', 'Smart Playlists',
  ]);
});

test('the four listening-statistics pages share one sidebar entry and a row of tabs', async ({ signedInContext }) => {
  const page = await signedInPage(signedInContext, DESKTOP);
  const statsEntry = page.getByRole('list', { name: 'More' }).getByRole('button', { name: 'Stats' });
  for (const former of ['History', 'Analytics', 'Achievements', 'Yearly Wrapped']) {
    await expect(page.getByRole('list', { name: 'More' }).getByRole('button', { name: former })).toHaveCount(0);
  }

  await statsEntry.click();
  const tabs = page.getByTestId('stats-tabs').getByRole('tab');
  await expect(tabs).toHaveText(['Analytics', 'History', 'Achievements', 'Yearly Wrapped']);
  await expect(page).toHaveURL(/\/analytics$/);

  await tabs.filter({ hasText: 'History' }).click();
  await expect(page).toHaveURL(/\/history$/);
  await expect(tabs.filter({ hasText: 'History' })).toHaveAttribute('aria-selected', 'true');
  await expect(statsEntry).toHaveClass(/Mui-selected/);
});

test('the top bar has one button for adding, one for activity and one for logging out', async ({ signedInContext }) => {
  const page = await signedInPage(signedInContext, PHONE);

  const header = page.locator('header');
  for (const name of ['Add music', 'Download activity', 'Logout']) {
    await expect(header.getByRole('button', { name, exact: true })).toBeVisible();
  }
});

test('logging out asks first when it would remove music saved for offline listening', async ({ signedInContext }) => {
  const page = await signedInPage(signedInContext, DESKTOP);
  await page.evaluate(async (cacheName) => {
    const cache = await caches.open(cacheName);
    await cache.put('/api/audio/offline-one/download/', new Response('saved', { status: 200 }));
  }, SW_PINNED_AUDIO_CACHE);

  await page.getByTestId('topbar-logout').click();
  const question = page.getByTestId('confirm-dialog');
  await expect(question).toContainText('1 track saved for offline listening will be removed from this device.');
  await question.getByRole('button', { name: 'Cancel' }).click();

  await expect(question).toBeHidden();
  await expect(page.getByTestId('add-music')).toBeVisible();
  const stillSaved = await page.evaluate(async (cacheName) => (await (await caches.open(cacheName)).keys()).length, SW_PINNED_AUDIO_CACHE);
  expect(stillSaved).toBe(1);
});

test.describe('page scroll controls', () => {
  test.use({ serviceWorkers: 'block' });

  for (const viewport of [PHONE, DESKTOP]) {
    test(`back to top follows library and delayed history at ${viewport.width}px`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({ reducedMotion: viewport === PHONE ? 'reduce' : 'no-preference' });
      const tracks = Array.from({ length: 45 }, (_, id) => ({
        id: id + 1, youtube_id: `id${id}`, title: `Tune ${id}`, duration: 200, channel_name: 'Channel',
        file_path: `${id}.wav`, file_size: 1, play_count: 1, audio_id: id + 1, duration_listened: 30,
        listened_at: new Date().toISOString(), artist: 'Artist', completed: false, genre: '',
      }));
      let release!: () => void;
      const delayed = new Promise<void>(resolve => { release = resolve; });
      await page.route('**/api/**', async route => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/api/user/account/') return route.fulfill({ json: { id: 1, username: 'listener' } });
        if (path === '/api/user/config/') return route.fulfill({ json: { extra_settings: {} } });
        if (path === '/api/audio/list/') return route.fulfill({ json: { data: tracks, next: null } });
        if (path === '/api/stats/history/') {
          await delayed;
          return route.fulfill({ json: { results: tracks, total_pages: 1 } });
        }
        return route.fulfill({ json: {} });
      });
      for (const route of ['/library', '/history']) {
        const request = route === '/history' && page.waitForRequest('**/api/stats/history/**');
        await page.goto(route);
        if (request) {
          await request;
          await expect(page.locator('[data-history-page]')).toHaveCount(0);
          release();
        }
        await expect(page.getByText('Tune 0', { exact: true }).first()).toBeVisible();
        const area = page.getByTestId('page-scroll');
        const button = page.getByRole('button', { name: 'scroll to top' });
        await area.evaluate(el => { el.scrollTop = 550; });
        await expect.poll(() => area.evaluate(el => el.scrollTop)).toBeGreaterThan(400);
        expect(await page.evaluate(() => window.scrollY)).toBe(0);
        await expect(button).toBeVisible();
        await button.click();
        await expect.poll(() => area.evaluate(el => el.scrollTop)).toBe(0);
        await expect(button).toBeHidden();
      }
      if (viewport === PHONE) {
        await page.getByTestId('bottom-nav').getByRole('button', { name: 'Library' }).click();
        await expect(page).toHaveURL(/\/library$/);
      }
    });
  }
});
