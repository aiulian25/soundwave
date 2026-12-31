import { test as base, expect, type BrowserContext, type ViewportSize } from '@playwright/test';
import { login } from './helpers';

export type OpenSignedInContext = (viewport?: ViewportSize) => Promise<BrowserContext>;

// Reuse the seeded login within one spec, never its live pages or service workers.
export function signedInSuite() {
  let state: Awaited<ReturnType<BrowserContext['storageState']>>;
  return base.extend<{ signedInContext: OpenSignedInContext }>({
    signedInContext: async ({ browser }, provide) => {
      if (!state) {
        const session = await browser.newContext();
        try {
          const page = await session.newPage();
          const [response] = await Promise.all([
            page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/user/login/'),
            login(page),
          ]);
          expect(response.status()).toBe(200);
          await expect(page.getByTestId('add-music')).toBeVisible();
          state = await session.storageState();
        } finally {
          await session.close();
        }
      }
      const owned = new Set<BrowserContext>();
      try {
        await provide(async viewport => {
          const context = await browser.newContext({ storageState: state, viewport });
          owned.add(context);
          context.once('close', () => owned.delete(context));
          return context;
        });
      } finally {
        await Promise.all([...owned].map(context => context.close()));
        expect(owned.size).toBe(0);
      }
    },
  });
}
