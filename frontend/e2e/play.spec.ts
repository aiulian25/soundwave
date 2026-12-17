import { test, expect, type Page, type Route } from '@playwright/test';
import { silentWav, track } from './audioFixture';
import { login, E2E_TRACK_TITLE } from './helpers';

test('playing the seeded track starts playback', async ({ page }) => {
  await login(page);

  // Go to the Library and start the seeded track.
  await page.goto('/library');
  const row = page.getByText(E2E_TRACK_TITLE).first();
  await expect(row).toBeVisible({ timeout: 20_000 });
  await row.click();

  // The player's play/pause control reflects the playing state via data-playing.
  const playPause = page.getByTestId('player-playpause');
  await expect(playPause).toBeVisible({ timeout: 20_000 });
  await expect(playPause).toHaveAttribute('data-playing', 'true', { timeout: 20_000 });
});

const [a, b, c, opening, next, late] = ['A', 'B', 'C', 'R', 'S', 'T'].map((id, i) => track(i + 1, id, 120));
type Track = typeof opening;
type Report = { youtube_id: string; queue_youtube_ids: string[]; queue_index: number; is_playing: boolean };

async function radioLibrary(page: Page, first: Track | null = opening) {
  const tracks = [a, b, c, opening, next, late];
  const find = (id: string) => tracks.find(item => item.youtube_id === id);
  const server = { current: null as Track | null, skips: [] as string[], reports: [] as Report[], stops: 0, picks: 0 };
  const session = () => ({
    mode: 'favorites', seed_title: 'Favorite songs', is_active: Boolean(server.current),
    current_youtube_id: server.current?.youtube_id ?? '', tracks_played: 1, tracks_skipped: server.skips.length,
  });
  let saved: Report | undefined;
  await page.addInitScript(() => Object.defineProperty(navigator, 'onLine', { value: true }));
  await page.route('**/media/*.wav', route => route.fulfill({ contentType: 'audio/wav', body: silentWav(120) }));
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const reply = (json: object) => route.fulfill({ json });
    if (path === '/api/user/account/') return reply({ id: 1, username: 'listener', password_change_required: false });
    if (path === '/api/user/config/') return reply({ extra_settings: {}, playback_sync_enabled: true, prefetch_enabled: false });
    if (path === '/api/audio/list/') return reply({ data: [a, b, c], next: null });
    const audio = path.match(/^\/api\/audio\/([^/]+)\/$/);
    if (audio) return reply(find(audio[1])!);
    if (path === '/api/radio/start/') {
      server.current = first;
      return reply({ session: { ...session(), is_active: true }, first_track: first });
    }
    if (path === '/api/radio/status/') {
      return reply({ has_session: Boolean(server.current), session: session(), current_track: server.current });
    }
    if (path === '/api/radio/skip/') server.skips.push(request.postDataJSON().youtube_id);
    if (path === '/api/radio/next/') {
      server.picks++;
      server.current = next;
      return reply({ track: next, total_played: 2 });
    }
    if (path === '/api/radio/stop/') {
      server.stops++;
      server.current = null;
    }
    if (path === '/api/playback-sync/' && request.method() === 'POST') {
      saved = request.postDataJSON() as Report;
      if (saved.is_playing) server.reports.push(saved);
      return reply({});
    }
    if (path === '/api/playback-sync/') {
      return reply({ has_session: Boolean(saved), session: saved && {
        ...saved, is_live: false, seconds_since_update: 1, audio_details: find(saved.youtube_id),
      } });
    }
    if (path === '/api/playback-sync/queue/' && saved) {
      return reply({ data: saved.queue_youtube_ids.map(find), index: saved.queue_index, missing: 0 });
    }
    return reply({ data: [] });
  });
  await page.goto('/library');

  const checkSelection = async (queue: Track[]) => {
    const selected = queue[queue.length - 1];
    const audio = page.locator('audio');
    await expect(audio).toHaveAttribute('src', selected.media_url);
    await expect.poll(() => audio.evaluate((el: HTMLAudioElement) => !el.paused && el.currentTime > 0)).toBe(true);
    expect(server.current?.youtube_id).toBe(selected.youtube_id);
    await page.getByRole('button', { name: /^Queue \(/ }).click();
    await expect(page.locator('li[draggable="false"]')).toContainText(selected.title);
    await page.getByRole('button', { name: 'Close', exact: true }).click();
    // Wait for a fresh sync after each selection, including after the reload.
    await expect.poll(() => server.reports.at(-1), { timeout: 10_000 }).toMatchObject({
      youtube_id: selected.youtube_id, queue_youtube_ids: queue.map(item => item.youtube_id), queue_index: queue.length - 1,
    });
    server.reports.length = 0;
  };
  return { server, checkSelection };
}

async function startMixFromQueue(page: Page) {
  await page.getByText(b.title, { exact: true }).click();
  await expect(page.locator('audio')).toHaveAttribute('src', b.media_url);
  await page.getByTestId('player-start-radio').click();
  await page.getByText('Favorites Mix', { exact: true }).click();
}

test.describe('radio selection', () => {
  test.use({ serviceWorkers: 'block' });

  test('starting from idle plays the server pick from the library menu', async ({ page }) => {
    const { checkSelection } = await radioLibrary(page);
    await page.getByTestId('track-row').first().getByRole('button', { name: 'More actions' }).click();
    await page.getByRole('menuitem', { name: 'Start Radio' }).click();
    await page.getByText('Favorites Mix', { exact: true }).click();
    await checkSelection([opening]);
  });

  test('a mix replaces the old queue, advances, resumes and ignores a late pick after stop', async ({ page }) => {
    const { server, checkSelection } = await radioLibrary(page);
    await startMixFromQueue(page);
    await checkSelection([opening]);
    await page.getByTestId('player-next').click();
    await checkSelection([opening, next]);
    expect(server.skips).toEqual([opening.youtube_id]);

    await page.reload();
    await page.getByRole('button', { name: /^Resume at / }).click();
    await checkSelection([opening, next]);

    let delayed!: Route;
    await page.route('**/api/radio/next/', route => { delayed = route; }, { times: 1 });
    await page.getByTestId('player-next').click();
    await expect.poll(() => Boolean(delayed)).toBe(true);
    expect(server.skips).toEqual([opening.youtube_id, next.youtube_id]);
    await page.getByRole('button', { name: 'Stop Radio', exact: true }).click();
    await delayed.fulfill({ json: { track: late, total_played: 3 } });
    await expect(page.getByTestId('player-start-radio')).toBeVisible();
    await expect.poll(() => server.current).toBeNull();
    // Force a new sync after the delayed response has been released.
    const toggle = page.getByTestId('player-playpause');
    await toggle.click();
    await toggle.click();
    await expect.poll(() => server.reports.at(-1), { timeout: 10_000 }).toMatchObject({
      youtube_id: next.youtube_id, queue_youtube_ids: [opening.youtube_id, next.youtube_id], queue_index: 1,
    });
    await expect(page.locator('audio')).toHaveAttribute('src', next.media_url);
  });

  test('even when the opening pick is already playing, Next selects the appended row', async ({ page }) => {
    const { server, checkSelection } = await radioLibrary(page, b);
    await startMixFromQueue(page);
    await expect(page.getByRole('button', { name: 'Stop Radio', exact: true })).toBeVisible();
    await page.getByTestId('player-next').click();
    await checkSelection([b, next]);

    // Going back to a hand-picked song leaves radio, even mid-feedback.
    let feedback!: Route;
    await page.route('**/api/radio/skip/', route => { feedback = route; }, { times: 1 });
    await page.getByTestId('player-next').click();
    await expect.poll(() => Boolean(feedback)).toBe(true);
    await page.getByTestId('player-next').click();
    await page.getByRole('button', { name: 'Previous track' }).click();
    await expect.poll(() => server.stops).toBe(1);
    await feedback.fulfill({ json: {} });
    await expect.poll(() => server.reports.at(-1), { timeout: 10_000 }).toMatchObject({
      youtube_id: b.youtube_id, queue_youtube_ids: [b.youtube_id, next.youtube_id], queue_index: 0,
    });
    await expect(page.locator('audio')).toHaveAttribute('src', b.media_url);
    await expect(page.getByTestId('player-start-radio')).toBeVisible();
    expect(server.skips).toEqual([b.youtube_id]);
    expect(server.picks).toBe(1);
  });

  test('an empty mix leaves ordinary playback and the old queue intact', async ({ page }) => {
    const { server } = await radioLibrary(page, null);
    const started = page.waitForResponse('**/api/radio/start/');
    await startMixFromQueue(page);
    await started;
    await expect(page.getByTestId('player-start-radio')).toBeVisible();
    await expect.poll(() => server.stops).toBe(1);
    await expect(page.locator('audio')).toHaveAttribute('src', b.media_url);
    await page.getByTestId('player-next').click();
    await expect(page.locator('audio')).toHaveAttribute('src', c.media_url);
    expect(server.skips).toEqual([]);
  });
});
