import { test, expect } from '@playwright/test';
import { login } from './helpers';

// Keep the native touch smoke check alongside the deterministic update check.
test('Home (pull-to-refresh host) loads and tolerates touch', async ({ page }) => {
  await login(page);
  await page.goto('/');
  await expect(page.getByTestId('home-root')).toBeVisible({ timeout: 20_000 });

  const client = await page.context().newCDPSession(page);
  const x = 400;
  await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y: 240 }] });
  await client.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: 520 }] });
  await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });

  // App still alive and on Home after the touch sequence.
  await expect(page.getByTestId('home-root')).toBeVisible();
});

test.describe('resolved scroll owner', () => {
  test.use({ serviceWorkers: 'block' });
  test('one pull reloads Home and retains pinned audio and images', async ({ page }) => {
    let loads = 0;
    page.on('framenavigated', frame => { if (frame === page.mainFrame()) loads++; });
    await page.route('**/api/**', route => route.fulfill({ json:
      route.request().url().endsWith('/account/') ? { id: 4, username: 'listener' }
        : { extra_settings: {}, recently_added: [], recently_played: [], continue_listening: [], made_for_you: [] },
    }));
    await page.goto('/');
    const root = page.getByTestId('home-root');
    await expect(root).toBeVisible();
    const before = loads;
    await root.evaluate(async node => {
      for (const name of ['soundwave-v99', 'soundwave-audio-v99', 'soundwave-images-v99']) {
        await (await caches.open(name)).put('/fixture', new Response('stored'));
      }
      let parent = node.parentElement;
      while (parent && !['auto', 'scroll'].includes(getComputedStyle(parent).overflowY)) parent = parent.parentElement;
      for (const [name, clientY] of [['touchstart', 0], ['touchmove', 200], ['touchend', 200]] as const) {
        (parent ?? window).dispatchEvent(Object.assign(new Event(name, { cancelable: true }), { touches: [{ clientY }] }));
      }
    });
    await expect.poll(() => loads).toBe(before + 1);
    await expect(root).toBeVisible();
    expect(await page.evaluate(async () => Promise.all(
      ['soundwave-v99', 'soundwave-audio-v99', 'soundwave-images-v99'].map(async cacheName =>
        (await caches.match('/fixture', { cacheName }))?.text() ?? null),
    ))).toEqual([null, 'stored', 'stored']);
    expect(loads).toBe(before + 1);
  });
});
