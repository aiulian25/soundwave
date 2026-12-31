import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import ApiKeysCard from './ApiKeysCard';

const api = vi.hoisted(() => ({ listApiKeys: vi.fn(), createApiKey: vi.fn(), deleteApiKey: vi.fn() }));
vi.mock('../api/client', () => ({ userAPI: api }));
vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const created = { id: 2, name: 'current', key_prefix: 'example' };
const existing = { ...created, id: 1, name: 'other' };
const full = 'example-once-visible';
const success = vi.fn();
const button = (key: string) => [...document.querySelectorAll('button')].find(b => b.textContent === key)!;
const click = (target: HTMLElement) => act(async () => target.click());
const copy = () => document.querySelector<HTMLButtonElement>('[aria-label="common.copy"]')!;
let root: Root;
let host: HTMLElement;
const mount = () => act(async () => root.render(createElement(ApiKeysCard, { onSuccess: success, onError: vi.fn() })));
const create = async () => {
  await click(button('settings.apiKeys.createKeyButton'));
  await click(button('settings.apiKeys.createDialog.createButton'));
};

beforeEach(() => {
  vi.resetAllMocks();
  api.listApiKeys.mockResolvedValueOnce({ data: [existing] }).mockResolvedValue({ data: [existing, created] });
  api.createApiKey.mockResolvedValue({ data: { ...created, key: full } });
  api.deleteApiKey.mockResolvedValue({ status: 204 });
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
});

it('distinguishes a failed initial read from an empty account', async () => {
  api.listApiKeys.mockReset().mockRejectedValueOnce(new Error()).mockResolvedValue({ data: [] });
  await mount();
  expect(host.textContent).not.toContain('settings.apiKeys.noKeysYet');
  await click(button('common.retry'));
  expect(host.textContent).toContain('settings.apiKeys.noKeysYet');
  expect(api.createApiKey).not.toHaveBeenCalled();
});

it.each(['denied', 'unavailable', 'allowed'])('waits for the clipboard when %s', async mode => {
  await mount();
  api.listApiKeys.mockRejectedValueOnce(new Error());
  await create();
  expect(host.textContent).toContain(full);
  await click(button('common.retry'));
  expect(api.createApiKey).toHaveBeenCalledTimes(1);
  success.mockClear();
  let finish!: () => void;
  const writeText = vi.fn(() => new Promise<void>((resolve, reject) => {
    finish = mode === 'denied' ? () => reject(new Error()) : resolve;
  }));
  vi.stubGlobal('navigator', { clipboard: mode === 'unavailable' ? undefined : { writeText } });
  await click(copy());
  expect(success).not.toHaveBeenCalled();
  if (mode !== 'unavailable') {
    expect(writeText).toHaveBeenCalledWith(full);
    await act(async () => finish());
  }
  if (mode === 'allowed') expect(success).toHaveBeenCalledWith('settings.alerts.copiedToClipboard', 2000);
  else {
    expect(success).not.toHaveBeenCalled();
    expect(host.textContent).toContain('settings.apiKeys.copyManually');
    expect(host.textContent).toContain(full);
  }
});

it.each([existing, created])('removes only deleted key $name even when refresh fails', async key => {
  await mount();
  await create();
  const row = [...host.querySelectorAll('tbody tr')].find(tr => tr.textContent?.includes(key.name))!;
  await click(row.querySelector('button')!);
  api.listApiKeys.mockRejectedValueOnce(new Error()).mockResolvedValue({ data: [existing, created].filter(k => k !== key) });
  await click(button('common.delete'));
  expect(host.textContent?.includes(full)).toBe(key !== created);
  expect(Boolean(copy())).toBe(key !== created);
  expect(host.textContent).not.toContain(key.name);
  await click(button('common.retry'));
  expect(api.deleteApiKey).toHaveBeenCalledTimes(1);
  expect(api.deleteApiKey).toHaveBeenCalledWith(key.id);
  expect(api.createApiKey).toHaveBeenCalledTimes(1);
});
