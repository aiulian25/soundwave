import { test, expect, Page, Browser } from '@playwright/test';

// A real <audio> element and real IndexedDB against a stubbed API, so no real login is spent.
const STUB_ACCOUNT = { id: 1, username: 'stub', email: 'stub@example.test', password_change_required: false };
const SAMPLE_RATE = 8000;
const TRACK_SECONDS = 60;
const SYNCED = '[00:10.00]First line\n[00:20.00]Second line\n[00:30.00]Third line';
const REVISION = 'revision-one';
const MINIMUM_STAMP_SECONDS = 1;
const STAMP_TOLERANCE_SECONDS = 1.5;
const TRACK = {
  id: 1, youtube_id: 'lyricTrack1', title: 'Timed song', channel_name: 'x', duration: TRACK_SECONDS,
  media_url: '/media/1.wav', file_path: '1.wav',
};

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

const lyricsRecord = (syncedLyrics: string, revision: string, original = '') => ({
  audio_id: TRACK.youtube_id, audio_title: TRACK.title, synced_lyrics: syncedLyrics,
  original_synced_lyrics: original, revision, plain_lyrics: '', is_instrumental: false, source: 'lrclib',
  language: '', has_lyrics: true, is_synced: true, display_lyrics: syncedLyrics, fetch_attempted: true,
  fetch_attempts: 1, last_error: '',
});

interface Stubs {
  current: ReturnType<typeof lyricsRecord>;
  saves: { synced_lyrics: string; base_revision: string }[];
  timingReply?: Promise<void>;
}

function holdTimingReply(stubs: Stubs) {
  let release!: () => void;
  stubs.timingReply = new Promise<void>((resolve) => { release = resolve; });
  return release;
}

async function openEditor(browser: Browser) {
  const context = await browser.newContext({ serviceWorkers: 'block', viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  const stubs: Stubs = { current: lyricsRecord(SYNCED, REVISION), saves: [] };

  await context.route((url) => url.pathname.startsWith('/media/'), (route) =>
    route.fulfill({ status: 200, contentType: 'audio/wav', body: silentWav(TRACK_SECONDS) }));
  await context.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const url = new URL(route.request().url());
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

    if (url.pathname === '/api/user/account/') return json(STUB_ACCOUNT);
    if (url.pathname === '/api/user/config/') return json({ extra_settings: {}, playback_sync_enabled: false });
    if (url.pathname === '/api/audio/list/') return json({ data: [TRACK], next: null });
    if (url.pathname.endsWith('/lyrics/timing/')) {
      const body = route.request().postDataJSON();
      if (body.base_revision !== stubs.current.revision) return json({ error: 'changed', current: stubs.current }, 409);
      stubs.saves.push(body);
      await stubs.timingReply;
      stubs.current = lyricsRecord(body.synced_lyrics, 'revision-saved', SYNCED);
      return json(stubs.current);
    }
    if (url.pathname.endsWith('/lyrics/')) return json(stubs.current);
    return json({ data: [] });
  });

  await page.goto('/library');
  await showEditor(page);
  return { context, page, stubs };
}

async function showEditor(page: Page) {
  await page.getByText(TRACK.title).first().click();
  await expect(page.getByTestId('player-playpause')).toBeVisible({ timeout: 20_000 });
  await page.getByTitle('Click to toggle lyrics').first().click();
  await page.getByRole('button', { name: 'Adjust timing' }).click();
  await expect(page.getByTestId('lyrics-timing-editor')).toBeVisible();
}

const shownTimes = (page: Page) =>
  page.getByTestId('lyrics-timing-line').getByRole('button', { name: /^Play from/ }).allTextContents();
const storedRecord = (page: Page, storeName: string) => page.evaluate(({ storeName, youtubeId }) => new Promise<any>((resolve, reject) => {
  const opening = indexedDB.open('soundwave-offline');
  opening.onerror = () => reject(opening.error);
  opening.onsuccess = () => {
    const reading = opening.result.transaction(storeName).objectStore(storeName).get(youtubeId);
    reading.onsuccess = () => {
      opening.result.close();
      resolve(reading.result);
    };
  };
}), { storeName, youtubeId: TRACK.youtube_id });
const storedDraftStart = async (page: Page) => (await storedRecord(page, 'lyricsTimingDrafts'))?.lines[0].timeMs;

function abortDraftWrites(page: Page) {
  return page.evaluateHandle(() => {
    const put = IDBObjectStore.prototype.put;
    IDBObjectStore.prototype.put = function (...args) {
      const request = put.apply(this, args);
      // Even a successful request can be rolled back before the transaction commits.
      if (this.name === 'lyricsTimingDrafts') request.addEventListener('success', () => this.transaction.abort());
      return request;
    };
    return () => { IDBObjectStore.prototype.put = put; };
  });
}

async function exportedLrc(page: Page) {
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('button', { name: 'Download revised LRC' }).click(),
  ]);
  const chunks: Buffer[] = [];
  for await (const chunk of await download.createReadStream()) chunks.push(chunk as Buffer);
  return Buffer.concat(chunks).toString();
}

const parsePosition = (shown: string) => {
  const [minutes, seconds] = shown.split(':');
  return Number(minutes) * 60 + Number(seconds);
};

test('shifting all lines, undoing, and saving sends the canonical timing', async ({ browser }) => {
  const { page, context, stubs } = await openEditor(browser);

  await page.getByRole('button', { name: '1 s later', exact: true }).click();
  await page.getByRole('button', { name: '1 s later', exact: true }).click();
  await expect.poll(() => shownTimes(page)).toEqual(['0:12.000', '0:22.000', '0:32.000']);

  await page.getByRole('button', { name: 'Undo' }).click();
  await expect.poll(() => shownTimes(page)).toEqual(['0:11.000', '0:21.000', '0:31.000']);

  await page.getByRole('button', { name: 'Save timing' }).click();
  await expect(page.getByTestId('lyrics-timing-editor')).toBeHidden();

  expect(stubs.saves).toEqual([{
    synced_lyrics: '[00:11.000]First line\n[00:21.000]Second line\n[00:31.000]Third line',
    base_revision: REVISION,
  }]);
  // What offline playback reads next, and no draft left to come back later.
  await expect.poll(async () => (await storedRecord(page, 'lyrics'))?.synced_lyrics)
    .toBe('[00:11.000]First line\n[00:21.000]Second line\n[00:31.000]Third line');
  expect(await storedRecord(page, 'lyricsTimingDrafts')).toBeUndefined();
  await context.close();
});

test('the stamp key times the next line at the playing position, and order is enforced', async ({ browser }) => {
  const { page, context } = await openEditor(browser);
  const playingPosition = () => page.evaluate(() => document.querySelector('audio')!.currentTime);
  await expect.poll(playingPosition, { timeout: 20_000 }).toBeGreaterThan(MINIMUM_STAMP_SECONDS);

  await page.getByTestId('lyrics-timing-editor').press('t');
  const stampedAt = await playingPosition();
  const [firstTime] = await shownTimes(page);
  expect(Math.abs(parsePosition(firstTime) - stampedAt)).toBeLessThan(STAMP_TOLERANCE_SECONDS);
  expect(firstTime).not.toBe('0:10.000');

  // Still far earlier than the second line's 20 seconds, so the third line ends up out of order.
  await page.getByRole('button', { name: 'Stamp this line at the current position' }).nth(2).click();
  await expect(page.getByText('Starts before the previous line')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Save timing' })).toBeDisabled();
  await context.close();
});

test('a draft survives an offline reload and can be downloaded with the same timing', async ({ browser }) => {
  const { page, context, stubs } = await openEditor(browser);

  await page.getByRole('button', { name: '0.1 s later', exact: true }).click();
  await expect.poll(() => shownTimes(page)).toEqual(['0:10.100', '0:20.100', '0:30.100']);
  // The write finishes after the screen updates, and a reload in between would abandon it.
  await expect.poll(() => storedDraftStart(page)).toBe(10_100);

  await page.reload();
  await showEditor(page);
  await expect(page.getByText('Your unsaved draft was restored')).toBeVisible();
  await expect.poll(() => shownTimes(page)).toEqual(['0:10.100', '0:20.100', '0:30.100']);

  await context.setOffline(true);
  await page.getByRole('button', { name: 'Save timing' }).click();
  await expect(page.getByText('You are offline')).toBeVisible();
  expect(stubs.saves).toEqual([]);

  expect(await exportedLrc(page)).toBe('[00:10.100]First line\n[00:20.100]Second line\n[00:30.100]Third line');

  await context.setOffline(false);
  await page.getByRole('button', { name: 'Save timing' }).click();
  await expect(page.getByTestId('lyrics-timing-editor')).toBeHidden();
  expect(stubs.saves).toHaveLength(1);
  expect(stubs.saves[0].synced_lyrics).toContain('[00:10.100]First line');
  await context.close();
});

test('an aborted draft write allows export and offline retry without claiming success', async ({ browser }) => {
  const { page, context, stubs } = await openEditor(browser);
  const save = page.getByRole('button', { name: 'Save timing' });
  const failure = page.getByText('Could not save this draft on this device');
  await context.setOffline(true);
  const restoreWrites = await abortDraftWrites(page);

  await page.getByRole('button', { name: '1 s later', exact: true }).click();
  await expect.soft(failure).toBeVisible();
  await save.click();
  await expect(save).toBeEnabled();
  await expect(page.getByText('Your changes are kept on this device')).toBeHidden();
  await expect(failure).toBeVisible();
  expect(await storedDraftStart(page)).toBeUndefined();
  expect(await exportedLrc(page)).toBe('[00:11.000]First line\n[00:21.000]Second line\n[00:31.000]Third line');

  await restoreWrites.evaluate((restore) => restore());
  await save.click();
  await expect(page.getByText('You are offline')).toBeVisible();
  await expect(failure).toBeHidden();
  expect(await storedDraftStart(page)).toBe(11_000);
  expect(stubs.saves).toEqual([]);
  await context.setOffline(false);
  await page.reload();
  await showEditor(page);
  await expect(page.getByText('Your unsaved draft was restored')).toBeVisible();
  expect(await shownTimes(page)).toEqual(['0:11.000', '0:21.000', '0:31.000']);
  await context.close();
});

test('a server failure only reports a local copy if the latest draft committed', async ({ browser }) => {
  const { page, context } = await openEditor(browser);
  const save = page.getByRole('button', { name: 'Save timing' });
  const shift = page.getByRole('button', { name: '1 s later', exact: true });
  const kept = page.getByText('Your changes are kept on this device');
  let attempts = 0;
  await page.route('**/lyrics/timing/', (route) => {
    attempts++;
    return route.fulfill({ status: 503, json: {} });
  });
  await shift.click();
  await save.click();
  await expect(kept).toBeVisible();
  expect(await storedDraftStart(page)).toBe(11_000);

  await abortDraftWrites(page);
  await shift.click();
  await save.click();
  await expect(save).toBeEnabled();
  expect(attempts).toBe(2);
  await expect(kept).toBeHidden();
  await expect(page.getByText('Could not save this draft on this device')).toBeVisible();
  expect((await shownTimes(page))[0]).toBe('0:12.000');
  expect(await storedDraftStart(page)).toBe(11_000);
  await context.close();
});

test('a late save reply leaves a newer nudge open and restores its original revision', async ({ browser }) => {
  const { page, context, stubs } = await openEditor(browser);
  const save = page.getByRole('button', { name: 'Save timing' });
  const release = holdTimingReply(stubs);
  try {
    await page.getByRole('button', { name: '1 s later', exact: true }).click();
    await save.click();
    await expect.poll(() => stubs.saves.length).toBe(1);
    await page.getByRole('button', { name: 'Move this line 0.1 s later' }).first().click();
    await expect.poll(() => storedDraftStart(page)).toBe(11_100);
  } finally {
    release();
  }

  await expect(save).toBeEnabled();
  expect(stubs.saves[0].synced_lyrics).toContain('[00:11.000]First line');
  expect(await storedDraftStart(page)).toBe(11_100);
  expect((await storedRecord(page, 'lyricsTimingDrafts')).base_revision).toBe(REVISION);
  await page.reload();
  await showEditor(page);
  await expect(page.getByText('Your unsaved draft was restored')).toBeVisible();
  expect(await shownTimes(page)).toEqual(['0:11.100', '0:21.000', '0:31.000']);
  await save.click();
  await expect(page.getByTestId('lyrics-timing-conflict')).toBeVisible();
  expect(stubs.saves).toHaveLength(1);
  await context.close();
});

test('saving in one tab cannot delete a newer draft written in another', async ({ browser }) => {
  const { page, context, stubs } = await openEditor(browser);
  const release = holdTimingReply(stubs);
  try {
    await page.getByRole('button', { name: '1 s later', exact: true }).click();
    await page.getByRole('button', { name: 'Save timing' }).click();
    await expect.poll(() => stubs.saves.length).toBe(1);
    const other = await context.newPage();
    await other.goto('/library');
    await showEditor(other);
    await expect(other.getByText('Your unsaved draft was restored')).toBeVisible();
    await other.getByRole('button', { name: '1 s later', exact: true }).click();
    await expect.poll(() => storedDraftStart(page)).toBe(12_000);
  } finally {
    release();
  }

  await expect(page.getByTestId('lyrics-timing-editor')).toBeHidden();
  expect(await storedDraftStart(page)).toBe(12_000);
  await context.close();
});

test('a change made elsewhere shows a conflict instead of being overwritten', async ({ browser }) => {
  const { page, context, stubs } = await openEditor(browser);

  await page.getByRole('button', { name: '1 s later', exact: true }).click();
  stubs.current = lyricsRecord('[00:15.000]First line\n[00:25.000]Second line\n[00:35.000]Third line', 'revision-other');
  await page.getByRole('button', { name: 'Save timing' }).click();

  await expect(page.getByTestId('lyrics-timing-conflict')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Save timing' })).toBeDisabled();
  expect(stubs.saves).toEqual([]);
  await expect.poll(() => shownTimes(page)).toEqual(['0:11.000', '0:21.000', '0:31.000']);

  await page.getByRole('button', { name: 'Use the latest' }).click();
  await expect.poll(() => shownTimes(page)).toEqual(['0:15.000', '0:25.000', '0:35.000']);
  await context.close();
});

test('keeping mine after a conflict saves against the latest revision', async ({ browser }) => {
  const { page, context, stubs } = await openEditor(browser);

  await page.getByRole('button', { name: '1 s later', exact: true }).click();
  stubs.current = lyricsRecord('[00:15.000]First line\n[00:25.000]Second line\n[00:35.000]Third line', 'revision-other');
  await page.getByRole('button', { name: 'Save timing' }).click();
  await page.getByRole('button', { name: 'Keep mine' }).click();
  await page.getByRole('button', { name: 'Save timing' }).click();

  await expect(page.getByTestId('lyrics-timing-editor')).toBeHidden();
  expect(stubs.saves[0]).toEqual({
    synced_lyrics: '[00:11.000]First line\n[00:21.000]Second line\n[00:31.000]Third line',
    base_revision: 'revision-other',
  });
  await context.close();
});

for (const action of ['reset', 'latest', 'failed write', 'unobserved']) {
  test(`draft ownership survives ${action} in the original tab`, async ({ browser }) => {
    const { page, context, stubs } = await openEditor(browser);
    try {
      const nudge = (tab: Page) => tab.getByRole('button', { name: '1 s later', exact: true }).click();
      if (action !== 'unobserved') {
        await nudge(page);
        await expect.poll(() => storedDraftStart(page)).toBe(11_000);
      }
      if (action === 'latest') {
        stubs.current = lyricsRecord('[00:15.000]First line\n[00:25.000]Second line\n[00:35.000]Third line', 'later');
        await page.getByRole('button', { name: 'Save timing' }).click();
        await expect(page.getByTestId('lyrics-timing-conflict')).toBeVisible();
      }
      const other = await context.newPage();
      await other.goto('/library');
      await showEditor(other);
      if (action !== 'unobserved') await expect(other.getByText('Your unsaved draft was restored')).toBeVisible();
      await nudge(other);
      const expected = action === 'unobserved' ? 11_000 : 12_000;
      await expect.poll(() => storedDraftStart(other)).toBe(expected);
      const stored = await storedRecord(other, 'lyricsTimingDrafts');
      if (action === 'failed write') {
        await abortDraftWrites(page);
        await nudge(page);
        await expect(page.getByText('Could not save this draft on this device')).toBeVisible();
      }
      await page.getByRole('button', { name: action === 'latest' ? 'Use the latest' : 'Discard changes' }).click();
      await expect.poll(async () => (await shownTimes(page))[0]).toBe(action === 'latest' ? '0:15.000' : '0:10.000');
      expect(await storedRecord(page, 'lyricsTimingDrafts')).toEqual(stored);
      await other.reload();
      await showEditor(other);
      await expect(other.getByText('Your unsaved draft was restored')).toBeVisible();
      expect((await shownTimes(other))[0]).toBe(expected === 12000 ? '0:12.000' : '0:11.000');
    } finally {
      await context.close();
    }
  });
}

test('discard removes this tab’s restored draft even after a failed edit', async ({ browser }) => {
  const { page, context } = await openEditor(browser);
  try {
    const nudge = page.getByRole('button', { name: '1 s later', exact: true });
    await nudge.click();
    await expect.poll(() => storedDraftStart(page)).toBe(11_000);
    await page.reload();
    await showEditor(page);
    await expect(page.getByText('Your unsaved draft was restored')).toBeVisible();
    await abortDraftWrites(page);
    await nudge.click();
    await expect(page.getByText('Could not save this draft on this device')).toBeVisible();
    await page.getByRole('button', { name: 'Discard changes' }).click();
    await expect.poll(() => storedDraftStart(page)).toBeUndefined();
  } finally {
    await context.close();
  }
});
