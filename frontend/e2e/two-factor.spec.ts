import { createHmac } from 'node:crypto';
import { test, expect, type Page } from '@playwright/test';
import { E2E_PASSWORD, login } from './helpers';

const BASE32_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
const CODE_LIFETIME_MS = 30_000;
const BACKUP_CODE = /[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}/g;

// The server accepts the code of the step after its own clock's, for clocks that disagree.
const STEPS_ACCEPTED_AHEAD = 1;
let lastUsedStep = 0;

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
async function turnOffIfStillOn(page: Page, secret: string): Promise<void> {
  const stillOn = await page.evaluate(async () => (await (await fetch('/api/user/2fa/status/')).json()).enabled);
  if (!stillOn) return;
  const unusedCode = await unusedAuthenticatorCode(page, secret);
  await page.evaluate(async (code) => {
    const csrfToken = document.cookie.match(/csrftoken=([^;]+)/)?.[1] ?? '';
    await fetch('/api/user/2fa/disable/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
      body: JSON.stringify({ code }),
    });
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
