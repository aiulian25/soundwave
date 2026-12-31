import { test, expect } from '@playwright/test';

test('the installed app serves every declared PNG at its advertised size', async ({ request }) => {
  const response = await request.get('/manifest.json');
  expect(response.ok()).toBe(true);
  const manifest = await response.json();
  const shortcuts = manifest.shortcuts.flatMap((item: { icons: unknown[] }) => item.icons);
  for (const { src, sizes } of [...manifest.icons, ...shortcuts, ...(manifest.screenshots ?? [])]) {
    const asset = await request.get(src);
    expect(asset.status(), src).toBe(200);
    expect(asset.headers()['content-type'], src).toBe('image/png');
    const bytes = await asset.body();
    expect(bytes.subarray(0, 8).toString('hex'), src).toBe('89504e470d0a1a0a');
    expect(`${bytes.readUInt32BE(16)}x${bytes.readUInt32BE(20)}`, src).toBe(sizes);
  }
});

test('the shell caches the served favicon and the legacy URL serves identical icon bytes', async ({ request }) => {
  const worker = await (await request.get('/service-worker.js')).text();
  expect(worker).toContain("'/img/favicon.ico'");
  const icon = await request.get('/img/favicon.ico');
  const bytes = await icon.body();
  for (const response of [icon, await request.get('/favicon.ico')]) {
    expect(response.status()).toBe(200);
    expect(response.headers()['content-type']).toMatch(/^image\/(x-icon|vnd.microsoft.icon)/);
    expect((await response.body()).equals(bytes)).toBe(true);
  }
  expect(bytes.subarray(0, 6).toString('hex')).toBe('000001000300');
  expect([6, 22, 38].map(offset => bytes[offset])).toEqual([16, 32, 48]);
});
