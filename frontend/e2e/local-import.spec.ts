import { expect, test } from '@playwright/test';
import { silentWav } from './audioFixture';

test.use({ serviceWorkers: 'block' });

test('an aborted local import retains prior rows and allows retry', async ({ page }) => {
  const errors: Error[] = [];
  page.on('pageerror', error => errors.push(error));
  await page.route('**/api/**', route => route.fulfill({
    json: route.request().url().endsWith('/account/') ? { id: 8, username: 'listener' } : { extra_settings: {} },
  }));
  await page.goto('/local-files');
  const files = page.getByRole('button', { name: 'Select Files' });
  async function choose(name: string) {
    const chooser = page.waitForEvent('filechooser');
    await files.click();
    await (await chooser).setFiles({ name, mimeType: 'audio/wav', buffer: silentWav(2) });
  }
  await choose('original.wav');
  await expect(page.getByText('original').first()).toBeVisible();
  await page.evaluate(() => {
    const put = IDBObjectStore.prototype.put;
    IDBObjectStore.prototype.put = function (...args) {
      const request = put.apply(this, args);
      if (this.name === 'audioFiles') {
        IDBObjectStore.prototype.put = put;
        request.onsuccess = () => this.transaction.abort();
      }
      return request;
    };
  });
  await choose('retry.wav');
  await expect(page.getByText('Added 0 · Skipped 0 · Failed 1')).toBeVisible();
  await expect(files).toBeEnabled();
  await expect(page.getByRole('button', { name: 'Select Folder' })).toBeEnabled();
  await page.reload();
  await expect(page.getByText('original').first()).toBeVisible();
  await expect(page.getByText('retry')).toHaveCount(0);
  await choose('retry.wav');
  await expect(page.getByText('retry').first()).toBeVisible();
  await expect(page.getByTestId('track-row')).toHaveCount(2);
  await page.evaluate((bytes) => {
    Object.defineProperty(window, 'showDirectoryPicker', { value: async () => ({
      async *values() {
        yield { kind: 'file', name: 'notes.txt' };
        yield { kind: 'file', name: 'missing.wav', getFile: async () => { throw new Error('missing'); } };
        yield { kind: 'file', name: 'third.wav', getFile: async () =>
          new File([new Uint8Array(bytes)], 'third.wav', { type: 'audio/wav' }) };
      },
    }) });
  }, Array.from(silentWav(1)));
  await page.getByRole('button', { name: 'Select Folder' }).click();
  await expect(page.getByText('Added 1 · Skipped 1 · Failed 1')).toBeVisible();
  await expect(page.getByTestId('track-row')).toHaveCount(3);
  expect(errors).toEqual([]);
});

test('same-prefix local keys select distinct bytes and history entries', async ({ page }) => {
  await page.route('**/api/**', route => route.fulfill({
    json: route.request().url().endsWith('/account/') ? { id: 8, username: 'listener' } : { extra_settings: {}, shuffle_enabled: false },
  }));
  await page.goto('/local-files');
  await expect(page.getByRole('button', { name: 'Select Files' })).toBeVisible();
  await page.evaluate(async bytes => {
    const db = await new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('SoundWaveLocalAudio-account-8');
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    const tx = db.transaction('audioFiles', 'readwrite');
    for (const [i, suffix] of ['a', 'b'].entries()) {
      const data = new Uint8Array(bytes);
      data[44] = 120 + i;
      const file = new File([data], suffix + '.wav', { type: 'audio/wav' });
      tx.objectStore('audioFiles').put({
        id: '123-' + suffix, title: 'Local ' + suffix, artist: 'Artist', album: '', duration: 20,
        file, fileName: file.name, fileSize: file.size, mimeType: file.type, addedDate: new Date(), playCount: 0,
      });
    }
    await new Promise<void>((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onabort = () => reject(tx.error);
    });
    db.close();
  }, Array.from(silentWav(20)));
  // Production permits media playback but blocks fetch(blob:). Observe the
  // actual Blob for the URL selected by the media element without fetching it.
  await page.addInitScript(() => {
    const sources = new Map<string, Blob>();
    const create = URL.createObjectURL.bind(URL);
    URL.createObjectURL = source => {
      const url = create(source);
      if (source instanceof Blob) sources.set(url, source);
      return url;
    };
    Object.assign(window, { playbackSources: sources });
  });
  await page.reload();
  const row = (suffix: string) => page.getByTestId('track-row').filter({ hasText: 'Local ' + suffix });
  const audio = page.locator('audio');
  const check = async (suffix: string, byte: number) => {
    await expect(row(suffix).getByRole('img', { name: 'Now playing' })).toBeVisible();
    await expect.poll(() => audio.evaluate(async (el: HTMLAudioElement) => {
      if (el.paused || !el.currentSrc || el.currentSrc !== el.src) return null;
      const { playbackSources } = window as typeof window & { playbackSources: Map<string, Blob> };
      const blob = playbackSources.get(el.currentSrc);
      return blob ? new Uint8Array(await blob.slice(44, 45).arrayBuffer())[0] : null;
    })).toBe(byte);
    return audio.getAttribute('src');
  };
  await row('a').click();
  const first = await check('a', 120);
  await row('b').click();
  expect(await check('b', 121)).not.toBe(first);
  await page.getByRole('button', { name: 'Previous track', exact: true }).click();
  await check('a', 120);
  await audio.evaluate((el: HTMLAudioElement) => { el.currentTime = el.duration - 0.25; });
  await check('b', 121);
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('soundwave_play_history')!))).toEqual(['local:123-a', 'local:123-b']);
});

for (const language of ['en', 'ro']) {
  test(`localized missing artist preserves supplied names in ${language}`, async ({ page }) => {
    await page.addInitScript(lng => {
      if (!localStorage.getItem('soundwave_language')) localStorage.setItem('soundwave_language', lng);
    }, language);
    await page.route('**/api/**', route => route.fulfill({
      json: route.request().url().endsWith('/account/') ? { id: 8, username: 'listener' } : { extra_settings: {} },
    }));
    await page.goto('/local-files');
    const choose = page.getByRole('button', { name: language === 'ro' ? 'Selectează fișiere' : 'Select Files' });
    await expect(choose).toBeVisible();
    await page.evaluate(() => {
      Object.assign(window, { jsmediatags: {
        read(file: File, handler: { onSuccess: (value: unknown) => void }) {
          handler.onSuccess({ tags: file.name.startsWith('named') ? { artist: 'Unknown Artist' } : {} });
        },
      } });
    });
    const chooser = page.waitForEvent('filechooser');
    await choose.click();
    await (await chooser).setFiles(['named.wav', 'untagged.wav'].map(name => ({
      name, mimeType: 'audio/wav', buffer: silentWav(2),
    })));
    const row = (title: string) => page.getByTestId('track-row').filter({ hasText: title });
    await expect(row('named')).toContainText('Unknown Artist');
    await expect(row('untagged')).toContainText(language === 'ro' ? 'Artist necunoscut' : 'Unknown Artist');
    await page.evaluate(lng => localStorage.setItem('soundwave_language', lng), language === 'ro' ? 'en' : 'ro');
    await page.reload();
    await expect(row('named')).toContainText('Unknown Artist');
    await expect(row('untagged')).toContainText(language === 'en' ? 'Artist necunoscut' : 'Unknown Artist');
  });
}
