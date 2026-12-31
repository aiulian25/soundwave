import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const manager = vi.hoisted(() => ({
  registerServiceWorker: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  getCacheSize: vi.fn().mockResolvedValue(null),
  canInstall: vi.fn().mockReturnValue(false),
  getIsInstalled: vi.fn().mockReturnValue(false),
}));

vi.mock('../utils/pwa', async (original) => ({ ...(await original<typeof import('../utils/pwa')>()), pwaManager: manager }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { PWAProvider, usePWA } = await import('./PWAContext');
const { offlineSupport } = await import('../utils/pwa');

const ACTIVE_WORKER = { active: {} } as ServiceWorkerRegistration;
const WORKER_BEING_INSTALLED = { active: null } as ServiceWorkerRegistration;

/** A browser that can run a worker and keep a cache, unless a test takes one of them away. */
const supportingBrowser = (workerReady: Promise<unknown> = new Promise(() => {})) => {
  vi.stubGlobal('caches', {});
  Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
  Object.defineProperty(navigator, 'serviceWorker', { value: { ready: workerReady }, configurable: true });
};

describe('what offline use can rely on', () => {
  beforeEach(() => supportingBrowser());

  it.each([
    ['there is no service worker support', () => Reflect.deleteProperty(navigator, 'serviceWorker')],
    ['the page is not served securely', () => Object.defineProperty(window, 'isSecureContext', { value: false, configurable: true })],
    ['the cache storage is gone', () => vi.stubGlobal('caches', undefined)],
  ])('is unsupported when %s, even with a worker', (_, takeAway) => {
    takeAway();

    expect(offlineSupport(ACTIVE_WORKER)).toBe('unsupported');
  });

  it('is unavailable when registration was refused', () => {
    expect(offlineSupport(null)).toBe('unavailable');
  });

  it('is installing until a worker is active, and ready after', () => {
    expect(offlineSupport(WORKER_BEING_INSTALLED)).toBe('installing');
    expect(offlineSupport(ACTIVE_WORKER)).toBe('ready');
  });
});

describe('the offline state the app is given', () => {
  let root: Root;
  let reported: string | null = null;

  function Reader() {
    reported = usePWA().offlineSupport;
    return null;
  }
  const mount = () =>
    act(async () => {
      root = createRoot(document.createElement('div'));
      root.render(createElement(PWAProvider, null, createElement(Reader)));
    });

  afterEach(() => act(() => root.unmount()));

  it('reports a refused registration as unavailable', async () => {
    supportingBrowser();
    manager.registerServiceWorker.mockResolvedValue(null);

    await mount();

    expect(reported).toBe('unavailable');
  });

  it('reports a pending installation, then readiness once the worker is active', async () => {
    let workerIsActive = (_: unknown) => {};
    supportingBrowser(new Promise((resolve) => (workerIsActive = resolve)));
    manager.registerServiceWorker.mockResolvedValue(WORKER_BEING_INSTALLED);

    await mount();
    expect(reported).toBe('installing');

    await act(async () => workerIsActive(ACTIVE_WORKER));
    expect(reported).toBe('ready');
  });

  it('leaves installing when the first worker becomes redundant', async () => {
    supportingBrowser();
    const installing = Object.assign(new EventTarget(), { state: 'installing' });
    manager.registerServiceWorker.mockResolvedValue({ installing, active: null });
    await mount();
    expect(reported).toBe('installing');
    installing.state = 'redundant';
    await act(async () => { installing.dispatchEvent(new Event('statechange')); });
    expect(reported).toBe('unavailable');
  });

  it('bounds a silent installation and recognizes later activation', async () => {
    vi.useFakeTimers();
    try {
      let activate!: (worker: ServiceWorkerRegistration) => void;
      supportingBrowser(new Promise(resolve => { activate = resolve; }));
      manager.registerServiceWorker.mockResolvedValue(WORKER_BEING_INSTALLED);
      await mount();
      await act(async () => { await vi.advanceTimersByTimeAsync(31000); });
      expect(reported).toBe('unavailable');
      await act(async () => activate(ACTIVE_WORKER));
      expect(reported).toBe('ready');
    } finally {
      vi.useRealTimers();
    }
  });
});
