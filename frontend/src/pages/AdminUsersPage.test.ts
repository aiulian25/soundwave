import { formatDateTime } from "../utils/formatDate";
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { createInstance } from 'i18next';
import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { I18nextProvider } from 'react-i18next';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({ get: vi.fn(), patch: vi.fn(), post: vi.fn(), delete: vi.fn() }));

vi.mock('../api/client', () => ({ default: server }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: AdminUsersPage } = await import('./AdminUsersPage');

const SAVE = 'adminUsers.actions.saveChanges';
const CREATE = 'adminUsers.actions.createUser';
const RESET = 'adminUsers.actions.reset2fa';
const CANCEL = 'common.cancel';
const CHANNEL_LIMIT = 'adminUsers.fields.maxChannels';
const NOTES = 'adminUsers.fields.notes';
const MULTILINE_NOTE = 'Family account.\nQuota raised in March.';
const OTHER_NOTE = 'Trial user';

const account = (id: number, user_notes: string) => ({
  id,
  username: `user${id}`,
  email: `user${id}@example.test`,
  is_admin: false,
  is_active: true,
  storage_quota_gb: 50,
  storage_used_gb: 1,
  storage_percent_used: 2,
  max_channels: 50,
  max_playlists: 100,
  date_joined: '2026-01-01T00:00:00Z',
  last_login: '2026-01-02T00:00:00Z',
  user_notes,
  stats: { total_channels: 0, total_playlists: 0, total_audio_files: 0 },
});
const ACCOUNTS = [
  { ...account(7, MULTILINE_NOTE), is_admin: true, is_active: false, storage_quota_gb: 80, max_channels: 7, max_playlists: 12 },
  { ...account(8, OTHER_NOTE), last_login: null },
];
const SYSTEM_STATS = {
  users: { total: 2, active: 1, admin: 1 },
  content: { channels: 0, playlists: 0, audio_files: 0 },
  storage: { used_gb: 2, quota_gb: 130 },
};

describe('editing an account', () => {
  let root: Root;
  let page: HTMLElement;
  let i18n: ReturnType<typeof createInstance>;

  const confirmation = () => document.querySelector<HTMLElement>('[data-testid="confirm-dialog"]');
  const confirmReset = () => confirmation()!.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')!;
  const feedback = () => document.querySelector('[role="dialog"] [role="alert"]')?.textContent;
  const button = (label: string) =>
    [...document.querySelectorAll('button')].find((candidate) => candidate.textContent === label)!;
  const press = (label: string) => act(async () => button(label).click());
  const field = (label: string) => {
    const caption = [...document.querySelectorAll('[role="dialog"] label')].find(
      (candidate) => candidate.firstChild?.textContent === label,
    )!;
    return document.getElementById(caption.getAttribute('for')!) as HTMLInputElement | HTMLTextAreaElement;
  };
  const type = (label: string, text: string) =>
    act(async () => {
      const target = field(label);
      Object.getOwnPropertyDescriptor(Object.getPrototypeOf(target), 'value')!.set!.call(target, text);
      target.dispatchEvent(new Event('input', { bubbles: true }));
    });
  const openEditorFor = (position: number) =>
    act(async () => document.querySelectorAll('[data-testid="EditIcon"]')[position].closest('button')!.click());

  beforeEach(async () => {
    i18n = createInstance();
    await i18n.init({ lng: 'cimode', fallbackLng: false, resources: {} });
    server.post.mockReset().mockResolvedValue({ data: {} });
    server.patch.mockReset().mockResolvedValue({ data: {} });
    server.get.mockImplementation(async (url: string) => ({
      data: url.endsWith('system_stats/') ? SYSTEM_STATS : { results: ACCOUNTS },
    }));
    page = document.body.appendChild(document.createElement('div'));
    root = createRoot(page);
    await act(async () => {
      root.render(createElement(I18nextProvider, { i18n }, createElement(AdminUsersPage)));
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    vi.useRealTimers();
    page.remove();
  });

  it.each(['en', 'ro'])('reports partial deletion once in %s', async lang => {
    const messages = JSON.parse(readFileSync(resolve(__dirname, `../../public/locales/${lang}/translation.json`), 'utf8'));
    i18n.addResourceBundle(lang, 'translation', messages);
    await act(async () => { await i18n.changeLanguage(lang); });
    server.delete.mockReset().mockResolvedValue({ data: { outcome: 'cleanup_incomplete', message: 'server text' } });
    await act(async () => document.querySelectorAll('[data-testid="DeleteIcon"]')[1].closest('button')!.click());
    const confirmation = document.querySelector<HTMLInputElement>('[role="dialog"] input')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(confirmation, 'user8');
      confirmation.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await press(i18n.t('adminUsers.actions.deletePermanently'));
    expect(server.delete).toHaveBeenCalledTimes(1);
    expect(document.body.textContent).toContain(messages.adminUsers.messages.cleanupIncomplete);
    expect(document.body.textContent).not.toContain('server text');
  });

  it.each([0, 1])('shows only recorded sign-ins in account details for row %i', async (index) => {
    await act(async () => document.querySelectorAll('[data-testid="InfoIcon"]')[index].closest('button')!.click());
    const stamp = ACCOUNTS[index].last_login;
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain(
      stamp ? formatDateTime(stamp) : 'adminUsers.values.never',
    );
  });

  it('keeps the saved note when only the channel limit changes', async () => {
    await openEditorFor(0);
    expect(field(NOTES).value).toBe(MULTILINE_NOTE);

    await type(CHANNEL_LIMIT, '60');
    await press(SAVE);

    expect(server.patch).toHaveBeenCalledWith('/user/admin/users/7/', { max_channels: 60 });
  });

  it('still clears a note the admin empties on purpose', async () => {
    await openEditorFor(0);
    await type(NOTES, '');
    await press(SAVE);

    expect(server.patch).toHaveBeenCalledWith('/user/admin/users/7/', { user_notes: '' });
  });

  it('recalculates storage at the existing route and refreshes the table and the totals', async () => {
    server.post.mockReset().mockResolvedValue({ data: { storage_used_gb: 1.75 } });
    await openEditorFor(0);
    server.get.mockClear();

    await press('adminUsers.actions.recalculateStorage');

    expect(server.post).toHaveBeenCalledWith('/user/admin/users/7/reset_storage/');
    expect(document.body.textContent).toContain('adminUsers.messages.storageRecalculated');
    expect(server.get.mock.calls.map(([url]) => url)).toEqual(
      expect.arrayContaining(['/user/admin/users/', '/user/admin/users/system_stats/']),
    );
  });

  it('shows each account its own note after cancelling another edit', async () => {
    await openEditorFor(0);
    await type(NOTES, 'abandoned draft');
    await press(CANCEL);

    await openEditorFor(1);
    expect(field(NOTES).value).toBe(OTHER_NOTE);
    expect(server.patch).not.toHaveBeenCalled();
  });

  describe('creating an account', () => {
    const identity = {
      username: 'newuser', email: 'newuser@example.test',
      password: 'Synthetic-Only-123!', password_confirm: 'Synthetic-Only-123!',
    };
    const defaults = {
      is_admin: false, is_active: true, storage_quota_gb: 50, max_channels: 50, max_playlists: 100, user_notes: '',
    };
    const toggle = (name: string) => [...document.querySelectorAll('[role="dialog"] label')]
      .find(label => label.textContent === `adminUsers.fields.${name}`)!.querySelector<HTMLInputElement>('input')!;
    const submit = () => act(async () => {
      [...document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button')]
        .find(candidate => candidate.textContent === CREATE)!.click();
    });
    const enterIdentity = async () => {
      await type('adminUsers.fields.username', identity.username);
      await type('adminUsers.fields.email', identity.email);
      await type('adminUsers.fields.password', identity.password);
      await type('adminUsers.fields.confirmPassword', identity.password_confirm);
    };
    const expectFreshForm = () => {
      for (const name of ['username', 'email', 'password', 'confirmPassword', 'notes']) {
        expect(field(`adminUsers.fields.${name}`).value).toBe('');
      }
      expect(toggle('adminUser').checked).toBe(false);
      expect(toggle('active').checked).toBe(true);
      expect(field('adminUsers.fields.storageQuotaGb').value).toBe('50');
      expect(field(CHANNEL_LIMIT).value).toBe('50');
      expect(field('adminUsers.fields.maxPlaylists').value).toBe('100');
    };

    it.each([CANCEL, SAVE])('starts clean after %s on an administrator and submits only new values', async action => {
      vi.useFakeTimers();
      await openEditorFor(0);
      expect(toggle('adminUser').checked).toBe(true);
      await type(NOTES, 'private note');
      await press(action);
      await act(async () => { await vi.runOnlyPendingTimersAsync(); });
      if (action === SAVE) expect(server.patch.mock.calls).toEqual([['/user/admin/users/7/', { user_notes: 'private note' }]]);
      else expect(server.patch).not.toHaveBeenCalled();
      await press(CREATE);
      expectFreshForm();
      await enterIdentity();
      await submit();
      expect(server.post.mock.calls).toEqual([['/user/admin/users/', { ...identity, ...defaults }]]);
    });

    it.each(['Cancel', 'Escape'])('discards credentials, notes and role on %s', async action => {
      vi.useFakeTimers();
      await press(CREATE);
      await enterIdentity();
      await type(NOTES, 'abandoned creation');
      await type(CHANNEL_LIMIT, '44');
      await act(async () => toggle('adminUser').click());
      if (action === 'Cancel') await press(CANCEL);
      else await act(async () => {
        field(NOTES).dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      });
      await act(async () => { await vi.runOnlyPendingTimersAsync(); });
      expect(document.querySelector('[role="dialog"]')).toBeNull();
      await press(CREATE);
      expectFreshForm();
      expect(server.post).not.toHaveBeenCalled();
    });

    it('preserves deliberate promotion and a rejected create draft for correction', async () => {
      server.post.mockRejectedValueOnce({ response: { status: 400, data: {} } });
      await press(CREATE);
      await enterIdentity();
      await act(async () => toggle('adminUser').click());
      await submit();
      expect(toggle('adminUser').checked).toBe(true);
      expect(field('adminUsers.fields.username').value).toBe(identity.username);
      await type(NOTES, 'intentional');
      await submit();
      expect(server.post).toHaveBeenLastCalledWith('/user/admin/users/', {
        ...identity, ...defaults, is_admin: true, user_notes: 'intentional',
      });
    });

    it('does not clear a newer draft when a previous creation finishes late', async () => {
      vi.useFakeTimers();
      let finish!: () => void;
      server.post.mockReturnValueOnce(new Promise<void>(resolve => { finish = resolve; }));
      await press(CREATE);
      await enterIdentity();
      await submit();
      await press(CANCEL);
      await act(async () => { await vi.runOnlyPendingTimersAsync(); });
      await press(CREATE);
      await type('adminUsers.fields.username', 'nextaccount');
      await act(async () => finish());
      await act(async () => { await vi.runOnlyPendingTimersAsync(); });
      expect(field('adminUsers.fields.username').value).toBe('nextaccount');
      expect(field('adminUsers.fields.password').value).toBe('');
      expect(server.post).toHaveBeenCalledTimes(1);
    });
  });

  it.each([
    ['en', 'Cancel', 'authenticator app', 'backup codes', 'passkeys'],
    ['ro', 'Anulează', 'aplicația de autentificare', 'codurile de rezervă', 'cheile de acces'],
  ])('warns about every method for the selected account and defaults to Cancel in %s', async (lang, cancel, app, codes, keys) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const messages = JSON.parse(readFileSync(resolve(__dirname, `../../public/locales/${lang}/translation.json`), 'utf8'));
    i18n.addResourceBundle(lang, 'translation', messages);
    await act(async () => {
      await i18n.changeLanguage(lang);
    });
    await openEditorFor(1);

    for (const dismissal of ['Cancel', 'Escape']) {
      await press(i18n.t(RESET));
      expect(server.post).not.toHaveBeenCalled();
      const dialog = confirmation()!;
      for (const detail of ['user8', app, codes, keys]) expect(dialog.textContent).toContain(detail);
      expect(confirmReset().textContent).toContain(keys);
      const safeChoice = dialog.querySelector('button')!;
      expect(safeChoice.textContent).toBe(cancel);
      expect(document.activeElement).toBe(safeChoice);
      await act(async () => {
        if (dismissal === 'Cancel') safeChoice.click();
        else safeChoice.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      });
      await act(async () => { await vi.runOnlyPendingTimersAsync(); });
      expect(confirmation()).toBeNull();
      expect(server.post).not.toHaveBeenCalled();
      expect(server.patch).not.toHaveBeenCalled();
      expect(field(i18n.t(NOTES)).value).toBe(OTHER_NOTE);
    }

    await press(i18n.t(RESET));
    await act(async () => confirmReset().click());
    for (const detail of ['user8', codes, keys]) expect(feedback()).toContain(detail);
  });

  it('resets only the displayed account once and keeps its draft separate from Save', async () => {
    let finish!: () => void;
    server.post.mockReturnValueOnce(new Promise<void>((resolve) => { finish = resolve; }));
    await openEditorFor(1);
    await type(NOTES, 'unsaved');
    await press(RESET);
    expect(server.post).not.toHaveBeenCalled();
    await act(async () => confirmReset().click());
    expect(confirmReset().disabled).toBe(true);
    await act(async () => {
      confirmation()!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    await act(async () => confirmReset().click());
    expect(server.post.mock.calls).toEqual([['/user/admin/users/8/reset_2fa/']]);
    expect(feedback()).toBeUndefined();

    await act(async () => finish());
    expect(feedback()).toBe('adminUsers.messages.twoFaReset');
    expect(field(NOTES).value).toBe('unsaved');
    expect(server.patch).not.toHaveBeenCalled();
    await press(SAVE);
    expect(server.patch).toHaveBeenCalledWith('/user/admin/users/8/', { user_notes: 'unsaved' });
    expect(server.post).toHaveBeenCalledTimes(1);
  });

  it('shows a rejected reset inside the editor and clears the error for the next account', async () => {
    server.post.mockRejectedValueOnce({ response: { status: 403 } });
    await openEditorFor(0);
    await press(RESET);
    await act(async () => confirmReset().click());
    expect(feedback()).toBe('adminUsers.errors.resetTwoFaFailed');
    expect(document.body.textContent).not.toContain('adminUsers.messages.twoFaReset');
    await press(CANCEL);
    await openEditorFor(1);
    expect(feedback()).toBeUndefined();
    expect(server.post.mock.calls).toEqual([['/user/admin/users/7/reset_2fa/']]);
    expect(server.patch).not.toHaveBeenCalled();
  });
});

// Each case renders a full page of accounts and takes seconds; the default limit is too tight on a busy machine.
const PAGING_TEST_TIMEOUT_MS = 20_000;

describe('paging through accounts', { timeout: PAGING_TEST_TIMEOUT_MS }, () => {
  const PAGE_SIZE = 50;
  const TOTAL = 51;
  const NEXT = 'adminUsers.pagination.next';
  const PREVIOUS = 'adminUsers.pagination.previous';
  const LOAD_FAILED = 'adminUsers.errors.loadUsersFailed';
  const DELETE_PERMANENTLY = 'adminUsers.actions.deletePermanently';
  const LAST_ACCOUNT_ID = TOTAL;

  let root: Root;
  let page: HTMLElement;
  let stored: ReturnType<typeof account>[];

  const control = (label: string) => document.querySelector<HTMLButtonElement>(`[aria-label="${label}"]`);
  const press = (label: string) => act(async () => control(label)!.click());
  const shown = () => document.body.textContent ?? '';
  const requestedPages = () =>
    server.get.mock.calls.filter(([url]) => url === '/user/admin/users/').map(([, config]) => config?.params?.page);

  /** Answers the way the server's page-number pagination does, including 404 past the end. */
  const servePages = () => {
    server.get.mockReset().mockImplementation(async (url: string, config?: { params?: { page?: number } }) => {
      if (url.endsWith('system_stats/')) {
        return { data: { ...SYSTEM_STATS, users: { ...SYSTEM_STATS.users, total: stored.length } } };
      }
      const requested = config?.params?.page ?? 1;
      const start = (requested - 1) * PAGE_SIZE;
      if (requested > 1 && start >= stored.length) throw { response: { status: 404, data: { detail: 'Invalid page.' } } };
      return {
        data: {
          count: stored.length,
          next: start + PAGE_SIZE < stored.length ? 'next-page' : null,
          previous: requested > 1 ? 'previous-page' : null,
          results: stored.slice(start, start + PAGE_SIZE),
        },
      };
    });
  };

  const open = async (total: number) => {
    stored = Array.from({ length: total }, (_, index) => account(index + 1, ''));
    servePages();
    server.patch.mockReset().mockResolvedValue({ data: {} });
    server.delete.mockReset().mockImplementation(async () => {
      stored = stored.filter((row) => row.id !== LAST_ACCOUNT_ID);
      return { data: {} };
    });
    page = document.body.appendChild(document.createElement('div'));
    root = createRoot(page);
    await act(async () => {
      root.render(createElement(AdminUsersPage));
    });
  };

  afterEach(() => {
    act(() => root.unmount());
    page.remove();
  });

  it('reaches the account that does not fit the first page', async () => {
    await open(TOTAL);
    expect(shown()).toContain('user50');
    expect(shown()).not.toContain(`user${LAST_ACCOUNT_ID}`);
    expect(control(PREVIOUS)!.disabled).toBe(true);

    await press(NEXT);

    expect(shown()).toContain(`user${LAST_ACCOUNT_ID}`);
    expect(shown()).not.toContain('user50');
    expect(control(NEXT)!.disabled).toBe(true);
    expect(shown()).toContain(String(TOTAL));
  });

  it('stays on the page of an account after editing it', async () => {
    await open(TOTAL);
    await press(NEXT);

    await act(async () => document.querySelector('[data-testid="EditIcon"]')!.closest('button')!.click());
    await act(async () =>
      [...document.querySelectorAll('button')].find((button) => button.textContent === 'adminUsers.actions.saveChanges')!.click(),
    );

    expect(requestedPages().pop()).toBe(2);
    expect(shown()).toContain(`user${LAST_ACCOUNT_ID}`);
  });

  it.each([false, true])('refreshes after deletion and reports partial cleanup (%s)', async (partial) => {
    await open(TOTAL);
    await press(NEXT);

    if (partial) {
      server.delete.mockImplementationOnce(async () => {
        stored = stored.filter((row) => row.id !== LAST_ACCOUNT_ID);
        return { data: { files_deleted: 1, file_errors: ['/private/example'], message: 'unsafe /private/example' } };
      });
    }
    await act(async () => document.querySelector('[data-testid="DeleteIcon"]')!.closest('button')!.click());
    const confirmation = document.querySelector<HTMLInputElement>('[role="dialog"] input')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(confirmation, `user${LAST_ACCOUNT_ID}`);
      confirmation.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await act(async () =>
      [...document.querySelectorAll('button')].find((button) => button.textContent === DELETE_PERMANENTLY)!.click(),
    );

    expect(server.delete).toHaveBeenCalledTimes(1);
    expect(shown()).not.toContain('/private/example');
    expect(shown()).toContain(partial ? 'adminUsers.messages.cleanupIncomplete' : 'adminUsers.messages.userDeleted');
    if (partial) {
      expect(shown()).not.toContain('adminUsers.messages.userDeleted');
      expect(document.querySelector('.MuiAlert-colorWarning')).toBeTruthy();
    }
    expect(shown()).toContain('user50');
    expect(shown()).not.toContain(LOAD_FAILED);
  });

  it('keeps the current page when the next one fails to load, and loads it on a second try', async () => {
    await open(TOTAL);
    server.get.mockRejectedValueOnce({ response: { status: 500, data: {} } });

    await press(NEXT);
    expect(shown()).toContain(LOAD_FAILED);
    expect(shown()).toContain('user50');

    await press(NEXT);
    expect(shown()).toContain(`user${LAST_ACCOUNT_ID}`);
  });

  it('shows no paging controls when every account fits one page', async () => {
    await open(PAGE_SIZE);

    expect(control(NEXT)).toBeNull();
    expect(control(PREVIOUS)).toBeNull();
  });
});
