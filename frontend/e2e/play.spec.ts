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

async function radioLibrary(page: Page, first: Track | null = opening, library = [a, b, c]) {
  const tracks = [a, b, c, opening, next, late];
  const find = (id: string) => tracks.find(item => item.youtube_id === id);
  const server = { current: null as Track | null, skips: [] as string[], reports: [] as Report[], stops: 0, picks: 0 };
  const session = () => ({
    mode: 'favorites', seed_title: 'Favorite songs', is_active: Boolean(server.current),
    current_youtube_id: server.current?.youtube_id ?? '', tracks_played: 1, tracks_skipped: server.skips.length,
  });
  let saved: Report | undefined;
  await page.addInitScript(() => Object.defineProperty(navigator, 'onLine', { value: true }));
  await page.route('**/media/*.wav', route => {
    const wav = silentWav(120);
    // Chromium needs byte ranges to make the synthetic track seekable.
    const range = route.request().headers().range?.match(/^bytes=(\d+)-/);
    if (!range) return route.fulfill({ contentType: 'audio/wav', body: wav });
    const start = Number(range[1]);
    return route.fulfill({
      status: 206, contentType: 'audio/wav', body: wav.subarray(start),
      headers: { 'Accept-Ranges': 'bytes', 'Content-Range': `bytes ${start}-${wav.length - 1}/${wav.length}` },
    });
  });
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const reply = (json: object) => route.fulfill({ json });
    if (path === '/api/user/account/') return reply({ id: 1, username: 'listener', password_change_required: false });
    if (path === '/api/user/config/') return reply({ extra_settings: {}, playback_sync_enabled: true, prefetch_enabled: false });
    if (path === '/api/audio/list/') return reply({ data: library, next: null });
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

  for (const language of ['en', 'ro']) {
    test(`radio mix descriptions in ${language}`, async ({ page }) => {
      const ro = language === 'ro';
      await page.addInitScript(lng => localStorage.setItem('soundwave_language', lng), language);
      await radioLibrary(page);
      await page.getByTestId('track-row').first().getByRole('button', {
        name: ro ? 'Mai multe acțiuni' : 'More actions',
      }).click();
      await page.getByRole('menuitem', { name: ro ? 'Pornește radio' : 'Start Radio' }).click();
      await expect(page.getByText(ro ? 'Preferă melodiile marcate ca favorite'
        : 'Favors tracks you marked as favorites')).toBeVisible();
      await expect(page.getByText(ro ? 'Preferă melodiile redate de mai puțin de trei ori'
        : 'Favors tracks played fewer than three times')).toBeVisible();
    });
  }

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

    const resumed = page.locator('audio');
    const element = await resumed.elementHandle();
    const position = await resumed.evaluate((el: HTMLAudioElement) => el.currentTime);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByTestId('player-minimize')).toBeVisible();
    await page.setViewportSize({ width: 1400, height: 850 });
    await expect(page.getByTestId('player-minimize')).toHaveCount(0);
    expect(await resumed.evaluate((el, original) => el === original, element)).toBe(true);
    expect(await resumed.evaluate((el: HTMLAudioElement) => el.currentTime)).toBeGreaterThanOrEqual(position);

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
    await expect(page.getByRole('alert')).toContainText('No favorite tracks');
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('player-start-radio')).toBeVisible();
    await expect.poll(() => server.stops).toBe(1);
    await expect(page.locator('audio')).toHaveAttribute('src', b.media_url);
    await page.getByTestId('player-next').click();
    await expect(page.locator('audio')).toHaveAttribute('src', c.media_url);
    expect(server.skips).toEqual([]);
  });

  for (const [choice, message] of [
    ['Focus', 'No eligible tracks with energy analysis'],
    ['Discovery Mode', 'No tracks match this mix'],
  ]) {
    test(`empty ${choice} explains the result and permits another selection`, async ({ page }) => {
      const { server } = await radioLibrary(page);
      await page.route('**/api/radio/start/', route => route.fulfill({
        json: { session: { is_active: true }, first_track: null },
      }), { times: 1 });
      await page.getByText(b.title, { exact: true }).click();
      await page.getByTestId('player-start-radio').click();
      await page.getByText(choice, { exact: true }).click();
      await expect(page.getByRole('alert')).toContainText(message);
      await expect.poll(() => server.stops).toBe(1);
      await expect(page.locator('audio')).toHaveAttribute('src', b.media_url);
      await page.getByText('Favorites Mix', { exact: true }).click();
      await expect(page.locator('audio')).toHaveAttribute('src', opening.media_url);
    });
  }

  test('rejected start offers retry without announcing an empty mix', async ({ page }) => {
    const { server } = await radioLibrary(page);
    await page.route('**/api/radio/start/', route => route.fulfill({ status: 503 }), { times: 1 });
    await startMixFromQueue(page);
    await expect(page.getByRole('alert')).toContainText('Could not start radio');
    await expect(page.locator('audio')).toHaveAttribute('src', b.media_url);
    expect(server.stops).toBe(0);
    await page.getByText('Favorites Mix', { exact: true }).click();
    await expect(page.locator('audio')).toHaveAttribute('src', opening.media_url);
  });

  for (const natural of [false, true]) {
    test(`radio measures played ranges across pause, stall, seek and resume before ${natural ? 'end' : 'skip'}`, async ({ page }) => {
      await radioLibrary(page);
      await startMixFromQueue(page);
      await expect(page.locator('audio')).toHaveAttribute('src', opening.media_url);
      await page.waitForFunction(() => document.querySelector('audio')!.currentTime >= 1);
      await page.getByTestId('player-playpause').click();
      await page.evaluate(() => {
        const audio = document.querySelector('audio')!;
        if (!audio.paused) throw new Error('Expected paused media');
        audio.dispatchEvent(new Event('waiting'));
        audio.dispatchEvent(new Event('stalled'));
        audio.currentTime = 115;
        const now = Date.now;
        Date.now = () => now() + 60000; // One minute passes without advancing media.
      });
      await page.waitForFunction(() => !document.querySelector('audio')!.seeking);
      const sent = page.waitForRequest(natural ? '**/api/radio/like/' : '**/api/radio/skip/');
      await page.getByTestId('player-playpause').click();
      await page.waitForFunction(() => document.querySelector('audio')!.currentTime >= 116);
      if (!natural) await page.getByTestId('player-next').click();
      const body = (await sent).postDataJSON();
      expect(body.youtube_id).toBe(opening.youtube_id);
      if (natural) expect(body.feedback_type).toBe('played');
      expect(body.listen_duration).toBeGreaterThanOrEqual(natural ? 5 : 2);
      expect(body.listen_duration).toBeLessThan(10);
      await expect(page.locator('audio')).toHaveAttribute('src', next.media_url);
    });
  }
});

test.describe('lazy route recovery', () => {
  test.use({ serviceWorkers: 'block' });

  for (const allowance of ['spent', 'blocked', 'fresh']) {
    test(`navigation recovers with ${allowance} session storage`, async ({ page }) => {
      let documents = 0;
      await page.addLocatorHandler(page.getByRole('dialog', { name: /Continue Listening/ }), async dialog => {
        await dialog.getByRole('button', { name: 'Not Now' }).click();
      });
      page.on('request', request => { if (request.isNavigationRequest()) documents++; });
      await radioLibrary(page);
      await page.evaluate(mode => {
        if (mode === 'spent') sessionStorage.setItem('sw_chunk_reloaded', '1');
        if (mode === 'blocked') Object.defineProperty(window, 'sessionStorage', {
          get() { throw new Error('storage unavailable'); },
        });
      }, allowance);
      const chunk = '**/assets/ChannelsPage-*.js';
      await page.route(chunk, route => route.abort());
      await page.getByText(b.title, { exact: true }).click();
      const audio = page.locator('audio');
      await expect.poll(() => audio.evaluate((el: HTMLAudioElement) => el.currentTime)).toBeGreaterThan(0);
      const element = await audio.elementHandle();
      const channels = page.getByRole('button', { name: 'Channels', exact: true });
      await channels.click();
      if (allowance === 'fresh') await expect.poll(() => documents).toBe(2);
      const failed = page.getByText('Could not load this page', { exact: true });
      await expect(failed).toBeVisible();
      await page.getByRole('button', { name: 'Library', exact: true }).click();
      await expect(page.getByText(a.title, { exact: true })).toBeVisible();
      expect(documents).toBe(allowance === 'fresh' ? 2 : 1);
      if (allowance !== 'fresh') {
        const position = await element!.evaluate(el => (el as HTMLAudioElement).currentTime);
        await expect.poll(() => element!.evaluate((el, previous) => el.isConnected && !(el as HTMLAudioElement).paused &&
          (el as HTMLAudioElement).currentTime > previous, position)).toBe(true);
      }
      await channels.click();
      await expect(failed).toBeVisible();
      await page.unroute(chunk);
      await page.getByRole('button', { name: 'Reload page' }).click();
      await expect(page.getByRole('heading', { name: 'YouTube Channels' })).toBeVisible();
      expect(documents).toBe(allowance === 'fresh' ? 3 : 2);
    });
  }
});

test.describe('related queue', () => {
  test.use({ serviceWorkers: 'block' });
  test('keeps duplicate focus, follows the next occurrence and inserts before the remaining tail', async ({ page }) => {
    const { server } = await radioLibrary(page, null, [a, b, c, b, late]);
    const queue = page.getByRole('button', { name: /^Queue \(/ });
    const close = page.getByRole('button', { name: 'Close', exact: true });
    await page.getByTestId('track-row').first().click();
    await queue.click();
    await page.getByRole('button', { name: 'Move down: Track B' }).last().press('Enter');
    const moved = page.getByRole('button', { name: 'Move up: Track B' }).last();
    await expect(moved).toBeFocused();
    await moved.press('Enter');
    await close.click();

    await page.route('**/similar/', route => route.fulfill({ json: { similar_tracks: [] } }));
    const select = async (pick: Track) => {
      await page.route('**/recommendations/', route => route.fulfill({ json: { recommendations: [pick] } }));
      await page.getByRole('button', { name: 'Related Tracks' }).click();
      await page.locator('li').getByText(pick.title, { exact: true }).first().click();
      await expect(page.locator('audio')).toHaveAttribute('src', pick.media_url);
    };
    const check = async (track: Track, index: number, ids: string[]) => {
      await expect.poll(() => server.reports.at(-1), { timeout: 10000 }).toMatchObject({
        youtube_id: track.youtube_id, queue_index: index, queue_youtube_ids: ids,
      });
      await queue.click();
      await expect(page.locator('li[draggable="false"]')).toContainText(track.title);
      await close.click();
      server.reports.length = 0;
    };
    const ids = ['A', 'B', 'C', 'B', 'T'];
    await select(c);
    await check(c, 2, ids);
    await select(b);
    await check(b, 3, ids);
    await page.reload();
    await page.getByRole('button', { name: /^Resume at / }).click();
    await check(b, 3, ids);
    await select(opening);
    await check(opening, 4, ['A', 'B', 'C', 'B', 'R', 'T']);
    await page.getByTestId('player-next').click();
    await expect(page.locator('audio')).toHaveAttribute('src', late.media_url);
  });
});

test.describe('responsive playback', () => {
  test.use({ serviceWorkers: 'block' });
  test('one source and listen survive resizing while playing, paused and resumed', async ({ page }) => {
    const desktop = { width: 1400, height: 850 };
    await page.setViewportSize(desktop);
    await radioLibrary(page);
    const events: { youtube_id: string; duration_listened: number; event_id: string }[] = [];
    await page.route('**/api/stats/record/', route => {
      events.push(route.request().postDataJSON());
      return route.fulfill({ status: 201, json: {} });
    });
    await page.getByTestId('track-row').first().click();
    const audio = page.locator('audio');
    await expect(audio).toHaveJSProperty('paused', false);
    await audio.evaluate((el: HTMLAudioElement) => { el.playbackRate = 8; });
    const time = () => audio.evaluate((el: HTMLAudioElement) => el.currentTime);
    await expect.poll(time).toBeGreaterThan(12);
    await audio.evaluate((el: HTMLAudioElement) => { el.playbackRate = 1; });
    const crossing = async (paused: boolean) => {
      const original = await audio.elementHandle();
      const position = await time();
      for (const size of [{ width: 390, height: 844 }, desktop]) {
        await page.setViewportSize(size);
        await expect(page.getByTestId('player-minimize')).toHaveCount(size === desktop ? 0 : 1);
        await expect(audio).toHaveCount(1);
        expect(await audio.evaluate((el, old) => el === old, original)).toBe(true);
        await expect(audio).toHaveAttribute('src', a.media_url);
        await expect(audio).toHaveJSProperty('paused', paused);
        expect(await time()).toBeGreaterThanOrEqual(position);
        if (paused) expect(await time()).toBeCloseTo(position, 2);
      }
      expect(events).toHaveLength(0);
    };
    await crossing(false);
    const toggle = page.getByTestId('player-playpause');
    await toggle.click();
    await expect(audio).toHaveJSProperty('paused', true);
    await crossing(true);
    await toggle.click();
    await expect(audio).toHaveJSProperty('paused', false);
    await crossing(false);
    await page.getByTestId('player-next').click();
    await expect(audio).toHaveAttribute('src', b.media_url);
    await expect.poll(() => events.length).toBe(1);
    expect(events[0].youtube_id).toBe(a.youtube_id);
    expect(events[0].event_id).toBeTruthy();
    expect(events[0].duration_listened).toBeGreaterThanOrEqual(10);
  });
});

test.describe('media session lifecycle', () => {
  test.use({ serviceWorkers: 'block' });
  for (const fake of [true, false]) {
    test(`${fake ? 'recording' : 'native'} session survives artwork, callbacks and natural completion`, async ({ page }) => {
      if (fake) await page.addInitScript(() => {
        const handlers = new Map<string, () => void>();
        const states: string[] = [];
        let position = 0;
        Object.defineProperty(navigator, 'mediaSession', { value: {
          metadata: null,
          get playbackState() { return states.at(-1) ?? 'none'; },
          set playbackState(value: string) { states.push(value); },
          setPositionState(data: MediaPositionState) { position = data.position ?? 0; },
          setActionHandler(action: string, handler: (() => void) | null) {
            if (handler) handlers.set(action, handler);
            else handlers.delete(action);
          },
        } });
        Object.assign(window, { sessionProbe: {
          handlers, states, position: () => position,
        } });
      });
      await radioLibrary(page, null, [a]);
      let artwork: Route | undefined;
      await page.route('**/api/audio/A/player/', route => { artwork = route; });
      await page.getByTestId('track-row').first().click();
      const audio = page.locator('audio');
      const state = () => page.evaluate(() => navigator.mediaSession.playbackState);
      await expect(audio).toHaveJSProperty('paused', false);
      await expect.poll(state).toBe('playing');
      await expect.poll(() => !!artwork).toBe(true);
      await artwork!.fulfill({ json: { artwork_ticket_url: '/img/icons/icon-192x192.png?late' } });
      await expect.poll(() => page.evaluate(() => navigator.mediaSession.metadata?.artwork[0]?.src)).toContain('?late');
      await expect.poll(state).toBe('playing');
      await page.setViewportSize({ width: 390, height: 844 });
      await expect(page.getByTestId('player-minimize')).toBeVisible();
      await page.setViewportSize({ width: 1400, height: 850 });
      await expect(page.getByTestId('player-minimize')).toHaveCount(0);
      expect(await state()).toBe('playing');
      const control = async (action: 'play' | 'pause') => {
        if (fake) await page.evaluate(name => (window as any).sessionProbe.handlers.get(name)(), action);
        else await page.getByTestId('player-playpause').click();
      };
      await control('pause');
      await expect(audio).toHaveJSProperty('paused', true);
      await expect.poll(state).toBe('paused');
      await control('play');
      await expect.poll(state).toBe('playing');
      await audio.evaluate((el: HTMLAudioElement) => { el.currentTime = el.duration - 0.3; });
      await expect(audio).toHaveJSProperty('ended', true);
      await expect.poll(state).toBe('paused');
      if (fake) {
        expect(await page.evaluate(() => (window as any).sessionProbe.states)).not.toContain('none');
        expect(await page.evaluate(() => (window as any).sessionProbe.position())).toBeCloseTo(120, 1);
        expect(await page.evaluate(() => (window as any).sessionProbe.handlers.size)).toBe(7);
      }
      await page.getByTestId('topbar-logout').click();
      await expect(audio).toHaveCount(0);
      await expect.poll(state).toBe('none');
      expect(await page.evaluate(() => navigator.mediaSession.metadata)).toBeNull();
      if (fake) expect(await page.evaluate(() => (window as any).sessionProbe.handlers.size)).toBe(0);
    });
  }
});
