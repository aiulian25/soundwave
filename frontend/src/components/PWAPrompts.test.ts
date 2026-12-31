import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const pwa = vi.hoisted(() => ({ updateApp: vi.fn() }));

vi.mock('../context/PWAContext', () => ({
  usePWA: () => ({
    isOnline: true,
    canInstall: false,
    isInstalled: true,
    isUpdateAvailable: true,
    showInstallPrompt: vi.fn(),
    updateApp: pwa.updateApp,
  }),
}));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: PWAPrompts } = await import('./PWAPrompts');

const UPDATE = 'pwa.updateAction';
const READY_TO_INSTALL = 'pwa.updateDescription';
const COULD_NOT_LOAD = 'pwa.updateFailed';
const CLOSING_ANIMATION_MS = 500;

describe('the update prompt', () => {
  let root: Root;
  const shown = () => document.body.textContent ?? '';
  const updateButton = () => [...document.querySelectorAll('button')].find((button) => button.textContent === UPDATE);
  const pressUpdate = () => act(async () => updateButton()!.click());
  /** The prompt leaves with a short animation and is only then taken out of the page. */
  const promptHasClosed = () =>
    act(async () => {
      await new Promise((resolve) => setTimeout(resolve, CLOSING_ANIMATION_MS));
    });

  beforeEach(async () => {
    pwa.updateApp.mockReset();
    root = createRoot(document.body.appendChild(document.createElement('div')));
    await act(async () => {
      root.render(createElement(PWAPrompts));
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    document.body.innerHTML = '';
  });

  it('asks for the update once and goes away when it worked', async () => {
    pwa.updateApp.mockResolvedValue(undefined);
    expect(shown()).toContain(READY_TO_INSTALL);

    await pressUpdate();
    await promptHasClosed();

    expect(pwa.updateApp).toHaveBeenCalledOnce();
    expect(shown()).not.toContain(READY_TO_INSTALL);
    expect(shown()).not.toContain(COULD_NOT_LOAD);
  });

  it('stays, says the new version could not be loaded, and works on a second press', async () => {
    pwa.updateApp.mockRejectedValueOnce(new Error('did not take over')).mockResolvedValue(undefined);

    await pressUpdate();
    expect(shown()).toContain(COULD_NOT_LOAD);
    expect(updateButton()).toBeDefined();

    await pressUpdate();
    expect(pwa.updateApp).toHaveBeenCalledTimes(2);
    expect(shown()).not.toContain(COULD_NOT_LOAD);
  });
});
