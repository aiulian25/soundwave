import { expect, test } from '@playwright/test';

test.use({ timezoneId: 'Europe/London', locale: 'en-GB', serviceWorkers: 'block' });

// Explicit offsets keep the fixtures independent of the test runner's time zone.
const weekends = [
  { monday: '2026-03-30T00:00+01:00', sunday: '2026-03-29T00:00Z', previous: '2026-03-22T00:00Z', tuesday: '2026-03-31' },
  { monday: '2026-10-26T00:00Z', sunday: '2026-10-25T00:00+01:00', previous: '2026-10-18T00:00+01:00', tuesday: '2026-10-27' },
  { monday: '2026-06-15T00:00+01:00', sunday: '2026-06-14T00:00+01:00', previous: '2026-06-07T00:00+01:00', tuesday: '2026-06-16' },
];

for (const { monday, sunday, previous, tuesday } of weekends) {
  // On Monday, Yesterday takes priority over This Week. Tuesday exposes the week boundary.
  for (const day of [monday.slice(0, 10), tuesday]) {
    test(`history groups plays around London midnight on ${day}`, async ({ page }) => {
      await page.clock.setFixedTime(new Date(`${day}T12:00:00Z`));
      const results = [monday, sunday, previous].flatMap((start, i) => {
        const title = ['Monday', 'Sunday', 'Previous Sunday'][i];
        return [0, 1].map((ms) => ({
          id: i * 2 + ms + 1, audio_id: 1, youtube_id: 'track', channel_name: 'Channel', artist: 'Artist',
          title: `${ms ? 'Before' : 'At'} ${title}`, listened_at: new Date(Date.parse(start) - ms).toISOString(),
          duration_listened: 30, completed: false, thumbnail_url: '', genre: '',
        }));
      });
      await page.route('**/api/**', (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/api/user/account/') return route.fulfill({ json: { id: 1, username: 'listener' } });
        if (path === '/api/user/config/') return route.fulfill({ json: { extra_settings: {} } });
        if (path === '/api/stats/history/') return route.fulfill({ json: { results, total_pages: 1 } });
        return route.fulfill({ json: {} });
      });
      await page.goto('/history');

      const timeline = page.locator('[data-history-page]');
      const expectGroup = async (label: string, titles: string[]) => {
        const rows = timeline.getByText(label, { exact: true }).locator('../..').getByRole('listitem');
        await expect(rows).toHaveCount(titles.length);
        await expect(rows).toContainText(titles);
      };
      await expectGroup(day === tuesday ? 'Yesterday' : 'Today', ['At Monday']);
      await expectGroup(day === tuesday ? 'This Week' : 'Yesterday', ['Before Monday', 'At Sunday']);
      await expectGroup('Last Week', ['Before Sunday', 'At Previous Sunday']);
      await expectGroup('This Month', ['Before Previous Sunday']);
    });
  }
}
