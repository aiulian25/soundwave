import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import AppVersionStatus from './AppVersionStatus';

const getInfo = vi.hoisted(() => vi.fn());
vi.mock('../api/client', () => ({ versionAPI: { getInfo } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const response = (checked: boolean, newer = false) => ({
  data: { checked, current_version: '1', latest_version: newer ? '2' : '1', update_available: newer },
});
let root: Root;
let host: HTMLElement;
const mount = () => act(async () => root.render(<AppVersionStatus />));
const event = (name: string) => act(async () => { window.dispatchEvent(new Event(name)); });
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  getInfo.mockReset();
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

it.each(['disabled', 'upstream unavailable'])('shows the running version only with unavailable status when %s', async () => {
  getInfo.mockResolvedValue(response(false));
  await mount();
  expect(host.textContent).toContain('V1');
  expect(host.textContent).toContain('appVersion.unavailable');
  expect(host.querySelector('button')).toBeNull();
});

it('withdraws old guidance and accepts only the latest reconnect result', async () => {
  getInfo.mockResolvedValueOnce(response(true, true));
  await mount();
  const button = () => host.querySelector('button');
  expect(button()?.getAttribute('aria-label')).toBe('appVersion.tooltip');
  await act(async () => button()!.click());
  expect(document.body.textContent).toContain('docker compose pull');
  await event('offline');
  expect(document.body.textContent).not.toContain('docker compose pull');
  expect(host.textContent).toContain('appVersion.unavailable');
  let finish!: (value: unknown) => void;
  getInfo.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce(response(true));
  await event('online');
  await event('online');
  await act(async () => finish(response(true, true)));
  expect(button()?.getAttribute('aria-label')).toBe('appVersion.upToDate');
  getInfo.mockRejectedValueOnce(new Error('network'));
  await event('online');
  expect(host.textContent).toContain('appVersion.unavailable');
  expect(button()).toBeNull();
});
