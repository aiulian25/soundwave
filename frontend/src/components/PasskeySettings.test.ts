import { act, createElement, StrictMode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import PasskeySettings from './PasskeySettings';

const api = vi.hoisted(() => ({
  passkeys: vi.fn(),
  passkeyAvailability: vi.fn(),
  passkeyEnrolOptions: vi.fn(),
  passkeyEnrol: vi.fn(),
  passkeyRemove: vi.fn(),
}));
const register = vi.hoisted(() => vi.fn());
const browserSupported = vi.hoisted(() => vi.fn());
vi.mock('../api/client', () => ({ userAPI: api }));
vi.mock('@simplewebauthn/browser', () => ({ browserSupportsWebAuthn: browserSupported, startRegistration: register }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const existing = { id: 4, name: 'Laptop', rp_id: 'localhost', created_at: '2026-01-01T00:00:00Z', last_used_at: null };
const saved = { ...existing, id: 9, name: 'Phone' };
const failedRead = { response: { status: 503 } };

// Control exactly when a GET finishes, independently of the write that triggered it.
function holdNextList() {
  let finish!: (rows: typeof existing[]) => void;
  let fail!: () => void;
  api.passkeys.mockReturnValueOnce(new Promise((resolve, reject) => {
    finish = (data) => resolve({ data });
    fail = () => reject(failedRead);
  }));
  return { finish, fail };
}

function holdAvailability() {
  let answer!: (usable: boolean) => void;
  api.passkeyAvailability.mockReturnValueOnce(new Promise((resolve) => {
    answer = (usable) => resolve({ data: { usable, offered: false } });
  }));
  return (usable: boolean) => act(async () => answer(usable));
}

describe('passkey settings', () => {
  let host: HTMLElement;
  let root: Root;
  const mount = () => act(async () => root.render(createElement(PasskeySettings, { twoFactorEnabled: true })));
  const byId = (id: string) => document.querySelector<HTMLButtonElement>(`button[data-testid="${id}"]`)!;
  const alerts = () => [...host.querySelectorAll('[role="alert"]')].map((alert) => alert.textContent);
  const rows = () => [...host.querySelectorAll('[data-testid="passkey-row"]')];
  const click = (button: HTMLButtonElement) => act(async () => button.click());
  const inputs = () => [...document.querySelectorAll<HTMLInputElement>('[role="dialog"] input')];
  const finishTransition = () => act(async () => { await vi.runOnlyPendingTimersAsync(); });
  const add = async () => {
    await click(byId('passkey-add'));
    await act(async () => {
      const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
      inputs().forEach((input, index) => {
        setValue.call(input, ['test password', '123456', 'draft name'][index]);
        input.dispatchEvent(new Event('input', { bubbles: true }));
      });
    });
    await click(byId('passkey-add-submit'));
    await finishTransition();
  };
  const removeFirst = async () => {
    await click(rows()[0].querySelector('button')!);
    await click(byId('passkey-remove-confirm'));
    await finishTransition();
  };

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    vi.resetAllMocks();
    browserSupported.mockReturnValue(true);
    api.passkeys.mockResolvedValue({ data: [existing] });
    api.passkeyAvailability.mockResolvedValue({ data: { usable: true } });
    api.passkeyEnrolOptions.mockResolvedValue({ data: {} });
    register.mockResolvedValue({ id: 'test-credential' });
    api.passkeyEnrol.mockResolvedValue({ status: 201, data: saved });
    api.passkeyRemove.mockResolvedValue({ status: 204 });
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
  });

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    vi.useRealTimers();
  });

  it.each([true, false])('waits for factor status before enrollment, enabled=%s', async enabled => {
    await act(async () => root.render(createElement(PasskeySettings, { twoFactorEnabled: null })));
    expect(rows()).toHaveLength(1);
    expect(byId('passkey-add')).toBeNull();
    await act(async () => root.render(createElement(PasskeySettings, { twoFactorEnabled: enabled })));
    await click(byId('passkey-add'));
    expect(Boolean(document.querySelector('input[autocomplete="one-time-code"]'))).toBe(enabled);
  });

  describe('availability', () => {
    const expectChecking = () => {
      expect(host.textContent).not.toContain('passkeys.unavailableHere');
      expect(host.querySelector('[role="status"]')?.textContent).toContain('passkeys.checkingAvailability');
      expect(byId('passkey-add')).toBeNull();
      expect(byId('passkey-availability-retry')).toBeNull();
    };

    it.each([true, false])('keeps existing keys manageable while waiting for usable=%s', async (usable) => {
      const respond = holdAvailability();
      await mount();
      expectChecking();
      await click(rows()[0].querySelector('button')!);
      expect(byId('passkey-remove-confirm').disabled).toBe(false);
      expect(api.passkeyRemove).not.toHaveBeenCalled();

      await respond(usable);
      expect(host.textContent).not.toContain('passkeys.checkingAvailability');
      expect(Boolean(byId('passkey-add'))).toBe(usable);
      expect(alerts().includes('passkeys.unavailableHere')).toBe(!usable);
      expect(byId('passkey-availability-retry')).toBeNull();
    });

    it('retries a failed check without repeating the list request or starting registration', async () => {
      api.passkeyAvailability.mockRejectedValueOnce(failedRead);
      await mount();
      expect(host.textContent).not.toContain('passkeys.unavailableHere');
      expect(host.textContent).toContain('passkeys.errors.availability');
      expect(byId('passkey-add')).toBeNull();
      expect(rows()[0].textContent).toContain(existing.name);

      const respond = holdAvailability();
      await click(byId('passkey-availability-retry'));
      expectChecking();
      await respond(true);
      expect(byId('passkey-add')).not.toBeNull();
      expect(host.textContent).not.toContain('passkeys.errors.availability');
      expect(api.passkeyAvailability).toHaveBeenCalledTimes(2);
      expect(api.passkeys).toHaveBeenCalledTimes(1);
      expect(api.passkeyEnrolOptions).not.toHaveBeenCalled();
      expect(register).not.toHaveBeenCalled();
      expect(api.passkeyRemove).not.toHaveBeenCalled();
    });

    it.each([{}, { usable: 'false' }])('treats a missing or non-boolean decision as a failed check (%j)', async (data) => {
      api.passkeyAvailability.mockResolvedValueOnce({ data });
      await mount();
      expect(byId('passkey-add')).toBeNull();
      expect(host.textContent).not.toContain('passkeys.unavailableHere');
      expect(byId('passkey-availability-retry')).not.toBeNull();
    });

    it('skips the address check on unsupported browsers and still loads saved keys', async () => {
      browserSupported.mockReturnValue(false);
      await mount();
      expect(alerts()).toContain('passkeys.unavailableBrowser');
      expect(host.textContent).not.toContain('passkeys.unavailableHere');
      expect(byId('passkey-add')).toBeNull();
      expect(byId('passkey-availability-retry')).toBeNull();
      expect(api.passkeyAvailability).not.toHaveBeenCalled();
      expect(rows()[0].textContent).toContain(existing.name);
    });

    it('ignores a late decision from the first StrictMode effect', async () => {
      const first = holdAvailability();
      await act(async () => {
        root.render(createElement(StrictMode, null, createElement(PasskeySettings, { twoFactorEnabled: false })));
      });
      expect(api.passkeyAvailability).toHaveBeenCalledTimes(2);
      expect(byId('passkey-add')).not.toBeNull();
      await first(false);
      expect(byId('passkey-add')).not.toBeNull();
      expect(host.textContent).not.toContain('passkeys.unavailableHere');
    });
  });

  it('uses the saved row and clears the form before the GET settles, then retries only the read', async () => {
    await mount();
    const refresh = holdNextList();
    await add();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(rows()).toHaveLength(2);
    expect(rows()[0].textContent).toContain(saved.name);
    expect(rows()[1].textContent).toContain(existing.name);
    expect(alerts()).toContain('passkeys.added');

    await act(async () => refresh.fail());
    expect(host.textContent).toContain('passkeys.errors.listRefresh');
    expect(alerts()).toContain('passkeys.added');
    expect(host.textContent).not.toContain('passkeys.errors.generic');
    expect(rows()[0].textContent).toContain(saved.name);
    api.passkeys.mockResolvedValueOnce({ data: [saved, { ...existing, name: 'Updated laptop' }] });
    await click(byId('passkey-refresh'));
    expect(host.textContent).not.toContain('passkeys.errors.listRefresh');
    expect(rows()[1].textContent).toContain('Updated laptop');
    expect(api.passkeys).toHaveBeenCalledTimes(3);
    expect(api.passkeyAvailability).toHaveBeenCalledTimes(1);
    expect(api.passkeyEnrolOptions).toHaveBeenCalledTimes(1);
    expect(register).toHaveBeenCalledTimes(1);
    expect(api.passkeyEnrol).toHaveBeenCalledTimes(1);
    expect(api.passkeyRemove).not.toHaveBeenCalled();
    await click(byId('passkey-add'));
    expect(inputs().map((input) => input.value)).toEqual(['', '', '']);
  });

  it('removes only the confirmed ID when two keys share a name, even after a failed refresh', async () => {
    const sameName = { ...saved, name: existing.name, last_used_at: saved.created_at };
    api.passkeys.mockResolvedValueOnce({ data: [sameName, existing] });
    await mount();
    const refresh = holdNextList();
    await removeFirst();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(rows()).toHaveLength(1);
    expect(rows()[0].textContent).toContain('passkeys.neverUsed');
    expect(alerts()).toContain('passkeys.removed');
    await act(async () => refresh.fail());
    expect(rows()).toHaveLength(1);
    expect(host.textContent).toContain('passkeys.errors.listRefresh');
    expect(host.textContent).not.toContain('passkeys.errors.generic');
    await click(byId('passkey-refresh'));
    expect(host.textContent).not.toContain('passkeys.errors.listRefresh');
    expect(api.passkeys).toHaveBeenCalledTimes(3);
    expect(api.passkeyRemove.mock.calls).toEqual([[saved.id]]);
    expect(api.passkeyEnrol).not.toHaveBeenCalled();
    expect(register).not.toHaveBeenCalled();
  });

  it('ignores a late initial list and a late error from before a newer removal', async () => {
    const initial = holdNextList();
    await mount();
    const afterAdd = holdNextList();
    await add();
    await act(async () => initial.finish([]));
    expect(rows()[0].textContent).toContain(saved.name);
    await removeFirst();
    await act(async () => afterAdd.fail());
    expect(rows()).toHaveLength(1);
    expect(rows()[0].textContent).toContain(existing.name);
    expect(host.textContent).not.toContain('passkeys.errors.listRefresh');
  });

  it('does not resurrect a removed key when an earlier refresh finally returns', async () => {
    await mount();
    const afterAdd = holdNextList();
    await add();
    api.passkeys.mockRejectedValueOnce(failedRead);
    await removeFirst();
    await act(async () => afterAdd.finish([saved, existing]));
    expect(rows()).toHaveLength(1);
    expect(rows()[0].textContent).toContain(existing.name);
    expect(host.textContent).toContain('passkeys.errors.listRefresh');
  });

  it('keeps a rejected registration in the dialog without claiming success or refreshing', async () => {
    await mount();
    api.passkeyEnrol.mockRejectedValueOnce({ response: { status: 400, data: { code: 'passkey_refused' } } });
    await add();
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain('passkeys.errors.passkey_refused');
    expect(alerts()).not.toContain('passkeys.added');
    expect(rows()).toHaveLength(1);
    expect(api.passkeys).toHaveBeenCalledTimes(1);
  });

  it('keeps the row and reports a refused deletion as a write error', async () => {
    await mount();
    api.passkeyRemove.mockRejectedValueOnce({ response: { status: 403 } });
    await removeFirst();
    expect(rows()[0].textContent).toContain(existing.name);
    expect(host.textContent).toContain('passkeys.errors.generic');
    expect(host.textContent).not.toContain('passkeys.removed');
    expect(host.textContent).not.toContain('passkeys.errors.listRefresh');
    expect(api.passkeys).toHaveBeenCalledTimes(1);
  });
});
