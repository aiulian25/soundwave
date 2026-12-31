import { test, expect, Page, Browser, type Locator, type Route } from '@playwright/test';
import { silentWav, track } from './audioFixture';

// Real playback in a real <audio> element against a stubbed API, so no real login is spent.
// Playback is sped up, which is fine because listened time follows playback position.
const STUB_ACCOUNT = { id: 1, username: 'stub', email: 'stub@example.test', password_change_required: false };
const FAST_PLAYBACK_RATE = 4;
const LONG_TRACK_SECONDS = 120;
const SHORT_TRACK_SECONDS = 12;
const LONG_A = track(1, 'longA', LONG_TRACK_SECONDS);
const LONG_B = track(2, 'longB', LONG_TRACK_SECONDS);
const SHORT = track(3, 'short', SHORT_TRACK_SECONDS);

interface Progress {
  youtube_id: string;
  position: number;
  completed: boolean;
  writer_id: string;
  play_number: number;
  sequence: number;
}

interface Stubs {
  events: any[];
  progress: Progress[];
  radioCalls: string[];
  failNextEvents: number;
}

async function openLibrary(browser: Browser, tracks: unknown[], extraSettings: object = {}) {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  // The stub API is reachable even when the test browser has only a loopback interface.
  await page.addInitScript(() => Object.defineProperty(navigator, 'onLine', { value: true }));
  const stubs: Stubs = { events: [], progress: [], radioCalls: [], failNextEvents: 0 };

  const config = { extra_settings: {}, playback_sync_enabled: false, ...extraSettings };
  await page.route((url) => url.pathname.startsWith('/media/'), (route) => {
    const seconds = route.request().url().includes('short') ? SHORT_TRACK_SECONDS : LONG_TRACK_SECONDS;
    const wav = silentWav(seconds);
    // Chromium needs byte ranges to make the synthetic track seekable.
    const range = route.request().headers().range?.match(/^bytes=(\d+)-/);
    if (!range) return route.fulfill({ contentType: 'audio/wav', body: wav });
    const start = Number(range[1]);
    return route.fulfill({
      status: 206, contentType: 'audio/wav', body: wav.subarray(start),
      headers: { 'Accept-Ranges': 'bytes', 'Content-Range': `bytes ${start}-${wav.length - 1}/${wav.length}` },
    });
  });
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const url = new URL(route.request().url());
    const json = (body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

    if (url.pathname === '/api/user/account/') return json(STUB_ACCOUNT);
    if (url.pathname === '/api/user/config/') {
      // GET returns settings directly, while a successful save wraps the updated settings.
      if (route.request().method() === 'POST') {
        Object.assign(config, route.request().postDataJSON());
        return json({ config });
      }
      return json(config);
    }
    if (url.pathname === '/api/audio/list/') return json({ data: tracks, next: null });
    const progress = url.pathname.match(/^\/api\/audio\/([^/]+)\/progress\/$/);
    if (progress) {
      const update = route.request().postDataJSON();
      stubs.progress.push({ ...update, youtube_id: progress[1] });
      return json({ position: update.position, completed: update.completed });
    }
    if (url.pathname === '/api/stats/record/') {
      if (stubs.failNextEvents > 0) {
        stubs.failNextEvents -= 1;
        return route.abort('failed');
      }
      stubs.events.push(route.request().postDataJSON());
      return json({}, 201);
    }
    if (url.pathname === '/api/radio/start/') return json({ session: { is_active: true, current_youtube_id: LONG_A.youtube_id, tracks_skipped: 0 }, first_track: LONG_A });
    if (url.pathname === '/api/radio/next/') return json({ track: SHORT, reason: 'next', total_played: 1 });
    if (url.pathname === '/api/radio/skip/' || url.pathname === '/api/radio/like/') {
      stubs.radioCalls.push(url.pathname);
      return json({});
    }
    return json({ data: [] });
  });

  await page.goto('/library');
  return { context, page, stubs };
}

async function startTrack(page: Page, title: string) {
  await page.getByText(title).first().click();
  await expect(page.getByTestId('player-playpause')).toHaveAttribute('data-playing', 'true', { timeout: 20_000 });
}

const position = (page: Page) => page.evaluate(() => document.querySelector('audio')!.currentTime);
const speedUp = (page: Page) => page.evaluate((rate) => {
  document.querySelector('audio')!.playbackRate = rate;
}, FAST_PLAYBACK_RATE);

test('a partial listen survives a skip, and seek distance adds nothing', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [LONG_A, LONG_B]);
  await startTrack(page, LONG_A.title);
  await speedUp(page);
  // At 4x, a one-second polling interval can hide four seconds of undercounting.
  await page.waitForFunction(() => document.querySelector('audio')!.currentTime >= 12, undefined, { timeout: 20_000 });
  const beforeSeek = await page.evaluate(() => {
    const element = document.querySelector('audio')!;
    const heard = element.currentTime;
    element.currentTime = heard + 60;
    return heard;
  });
  await page.getByTestId('player-next').click();

  await expect.poll(() => stubs.events.length).toBe(1);
  const [event] = stubs.events;
  expect(event).toMatchObject({ youtube_id: LONG_A.youtube_id, completed: false });
  expect(beforeSeek).toBeGreaterThanOrEqual(12);
  expect(event.duration_listened).toBeGreaterThanOrEqual(Math.floor(beforeSeek));
  expect(event.duration_listened).toBeLessThan(30);

  await expect.poll(() => stubs.progress[0]).toMatchObject({ youtube_id: LONG_A.youtube_id, completed: false });
  expect(stubs.progress[0].position).toBeGreaterThanOrEqual(72);

  await context.close();
});

test('a track that plays to its end is one completed play', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [SHORT]);
  await startTrack(page, SHORT.title);
  await speedUp(page);

  await expect.poll(() => stubs.events.length, { timeout: 20_000 }).toBe(1);
  expect(stubs.events[0]).toMatchObject({ youtube_id: SHORT.youtube_id, completed: true });

  await context.close();
});

async function seekWhilePlaying(page: Page, seconds: number) {
  await page.waitForFunction(() => {
    const audio = document.querySelector('audio');
    return audio && !audio.paused && audio.currentTime > 0;
  });
  await page.locator('audio').evaluate((audio: HTMLAudioElement, time) => new Promise<void>((resolve) => {
    audio.addEventListener('seeked', () => resolve(), { once: true });
    audio.currentTime = time;
  }), seconds);
}

async function closeDesktopPlayer(page: Page) {
  // Changing routes leaves the player mounted. A downward swipe on desktop closes it.
  const audio = page.locator('audio');
  await audio.evaluate((element) => {
    const point = (clientY: number) => new Touch({ identifier: 1, target: element, clientX: 80, clientY });
    element.dispatchEvent(new TouchEvent('touchstart', { bubbles: true, touches: [point(100)] }));
    element.dispatchEvent(new TouchEvent('touchend', { bubbles: true, changedTouches: [point(250)] }));
  });
  await expect(audio).toHaveCount(0);
}

async function reloadHome(page: Page, stubs: Stubs) {
  const card = (audio: typeof LONG_A, position: number) => ({
    ...audio, position, time_left: audio.duration - position, progress_percent: 100 * position / audio.duration,
  });
  await page.route('**/api/stats/homepage/', (route) => {
    // Deliberately expose the last write, even if cleanup incorrectly reopened the track.
    const last = stubs.progress[stubs.progress.length - 1];
    const cards = [card(LONG_B, 30)];
    if (last && !last.completed && last.position > 10) cards.push(card(LONG_A, last.position));
    return route.fulfill({ json: { continue_listening: cards } });
  });
  await page.goto('/');
  await page.reload();
  await expect(page.getByText(LONG_B.title, { exact: true })).toBeVisible();
}

test('finishing the last track survives pause, player cleanup and home reload', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [LONG_A]);
  await startTrack(page, LONG_A.title);
  await seekWhilePlaying(page, LONG_TRACK_SECONDS - 1);
  await expect(page.getByTestId('player-playpause')).toHaveAttribute('data-playing', 'false');
  await expect.poll(() => stubs.progress[0]).toMatchObject({
    youtube_id: LONG_A.youtube_id, position: LONG_TRACK_SECONDS, completed: true,
  });
  await closeDesktopPlayer(page);
  await reloadHome(page, stubs);
  await expect(page.getByText(LONG_A.title, { exact: true })).toHaveCount(0);
  expect(stubs.progress.map((save) => save.completed)).toEqual([true]);
  await context.close();
});

test('a delayed pause precedes completion even when delivered last, and replay saves again', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [LONG_A]);
  let delayed!: Route;
  await page.route('**/api/audio/longA/progress/', (route) => { delayed = route; }, { times: 1 });
  const toggle = page.getByTestId('player-playpause');
  await startTrack(page, LONG_A.title);
  await seekWhilePlaying(page, 20);
  await toggle.click();
  await expect.poll(() => Boolean(delayed)).toBe(true);
  await toggle.click();
  await seekWhilePlaying(page, LONG_TRACK_SECONDS - 1);
  await expect(toggle).toHaveAttribute('data-playing', 'false');
  await expect.poll(() => stubs.progress[0]?.completed).toBe(true);
  await delayed.fallback();
  await expect.poll(() => stubs.progress.length).toBe(2);
  const [finish, pause] = stubs.progress;
  expect(pause.completed).toBe(false);
  expect(pause.position).toBeGreaterThanOrEqual(20);
  expect(pause.position).toBeLessThan(30);
  expect(pause.writer_id).toBeTruthy();
  expect(finish.writer_id).toBe(pause.writer_id);
  expect(finish.play_number).toBe(pause.play_number);
  expect(finish.sequence).toBeGreaterThan(pause.sequence);

  await toggle.click();
  await seekWhilePlaying(page, 42);
  await closeDesktopPlayer(page);
  await expect.poll(() => stubs.progress.length).toBe(3);
  const replay = stubs.progress[2];
  expect(replay).toMatchObject({ completed: false, writer_id: finish.writer_id });
  expect(replay.play_number).toBeGreaterThan(finish.play_number);
  expect(replay.sequence).toBeGreaterThan(0);
  expect(replay.position).toBeGreaterThanOrEqual(42);
  expect(replay.position).toBeLessThan(52);
  await reloadHome(page, stubs);
  await expect(page.getByText(LONG_A.title, { exact: true })).toBeVisible();
  await context.close();
});

async function expectTransport(page: Page, playing: boolean) {
  const toggle = page.getByTestId('player-playpause');
  await expect(toggle).toHaveAttribute('data-playing', String(playing));
  await expect(toggle).toHaveAccessibleName(playing ? 'Pause' : 'Play');
  await expect(page.locator('audio')).toHaveJSProperty('paused', !playing);
  if (playing) await expect.poll(() => position(page)).toBeGreaterThan(0);
}

const timeline = (page: Page) => page.locator('.waveform-handle').locator('..');

test('waveform drag released outside keeps native pause, progress and resume in sync', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [LONG_A]);
  await startTrack(page, LONG_A.title);
  await seekWhilePlaying(page, 20);
  const bar = timeline(page);
  await bar.scrollIntoViewIfNeeded();
  const { x, y, width, height } = (await bar.boundingBox())!;
  await page.mouse.move(x + width * 0.75, y + height / 2);
  await page.mouse.down();
  await page.mouse.move(x + width * 0.6, y - 30);
  await page.mouse.up();

  const toggle = page.getByTestId('player-playpause');
  await toggle.click();
  await expectTransport(page, false);
  const pausedAt = await position(page);
  expect(pausedAt).toBeLessThan(35);
  await expect.poll(() => stubs.progress).toHaveLength(1);
  expect(stubs.progress[0]).toMatchObject({ youtube_id: LONG_A.youtube_id, completed: false });
  expect(Math.abs(stubs.progress[0].position - Math.floor(pausedAt))).toBeLessThanOrEqual(1);
  await toggle.click();
  await expect.poll(() => position(page)).toBeGreaterThan(pausedAt + 0.5);
  expect(stubs.progress).toHaveLength(1);
  await context.close();
});

async function dragLeft(page: Page, control: Locator, cancel = false) {
  await control.scrollIntoViewIfNeeded();
  const { x, y, width, height } = (await control.boundingBox())!;
  const point = (fraction: number) => [{ x: x + width * fraction, y: y + height / 2 }];
  expect(width * 0.8).toBeGreaterThan(80); // Greater than the player's swipe threshold.
  const client = await page.context().newCDPSession(page);
  await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: point(0.9) });
  await client.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: point(0.1) });
  await client.send('Input.dispatchTouchEvent', { type: cancel ? 'touchCancel' : 'touchEnd', touchPoints: [] });
  await client.detach();
}

test('waveform touch interruption discards the preview and still allows pause', async ({ browser }) => {
  const { context, page } = await openLibrary(browser, [LONG_A, LONG_B]);
  await startTrack(page, LONG_A.title);
  await seekWhilePlaying(page, 30);
  await dragLeft(page, timeline(page), true);
  await page.getByTestId('player-playpause').click();
  await expectTransport(page, false);
  expect(await position(page)).toBeGreaterThanOrEqual(30);
  expect(await position(page)).toBeLessThan(45);
  await expect(page.locator('audio')).toHaveAttribute('src', LONG_A.media_url);
  await context.close();
});

test('waveform and volume drags adjust their controls without swiping to the next song', async ({ browser }) => {
  const { context, page } = await openLibrary(browser, [LONG_A, LONG_B]);
  await startTrack(page, LONG_A.title);
  await expectTransport(page, true);
  await page.getByTestId('player-playpause').click();
  await expectTransport(page, false);
  await dragLeft(page, timeline(page));
  await expect(page.locator('audio')).toHaveAttribute('src', LONG_A.media_url);
  await expect.poll(() => position(page)).toBeCloseTo(12, 0);
  const slider = page.getByRole('slider', { name: 'Volume' });
  const saved = page.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/user/config/' &&
    response.request().method() === 'POST' && 'volume' in response.request().postDataJSON());
  await dragLeft(page, slider.locator('xpath=ancestor::*[contains(@class,"MuiSlider-root")][1]'));
  const response = await saved;
  expect(response.ok()).toBe(true);
  expect((await response.json()).config.volume).toBeLessThan(15);
  await expect.poll(() => slider.evaluate((input: HTMLInputElement) => input.valueAsNumber)).toBeLessThan(15);
  await expect(page.locator('audio')).toHaveAttribute('src', LONG_A.media_url);
  await expectTransport(page, false);
  // The same gesture away from the controls still navigates.
  await dragLeft(page, page.getByRole('heading', { name: LONG_A.title }));
  await expect(page.locator('audio')).toHaveAttribute('src', LONG_B.media_url);
  await context.close();
});

test('waveform ignores input until the stream address resolves', async ({ browser }) => {
  const unresolved = { ...LONG_A, file_path: undefined, media_url: undefined };
  const { context, page } = await openLibrary(browser, [unresolved], { prefetch_enabled: false });
  let resolve!: () => void;
  const ready = new Promise<void>(done => { resolve = done; });
  await page.route('**/api/audio/longA/player/', async route => {
    await ready;
    await route.fulfill({ json: { stream_url: LONG_A.media_url } });
  });
  await startTrack(page, LONG_A.title);
  const toggle = page.getByTestId('player-playpause');
  await expect(toggle).toBeDisabled();
  await timeline(page).click();
  resolve();
  await expectTransport(page, true);
  expect(await position(page)).toBeLessThan(10);
  await toggle.click();
  await expectTransport(page, false);
  await context.close();
});

for (const action of ['pause', 'skip', 'error'] as const) {
  test('waveform seek before metadata respects a subsequent ' + action, async ({ browser }) => {
    const { context, page } = await openLibrary(browser, [LONG_A, LONG_B]);
    let pending!: Route;
    await page.route('**/media/longA.wav', route => { pending = route; }, { times: 1 });
    await startTrack(page, LONG_A.title);
    await expect.poll(() => Boolean(pending)).toBe(true);
    const element = page.locator('audio');
    await expect(element).toHaveJSProperty('readyState', 0);
    await expect(element).toHaveJSProperty('paused', false);
    await timeline(page).click();
    if (action === 'pause') {
      await page.getByTestId('player-playpause').click();
      await page.evaluate(() => (document.activeElement as HTMLElement)?.blur());
      await page.keyboard.press('ArrowRight');
      await page.keyboard.press('ArrowRight');
      await pending.fallback();
      await expect.poll(() => position(page)).toBeCloseTo(66, 0);
      await expect(element).toHaveJSProperty('seeking', false);
      await expectTransport(page, false);
    } else {
      if (action === 'skip') await page.getByTestId('player-next').click();
      else await pending.abort('failed');
      await expect(element).toHaveAttribute('src', LONG_B.media_url);
      await expectTransport(page, true);
      expect(await position(page)).toBeLessThan(10);
      await page.getByTestId('player-playpause').click();
      await expectTransport(page, false);
    }
    await context.close();
  });
}

test('waveform seek and chapter jump leave paused keyboard seeking available', async ({ browser }) => {
  const chapters = [{ title: 'Opening', start: 0, end: 36 }, { title: 'Second chapter', start: 36, end: 120 }];
  const { context, page } = await openLibrary(browser, [{ ...LONG_A, chapters }], { seek_duration: 3 });
  await startTrack(page, LONG_A.title);
  await expectTransport(page, true);
  await page.getByTestId('player-playpause').click();
  await expectTransport(page, false);
  await timeline(page).click();
  await expect.poll(() => position(page)).toBeCloseTo(60, 0);
  await page.getByRole('button', { name: 'Chapters (2)' }).click();
  await page.getByRole('button', { name: /Second chapter/ }).click();
  await expect.poll(() => position(page)).toBeCloseTo(36);
  await page.evaluate(() => (document.activeElement as HTMLElement)?.blur());
  await page.keyboard.press('ArrowRight');
  await expect.poll(() => position(page)).toBeCloseTo(39);
  await expectTransport(page, false);
  await context.close();
});

async function expectTwoCompletedPlays(stubs: Stubs) {
  await expect.poll(() => stubs.events.length, { timeout: 20_000 }).toBe(2);
  for (const event of stubs.events) {
    expect(event).toMatchObject({ youtube_id: SHORT.youtube_id, completed: true });
    expect(event.event_id).toBeTruthy();
  }
  expect(stubs.events[0].event_id).not.toBe(stubs.events[1].event_id);
  await expect.poll(() => stubs.progress.length).toBe(2);
  const [first, second] = stubs.progress;
  expect(first.completed && second.completed).toBe(true);
  expect(second.writer_id).toBe(first.writer_id);
  expect(second.play_number).toBeGreaterThan(first.play_number);
}

for (const mode of ['one', 'all']) {
  test(`repeat-${mode} makes separate plays of a single track`, async ({ browser }) => {
    const { context, page, stubs } = await openLibrary(browser, [SHORT], { repeat_mode: mode, shuffle_enabled: false });
    await startTrack(page, SHORT.title);
    await speedUp(page);
    await expectTwoCompletedPlays(stubs);
    // Two completions with a moving element means a third play has started.
    await expectTransport(page, true);
    await context.close();
  });
}

test('adjacent identical tracks advance the cursor and stop after both plays', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [SHORT, SHORT], { repeat_mode: 'none', shuffle_enabled: false });
  await startTrack(page, SHORT.title);
  await speedUp(page);
  await expect(page.getByRole('button', { name: 'Previous track' })).toBeEnabled({ timeout: 15_000 });
  await expect(page.getByTestId('player-next')).toBeDisabled();
  await expectTransport(page, true);
  await expectTwoCompletedPlays(stubs);
  await expectTransport(page, false);
  await expect(page.locator('audio')).toHaveJSProperty('ended', true);
  await context.close();
});

test('sleep timer stops repeat-all at the end of this track', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [SHORT], { repeat_mode: 'all' });
  await startTrack(page, SHORT.title);
  await page.getByRole('button', { name: 'Sleep timer', exact: true }).click();
  await page.getByRole('button', { name: 'This Track' }).click();
  await page.getByRole('button', { name: 'Start Sleep Timer' }).click();
  await expect(page.getByRole('button', { name: 'Sleep timer active' })).toBeVisible();
  await speedUp(page);
  await expect.poll(() => stubs.events.map(event => event.completed), { timeout: 15_000 }).toEqual([true]);
  await expectTransport(page, false);
  await expect(page.locator('audio')).toHaveJSProperty('ended', true);
  await expect.poll(() => stubs.progress.map(save => save.completed)).toEqual([true]);
  await context.close();
});

test('a rejected repeat-all restart leaves the completed play intact and allows retry', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [SHORT], { repeat_mode: 'all' });
  await startTrack(page, SHORT.title);
  await expectTransport(page, true);
  // Block just the automatic restart. The initial play and manual retry are native.
  await page.locator('audio').evaluate((audio: HTMLAudioElement) => {
    const play = audio.play;
    audio.play = () => {
      audio.play = play;
      return Promise.reject(new DOMException('Restart denied', 'NotAllowedError'));
    };
  });
  await speedUp(page);
  await expect.poll(() => stubs.events.map(event => event.completed), { timeout: 15_000 }).toEqual([true]);
  await expectTransport(page, false);
  await expect.poll(() => position(page)).toBe(0);
  await expect.poll(() => stubs.progress.map(save => save.completed)).toEqual([true]);
  await page.getByTestId('player-playpause').click();
  await expectTransport(page, true);
  await expectTwoCompletedPlays(stubs);

  await context.close();
});

function listeningOutbox(page: Page, seed: object[] = []) {
  return page.evaluate(async (events) => {
    const db: IDBDatabase = await new Promise((resolve, reject) => {
      const opening = indexedDB.open('soundwave-offline');
      opening.onsuccess = () => resolve(opening.result);
      opening.onerror = () => reject(opening.error);
    });
    const rows: any[] = await new Promise((resolve, reject) => {
      const tx = db.transaction('listeningOutbox', events.length ? 'readwrite' : 'readonly');
      const store = tx.objectStore('listeningOutbox');
      events.forEach((event) => store.put(event));
      const reading = store.getAll();
      tx.oncomplete = () => resolve(reading.result);
      tx.onabort = () => reject(tx.error);
    });
    db.close();
    return rows;
  }, seed);
}

test('a failed delivery waits and is sent again with the same identity and time', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [SHORT]);
  stubs.failNextEvents = 1;
  await startTrack(page, SHORT.title);
  await speedUp(page);

  const waitingEvent = async () => (await listeningOutbox(page))[0] ?? null;
  await expect.poll(async () => (await waitingEvent())?.event_id ?? null, { timeout: 20_000 }).not.toBeNull();
  const stored = await waitingEvent();
  expect(stubs.events).toHaveLength(0);

  await page.reload();

  await expect.poll(() => stubs.events.length, { timeout: 20_000 }).toBe(1);
  expect(stubs.events[0]).toMatchObject({ event_id: stored.event_id, occurred_at: stored.occurred_at });
  await expect.poll(waitingEvent).toBeNull();

  await context.close();
});

test('a rejected play stays available for retry without blocking a later play', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [LONG_A, LONG_B]);
  await expect(page.getByText(LONG_A.title).first()).toBeVisible();
  const earlier = {
    youtube_id: LONG_A.youtube_id, duration_listened: 25, completed: false,
    event_id: 'bbbbbbbb-1111-4111-8111-111111111111', occurred_at: '2026-01-01T10:00:00Z',
  };
  const later = {
    ...earlier, youtube_id: LONG_B.youtube_id,
    event_id: 'aaaaaaaa-2222-4222-8222-222222222222', occurred_at: '2026-01-01T10:05:00Z',
  };
  const owner = String(STUB_ACCOUNT.id);
  await listeningOutbox(page, [{ ...earlier, owner }, { ...later, owner }]);
  let rejectEarlier = true;
  const attempts: unknown[] = [];
  await page.route('**/api/stats/record/', (route) => {
    const event = route.request().postDataJSON();
    attempts.push(event);
    if (rejectEarlier && event.event_id === earlier.event_id) return route.fulfill({ status: 500, json: {} });
    return route.fallback();
  });

  await page.reload();
  const warning = page.getByTestId('listening-sync-warning');
  await expect(warning).toBeVisible();
  await expect.poll(() => listeningOutbox(page)).toEqual([expect.objectContaining({ ...earlier, owner })]);
  expect(attempts).toEqual([earlier, later]);
  expect(stubs.events).toEqual([later]);

  await page.reload();
  await expect(warning).toBeVisible();
  expect(attempts).toEqual([earlier, later, earlier]);

  rejectEarlier = false;
  await warning.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect.poll(() => listeningOutbox(page)).toEqual([]);
  await expect(warning).toBeHidden();
  expect(stubs.events).toEqual([later, earlier]);
  await context.close();
});

test('radio hears a skip as a skip and a natural end as a play', async ({ browser }) => {
  const { context, page, stubs } = await openLibrary(browser, [LONG_A]);
  await startTrack(page, LONG_A.title);
  await page.getByTestId('player-start-radio').first().click();
  await page.getByText('Track Radio').click();

  await page.getByTestId('player-next').click();
  await expect(page.locator('audio')).toHaveAttribute('src', /short/);
  expect(stubs.radioCalls).toEqual(['/api/radio/skip/']);

  await expect(page.getByTestId('player-playpause')).toHaveAttribute('data-playing', 'true', { timeout: 20_000 });
  await speedUp(page);
  await expect.poll(() => stubs.radioCalls, { timeout: 20_000 }).toEqual(['/api/radio/skip/', '/api/radio/like/']);

  await context.close();
});

test('awards from reload, reconnect and manual retry appear in delivery order once', async ({ browser }) => {
  const { page, context } = await openLibrary(browser, [LONG_A]);
  try {
    await expect(page.getByText(LONG_A.title).first()).toBeVisible();
    const seed = (id: number) => ({
      youtube_id: LONG_A.youtube_id, owner: String(STUB_ACCOUNT.id), duration_listened: 25, completed: false,
      event_id: `aaaaaaaa-2222-4222-8222-22222222222${id}`, occurred_at: `2026-01-01T10:0${id}:00Z`,
    });
    const patches: string[] = [];
    page.on('request', request => {
      if (request.method() === 'PATCH' && request.url().includes('achievement')) patches.push(request.url());
    });
    let reject = false;
    await page.route('**/api/stats/record/', route => {
      if (reject) return route.fulfill({ status: 503, json: {} });
      const id = Number(route.request().postDataJSON().event_id.slice(-1));
      return route.fulfill({ json: { new_achievements: [{
        id, achievement_type: `test_${id}`, name: `Award ${id}`, description: 'New milestone', seen: false,
      }] } });
    });
    await listeningOutbox(page, [seed(1), seed(2)]);
    await page.reload();
    const notice = page.getByRole('dialog');
    const acknowledge = async (id: number) => {
      await expect(notice).toContainText(`Award ${id}`);
      await notice.getByRole('button', { name: /Awesome|Next/ }).click();
    };
    await expect.poll(() => listeningOutbox(page)).toEqual([]);
    await acknowledge(1);
    await acknowledge(2);
    await listeningOutbox(page, [seed(3)]);
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await acknowledge(3);
    reject = true;
    await listeningOutbox(page, [seed(4)]);
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    const retry = page.getByTestId('listening-sync-warning').getByRole('button', { name: 'Retry' });
    await expect(retry).toBeVisible();
    reject = false;
    await retry.click();
    await acknowledge(4);
    await expect.poll(() => listeningOutbox(page)).toEqual([]);
    await page.reload();
    await expect(page.getByText(LONG_A.title).first()).toBeVisible();
    await expect(notice).toHaveCount(0);
    expect(patches).toEqual([]);
  } finally {
    await context.close();
  }
});

test('an award arriving after an account switch stays with the previous session', async ({ browser }) => {
  const { page, context } = await openLibrary(browser, [LONG_A]);
  const second = { ...STUB_ACCOUNT, id: 2, username: 'second' };
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  try {
    await expect(page.getByText(LONG_A.title).first()).toBeVisible();
    await page.route('**/api/user/logout/', route => route.fulfill({ json: { message: 'Logged out successfully' } }));
    await page.route('**/api/user/login/', route => route.fulfill({ json: { user: second } }));
    const record = '**/api/stats/record/';
    await page.route(record, async route => {
      await held;
      await route.fulfill({ json: { new_achievements: [{ id: 9, name: 'Previous award', achievement_type: 'previous' }] } });
    });
    await listeningOutbox(page, [{
      youtube_id: LONG_A.youtube_id, owner: '1', duration_listened: 25, completed: false,
      event_id: 'aaaaaaaa-2222-4222-8222-222222222229', occurred_at: '2026-01-01T10:00:00Z',
    }]);
    const [request] = await Promise.all([
      page.waitForRequest(record),
      page.evaluate(() => window.dispatchEvent(new Event('online'))),
    ]);
    await page.getByTestId('topbar-logout').click();
    await page.getByTestId('login-username').fill(second.username);
    await page.route('**/api/user/account/', route => route.fulfill({ json: second }));
    await page.getByTestId('login-password').fill('sample');
    await page.getByTestId('login-submit').click();
    await expect.poll(() => page.evaluate(() => localStorage.getItem('soundwave_data_owner'))).toBe('2');
    release();
    await (await request.response())?.finished();
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    await expect(page.getByText(LONG_A.title).first()).toBeVisible();
    await expect(page.getByText('Previous award')).toHaveCount(0);
  } finally {
    release();
    await context.close();
  }
});

test('sleep timer offers fade only for time and restores volume on manual resume', async ({ browser }) => {
  const { page, context } = await openLibrary(browser, [LONG_A, LONG_B]);
  await startTrack(page, LONG_A.title);
  const audio = page.locator('audio');
  const toggle = page.getByTestId('player-playpause');
  const button = (name: string) => page.getByRole('button', { name, exact: true });
  const now = Date.now();
  await page.clock.setFixedTime(now);
  await button('Sleep timer').click();
  const fade = page.getByText('Fade out before stopping');
  await expect(fade).toBeVisible();
  for (const mode of ['Songs', 'This Track']) {
    await button(mode).click();
    await expect(fade).toHaveCount(0);
    await expect(page.getByText('Gradually reduce volume for a smoother ending')).toHaveCount(0);
  }
  await button('Time').click();
  await button('Start Sleep Timer').click();
  await toggle.click();
  await expectTransport(page, false);
  await audio.evaluate((el: HTMLAudioElement) => { el.currentTime = 20; });
  await page.clock.setFixedTime(now + 1770000);
  await button('Sleep timer active').click();
  await expect(page.getByText('Fading out...')).toBeVisible();
  await button('Close').click();
  await toggle.click();
  await page.clock.setFixedTime(now + 1785000);
  await expect.poll(() => audio.evaluate((el: HTMLAudioElement) => el.volume)).toBeCloseTo(0.6);
  await page.clock.setFixedTime(now + 1800000);
  await expectTransport(page, false);
  await toggle.click();
  await expectTransport(page, true);
  await expect(audio).toHaveJSProperty('volume', 0.8);
  await context.close();
});

test('songs timer stops after one song without fading', async ({ browser }) => {
  const { page, context } = await openLibrary(browser, [SHORT, LONG_B]);
  await startTrack(page, SHORT.title);
  await page.getByRole('button', { name: 'Sleep timer', exact: true }).click();
  await page.getByRole('button', { name: 'Songs', exact: true }).click();
  await page.getByText('1 song', { exact: true }).click();
  await page.getByRole('button', { name: 'Start Sleep Timer' }).click();
  await speedUp(page);
  await expect(page.locator('audio')).toHaveJSProperty('ended', true);
  await expectTransport(page, false);
  await expect(page.locator('audio')).toHaveJSProperty('volume', 0.8);
  await context.close();
});
