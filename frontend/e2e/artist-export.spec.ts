import { test, expect, Page } from '@playwright/test';

// The API is stubbed, so this exercises the export flow alone and uses no real login.
const STUB_ACCOUNT = { id: 1, username: 'stub', email: 'stub@example.test', password_change_required: false };
const ARTIST = 'Northwind Trio';
const FAILING_ID = 'failingTrack';
const TRACKS = [
  { youtube_id: FAILING_ID, title: 'Second Song', duration: 240, audio_format: 'm4a', file_size: 4_000_000 },
  { youtube_id: 'goodTrackOne', title: 'First Song', duration: 358, audio_format: 'm4a', file_size: 6_000_000 },
  { youtube_id: 'goodTrackTwo', title: 'Third Song', duration: 404, audio_format: 'm4a', file_size: 7_000_000 },
];
const CONVERSION_FAILED = 'Audio conversion failed';
const ATTEMPTS_PER_TRACK = 3;
// Two pauses between three attempts, with room to spare.
const EXPORT_FINISHED_TIMEOUT_MS = 20_000;

async function openArtistPicker(page: Page, exportRequests: string[], failingTrackWorks: () => boolean) {
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const url = new URL(route.request().url());
    const json = (body: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    const exported = url.pathname.match(/^\/api\/audio\/([^/]+)\/export\/$/);

    if (url.pathname === '/api/user/account/') return json(STUB_ACCOUNT);
    if (url.pathname === '/api/user/config/') return json({ extra_settings: {}, playback_sync_enabled: false });
    if (url.pathname === '/api/audio/artists/') return json({ data: [{ name: ARTIST, track_count: TRACKS.length }] });
    if (url.pathname === '/api/audio/artists/tracks/') return json({ data: TRACKS });
    if (exported) {
      exportRequests.push(exported[1]);
      if (exported[1] === FAILING_ID && !failingTrackWorks()) {
        return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: CONVERSION_FAILED }) });
      }
      return route.fulfill({
        status: 200, contentType: 'audio/mpeg', headers: { 'Content-Disposition': `attachment; filename="${exported[1]}.mp3"` }, body: 'ID3',
      });
    }
    return json({ data: [], count: 0, next: null });
  });
  await page.goto('/search');
  // By its own placeholder: until the sign-in check answers, the first text box on the page is the login form's.
  await page.getByPlaceholder(/Search for songs/).fill('north');
  await page.getByTestId('artist-result').getByRole('button', { name: 'Export tracks' }).click();
  await expect(page.getByTestId('artist-export-picker')).toBeVisible();
}

test('an artist export retries a failing track, reports it, and can retry it afterwards', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  const exportRequests: string[] = [];
  let failingTrackWorks = false;
  await openArtistPicker(page, exportRequests, () => failingTrackWorks);

  await expect(page.getByTestId('artist-export-selection')).toContainText('Selected: 3');
  await page.getByTestId('artist-export-next').click();
  await page.getByTestId('bulk-export-start').click();

  // Hidden while it runs, the export stays one click away.
  await page.getByRole('button', { name: 'Hide' }).click();
  await expect(page.getByTestId('bulk-export-summary')).toBeHidden();
  await page.getByTestId('bulk-export-bar').click();

  const summary = page.getByTestId('bulk-export-summary');
  await expect(summary).toHaveText('Export finished: 2 of 3 saved', { timeout: EXPORT_FINISHED_TIMEOUT_MS });
  const result = page.getByRole('dialog');
  await expect(result).toContainText('Second Song');
  await expect(result).toContainText(CONVERSION_FAILED);
  expect(exportRequests.filter((id) => id === FAILING_ID)).toHaveLength(ATTEMPTS_PER_TRACK);
  expect(new Set(exportRequests).size).toBe(TRACKS.length);

  failingTrackWorks = true;
  await result.getByRole('button', { name: 'Retry failed (1)' }).click();

  await expect(summary).toHaveText('Export finished: 1 of 1 saved', { timeout: EXPORT_FINISHED_TIMEOUT_MS });
  await context.close();
});

test('only the ticked tracks are exported', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  const exportRequests: string[] = [];
  await openArtistPicker(page, exportRequests, () => true);

  await page.getByRole('button', { name: 'Second Song' }).click();
  await page.getByRole('button', { name: 'Third Song' }).click();
  await page.getByTestId('artist-export-next').click();
  await page.getByTestId('bulk-export-start').click();

  await expect(page.getByTestId('bulk-export-summary')).toHaveText('Export finished: 1 of 1 saved');
  expect(exportRequests).toEqual(['goodTrackOne']);
  await context.close();
});
