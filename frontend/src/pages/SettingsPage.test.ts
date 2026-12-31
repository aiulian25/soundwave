import { act, createElement, StrictMode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({
  twoFactorStatus: vi.fn(),
  twoFactorSetup: vi.fn(),
  twoFactorDisable: vi.fn(),
  twoFactorRegenerateCodes: vi.fn(),
  account: vi.fn(),
}));
const nothing = vi.hoisted(() => () => ({ default: () => null }));

vi.mock('../api/client', () => ({ userAPI: server }));
vi.mock('../AppWithTheme', () => ({ useThemeContext: () => ({ themeMode: 'dark', setThemeMode: vi.fn() }) }));
vi.mock('../context/SettingsContext', () => ({
  useSettings: () => ({ settings: {}, updateSetting: vi.fn(), updateExtraSetting: vi.fn(), getExtraSetting: vi.fn() }),
}));
vi.mock('../hooks/useCookieHealth', () => ({ useCookieHealth: () => null }));
vi.mock('../components/ThemePreview', nothing);
vi.mock('../components/VisualizerThemePreview', nothing);
vi.mock('../components/PWASettingsCard', nothing);
vi.mock('../components/PasskeySettings', nothing);
vi.mock('../components/UserProfileCard', nothing);
vi.mock('../components/BackupRestoreCard', nothing);
vi.mock('../components/ApiKeysCard', nothing);
vi.mock('../components/CookieHealthNotice', nothing);

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: SettingsPage } = await import('./SettingsPage');

const ENABLE = 'settings.twoFactor.enableButton';
const REGENERATE = 'settings.twoFactor.regenerateCodesButton';
const CONTINUE = 'settings.twoFactor.proofDialog.continue';
const OPEN_DISABLE_DIALOG = 'settings.twoFactor.disableButton';
const DISABLE = 'settings.twoFactor.disableDialog.disableButton';
const NEW_CODES = ['1111-2222-3333', '4444-5555-6666'];

describe('two-factor settings', () => {
  let root: Root;
  let page: HTMLElement;

  const button = (label: string) =>
    [...document.querySelectorAll('button')].find((candidate) => candidate.textContent === label)!;
  const codeInput = () => document.querySelector<HTMLInputElement>('[role="dialog"] input')!;
  const press = (label: string) => act(async () => button(label).click());
  const shown = () => document.body.textContent;
  const enterCode = (code: string) =>
    act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(codeInput(), code);
      codeInput().dispatchEvent(new Event('input', { bubbles: true }));
    });

  const openSettings = async (enabled: boolean, strict = false) => {
    server.twoFactorStatus.mockResolvedValue({ data: { enabled, backup_codes_count: 10 } });
    server.twoFactorDisable.mockReset().mockResolvedValue({ data: {} });
    server.twoFactorSetup.mockReset().mockResolvedValue({
      data: { secret: 'NEWSECRET', qr_code: 'data:,', backup_codes: NEW_CODES },
    });
    server.twoFactorRegenerateCodes.mockReset().mockResolvedValue({ data: { backup_codes: NEW_CODES } });
    server.account.mockResolvedValue({ data: {} });
    page = document.body.appendChild(document.createElement('div'));
    root = createRoot(page);
    await act(async () => {
      const settings = createElement(MemoryRouter, null, createElement(SettingsPage));
      root.render(strict ? createElement(StrictMode, null, settings) : settings);
    });
  };

  afterEach(() => {
    act(() => root.unmount());
    page.remove();
  });

  it('waits for a confirmed status and ignores a late older read', async () => {
    let finish!: (value: unknown) => void;
    server.twoFactorStatus.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    await openSettings(true, true);
    expect(button(OPEN_DISABLE_DIALOG)).toBeTruthy();
    await act(async () => finish({ data: { enabled: false, backup_codes_count: 0 } }));
    expect(button(ENABLE)).toBeUndefined();
    expect(button(OPEN_DISABLE_DIALOG)).toBeTruthy();
  });

  it('offers only a status retry after a pending read fails', async () => {
    let reject!: () => void;
    server.twoFactorStatus.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
    await openSettings(true);
    expect(shown()).toContain('settings.twoFactor.checking');
    expect(button(ENABLE)).toBeUndefined();
    await act(async () => reject());
    expect(shown()).toContain('settings.twoFactor.statusFailed');
    expect(button(ENABLE)).toBeUndefined();
    await press('common.retry');
    expect(button(OPEN_DISABLE_DIALOG)).toBeTruthy();
    expect(server.twoFactorSetup).not.toHaveBeenCalled();
  });

  it.each([null, { enabled: 'false' }, { enabled: true, backup_codes_count: -1 }])(
    'gates settings on malformed status %j', async data => {
      server.twoFactorStatus.mockResolvedValueOnce({ data });
      await openSettings(false);
      expect(button('common.retry')).toBeTruthy();
      expect(button(ENABLE)).toBeUndefined();
      expect(button(REGENERATE)).toBeUndefined();
    },
  );

  it('retains a committed disable and retries only the status', async () => {
    await openSettings(true);
    await press(OPEN_DISABLE_DIALOG);
    await enterCode('123456');
    server.twoFactorStatus.mockRejectedValueOnce(new Error('offline'));
    await press(DISABLE);
    expect(shown()).toContain('settings.alerts.twoFactorDisabled');
    expect(button(OPEN_DISABLE_DIALOG)).toBeUndefined();
    server.twoFactorStatus.mockResolvedValueOnce({ data: { enabled: false, backup_codes_count: 0 } });
    await press('common.retry');
    expect(button(ENABLE)).toBeTruthy();
    expect(server.twoFactorDisable).toHaveBeenCalledTimes(1);
  });

  it('asks for the password before showing a new secret', async () => {
    await openSettings(false);

    await press(ENABLE);
    expect(server.twoFactorSetup).not.toHaveBeenCalled();
    expect(codeInput().type).toBe('password');
    expect(button(CONTINUE).disabled).toBe(true);
    await enterCode('my password');
    await press(CONTINUE);

    expect(server.twoFactorSetup).toHaveBeenCalledWith({ password: 'my password' });
    expect(document.querySelector('input[readonly]')).toHaveProperty('value', 'NEWSECRET');
  });

  it.each([
    [401, 'settings.alerts.currentPasswordIncorrect'],
    [429, 'settings.alerts.tooManyAttempts'],
    [500, 'settings.alerts.setup2faFailed'],
  ])('says why setup was refused with %i and lets the owner try again', async (status, message) => {
    await openSettings(false);
    server.twoFactorSetup.mockRejectedValueOnce({ response: { status } });

    await press(ENABLE);
    await enterCode('my password');
    await press(CONTINUE);
    expect(shown()).toContain(message);

    await press(CONTINUE);
    expect(document.querySelector('input[readonly]')).toHaveProperty('value', 'NEWSECRET');
  });

  it('regenerates backup codes with a current code and shows the new ones', async () => {
    await openSettings(true);

    await press(REGENERATE);
    await enterCode('123456');
    await press(CONTINUE);

    expect(server.twoFactorRegenerateCodes).toHaveBeenCalledWith({ code: '123456' });
    for (const code of NEW_CODES) expect(shown()).toContain(code);
    expect(shown()).not.toContain('settings.twoFactor.setupDialog.backToSetup');
  });

  it('keeps regenerated codes available after a failed refresh', async () => {
    await openSettings(true);
    await press(REGENERATE);
    await enterCode('123456');
    server.twoFactorStatus.mockRejectedValueOnce(new Error('offline'));
    await press(CONTINUE);
    for (const code of NEW_CODES) expect(shown()).toContain(code);
    expect(shown()).not.toContain('settings.twoFactor.setupDialog.backToSetup');
    await press('common.close');
    await press('common.retry');
    expect(server.twoFactorRegenerateCodes).toHaveBeenCalledTimes(1);
    expect(button(REGENERATE)).toBeTruthy();
  });

  it('keeps asking when the code to regenerate with is wrong', async () => {
    await openSettings(true);
    server.twoFactorRegenerateCodes.mockRejectedValueOnce({ response: { status: 400 } });

    await press(REGENERATE);
    await enterCode('000000');
    await press(CONTINUE);

    expect(shown()).toContain('settings.alerts.invalidVerificationCode');
    expect(shown()).not.toContain(NEW_CODES[0]);
    expect(button(CONTINUE).disabled).toBe(false);
  });

  it.each(['123456', 'AB12-CD34-EF56'])('turns off with %s, an authenticator code or a backup code', async (code) => {
    await openSettings(true);
    await press(OPEN_DISABLE_DIALOG);
    await enterCode(code);
    expect(codeInput().maxLength).toBeGreaterThanOrEqual(code.length);
    expect(button(DISABLE).disabled).toBe(false);

    await press(DISABLE);

    expect(server.twoFactorDisable).toHaveBeenCalledWith({ code });
  });

  it.each(['', '12345', 'AB12-CD34'])('waits for the rest of "%s" before turning off', async (code) => {
    await openSettings(true);
    await press(OPEN_DISABLE_DIALOG);
    await enterCode(code);
    expect(button(DISABLE).disabled).toBe(true);
  });
});
