import { signedInSuite, type OpenSignedInContext } from './signedInTest';
import { expect, Page } from '@playwright/test';

// An expired YouTube sign-in should be visible before a queue of downloads fails one by one.
// The state comes from the server; these tests set it to see what the app does with each answer.
// Sign-in is rate limited, so the file signs in once and every test reuses that session.
const test = signedInSuite();

async function openWithCookieState(signedInContext: OpenSignedInContext, path: string, answer: { state: string | null }): Promise<Page> {
  const context = await signedInContext();
  const page = await context.newPage();
  await page.addLocatorHandler(page.getByRole('dialog', { name: 'Continue Listening?' }), async (dialog) => {
    await dialog.getByRole('button', { name: 'Not Now' }).click();
  });
  await page.route('**/api/download/cookie-health/', (route) =>
    answer.state === null
      ? route.fallback()
      : route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ state: answer.state }) }));
  await page.goto(path);
  return page;
}

const notice = (page: Page) => page.getByTestId('cookie-health');
const openActivity = (page: Page) => page.getByRole('button', { name: 'Download activity' }).click();

test('the activity panel says once that new cookies are needed, and stops after a download succeeds', async ({ signedInContext }) => {
  const answer = { state: 'needs_new_cookies' };
  const page = await openWithCookieState(signedInContext, '/', answer);

  await openActivity(page);
  await expect(notice(page)).toHaveCount(1);
  await expect(notice(page)).toContainText('YouTube sign-in: needs new cookies');
  await expect(notice(page)).toContainText('Replace cookies.txt on the server with a fresh export');

  answer.state = 'working';
  await page.getByRole('button', { name: 'Refresh' }).click();

  await expect(notice(page)).toHaveCount(0);
});

test('the activity panel stays quiet while sign-in works or is not known', async ({ signedInContext }) => {
  for (const state of ['working', 'unknown']) {
    const page = await openWithCookieState(signedInContext, '/', { state });
    await openActivity(page);

    await expect(page.getByText('No download activity').or(page.getByText('Completed')).first()).toBeVisible();
    await expect(notice(page)).toHaveCount(0);
    await page.context().close();
  }
});

test('a cookies file the server cannot use is explained differently', async ({ signedInContext }) => {
  const page = await openWithCookieState(signedInContext, '/', { state: 'file_not_accessible' });

  await openActivity(page);

  await expect(notice(page)).toContainText('cookies.txt cannot be used');
  await expect(notice(page)).toContainText('chmod 600');
});

test('settings always shows the state of the YouTube sign-in', async ({ signedInContext }) => {
  const working = await openWithCookieState(signedInContext, '/settings', { state: 'working' });
  await expect(notice(working)).toContainText('YouTube sign-in: working');
  await expect(notice(working)).toHaveAttribute('data-state', 'working');

  const expired = await openWithCookieState(signedInContext, '/settings', { state: 'needs_new_cookies' });
  await expect(notice(expired)).toContainText('YouTube sign-in: needs new cookies');
});

test('the real server answers for an account that has downloaded nothing yet', async ({ signedInContext }) => {
  const page = await openWithCookieState(signedInContext, '/settings', { state: null });

  await expect(notice(page)).toContainText('YouTube sign-in:');
  await expect(notice(page)).toHaveAttribute('data-state', /^(unknown|working)$/);
});
