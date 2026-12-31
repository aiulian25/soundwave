import { test, expect, Page, type Route } from '@playwright/test';

// The API is stubbed, so this exercises the browser side alone and spends none of the
// suite's login rate limit. Workers are blocked so every request reaches page.route.
const STUB_ACCOUNT = { id: 1, username: 'stub', email: 'stub@example.test', password_change_required: false };
const STUB_SESSION = {
  youtube_id: 'stubA',
  position: 30,
  duration: 100,
  queue_youtube_ids: ['stubB', 'stubA'],
  queue_index: 1,
  device_name: 'Elsewhere',
  seconds_since_update: 60,
  audio_details: { id: 1, youtube_id: 'stubA', title: 'Stub Track', channel_name: 'C', artist: 'C', duration: 100 },
};

async function stubApi(page: Page, playbackSyncEnabled: boolean) {
  const syncRequests: string[] = [];
  await page.route((url) => url.pathname.startsWith('/api/'), (route) => {
    const url = new URL(route.request().url());
    const json = (body: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

    if (url.pathname.startsWith('/api/playback-sync/')) {
      syncRequests.push(`${route.request().method()} ${url.pathname}`);
      return json({ has_session: true, session: STUB_SESSION });
    }
    if (url.pathname === '/api/user/account/') return json(STUB_ACCOUNT);
    if (url.pathname === '/api/user/config/') {
      return json({ extra_settings: {}, playback_sync_enabled: playbackSyncEnabled });
    }
    return json({ data: [], next: null });
  });
  return syncRequests;
}

for (const [label, enabled] of [['disabled', false], ['enabled', true]] as const) {
  test(`loading the app with sync ${label}`, async ({ browser }) => {
    const context = await browser.newContext({ serviceWorkers: 'block' });
    const page = await context.newPage();
    const syncRequests = await stubApi(page, enabled);

    await page.goto('/');
    await page.waitForLoadState('networkidle');
    await page.reload();
    await page.waitForLoadState('networkidle');

    const dialogTitle = page.getByText('Continue Listening?');
    if (enabled) {
      await expect(dialogTitle).toBeVisible();
      expect(syncRequests.length).toBeGreaterThan(0);
    } else {
      await expect(dialogTitle).toHaveCount(0);
      expect(syncRequests).toEqual([]);
    }
    await context.close();
  });
}

for (const [held, enabled] of [['session', false], ['session', true], ['track', true], ['queue', true]] as const) {
  const label = enabled ? 'enabled' : 'disabled';
  test(`a late resume ${held} response cannot replace the next account's state with sync ${label}`, async ({ browser }) => {
    const context = await browser.newContext({ serviceWorkers: 'block' });
    const page = await context.newPage();
    const second = { ...STUB_ACCOUNT, id: 2, username: 'second' };
    const ownSession = {
      ...STUB_SESSION, device_name: 'Second device',
      audio_details: { ...STUB_SESSION.audio_details, title: 'Second track' },
    };
    const delayed: Route[] = [];
    const oldTrack = { ...STUB_SESSION.audio_details, file_path: 'sample.wav', media_url: '/media/sample.wav' };
    const oldQueue = { data: [oldTrack], index: 0, missing: 2 };
    const sync: string[] = [];
    let switched = false;
    try {
      await stubApi(page, true);
      await page.route('**/api/user/logout/', route => route.fulfill({ json: { message: 'Logged out successfully' } }));
      await page.route('**/api/audio/stubA/', route => {
        if (held === 'track') delayed.push(route);
        else return route.fulfill({ json: oldTrack });
      });
      await page.route('**/api/playback-sync/**', route => {
        const method = route.request().method();
        const queue = route.request().url().endsWith('/queue/');
        if (!switched && method === 'GET') {
          // Both the initial lookup and any live-device checks can be in flight.
          if (held === 'session' || queue) {
            delayed.push(route);
            return;
          }
          return route.fulfill({ json: { has_session: true, session: STUB_SESSION } });
        }
        sync.push(queue ? 'queue' : method);
        return route.fulfill({ json: queue ? oldQueue : { has_session: true, session: ownSession } });
      });
      await page.goto('/');
      if (held !== 'session') await page.getByRole('button', { name: /^Resume at / }).click();
      await expect.poll(() => delayed.length).toBeGreaterThan(0);
      const started = await page.evaluate(() => performance.timeOrigin);
      await page.evaluate(() => window.dispatchEvent(new CustomEvent('auth-required')));
      await page.getByTestId('login-username').fill(second.username);
      await page.getByTestId('login-password').fill('sample');

      switched = true;
      await page.route('**/api/user/login/', route => route.fulfill({ json: { user: second } }));
      await page.route('**/api/user/account/', route => route.fulfill({ json: second }));
      let settings!: Route;
      await page.route('**/api/user/config/', route => { settings = route; }, { times: 1 });
      await page.getByTestId('login-submit').click();
      await expect.poll(() => Boolean(settings)).toBe(true);
      await expect(page.getByTestId('topbar-logout')).toBeVisible();
      // Let any visibility-triggered poll reach the stub while B's settings are held.
      await page.evaluate(async () => {
        document.dispatchEvent(new Event('visibilitychange'));
        await fetch('/api/user/account/');
      });
      expect(sync).toEqual([]);
      await settings.fulfill({ json: { extra_settings: {}, playback_sync_enabled: enabled } });
      const dialog = page.getByRole('dialog');
      if (enabled) await expect(dialog).toContainText('Second track');

      const response = held === 'track' ? oldTrack : held === 'queue' ? oldQueue : { has_session: true, session: STUB_SESSION };
      for (const route of delayed) {
        await route.fulfill({ json: response });
        await (await route.request().response())?.finished();
      }
      await page.waitForLoadState('networkidle');
      expect(await page.evaluate(() => performance.timeOrigin)).toBe(started);
      await expect(page.getByText(STUB_SESSION.audio_details.title)).toHaveCount(0);
      await expect(page.getByText(STUB_SESSION.device_name, { exact: false })).toHaveCount(0);
      expect(sync).not.toContain('DELETE');
      expect(sync).not.toContain('queue');
      await expect(page.getByTestId('player-playpause')).toHaveCount(0);
      if (enabled) {
        await expect(dialog).toContainText('Second device');
        await dialog.getByRole('button', { name: 'Not Now' }).click();
        await expect(dialog).toHaveCount(0);
        await expect.poll(() => sync.filter(method => method === 'DELETE')).toHaveLength(1);
      } else {
        await expect(dialog).toHaveCount(0);
        expect(sync).toEqual([]);
      }
    } finally {
      await context.close();
    }
  });
}
