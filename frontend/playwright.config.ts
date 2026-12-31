import { readdirSync } from 'node:fs';
import { defineConfig, devices } from '@playwright/test';

// The app under test (the built PWA served by the prod stack). Override in CI.
const BASE_URL = process.env.E2E_BASE_URL || 'http://localhost:8889';

// Contexts isolate storage, but all files in a worker otherwise share the same
// Chromium process. Bound its lifetime in CI and keep the normal project filter.
// The last project keeps Playwright's default discovery for any other test files.
const chromium = {
  name: 'chromium',
  use: { ...devices['Desktop Chrome'], hasTouch: true, viewport: { width: 1280, height: 900 } },
};
const specs = process.env.CI
  ? readdirSync(new URL('./e2e/', import.meta.url))
      .filter(file => file.endsWith('.spec.ts'))
      .sort()
      .map(file => `**/e2e/${file}`)
  : [];

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: BASE_URL,
    trace: 'on-first-retry',
    video: 'retain-on-failure',
    screenshot: 'only-on-failure',
    // Touch enabled for the pull-to-refresh gesture; autoplay so the audio element can
    // start without a synthetic user-gesture per click.
    hasTouch: true,
    launchOptions: { args: ['--autoplay-policy=no-user-gesture-required'] },
  },
  projects: [
    ...specs.map(testMatch => ({ ...chromium, testMatch })),
    { ...chromium, testIgnore: specs },
  ],
});
