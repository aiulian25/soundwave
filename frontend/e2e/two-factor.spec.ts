import { createHmac } from 'node:crypto';
import { test, expect, type Page } from '@playwright/test';
import { E2E_USERNAME, E2E_PASSWORD, E2E_SECOND_USERNAME, login } from './helpers';

const BASE32_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
const CODE_LIFETIME_MS = 30_000;
const BACKUP_CODE = /[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}/g;

// The server accepts the code of the step after its own clock's, for clocks that disagree.
const STEPS_ACCEPTED_AHEAD = 1;
let lastUsedStep = 0;

// Each test uses a different account with its own unused time steps.
test.beforeEach(() => { lastUsedStep = 0; });

const currentStep = () => Math.floor(Date.now() / CODE_LIFETIME_MS);

/**
 * A code the server has not seen yet. Each code works once and makes older ones useless, so
 * this takes the step after the last one used, waiting for the clock when that is too far ahead.
 */
async function unusedAuthenticatorCode(page: Page, secret: string): Promise<string> {
  const step = Math.max(currentStep(), lastUsedStep + 1);
  const firstAcceptedAt = (step - STEPS_ACCEPTED_AHEAD) * CODE_LIFETIME_MS;
  if (Date.now() < firstAcceptedAt) await page.waitForTimeout(firstAcceptedAt - Date.now());
  lastUsedStep = step;
  return authenticatorCode(secret, step);
}

/** What an authenticator app shows for this secret at a time step (RFC 6238). */
function authenticatorCode(secret: string, step: number): string {
  const bits = [...secret].map((letter) => BASE32_ALPHABET.indexOf(letter).toString(2).padStart(5, '0')).join('');
  const key = Buffer.from(bits.match(/.{8}/g)!.map((byte) => parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(step));
  const digest = createHmac('sha1', key).update(counter).digest();
  const start = digest[digest.length - 1] & 0xf;
  return String((digest.readUInt32BE(start) & 0x7fffffff) % 1_000_000).padStart(6, '0');
}

/** The other specs sign in to this account with a password alone, so a failure must not leave it on. */
async function turnOffIfStillOn(page: Page, secret: string, backupCode?: string): Promise<void> {
  const stillOn = await page.evaluate(async () => (await (await fetch('/api/user/2fa/status/')).json()).enabled);
  if (!stillOn) return;
  const unusedCode = backupCode ?? await unusedAuthenticatorCode(page, secret);
  await page.evaluate(async (code) => {
    const csrfToken = document.cookie.match(/csrftoken=([^;]+)/)?.[1] ?? '';
    const response = await fetch('/api/user/2fa/disable/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
      body: JSON.stringify({ code }),
    });
    if (!response.ok) throw new Error('Failed to restore the two-factor test account');
  }, unusedCode);
}

test('two-factor is set up with the password, its backup codes regenerated, and one of them turns it off', async ({ page }) => {
  await login(page);
  await page.goto('/settings');
  const dialog = page.getByRole('dialog');
  const enable = page.getByRole('button', { name: 'Enable Two-Factor Authentication' });

  await enable.click();
  await dialog.getByLabel('Current password').fill('not-the-password');
  await dialog.getByRole('button', { name: 'Continue' }).click();
  await expect(dialog.getByRole('alert')).toHaveText('Current password is incorrect');
  await dialog.getByLabel('Current password').fill(E2E_PASSWORD);
  await dialog.getByRole('button', { name: 'Continue' }).click();

  const secret = await dialog.locator('input[readonly]').inputValue();
  try {
    await dialog.getByPlaceholder('000000').fill(await unusedAuthenticatorCode(page, secret));
    await dialog.getByRole('button', { name: 'Verify and Enable' }).click();
    await expect(enable).toBeHidden();

    await page.getByRole('button', { name: 'Regenerate Codes' }).click();
    await dialog.getByLabel('Verification code').fill(await unusedAuthenticatorCode(page, secret));
    await dialog.getByRole('button', { name: 'Continue' }).click();
    await expect(dialog.getByText('Save these backup codes')).toBeVisible();
    const backupCodes = (await dialog.innerText()).match(BACKUP_CODE)!;
    expect(new Set(backupCodes).size).toBe(10);
    await dialog.getByRole('button', { name: 'Close' }).click();

    await page.getByRole('button', { name: 'Disable Two-Factor Authentication' }).click();
    await dialog.getByPlaceholder('000000').fill(backupCodes[0]);
    await dialog.getByRole('button', { name: 'Disable 2FA' }).click();
    await expect(enable).toBeVisible();
  } finally {
    await turnOffIfStillOn(page, secret);
  }
});

test('sign-in accepts a complete backup code once and still accepts an authenticator code', async ({ page, browser }) => {
  // Keep the Settings session for cleanup even if the fresh sign-in fails.
  await login(page, E2E_SECOND_USERNAME);
  await page.goto('/settings');
  const dialog = page.getByRole('dialog');
  await page.getByRole('button', { name: 'Enable Two-Factor Authentication' }).click();
  await dialog.getByLabel('Current password').fill(E2E_PASSWORD);
  await dialog.getByRole('button', { name: 'Continue' }).click();
  const secret = await dialog.locator('input[readonly]').inputValue();
  await dialog.getByRole('button', { name: 'View Backup Codes' }).click();
  const codes = (await dialog.innerText()).match(BACKUP_CODE)!;
  expect(codes).toHaveLength(10);
  await dialog.getByRole('button', { name: 'Back to Setup' }).click();

  const context = await browser.newContext();
  try {
    await dialog.getByPlaceholder('000000').fill(await unusedAuthenticatorCode(page, secret));
    await dialog.getByRole('button', { name: 'Verify and Enable' }).click();
    await expect(page.getByRole('button', { name: 'Disable Two-Factor Authentication' })).toBeVisible();

    // Delay a real challenge without changing the server's answer.
    const switching = await browser.newContext({ serviceWorkers: 'block' });
    try {
      const screen = await switching.newPage();
      await screen.goto('/');
      const name = screen.getByTestId('login-username');
      const password = screen.getByTestId('login-password');
      const submit = screen.getByTestId('login-submit');
      const proof = screen.getByPlaceholder(/two-factor|backup code/i);
      await name.fill(E2E_SECOND_USERNAME);
      await password.fill(E2E_PASSWORD);
      let release!: () => void;
      const hold = new Promise<void>(resolve => { release = resolve; });
      let received!: () => void;
      const waiting = new Promise<void>(resolve => { received = resolve; });
      await screen.route('**/api/user/login/', async route => {
        const response = await route.fetch();
        expect((await response.json()).requires_2fa).toBe(true);
        received();
        await hold;
        await route.fulfill({ response });
      }, { times: 1 });
      await password.press('Enter');
      await waiting;
      await name.fill(E2E_USERNAME);
      const delivered = screen.waitForResponse('**/api/user/login/');
      release();
      await (await delivered).finished();
      await screen.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
      await expect(proof).toBeHidden();
      await expect(submit).toBeEnabled();

      await name.fill(E2E_SECOND_USERNAME);
      await password.fill(E2E_PASSWORD);
      await submit.click();
      await expect(proof).toBeVisible();
      await proof.fill('123');
      await name.fill(E2E_USERNAME);
      await expect(proof).toBeHidden();
      await password.fill(E2E_PASSWORD);
      const fresh = screen.waitForRequest('**/api/user/login/');
      await password.press('Enter');
      const payload = (await fresh).postDataJSON();
      expect(Object.keys(payload).sort()).toEqual(['password', 'username']);
      expect(payload.username).toBe(E2E_USERNAME);
      await expect(submit).toBeHidden();
      expect((await (await switching.request.get('/api/user/account/')).json()).username).toBe(E2E_USERNAME);
    } finally {
      await switching.close();
    }

    const signIn = await context.newPage();
    let loginRequests = 0;
    signIn.on('request', (request) => {
      if (request.method() === 'POST' && request.url().endsWith('/api/user/login/')) loginRequests++;
    });
    const submit = signIn.getByTestId('login-submit');
    const field = signIn.getByPlaceholder(/two-factor|backup code/i);
    const startSignIn = async () => {
      await signIn.goto('/');
      await signIn.getByTestId('login-username').fill(E2E_SECOND_USERNAME);
      await signIn.getByTestId('login-password').fill(E2E_PASSWORD);
      await submit.click();
      await expect(field).toBeVisible();
    };
    const checkAccount = async () => {
      await expect(submit).toBeHidden();
      const account = await context.request.get('/api/user/account/');
      expect((await account.json()).username).toBe(E2E_SECOND_USERNAME);
      const status = await context.request.get('/api/user/2fa/status/');
      expect(await status.json()).toMatchObject({ enabled: true, backup_codes_count: 9 });
    };

    await startSignIn();
    await field.pressSequentially(codes[0]);
    expect((await field.inputValue()).length).toBe(codes[0].length);
    await expect(field).toHaveAccessibleName('Authenticator or backup code');
    await field.selectText();
    await field.press('ControlOrMeta+c');
    await field.fill(codes[0] + 'X');
    await expect(submit).toBeDisabled();
    await field.fill(codes[0].slice(0, 6));
    await expect(submit).toBeDisabled();
    await field.press('Enter');
    await field.clear();
    await field.press('ControlOrMeta+v');
    await expect(submit).toBeEnabled();
    await submit.click();
    await checkAccount();
    expect(loginRequests).toBe(2); // Password, then the pasted code. Enter on a prefix sent nothing.

    await context.clearCookies();
    await startSignIn();
    await field.fill(codes[0]);
    const rejected = signIn.waitForResponse('**/api/user/login/');
    await submit.click();
    expect((await rejected).status()).toBe(401);
    await expect(field).toBeVisible();
    await field.fill(await unusedAuthenticatorCode(signIn, secret));
    await field.press('Enter');
    await checkAccount();
  } finally {
    await context.close();
    await turnOffIfStillOn(page, secret, codes[1]);
  }
});
