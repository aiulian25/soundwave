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
