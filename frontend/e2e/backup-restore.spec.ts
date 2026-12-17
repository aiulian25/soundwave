import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { test, expect, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const MIB = 1024 * 1024;
const backupFile = (buffer: Buffer) => ({ name: 'soundwave_backup.json', mimeType: 'application/json', buffer });
const backupInput = (page: Page) => page.locator('input[accept*=".json"]');
const v1 = {
  app: 'soundwave', schema_version: 1, exported_at: '2026-01-01T00:00:00Z',
  audio: [{ title: 'Muzică 🌊', youtube_id: 'A' }], playlists: [], smart_playlists: [], channels: [], user_config: {},
};

async function openSettings(page: Page, language = 'en') {
  await page.addInitScript((lng) => localStorage.setItem('soundwave_language', lng), language);
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/user/account/') return route.fulfill({ json: { id: 1, username: 'stub', email: 'stub@example.test' } });
    if (path === '/api/user/config/') return route.fulfill({ json: { extra_settings: {} } });
    if (path === '/api/user/api-keys/' || path === '/api/user/passkeys/') return route.fulfill({ json: [] });
    return route.fulfill({ json: { data: [] } });
  });
  await page.goto('/settings');
  await expect(backupInput(page)).toBeAttached();
}

test('the downloaded v1 and multipart files preserve the exact UTF-8 bytes from the server', async ({ page }) => {
  await openSettings(page);
  // Keep all keys in lexical order for the manifest checksum. Together the two
  // playlist descriptions take 6 MiB, above the legacy export limit.
  const description = 'ă'.repeat(1.5 * MIB);
  const manifest = {
    app: 'soundwave', exported_at: v1.exported_at,
    omissions: ['media', 'local_files', 'user_lyrics', 'listening_history', 'system_smart_playlists'],
    parts: [
      { id: 'audio:1', records: v1.audio },
      { id: 'playlists:1', records: [{ description, items: [{ position: 0, youtube_id: 'A' }], playlist_id: 'P1', title: 'First' }] },
      { id: 'playlists:2', records: [{ description, items: [], playlist_id: 'P2', title: 'Second' }] },
      { id: 'user_config:1', records: [{}] },
    ],
    schema_version: 2,
  };
  const v2 = { ...manifest, checksum: createHash('sha256').update(JSON.stringify(manifest)).digest('hex') };
  for (const definition of [v1, v2]) {
    const bytes = Buffer.from(JSON.stringify(definition));
    await page.route('**/appsettings/backup/', (route) => route.fulfill({ contentType: 'application/json', body: bytes }), { times: 1 });
    const download = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Create backup' }).click();
    const file = await download;
    expect(file.suggestedFilename()).toBe('soundwave_backup.json');
    expect((await readFile(await file.path())).equals(bytes)).toBe(true);
  }
});

test('a large legacy file reaches preview and confirmation byte for byte, with warnings visible first', async ({ page }) => {
  await openSettings(page);
  const bytes = Buffer.from(JSON.stringify({ ...v1, user_config: { extra_settings: { note: 'ă'.repeat(3 * MIB) } } }, null, 2));
  const uploads: { preview: boolean; recovery: boolean; exact: boolean; contentType: string }[] = [];
  await page.route('**/appsettings/restore/**', (route) => {
    const params = new URL(route.request().url()).searchParams;
    const preview = params.get('dry_run') === '1';
    uploads.push({
      preview, recovery: params.get('recover_legacy') === '1',
      exact: route.request().postDataBuffer()?.equals(bytes) ?? false,
      contentType: route.request().headers()['content-type']?.split(';')[0],
    });
    return route.fulfill({ json: {
      dry_run: preview, summary: { legacy_recovery: true, warnings: ['Existing rules will be kept.'] },
    } });
  });
  await backupInput(page).setInputFiles({ ...backupFile(bytes), mimeType: '' });
  const dialog = page.getByRole('dialog', { name: 'Restore preview' });
  await expect(dialog.getByText('Existing rules will be kept.')).toBeVisible();
  const expected = { recovery: true, exact: true, contentType: 'application/json' };
  expect(uploads).toEqual([{ preview: true, ...expected }]);
  await dialog.getByRole('button', { name: 'Apply restore' }).click();
  await expect(page.getByText('Restore started')).toBeVisible();
  expect(uploads).toHaveLength(2);
  expect(uploads[1]).toEqual({ preview: false, ...expected });
});

for (const [language, confirm, message] of [
  ['en', 'Apply restore', 'Library restored. Pending downloads will retry automatically.'],
  ['ro', 'Aplică restaurarea', 'Biblioteca a fost restaurată. Descărcările în așteptare vor fi reluate automat.'],
]) {
  test(`a committed restore with delayed downloads shows a recovery message in ${language}`, async ({ page }) => {
    await openSettings(page, language);
    await page.route('**/appsettings/restore/**', (route) => {
      const preview = new URL(route.request().url()).searchParams.get('dry_run') === '1';
      const summary = preview
        ? { downloads_to_enqueue: 1 }
        : { downloads_enqueued: 1, downloads_dispatched: 0, downloads_deferred: 1 };
      return route.fulfill({ json: { dry_run: preview, summary } });
    });
    await backupInput(page).setInputFiles(backupFile(Buffer.from(JSON.stringify(v1))));
    await page.getByRole('button', { name: confirm }).click();
    await expect(page.getByText(message)).toBeVisible();
  });
}

test('export, preview and apply refusals are visible at the point of failure', async ({ page }) => {
  await openSettings(page);
  await page.route('**/appsettings/backup/', (route) => route.fulfill({ status: 400, json: { error: 'Too many memberships.' } }));
  await page.getByRole('button', { name: 'Create backup' }).click();
  await expect(page.getByText('Too many memberships.')).toBeVisible();
  await page.route('**/appsettings/restore/**', (route) => {
    const preview = new URL(route.request().url()).searchParams.get('dry_run') === '1';
    return preview
      ? route.fulfill({ json: { dry_run: true, summary: { audio_total: 1 } } })
      : route.fulfill({ status: 400, json: { error: 'Cannot restore this playlist.' } });
  });
  await page.route('**/appsettings/restore/**', (route) => route.fulfill({ status: 400, json: { error: 'Invalid part.' } }), { times: 1 });
  const file = backupFile(Buffer.from(JSON.stringify(v1)));
  await backupInput(page).setInputFiles(file);
  await expect(page.getByText('Invalid part.')).toBeVisible();
  await backupInput(page).setInputFiles(file);
  await page.getByRole('button', { name: 'Apply restore' }).click();
  await expect(page.getByRole('dialog').getByText('Cannot restore this playlist.')).toBeVisible();
});

test('invalid successful responses cannot trigger a download', async ({ page }) => {
  await openSettings(page);
  const downloads: string[] = [];
  page.on('download', (item) => downloads.push(item.suggestedFilename()));
  await page.route('**/appsettings/backup/', (route) => route.fulfill({ json: { app: 'soundwave', schema_version: 2 } }));
  await page.getByRole('button', { name: 'Create backup' }).click();
  await expect(page.getByText("Couldn't create the backup")).toBeVisible();
  expect(downloads).toEqual([]);
});

test('an oversized file is refused locally with the limit in Romanian', async ({ page }) => {
  await openSettings(page, 'ro');
  let requests = 0;
  await page.route('**/appsettings/restore/**', (route) => { requests++; return route.abort(); });
  await backupInput(page).evaluate((input: HTMLInputElement, size) => {
    const files = new DataTransfer();
    files.items.add(new File([new Uint8Array(size)], 'large.json'));
    input.files = files.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }, 20 * MIB + 1);
  await expect(page.getByRole('alert').filter({ hasText: '20 MiB' })).toBeVisible();
  expect(requests).toBe(0);
});
