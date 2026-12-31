import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';

const offline = vi.hoisted(() => ({ support: 'ready' as string | null, updateAvailable: false, updateApp: vi.fn(), clearCache: vi.fn() }));

vi.mock('../context/PWAContext', () => ({
  usePWA: () => ({
    offlineSupport: offline.support,
    isOnline: true,
    canInstall: false,
    isInstalled: true,
    isUpdateAvailable: offline.updateAvailable,
    cacheSize: { usage: 0, quota: 1 },
    showInstallPrompt: vi.fn(),
    updateApp: offline.updateApp,
    clearCache: offline.clearCache,
  }),
}));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: PWASettingsCard } = await import('./PWASettingsCard');

const CLEAR_CACHE = 'pwaSettings.actions.clearCache';
const FEATURES = 'pwaSettings.features.title';
const ACTIVE = 'pwaSettings.features.status.ready';
const ROWS_THAT_NEED_THE_WORKER = 2;

describe('PWA settings card', () => {
  let root: Root;
  let host: HTMLElement;
  const requestPermission = vi.fn();

  /** The chips of the feature list; the card's connection chip at the top is another matter. */
  const chips = () =>
    [...host.querySelectorAll('.MuiChip-label')]
      .map((chip) => chip.textContent ?? '')
      .filter((label) => label.startsWith('pwaSettings.features.'));
  const showWithSupport = async (support: string | null) => {
    offline.support = support;
    await showWithPermission('default');
  };

  const showWithPermission = async (permission: NotificationPermission) => {
    requestPermission.mockReset();
    vi.stubGlobal('Notification', { permission, requestPermission });
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
    await act(async () => {
      root.render(createElement(PWASettingsCard));
    });
  };

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
  });

  it.each(['default', 'granted'] as const)(
    'neither asks for notification permission nor claims push delivery when the browser says %s',
    async (permission) => {
      await showWithPermission(permission);

      expect(host.querySelector('input[type="checkbox"]')).toBeNull();
      expect(host.textContent).not.toMatch(/notification/i);
      expect(requestPermission).not.toHaveBeenCalled();
    },
  );

  it.each([
    ['the browser lacks what offline use needs', 'unsupported'],
    ['the worker could not be registered', 'unavailable'],
    ['the worker is still being set up', 'installing'],
  ])('never says active when %s', async (_, support) => {
    await showWithSupport(support);

    expect(chips()).not.toContain(ACTIVE);
    expect(chips()).toEqual(Array(ROWS_THAT_NEED_THE_WORKER).fill(`pwaSettings.features.status.${support}`));
  });

  it('claims nothing before the state is known', async () => {
    await showWithSupport(null);

    expect(chips()).toEqual([]);
  });

  it('says active only on the rows that depend on the worker, once it is ready', async () => {
    await showWithSupport('ready');

    expect(chips()).toEqual(Array(ROWS_THAT_NEED_THE_WORKER).fill(ACTIVE));
  });

  it('says so and keeps the update button when the new version could not be loaded', async () => {
    offline.updateAvailable = true;
    offline.updateApp.mockReset().mockRejectedValue(new Error('did not take over'));
    await showWithSupport('ready');
    const update = () => [...host.querySelectorAll('button')].find((button) => button.textContent === 'pwa.updateAction');

    await act(async () => update()!.click());

    expect(host.textContent).toContain('pwa.updateFailed');
    expect(update()).toBeDefined();
    offline.updateAvailable = false;
  });

  it('keeps the cache and feature sections', async () => {
    await showWithPermission('default');

    expect(host.textContent).toContain(CLEAR_CACHE);
    expect(host.textContent).toContain(FEATURES);
  });

  it('confirms deletion of saved music before clearing all caches', async () => {
    offline.clearCache.mockResolvedValue(true);
    await showWithSupport('ready');
    const button = [...host.querySelectorAll('button')].find(button => button.textContent === CLEAR_CACHE)!;
    const dialog = () => document.querySelector('[data-testid="confirm-dialog"]')!;
    await act(async () => button.click());
    expect(dialog().textContent).toContain('pwaSettings.confirmClear');
    await act(async () => dialog().querySelector('button')!.click());
    expect(offline.clearCache).not.toHaveBeenCalled();
    await act(async () => button.click());
    await act(async () => dialog().querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')!.click());
    expect(offline.clearCache).toHaveBeenCalledTimes(1);
  });
});
