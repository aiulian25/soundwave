import { expect, test } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

for (const [available, percent] of [[0, 0], [2, 8], [null, 0]] as const) {
  test(`channel with 25 older downloads and ${available ?? 'unverified'} in the sync window`, async ({ page }) => {
    const channel = {
      id: 1, channel_id: 'UC_window', channel_name: 'Window tracks', subscriber_count: 5,
      sync_status: 'success', status_display: 'Success', video_count: 100, sync_depth: 25,
      downloaded_count: 25 + (available ?? 0), progress_percent: percent,
      window_available: available, window_total: available === null ? null : 25,
    };
    await page.addInitScript(() => Object.defineProperty(navigator, 'onLine', { value: true }));
    await page.route(url => url.pathname.startsWith('/api/'), route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === '/api/user/account/') return route.fulfill({ json: { id: 1, username: 'stub' } });
      if (pathname === '/api/user/config/') return route.fulfill({ json: { extra_settings: {} } });
      return route.fulfill({ json: { data: pathname === '/api/channel/' ? [channel] : [], next: null } });
    });
    await page.goto('/channels');
    await expect(page.getByText(String(channel.downloaded_count), { exact: true })).toBeVisible();
    const bar = page.getByRole('progressbar');
    if (available === null) {
      await expect(page.getByText('Waiting for sync')).toBeVisible();
      await expect(bar).toHaveCount(0);
    } else {
      await expect(page.getByText('Last sync')).toBeVisible();
      await expect(page.getByText(`${available}/25`)).toBeVisible();
      await expect(page.getByText(`${percent}%`, { exact: true })).toBeVisible();
      await expect(bar).toHaveAttribute('aria-valuenow', String(percent));
    }
  });
}
