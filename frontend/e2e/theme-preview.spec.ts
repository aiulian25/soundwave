import { expect, test } from '@playwright/test';
// Existing product palettes, independent of the preview implementation.
const palettes = [
  ['blue', 'Ocean Blue', '#13ec6a', '#00bcd4', '#0d1b2a', '#1b263b', '#e0f7fa'],
  ['green', 'Forest Green', '#13ec6a', '#13ec6a', '#102217', '#162e21', '#ffffff'],
  ['white', 'Light', '#13ec6a', '#13ec6a', '#f6f8f7', '#ffffff', '#0f172a'],
  ['lightBlue', 'Light Blue', '#06b6d4', '#0ea5e9', '#ecfeff', '#ffffff', '#0c4a6e'],
  ['dark', 'Dark', '#22d3ee', '#fbbf24', '#0f172a', '#1e293b', '#f8fafc'],
];

test.use({ serviceWorkers: 'block' });

test('every preview matches its applied palette and survives account reload', async ({ page }) => {
  let config = { theme: 'dark', extra_settings: {} };
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/user/account/') return route.fulfill({ json: { id: 1, username: 'listener' } });
    if (path === '/api/user/config/') {
      if (request.method() === 'POST') {
        config = { ...config, ...request.postDataJSON() };
        return route.fulfill({ json: { config } });
      }
      return route.fulfill({ json: config });
    }
    if (path.endsWith('/api-keys/') || path.endsWith('/passkeys/')) return route.fulfill({ json: [] });
    return route.fulfill({ json: { data: [] } });
  });
  await page.goto('/settings');
  const rgb = (hex: string) => 'rgb(' + hex.slice(1).match(/../g)!.map(v => parseInt(v, 16)).join(', ') + ')';
  for (const [mode, label, primary, secondary, background, paper, text] of palettes) {
    const name = page.getByText(label, { exact: true }).last();
    const card = name.locator('../..');
    await expect(name).toHaveCSS('color', rgb(text));
    await expect(card.locator(':scope > div').first()).toHaveCSS('background-image',
      `linear-gradient(135deg, ${rgb(background)} 0%, ${rgb(paper)} 100%)`);
    const bars = card.locator(':scope > div').nth(1).locator(':scope > div');
    await expect(bars.first()).toHaveCSS('background-color', rgb(primary));
    await expect(bars.last()).toHaveCSS('background-color', rgb(secondary));
    const saved = page.waitForResponse(r => r.url().endsWith('/user/config/') &&
      r.request().method() === 'POST' && r.request().postDataJSON().theme === mode && r.ok());
    await name.click();
    await saved;
    await expect(page.locator('body')).toHaveCSS('background-color', rgb(background));
    expect(await page.evaluate(() => localStorage.getItem('themeMode'))).toBe(mode);
    await page.reload();
    await expect(card.getByTestId('CheckCircleIcon')).toBeVisible();
    await expect(card).toHaveCSS('border-top-color', rgb(primary));
    await expect(page.locator('body')).toHaveCSS('background-color', rgb(background));
  }
});
