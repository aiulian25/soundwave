import { test, expect } from '@playwright/test';
import { login } from './helpers';

for (const [language, usernameHint] of [['en', 'Username'], ['ro', 'Nume utilizator']]) {
  test(`the ${language} login leaves password saving to the browser`, async ({ page }) => {
    await page.addInitScript((lang) => localStorage.setItem('soundwave_language', lang), language);
    await page.goto('/');
    const username = page.getByTestId('login-username');
    const password = page.getByTestId('login-password');
    await expect(username).toHaveAttribute('placeholder', usernameHint);
    await expect(page.getByRole('checkbox')).toHaveCount(0);
    await expect(username).toHaveAttribute('name', 'username');
    await expect(username).toHaveAttribute('autocomplete', 'username');
    await expect(password).toHaveAttribute('type', 'password');
    await expect(password).toHaveAttribute('name', 'password');
    await expect(password).toHaveAttribute('autocomplete', 'current-password');
  });
}

test('a user can log in with the default seven-day session', async ({ page, context }) => {
  const signIn = page.waitForResponse('**/api/user/login/');
  await login(page);
  const response = await signIn;
  expect(response.status()).toBe(200);
  expect(Object.keys(response.request().postDataJSON()).sort()).toEqual(['password', 'username']);
  const session = (await context.cookies()).find((cookie) => cookie.name === 'sw_session');
  expect(session?.httpOnly).toBe(true);
  const sevenDays = 7 * 24 * 60 * 60;
  expect(Math.abs(session!.expires - Date.now() / 1000 - sevenDays)).toBeLessThan(60);

  // The login form is gone and the app shell is shown.
  await expect(page.getByTestId('login-submit')).toBeHidden();
  // Sidebar version block confirms we're inside the app.
  await expect(page.getByText(/SoundWave/i).first()).toBeVisible();
});
