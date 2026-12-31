import { test, expect, type Page } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

const saved = {
  id: 1, username: 'listener', first_name: 'Sam', last_name: 'West',
  email: 'active@example.test', pending_email: 'previous@example.test',
};
const edit = {
  username: 'renamed', first_name: 'Alex', last_name: 'East', email: 'next@example.test',
  current_password: 'fixture-only', language: 'en',
};
const failure = "We couldn't send the confirmation email. None of your changes were saved.";

async function openProfile(page: Page) {
  await page.addInitScript(() => localStorage.setItem('soundwave_language', 'en'));
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/user/account/') return route.fulfill({ json: saved });
    if (path === '/api/user/config/') return route.fulfill({ json: { extra_settings: {} } });
    if (path === '/api/user/api-keys/' || path === '/api/user/passkeys/') return route.fulfill({ json: [] });
    return route.fulfill({ json: { data: [] } });
  });
  await page.goto('/settings');
  const username = page.getByLabel('Username (Login ID)');
  const first = page.getByLabel('First Name');
  const last = page.getByLabel('Last Name');
  const email = page.getByLabel('Email Address');
  const password = page.getByLabel('Current Password', { exact: true }).first();
  await expect(username).toHaveValue(saved.username);

  async function submit() {
    await username.fill(edit.username);
    await first.fill(edit.first_name);
    await last.fill(edit.last_name);
    await email.fill(edit.email);
    await password.fill(edit.current_password);
    await page.getByRole('button', { name: 'Update Profile', exact: true }).click();
  }
  return { username, first, last, email, password, submit };
}

test('profile verification sends every password character, even when all are spaces', async ({ page }) => {
  const form = await openProfile(page);
  const password = ' '.repeat(8);
  await form.username.fill(edit.username);
  await form.password.fill(password);
  const request = page.waitForRequest('**/api/user/profile/');
  await page.getByRole('button', { name: 'Update Profile', exact: true }).click();
  expect((await request).postDataJSON()).toEqual({ username: edit.username, current_password: password });
});

test('failed delivery restores the saved profile and a retry replaces only the pending address', async ({ page }) => {
  const form = await openProfile(page);
  const attempts: unknown[] = [];
  // A name changed elsewhere since the form loaded. The response is authoritative.
  const current = { ...saved, first_name: 'Samantha' };
  const updated = { ...saved, username: edit.username, first_name: edit.first_name, last_name: edit.last_name, pending_email: edit.email };
  await page.route('**/api/user/profile/', (route) => {
    const request = route.request();
    attempts.push({ method: request.method(), body: request.postDataJSON() });
    if (attempts.length === 1) {
      return route.fulfill({ status: 502, json: { code: 'email_send_failed', error: 'Delivery failed', user: current } });
    }
    return route.fulfill({ json: { code: 'email_confirmation_sent', pending_email: edit.email, user: updated } });
  });

  await form.submit();
  await expect(page.getByText(failure)).toBeVisible();
  await expect(form.username).toHaveValue(current.username);
  await expect(form.first).toHaveValue(current.first_name);
  await expect(form.last).toHaveValue(current.last_name);
  await expect(form.email).toHaveValue(current.email);
  await expect(form.password).toHaveValue('');
  await expect(page.getByText(current.pending_email)).toBeVisible();
  await expect(page.getByText(edit.email)).toHaveCount(0);
  await expect(page.getByText('Profile updated successfully!')).toHaveCount(0);
  const expected = { method: 'PATCH', body: edit };
  expect(attempts).toEqual([expected]);

  await form.submit();
  await expect(page.getByText(edit.email)).toBeVisible();
  await expect(page.getByText(current.pending_email)).toHaveCount(0);
  await expect(page.getByText(failure)).toHaveCount(0);
  await expect(form.username).toHaveValue(edit.username);
  await expect(form.first).toHaveValue(edit.first_name);
  await expect(form.last).toHaveValue(edit.last_name);
  await expect(form.email).toHaveValue(saved.email);
  await expect(form.password).toHaveValue('');
  expect(attempts).toEqual([expected, expected]);
});

test('a generic gateway error does not claim the profile was rolled back', async ({ page }) => {
  const form = await openProfile(page);
  await page.route('**/api/user/profile/', (route) => route.fulfill({ status: 502, json: { error: 'Gateway timeout' } }));
  await form.submit();
  await expect(page.getByText('Gateway timeout')).toBeVisible();
  await expect(page.getByText(failure)).toHaveCount(0);
});

test('a confirmation during delivery shows the newly confirmed address', async ({ page }) => {
  const form = await openProfile(page);
  const confirmed = { ...saved, email: saved.pending_email, pending_email: null };
  await page.route('**/api/user/profile/', (route) => route.fulfill({
    status: 409, json: { code: 'profile_conflict', user: confirmed },
  }));
  await form.submit();
  await expect(page.getByText('The profile changed. Review the saved details and try again.')).toBeVisible();
  await expect(form.username).toHaveValue(saved.username);
  await expect(form.email).toHaveValue(confirmed.email);
  await expect(form.password).toHaveValue('');
  await expect(page.getByText(/Awaiting confirmation/)).toHaveCount(0);
});
