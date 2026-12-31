import { randomUUID } from 'node:crypto';
import { expect, test } from '@playwright/test';
import { E2E_PASSWORD, login } from './helpers';

test('the same account stays signed in after first-login and Settings password changes', async ({ page }, testInfo) => {
  // seed_e2e supplies a fresh forced-change account for each attempt, separate from the shared users.
  const username = `e2e_password_change_${testInfo.retry}`;
  const firstPassword = randomUUID();
  const nextPassword = randomUUID();
  const logout = page.getByTestId('topbar-logout');

  const checkAfterReload = async () => {
    await page.reload();
    // This request shares the browser cookies but cannot be satisfied by the service worker.
    const account = await page.request.get('/api/user/account/');
    expect(account.status()).toBe(200);
    expect(await account.json()).toMatchObject({ username, password_change_required: false });
    await expect(logout).toBeVisible();
  };

  await test.step('complete the required first change', async () => {
    await login(page, username);
    await page.getByPlaceholder('Current password', { exact: true }).fill(E2E_PASSWORD);
    await page.getByPlaceholder('New password', { exact: true }).fill(firstPassword);
    await page.getByPlaceholder('Confirm new password', { exact: true }).fill(firstPassword);
    await page.getByRole('button', { name: 'Change password', exact: true }).click();
    await expect(logout).toBeVisible();
    await checkAfterReload();
  });

  await test.step('change the password again from Settings', async () => {
    await page.goto('/settings');
    await page.getByLabel('Current Password', { exact: true }).last().fill(firstPassword);
    await page.getByLabel('New Password', { exact: true }).fill(nextPassword);
    await page.getByLabel('Confirm New Password', { exact: true }).fill(nextPassword);
    await page.getByRole('button', { name: 'Change Password', exact: true }).click();
    await expect(page.getByText('Password changed successfully!', { exact: true })).toBeVisible();
    await checkAfterReload();
  });
});
