import { test, expect, Page, Browser } from '@playwright/test';

// A real <audio> element and real canvas against a stubbed API, so no real login is spent.
const STUB_ACCOUNT = { id: 1, username: 'stub', email: 'stub@example.test', password_change_required: false };
const SAMPLE_RATE = 8000;
const TRACK_SECONDS = 60;
const MOBILE = { width: 390, height: 844 };
const MAX_TAB_PRESSES = 60;

function silentWav(seconds: number): Buffer {
  const dataBytes = seconds * SAMPLE_RATE;
  const header = Buffer.alloc(44);
  header.write('RIFF', 0);
  header.writeUInt32LE(36 + dataBytes, 4);
  header.write('WAVEfmt ', 8);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(1, 22);
  header.writeUInt32LE(SAMPLE_RATE, 24);
  header.writeUInt32LE(SAMPLE_RATE, 28);
  header.writeUInt16LE(1, 32);
  header.writeUInt16LE(8, 34);
  header.write('data', 36);
  header.writeUInt32LE(dataBytes, 40);
  return Buffer.concat([header, Buffer.alloc(dataBytes, 128)]);
}

const track = (id: number, name: string) => ({
  id, youtube_id: `yt${id}`, title: name, channel_name: 'x', duration: TRACK_SECONDS,
  media_url: `/media/${id}.wav`, file_path: `${id}.wav`,
});
const TRACKS = [track(1, 'First song'), track(2, 'Second song'), track(3, 'Third song')];

async function openLibrary(
  browser: Browser,
  options: { visualizer?: string; glow?: boolean; language?: string; reducedMotion?: 'reduce'; viewport?: { width: number; height: number } } = {},
) {
  const context = await browser.newContext({
    serviceWorkers: 'block',
    reducedMotion: options.reducedMotion,
    viewport: options.viewport,
  });
  const page = await context.newPage();
  // Counts real drawing, whatever the visualizer style.
  await page.addInitScript(({ language, VISUALIZER_MIN_HEIGHT }) => {
    if (language) localStorage.setItem('soundwave_language', language);
    (window as any).canvasClears = 0;
    const original = CanvasRenderingContext2D.prototype.clearRect;
    CanvasRenderingContext2D.prototype.clearRect = function patched(...args) {
      // The seek bar has its own, much shorter canvas.
      if (this.canvas.height >= VISUALIZER_MIN_HEIGHT) (window as any).canvasClears += 1;
      return original.apply(this, args);
    };
  }, { language: options.language ?? '', VISUALIZER_MIN_HEIGHT: 100 });
  const wav = silentWav(TRACK_SECONDS);
  await page.route((url) => url.pathname.startsWith('/media/'), (route) => {
    // Chromium needs a byte range response for the keyboard seek checks.
    const range = route.request().headers().range?.match(/^bytes=(\d+)-/);
    if (!range) return route.fulfill({ contentType: 'audio/wav', body: wav });
    const start = Number(range[1]);
    return route.fulfill({
      status: 206, contentType: 'audio/wav', body: wav.subarray(start),
      headers: { 'Accept-Ranges': 'bytes', 'Content-Range': `bytes ${start}-${wav.length - 1}/${wav.length}` },
    });
  });
  let config: Record<string, unknown> = { extra_settings: {}, playback_sync_enabled: false, visualizer_enabled: true, visualizer_theme: options.visualizer, visualizer_glow: options.glow };
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const url = new URL(route.request().url());
    const json = (body: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

    if (url.pathname === '/api/user/account/') return json(STUB_ACCOUNT);
    if (url.pathname === '/api/user/config/') {
      if (route.request().method() === 'GET') return json(config);
      config = { ...config, ...route.request().postDataJSON() };
      return json({ config });
    }
    if (url.pathname === '/api/audio/list/') return json({ data: TRACKS, next: null });
    return json({ data: [] });
  });
  await page.goto('/library');
  return { context, page };
}

async function startFirstTrack(page: Page) {
  await page.getByText('First song').first().click();
  await expect(page.getByTestId('player-playpause')).toHaveAttribute('data-playing', 'true', { timeout: 20_000 });
  await expect(page.locator('audio')).toHaveJSProperty('paused', false);
}

const canvasClears = (page: Page) => page.evaluate(() => (window as any).canvasClears as number);
const position = (page: Page) => page.evaluate(() => document.querySelector('audio')!.currentTime);

test('player controls have names and report their state', async ({ browser }) => {
  const { context, page } = await openLibrary(browser);
  await startFirstTrack(page);

  for (const name of ['Pause', 'Previous track', 'Next track', 'Shuffle', 'Repeat: off', 'Mute']) {
    await expect(page.getByRole('button', { name, exact: true }).first()).toBeVisible();
  }
  await expect(page.getByRole('slider', { name: 'Volume' }).first()).toBeVisible();

  const mute = page.getByRole('button', { name: 'Mute', exact: true }).first();
  await expect(mute).toHaveAttribute('aria-pressed', 'false');
  await mute.click();
  await expect(page.getByRole('button', { name: 'Unmute', exact: true }).first()).toHaveAttribute('aria-pressed', 'true');

  await page.getByRole('button', { name: 'Repeat: off' }).first().click();
  await expect(page.getByRole('button', { name: 'Repeat: this track' }).first()).toBeVisible();
  await page.getByRole('button', { name: 'Repeat: this track' }).first().click();
  await expect(page.getByRole('button', { name: 'Repeat: all tracks' }).first()).toBeVisible();

  await page.getByRole('button', { name: 'Pause', exact: true }).first().click();
  await expect(page.getByRole('button', { name: 'Play', exact: true }).first()).toBeVisible();

  await context.close();
});

test('the names are translated', async ({ browser }) => {
  const { context, page } = await openLibrary(browser, { language: 'ro' });
  await startFirstTrack(page);

  await expect(page.getByRole('button', { name: 'Melodia următoare' }).first()).toBeVisible();
  await expect(page.getByRole('slider', { name: 'Volum' }).first()).toBeVisible();

  await context.close();
});

test('the queue can be reordered from the keyboard, and focus stays with the track', async ({ browser }) => {
  const { context, page } = await openLibrary(browser);
  await startFirstTrack(page);
  await page.locator('button:has(svg[data-testid="QueueMusicIcon"])').first().click();

  const upcoming = page.getByRole('listitem').filter({ has: page.getByRole('button', { name: /^Move down:/ }) });
  const moveDownSecond = page.getByRole('button', { name: 'Move down: Second song' });
  await expect(moveDownSecond).toBeVisible();
  await expect(page.getByRole('button', { name: 'Move up: Second song' })).toBeDisabled();

  await moveDownSecond.focus();
  await page.keyboard.press('Space');

  await expect(upcoming).toContainText(['Third song', 'Second song']);
  // It reached the end, so its Move down is disabled and focus moves to its Move up.
  await expect(page.getByRole('button', { name: 'Move up: Second song' })).toBeFocused();
  await expect(page.locator('audio')).toHaveJSProperty('paused', false);

  await page.keyboard.press('Enter');

  await expect(upcoming).toContainText(['Second song', 'Third song']);
  await expect(moveDownSecond).toBeFocused();
  await expect(page.locator('audio')).toHaveJSProperty('paused', false);

  await context.close();
});

test('the volume slider and sleep timer keep their keys during playback', async ({ browser }) => {
  const { context, page } = await openLibrary(browser);
  await startFirstTrack(page);
  const audio = page.locator('audio');
  await audio.evaluate(element => {
    element.addEventListener('seeking', () => element.setAttribute('data-sought', 'yes'));
  });

  const volume = page.getByRole('slider', { name: 'Volume' });
  await volume.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('Enter');
  await page.keyboard.press('ArrowLeft');
  await expect(volume).toHaveValue('79');
  await page.keyboard.press('ArrowRight');
  await expect(volume).toHaveValue('80');
  await expect(volume).toBeFocused();
  await expect(audio).toHaveJSProperty('paused', false);

  const timer = page.getByRole('button', { name: 'Sleep timer', exact: true });
  await timer.focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Sleep Timer' });
  await expect(dialog).toBeVisible();
  // MUI initially focuses the dialog container, before any button receives focus.
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('Space');
  await expect(audio).toHaveJSProperty('paused', false);
  await dialog.getByRole('button', { name: 'Close' }).focus();
  await page.keyboard.press('Space');
  await expect(dialog).toBeHidden();
  await expect(timer).toBeFocused();
  await expect(audio).toHaveJSProperty('paused', false);
  await expect(audio).not.toHaveAttribute('data-sought', 'yes');

  await context.close();
});

test('page shortcuts pause, seek and resume without taking focus or repeating handled keys', async ({ browser }) => {
  const { context, page } = await openLibrary(browser);
  await startFirstTrack(page);
  const audio = page.locator('audio');
  await page.evaluate(() => (document.activeElement as HTMLElement)?.blur());
  await expect(page.locator('body')).toBeFocused();
  await page.keyboard.press('Space');
  await expect(audio).toHaveJSProperty('paused', true);

  const pausedAt = await position(page);
  await page.evaluate(() => document.addEventListener('keydown', event => event.preventDefault(), { once: true }));
  await page.keyboard.press('ArrowRight');
  expect(await position(page)).toBeCloseTo(pausedAt);
  await page.keyboard.press('ArrowRight');
  await expect.poll(() => position(page)).toBeCloseTo(pausedAt + 3);
  await page.keyboard.press('ArrowLeft');
  await expect.poll(() => position(page)).toBeCloseTo(pausedAt);
  await page.keyboard.press('Space');
  await expect(audio).toHaveJSProperty('paused', false);
  await expect(page.locator('body')).toBeFocused();

  await context.close();
});

test('on a phone, the mini player is restored and played from the keyboard', async ({ browser }) => {
  const { context, page } = await openLibrary(browser, { viewport: MOBILE });
  await startFirstTrack(page);

  await page.getByRole('button', { name: 'Minimize player' }).focus();
  await page.keyboard.press('Enter');
  const restore = page.getByRole('button', { name: 'Open player: First song' });
  await expect(restore).toBeVisible();
  await expect(restore).toBeFocused();

  const miniPause = page.getByRole('button', { name: 'Pause', exact: true }).last();
  await expect(miniPause).toBeVisible();
  await miniPause.click();
  await expect(page.getByRole('button', { name: 'Play', exact: true }).last()).toBeVisible();
  await expect(restore).toBeVisible();

  // Reached by tabbing, as a keyboard user would, starting from the page.
  await page.locator('body').evaluate((body) => (body as HTMLElement).focus());
  for (let press = 0; press < MAX_TAB_PRESSES && !(await restore.evaluate((el) => el === document.activeElement)); press += 1) {
    await page.keyboard.press('Tab');
  }
  await expect(restore).toBeFocused();
  await page.keyboard.press('Enter');

  await expect(restore).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Minimize player' })).toBeFocused();

  await context.close();
});

test('nothing draws while the player is hidden, and the music carries on', async ({ browser }) => {
  const { context, page } = await openLibrary(browser, { viewport: MOBILE });
  await startFirstTrack(page);
  await expect.poll(() => canvasClears(page), { timeout: 10_000 }).toBeGreaterThan(5);

  await page.getByRole('button', { name: 'Minimize player' }).click();
  await expect(page.getByRole('button', { name: 'Open player: First song' })).toBeVisible();
  await page.waitForTimeout(800);

  const clearsWhenHidden = await canvasClears(page);
  const positionWhenHidden = await position(page);
  await page.waitForTimeout(1000);

  expect(await canvasClears(page)).toBe(clearsWhenHidden);
  expect(await position(page)).toBeGreaterThan(positionWhenHidden);

  await page.getByRole('button', { name: 'Open player: First song' }).click();
  await expect.poll(() => canvasClears(page), { timeout: 10_000 }).toBeGreaterThan(clearsWhenHidden);

  await context.close();
});

for (const visualizer of [undefined, 'rounded-bars']) {
  test(`visualizer starts at Radial Metallic and cycles into the rainbow palette from ${visualizer ?? 'defaults'}`, async ({ browser }) => {
    const { context, page } = await openLibrary(browser, { visualizer });
    await startFirstTrack(page);
    await page.locator('[title*="Radial Metallic"]').click();
    await expect(page.locator('[title*="Bars Classic"]')).toBeVisible();
    await expect.poll(() => page.evaluate(() => {
      const canvas = [...document.querySelectorAll('canvas')].find(c => c.height >= 100);
      return canvas?.getContext('2d')?.fillStyle;
    })).toBe('#9400d3');
    await context.close();
  });
}

for (const glow of [true, false]) {
  test(`oscilloscope respects glow ${glow} across a live resize`, async ({ browser }) => {
    const { context, page } = await openLibrary(browser, { visualizer: 'oscilloscope', glow });
    await page.evaluate(() => {
      const original = CanvasRenderingContext2D.prototype.stroke;
      CanvasRenderingContext2D.prototype.stroke = function(this: CanvasRenderingContext2D, path?: Path2D) {
        if (this.canvas.height >= 100) {
          this.canvas.dataset.blur = String(this.shadowBlur);
        }
        Reflect.apply(original, this, path ? [path] : []);
      };
    });
    await startFirstTrack(page);
    const canvas = page.locator('canvas[data-blur]');
    await expect(canvas).toHaveAttribute('data-blur', glow ? '8' : '0');
    await page.setViewportSize({ width: 760, height: 900 });
    await expect(canvas).toHaveAttribute('data-blur', '0');
    await page.setViewportSize({ width: 1200, height: 900 });
    await expect(canvas).toHaveAttribute('data-blur', glow ? '8' : '0');
    await context.close();
  });
}

test('nothing draws when less motion is asked for, and the music plays', async ({ browser }) => {
  const { context, page } = await openLibrary(browser, { reducedMotion: 'reduce' });
  await startFirstTrack(page);
  const started = await position(page);

  await page.waitForTimeout(1200);

  expect(await canvasClears(page)).toBe(0);
  expect(await position(page)).toBeGreaterThan(started);

  await context.close();
});

test('every visible button on the library page has a name, and primary buttons have readable text', async ({ browser }) => {
  const { page, context } = await openLibrary(browser);
  await expect(page.getByText('First song').first()).toBeVisible();

  const unnamedButtons = await page.evaluate(() => [...document.querySelectorAll('button, [role=button]')]
    .filter((button) => button.getBoundingClientRect().width > 0)
    .filter((button) => !button.getAttribute('aria-label') && !button.getAttribute('title') && !button.textContent?.trim())
    .map((button) => button.outerHTML.slice(0, 120)));
  expect(unnamedButtons).toEqual([]);

  const primaryButton = page.locator('.MuiButton-containedPrimary').first();
  await expect(primaryButton).toBeVisible();
  const textColor = await primaryButton.evaluate((button) => getComputedStyle(button).color);
  expect(textColor).not.toBe('rgb(255, 255, 255)');

  await context.close();
});


test('mute, zero, track changes and fade keep native volume aligned', async ({ browser }) => {
  const { context, page } = await openLibrary(browser);
  await startFirstTrack(page);
  const audio = page.locator('audio');
  const slider = page.getByRole('slider', { name: 'Volume' });
  const button = (name: string) => page.getByRole('button', { name, exact: true }).first();
  const check = async (muted: boolean, level: number) => {
    await expect(button(muted ? 'Unmute' : 'Mute')).toHaveAttribute('aria-pressed', String(muted));
    await expect(slider).toHaveValue(String(muted ? 0 : level));
    await expect(audio).toHaveJSProperty('muted', muted);
    await expect(audio).toHaveJSProperty('volume', level / 100);
  };
  await button('Mute').click();
  await check(true, 80);
  await slider.press('ArrowRight');
  await check(false, 1);
  await slider.press('End');
  await slider.press('ArrowLeft');
  await check(false, 99);
  await slider.press('Home');
  await check(true, 0);
  await button('Unmute').click();
  await check(false, 99);
  await button('Mute').click();
  await page.getByTestId('player-next').click();
  await expect(audio).toHaveAttribute('src', '/media/2.wav');
  await check(true, 99);
  await button('Unmute').click();
  const now = Date.now();
  await page.clock.setFixedTime(now);
  await button('Sleep timer').click();
  await button('Start Sleep Timer').click();
  await button('Sleep timer active').click();
  await page.clock.setFixedTime(now + 1770000);
  await expect(page.getByText(/Fading/i).first()).toBeVisible({ timeout: 3000 });
  await page.clock.setFixedTime(now + 1785000);
  await expect.poll(() => audio.evaluate((el: HTMLAudioElement) => el.volume)).toBeCloseTo(0.99 * 0.75);
  await expect(page.locator('input[type=range][aria-label=Volume]')).toHaveValue('99');
  await button('Cancel Timer').click();
  await check(false, 99);
  await context.close();
});

for (const [language, title, preset, failure] of [
  ['en', 'Choose Your Avatar', 'Preset avatar', 'Failed to set preset avatar'],
  ['ro', 'Alege avatarul', 'Avatar presetat', 'Setarea avatarului presetat a eșuat'],
]) {
  test(`avatar keyboard selection and failed save in ${language}`, async ({ browser }) => {
    const { context, page } = await openLibrary(browser, { language, viewport: MOBILE });
    const submitted: number[] = [];
    await page.route('**/api/user/avatar/preset/', route => {
      submitted.push(route.request().postDataJSON().preset);
      return route.fulfill({ status: submitted.length === 1 ? 200 : 400, json: {} });
    });
    const tabTo = async (name: string) => {
      const button = page.getByRole('button', { name, exact: true });
      await expect(button).toBeVisible();
      for (let i = 0; i < MAX_TAB_PRESSES && !await button.evaluate(el => el === document.activeElement); i++) {
        await page.keyboard.press('Tab');
      }
      await expect(button).toBeFocused();
      return button;
    };
    const trigger = await tabTo(title);
    await page.keyboard.press('Enter');
    const first = await tabTo(`${preset} 1`);
    await page.keyboard.press('Space');
    await expect(first).toHaveAttribute('aria-pressed', 'true');
    const second = await tabTo(`${preset} 2`);
    await page.keyboard.press('Enter');
    await expect(page.getByText(failure)).toBeVisible();
    await expect(first).toHaveAttribute('aria-pressed', 'true');
    await expect(second).toHaveAttribute('aria-pressed', 'false');
    expect(submitted).toEqual([1, 2]);
    await page.keyboard.press('Escape');
    await expect(trigger).toBeFocused();
    await context.close();
  });
}

const DIALOG_CLOSE_WAIT_MS = 1_000;

test('avatar highlight survives a refused upload and clears after deletion and reopen', async ({ browser }) => {
  const { context, page } = await openLibrary(browser, { language: 'en', viewport: MOBILE });
  await page.route('**/api/user/avatar/preset/', route => route.fulfill({ json: {} }));
  await page.route('**/api/user/avatar/upload/', route => route.request().method() === 'DELETE'
    ? route.fulfill({ status: 204 })
    : route.fulfill({ status: 400, json: { code: 'invalid_image' } }));
  const trigger = page.getByRole('button', { name: 'Choose Your Avatar' });
  const selected = page.getByRole('button', { name: 'Preset avatar 3' });
  const reopen = async () => {
    // A control that was just clicked can leave the dialog, and focus with it, for a moment;
    // Escape pressed in that moment closes nothing, so it is repeated until the dialog is gone.
    await expect(async () => {
      await page.keyboard.press('Escape');
      await expect(page.getByRole('dialog')).toBeHidden({ timeout: DIALOG_CLOSE_WAIT_MS });
    }).toPass();
    await trigger.click();
    await expect(selected).toBeVisible();
  };
  await trigger.click();
  await selected.click();
  await expect(selected).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('dialog').locator('input[type=file]').setInputFiles({
    name: 'invalid.png', mimeType: 'image/png', buffer: Buffer.from('invalid'),
  });
  await expect(page.getByText(/isn't a valid image/)).toBeVisible();
  await expect(selected).toHaveAttribute('aria-pressed', 'true');
  await reopen();
  await expect(selected).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: 'Remove Avatar' }).click();
  await expect(page.getByText('Avatar removed successfully!')).toBeVisible();
  await expect(selected).toHaveAttribute('aria-pressed', 'false');
  await reopen();
  await expect(page.getByRole('button', { name: /Preset avatar/, pressed: true })).toHaveCount(0);
  await context.close();
});
