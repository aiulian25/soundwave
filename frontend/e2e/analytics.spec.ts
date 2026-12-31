import { expect, test } from '@playwright/test';

test.use({ serviceWorkers: 'block', viewport: { width: 320, height: 720 } });

for (const [language, day, label, expected] of [
  ['en', 'Wednesday', 'Favorite Day', 'Wednesday'],
  ['ro', 'Sunday', 'Ziua preferată', 'Duminică'],
  ['ro', '', 'Ziua preferată', 'N/A'],
  ['ro', 'UnrecognizedWeekday', 'Ziua preferată', 'UnrecognizedWeekday'],
]) {
  test(`favorite day fits the mobile analytics card in ${language} for ${day || 'empty history'}`, async ({ page }) => {
    await page.addInitScript(lang => localStorage.setItem('soundwave_language', lang), language);
    await page.route('**/api/**', route => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/user/account/') return route.fulfill({ json: { id: 1, username: 'listener' } });
      if (path === '/api/user/config/') return route.fulfill({ json: { extra_settings: {} } });
      if (path === '/api/stats/insights/') {
        return route.fulfill({ json: {
          favorite_day: day, favorite_hour: null, total_listening_time: 0, total_tracks_played: 0,
          total_unique_tracks: 0, total_unique_artists: 0, avg_daily_listening: 0, current_streak: 0, longest_streak: 0,
          top_artists: [], top_channels: [], top_tracks: [], listening_by_hour: [], daily_listening: [],
          genre_distribution: [], recent_history: [],
        } });
      }
      return route.fulfill({ json: {} });
    });
    await page.goto('/analytics');
    const card = page.locator('.MuiCard-root').filter({ has: page.getByText(label, { exact: true }) });
    const value = card.getByRole('heading');
    await expect(value).toHaveText(expected);
    await page.evaluate(() => document.fonts.ready);
    expect(await card.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1);
    const lines = await value.evaluate(element => {
      const range = document.createRange();
      range.selectNodeContents(element);
      return range.getClientRects().length;
    });
    if (day === 'UnrecognizedWeekday') expect(lines).toBeGreaterThan(1);
    else expect(lines).toBe(1);
  });
}

for (const initial of [true, false]) {
  test(`mobile analytics recovers the selected period after failure (initial=${initial})`, async ({ page }) => {
    let failing = initial;
    const requests: string[] = [];
    let release!: () => void;
    const held = new Promise<void>(resolve => { release = resolve; });
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/api/user/account/') return route.fulfill({ json: { id: 1, username: 'listener' } });
      if (url.pathname === '/api/user/config/') return route.fulfill({ json: { extra_settings: {} } });
      if (url.pathname !== '/api/stats/insights/') return route.fulfill({ json: {} });
      const days = url.searchParams.get('days')!;
      requests.push(days);
      if (failing) return route.fulfill({ status: 503, json: {} });
      if (days === '90') await held;
      return route.fulfill({ json: {
        favorite_day: 'Wednesday', favorite_hour: null, total_listening_time: 0, total_tracks_played: Number(days) + 100,
        total_unique_tracks: 0, total_unique_artists: 0, avg_daily_listening: 0, current_streak: 0, longest_streak: 0,
        top_artists: [], top_channels: [], top_tracks: [], listening_by_hour: [], daily_listening: [],
        genre_distribution: [], recent_history: [],
      } });
    });
    await page.goto('/analytics');
    const choose = async (label: string) => {
      await page.getByRole('combobox').click({ timeout: 5000 });
      await page.getByRole('option', { name: label }).click();
    };
    const total = page.locator('.MuiCard-root').filter({ has: page.getByText('Tracks Played', { exact: true }) }).getByRole('heading');
    if (!initial) {
      await expect(total).toHaveText('130');
      failing = true;
      await choose('Last 7 days');
    }
    await expect(page.getByRole('alert')).toContainText('Unable to load analytics data', { timeout: 5000 });
    await expect(total).toHaveCount(0);
    failing = false;
    await page.getByRole('button', { name: 'Retry' }).click();
    const days = initial ? '30' : '7';
    await expect(total).toHaveText(String(Number(days) + 100));
    expect(requests.slice(-2)).toEqual([days, days]);
    try {
      await choose('Last 3 months');
      await expect.poll(() => requests.at(-1)).toBe('90');
      await choose('Last year');
      await expect(total).toHaveText('465');
      const late = page.waitForResponse(response => response.url().includes('days=90'));
      release();
      await (await late).finished();
      await expect(page.getByRole('combobox')).toContainText('Last year');
      await expect(total).toHaveText('465');
    } finally {
      release();
    }
  });
}
