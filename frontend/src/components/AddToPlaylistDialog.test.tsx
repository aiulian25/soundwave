import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { Audio } from '../types';
import AddToPlaylistDialog from './AddToPlaylistDialog';

const api = vi.hoisted(() => ({ list: vi.fn(), create: vi.fn(), addItem: vi.fn(), findContaining: vi.fn(), get: vi.fn() }));
vi.mock('../api/client', () => ({ playlistAPI: api }));

const close = vi.fn();
const created = { playlist_id: 'new-list', title: 'Mine', playlist_type: 'custom' };
const text = () => document.body.textContent || '';
const click = async (key: string) => act(async () => {
  const button = [...document.querySelectorAll<HTMLElement>('button,[role="button"]')].find(b => b.textContent === key);
  expect(button, key).toBeDefined();
  button!.click();
});
let root: Root;
const show = (id = 'track') => act(async () => {
  root.render(<AddToPlaylistDialog open onClose={close} track={{ youtube_id: id, title: id } as Audio} />);
});
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.resetAllMocks();
  root = createRoot(document.createElement('div'));
  api.list.mockResolvedValue({ data: { data: [] } });
  api.create.mockResolvedValue({ status: 201, data: created });
  api.findContaining.mockResolvedValue({ data: { data: [] } });
});
afterEach(() => {
  act(() => root.unmount());
  vi.unstubAllGlobals();
});

async function create() {
  await show();
  await click('addToPlaylist.actions.createNewPlaylist');
  const input = document.querySelector('input')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'Mine');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await click('addToPlaylist.actions.createAndAdd');
}

it('retries the missing add after 201 then 404, without another creation', async () => {
  api.addItem.mockRejectedValueOnce({ response: { status: 404 } }).mockResolvedValueOnce({ status: 201 });
  await create();
  expect(text()).toContain('addToPlaylist.errors.createdButNotAdded');
  expect(close).not.toHaveBeenCalled();
  await click('addToPlaylist.actions.retryAdd');
  expect(api.create).toHaveBeenCalledTimes(1);
  expect(api.addItem.mock.calls).toEqual([['new-list', 'track'], ['new-list', 'track']]);
  expect(close).toHaveBeenCalledOnce();
});

it.each([400, 0])('checks actual membership on duplicate or lost add response (%i)', async status => {
  api.addItem.mockRejectedValueOnce(status ? { response: { status } } : new Error('offline'));
  api.findContaining.mockResolvedValue({ data: { data: [created] } });
  await create();
  expect(api.findContaining).toHaveBeenCalledWith('track');
  expect(api.addItem).toHaveBeenCalledOnce();
  expect(api.create).toHaveBeenCalledOnce();
  expect(close).toHaveBeenCalledOnce();
});

it('checks again after losing connectivity and never switches the pending add to another track', async () => {
  api.addItem.mockRejectedValueOnce(new Error('offline'));
  api.findContaining.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ data: { data: [created] } });
  await create();
  expect(close).not.toHaveBeenCalled();
  await show('next');
  expect(text()).not.toContain('addToPlaylist.actions.retryAdd');
  expect(api.addItem.mock.calls).toEqual([['new-list', 'track']]);
});

it('retries a failed list read without claiming there are no lists', async () => {
  api.list.mockRejectedValueOnce(new Error('offline'));
  await show();
  expect(text()).toContain('playlists.errors.loadFailed');
  expect(text()).not.toContain('addToPlaylist.empty.noCustomPlaylists');
  await click('activity.retry');
  expect(text()).toContain('addToPlaylist.empty.noCustomPlaylists');
});

it('rechecks an unconfirmed add after reconnect before sending anything again', async () => {
  api.addItem.mockRejectedValueOnce(new Error('lost'));
  api.findContaining.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({ data: { data: [created] } });
  await create();
  expect(close).not.toHaveBeenCalled();
  await click('addToPlaylist.actions.retryAdd');
  expect(close).toHaveBeenCalledOnce();
  expect(api.create).toHaveBeenCalledOnce();
  expect(api.addItem).toHaveBeenCalledOnce();
});

it('refreshes existing lists after a lost creation response', async () => {
  api.create.mockRejectedValueOnce(new Error('lost'));
  api.list.mockResolvedValueOnce({ data: { data: [] } }).mockResolvedValueOnce({ data: { data: [created] } });
  await create();
  expect(text()).toContain('Mine');
  expect(api.create).toHaveBeenCalledOnce();
  expect(api.addItem).not.toHaveBeenCalled();
});
