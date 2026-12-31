import { signedInSuite, type OpenSignedInContext } from './signedInTest';
import { expect, Page, Locator, type Route } from '@playwright/test';
import { silentWav, track } from './audioFixture';
import { E2E_TRACK_TITLE, E2E_TRACK_YOUTUBE_ID } from './helpers';

// Stars are finer than a heart, and a smart playlist can follow them: "rated four or more".
// These run against the real server, so each test leaves the track unrated and removes its playlist.
// Sign-in is rate limited, so the file signs in once and every test reuses that session.
const test = signedInSuite();

const PLAYLIST_NAME = 'Rated in e2e';
const TOP_RATED_PRESET = 'Top Rated (4 stars and up)';
const TRACK_ADDRESS = `/api/audio/${E2E_TRACK_YOUTUBE_ID}/`;
const UNRATED = '0';
const PLAYER_READY = { timeout: 20_000 };

/** A write to the real server from the signed-in page, the way the app sends one. */
async function send(page: Page, method: string, path: string, body?: unknown): Promise<unknown> {
  return page.evaluate(async ({ method, path, body }) => {
    const csrfToken = document.cookie.split('; ').find((cookie) => cookie.startsWith('csrftoken='))?.split('=')[1] ?? '';
    const response = await fetch(path, {
      method,
      credentials: 'include',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return response.status === 204 ? null : response.json();
  }, { method, path, body });
}

async function forgetRatingAndPlaylist(page: Page) {
  await send(page, 'POST', TRACK_ADDRESS, { action: 'set_rating', rating: 0 });
  const listed = (await send(page, 'GET', '/api/playlist/smart/')) as { data: { id: number; name: string }[] };
  for (const playlist of listed.data.filter((candidate) => candidate.name === PLAYLIST_NAME)) {
    await send(page, 'DELETE', `/api/playlist/smart/${playlist.id}/`);
  }
}

async function open(signedInContext: OpenSignedInContext, path: string): Promise<Page> {
  const context = await signedInContext({ width: 1280, height: 900 });
  const page = await context.newPage();
  await page.addLocatorHandler(page.getByRole('dialog', { name: 'Continue Listening?' }), async (dialog) => {
    await dialog.getByRole('button', { name: 'Not Now' }).click();
  });
  await page.goto(path);
  await forgetRatingAndPlaylist(page);
  await page.reload();
  return page;
}

async function close(page: Page) {
  await forgetRatingAndPlaylist(page);
  await page.context().close();
}

const sampleRow = (page: Page) => page.getByTestId('track-row').filter({ hasText: E2E_TRACK_TITLE });
const stars = (scope: Page | Locator) => scope.getByTestId('track-rating');
const star = (scope: Page | Locator, position: number) => stars(scope).locator('label').nth(position - 1);

// The stars change optimistically. Navigation can cancel the outstanding write.
async function chooseRating(page: Page, position: number, expected = position) {
  const [saved] = await Promise.all([
    page.waitForResponse(response => {
      const request = response.request();
      if (request.method() !== 'POST' || new URL(response.url()).pathname !== TRACK_ADDRESS) return false;
      const edit = request.postDataJSON();
      return edit.action === 'set_rating' && edit.rating === expected;
    }),
    star(page, position).click(),
  ]);
  expect(saved.status()).toBe(200);
  expect(await saved.json()).toMatchObject({ rating: expected });
}

async function openMenuOfSample(page: Page) {
  await sampleRow(page).getByRole('button', { name: 'More actions' }).click();
  await expect(stars(page)).toBeVisible();
}

test('a smart playlist of tracks rated four or more follows the rating', async ({ signedInContext }) => {
  const page = await open(signedInContext, '/library');

  await openMenuOfSample(page);
  await expect(stars(page)).toHaveAttribute('data-rating', UNRATED);
  await chooseRating(page, 4);
  await expect(stars(page)).toHaveAttribute('data-rating', '4');

  await page.goto('/smart-playlists');
  await page.getByRole('button', { name: /^Create/ }).first().click();
  const dialog = page.getByRole('dialog', { name: 'Create Smart Playlist' });
  await dialog.getByLabel('Name').fill(PLAYLIST_NAME);
  await dialog.getByLabel(TOP_RATED_PRESET).check();
  await dialog.getByRole('button', { name: 'Create', exact: true }).click();

  await expect(page).toHaveURL(/\/smart-playlist\/\d+/);
  await expect(sampleRow(page)).toBeVisible();

  await openMenuOfSample(page);
  await expect(stars(page)).toHaveAttribute('data-rating', '4');
  await chooseRating(page, 3);
  // The saved three-star rating removes this row and its menu from Top Rated.
  await expect(sampleRow(page)).toHaveCount(0);
  await expect(page.getByText('No tracks match the rules')).toBeVisible();

  await page.reload();
  await expect(page.getByText('No tracks match the rules')).toBeVisible();
  await expect(sampleRow(page)).toHaveCount(0);

  await page.goto('/smart-playlists');
  await expect(page.locator('.MuiCard-root').filter({ hasText: PLAYLIST_NAME })).toContainText(/\D0 tracks$/);

  await close(page);
});

test('the rating is kept, and choosing the same star again takes it away', async ({ signedInContext }) => {
  const page = await open(signedInContext, '/library');

  await openMenuOfSample(page);
  await chooseRating(page, 5);
  await expect(stars(page)).toHaveAttribute('data-rating', '5');

  await page.reload();
  await openMenuOfSample(page);
  await expect(stars(page)).toHaveAttribute('data-rating', '5');

  await chooseRating(page, 5, 0);
  await expect(stars(page)).toHaveAttribute('data-rating', UNRATED);
  await page.reload();
  await openMenuOfSample(page);
  await expect(stars(page)).toHaveAttribute('data-rating', UNRATED);

  await close(page);
});

test('the keyboard can rate from the track menu', async ({ signedInContext }) => {
  const page = await open(signedInContext, '/library');

  await openMenuOfSample(page);
  const ratingRow = page.getByRole('menuitem', { name: /^Rating:/ });
  await ratingRow.focus();
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await expect(ratingRow).toHaveAccessibleName('Rating: 2 stars');
  await page.keyboard.press('ArrowLeft');
  await expect(ratingRow).toHaveAccessibleName('Rating: 1 star');

  await close(page);
});

test('stars the server did not keep are put back', async ({ signedInContext }) => {
  const page = await open(signedInContext, '/library');
  await page.route(`**${TRACK_ADDRESS}`, (route) =>
    route.request().method() === 'POST' ? route.fulfill({ status: 500, body: '{}' }) : route.fallback());

  await openMenuOfSample(page);
  const refused = page.waitForResponse((response) => response.url().endsWith(TRACK_ADDRESS) && response.status() === 500);
  await star(page, 4).click();
  await refused;

  await expect(stars(page)).toHaveAttribute('data-rating', UNRATED);

  await page.unroute(`**${TRACK_ADDRESS}`);
  await close(page);
});

test('the playing track can be rated from its details', async ({ signedInContext }) => {
  const page = await open(signedInContext, '/library');

  await sampleRow(page).click();
  await expect(page.getByTestId('player-playpause')).toBeVisible(PLAYER_READY);
  await page.getByTitle('Click to toggle lyrics').first().click();
  await page.getByRole('button', { name: 'Details' }).click();

  await expect(stars(page)).toHaveAttribute('data-rating', UNRATED);
  await chooseRating(page, 2);
  await expect(stars(page)).toHaveAttribute('data-rating', '2');

  await page.reload();
  await openMenuOfSample(page);
  await expect(stars(page)).toHaveAttribute('data-rating', '2');

  await close(page);
});

test.describe('player edits', () => {
  test.use({ serviceWorkers: 'block' });

  async function start(page: Page) {
    const tracks = ['A', 'B', 'C'].map((id, i) => ({ ...track(i + 1, id, 120), rating: i, is_favorite: false }));
    const edits: Route[] = [];
    await page.addInitScript(() => Object.defineProperty(navigator, 'onLine', { value: true }));
    await page.route('**/media/*.wav', route => route.fulfill({ contentType: 'audio/wav', body: silentWav(120) }));
    await page.route('**/api/**', route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path === '/api/user/account/') return route.fulfill({ json: { id: 1, username: 'listener' } });
      if (path === '/api/user/config/') return route.fulfill({ json: { extra_settings: {}, shuffle_enabled: false } });
      if (path === '/api/audio/list/') return route.fulfill({ json: { data: tracks, next: null } });
      if (path.endsWith('/lyrics/')) return route.fulfill({ json: { has_lyrics: false } });
      if (/^\/api\/audio\/[ABC]\/$/.test(path)) {
        if (request.method() === 'POST') {
          edits.push(route);
          return;
        }
        // Returning to a queued track must work without reloading the edited fields.
        return route.fulfill({ json: { description: 'Details' } });
      }
      return route.fulfill({ json: { data: [] } });
    });
    await page.goto('/library');
    await page.getByText(tracks[0].title, { exact: true }).first().click();
    await expect(page.locator('audio')).toHaveJSProperty('paused', false, PLAYER_READY);
    return async (index: number, body: object, status = 200) => {
      await expect.poll(() => edits.length).toBeGreaterThan(index);
      const edit = edits[index];
      await edit.fulfill({ status, json: body });
      await (await edit.request().response())!.finished();
      return edit.request().postDataJSON();
    };
  }

  async function details(page: Page) {
    await page.getByTitle('Click to toggle lyrics').first().click();
    await page.getByRole('button', { name: 'Details', exact: true }).click();
    await expect(stars(page)).toBeVisible();
  }

  async function closeDetails(page: Page) {
    await page.getByRole('button', { name: 'Lyrics', exact: true }).click();
    await page.getByRole('button', { name: 'Close', exact: true }).click();
  }

  test('menu favorite and player rating merge in reverse order and survive replay', async ({ page }) => {
    const reply = await start(page);
    await details(page);
    await star(page, 4).click();
    await closeDetails(page);
    const row = page.getByTestId('track-row').first();
    await row.getByRole('button', { name: 'More actions' }).click();
    await page.getByRole('menuitem', { name: 'Add to Favorites' }).click();
    expect(await reply(1, { is_favorite: true })).toEqual({ action: 'toggle_favorite' });
    await reply(0, { rating: 4 });
    await expect(await favoriteMenu(page)).toHaveText('Remove from Favorites');
    await page.keyboard.press('Escape');
    await row.getByRole('button', { name: 'More actions' }).click();
    await expect(page.getByRole('menuitem', { name: 'Rating: 4 stars' })).toBeVisible();
    await page.keyboard.press('Escape');
    await page.getByTestId('player-next').click();
    await row.click();
    await expect(await favoriteMenu(page)).toHaveText('Remove from Favorites');
  });

  async function favoriteMenu(page: Page) {
    await page.getByRole('button', { name: 'Track options' }).click();
    return page.getByRole('menuitem', { name: /Favorites$/ });
  }

  test('reverse replies after two skips update only the original queue entry', async ({ page }) => {
    const reply = await start(page);
    await details(page);
    await star(page, 4).click();
    await closeDetails(page);
    await (await favoriteMenu(page)).click();
    const next = page.getByTestId('player-next');
    await next.click();
    await expect(page.locator('audio')).toHaveAttribute('src', '/media/B.wav');
    await next.click();
    await expect(page.locator('audio')).toHaveAttribute('src', '/media/C.wav');
    expect(await reply(1, { is_favorite: true })).toEqual({ action: 'toggle_favorite' });
    expect(await reply(0, { rating: 4 })).toEqual({ action: 'set_rating', rating: 4 });
    await page.getByRole('button', { name: /^Queue \(/ }).click();
    await expect(page.locator('li[draggable="false"]')).toContainText('Track C');
    await page.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(next).toBeDisabled();
    await expect(page.locator('audio')).toHaveAttribute('src', '/media/C.wav');
    await expect(page.locator('audio')).toHaveJSProperty('paused', false);

    const previous = page.getByRole('button', { name: 'Previous track' });
    await previous.click();
    await previous.click();
    await expect(page.locator('audio')).toHaveAttribute('src', '/media/A.wav');
    await expect(await favoriteMenu(page)).toHaveText('Remove from Favorites');
    await page.keyboard.press('Escape');
    await details(page);
    await expect(stars(page)).toHaveAttribute('data-rating', '4');
  });

  test('confirmed edits stay paused until the listener selects the same track again', async ({ page }) => {
    const reply = await start(page);
    const toggle = page.getByTestId('player-playpause');
    await toggle.click();
    const audio = page.locator('audio');
    await expect(audio).toHaveJSProperty('paused', true);
    await details(page);
    await star(page, 5).click();
    await reply(0, { rating: 3 });
    await expect(stars(page)).toHaveAttribute('data-rating', '3');
    await closeDetails(page);
    await expect(audio).toHaveJSProperty('paused', true);
    await (await favoriteMenu(page)).click();
    await reply(1, { is_favorite: true });
    await expect(await favoriteMenu(page)).toHaveText('Remove from Favorites');
    await page.keyboard.press('Escape');
    await expect(toggle).toHaveAccessibleName('Play');
    await expect(audio).toHaveJSProperty('paused', true);
    await page.getByTestId('track-row').filter({ hasText: 'Track A' }).click();
    await expect(audio).toHaveJSProperty('paused', false);
  });

  test('newer saves supersede stale successes and failures independently for each field', async ({ page }) => {
    const reply = await start(page);
    await (await favoriteMenu(page)).click();
    await (await favoriteMenu(page)).click();
    await details(page);
    for (const n of [1, 2, 5]) await star(page, n).click();
    await reply(4, { rating: 5 });
    await reply(3, {}, 500);
    await reply(2, { rating: 1 });
    await reply(1, { is_favorite: false });
    await reply(0, { is_favorite: true });
    await closeDetails(page);
    await expect(await favoriteMenu(page)).toHaveText('Add to Favorites');
    await page.keyboard.press('Escape');
    await details(page);
    await expect(stars(page)).toHaveAttribute('data-rating', '5');
  });
});
