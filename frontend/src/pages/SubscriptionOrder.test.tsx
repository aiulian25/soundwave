import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsProvider, useSettings } from '../context/SettingsContext';
import { claimBrowserData } from '../utils/accountData';
import ChannelsPage from './ChannelsPage';
import PlaylistsPage from './PlaylistsPage';

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), list: vi.fn(), sync: vi.fn(), unsubscribe: vi.fn(), delete: vi.fn(), resume: vi.fn() }));
vi.mock('../components/ConfirmDialog', () => ({ useConfirm: () => ({ askToConfirm: async () => true }) }));
vi.mock('../api/client', () => ({ default: api, playlistAPI: api, channelAPI: api }));
vi.mock('../context/PWAContext', () => ({ usePWA: () => ({ isOnline: true }) }));
vi.mock('../utils/offlineLibrary', () => ({ verifiedOfflinePlaylists: async () => [] }));
vi.mock('../utils/offlineStorage', () => ({ offlineStorage: { clearAllData: async () => {} } }));
vi.mock('../utils/pwa', () => ({ pwaManager: { clearAccountCaches: async () => {} } }));

// Supply the result of a drop without relying on browser layout in happy-dom.
type Drop = (event: { active: { id: string }; over: { id: string } }) => void;
let drop: Drop;
vi.mock('@dnd-kit/core', async (original) => ({
  ...await original<typeof import('@dnd-kit/core')>(),
  DndContext: ({ children, onDragEnd }: { children: ReactNode; onDragEnd: Drop }) => {
    drop = onDragEnd;
    return children;
  },
}));
vi.mock('../components/SortableItem', () => ({
  default: ({ id, children }: { id: string; children: ReactNode }) => <div data-order-id={id}>{children}</div>,
}));

const A = 1;
const B = 2;
type Extras = Record<string, unknown>;

describe.each([
  { Page: PlaylistsPage, key: 'soundwave-playlist-order', label: 'playlists' },
  { Page: ChannelsPage, key: 'soundwave-channel-order', label: 'channels' },
])('$label order across sign-ins', ({ Page, key, label }) => {
  let root: Root;
  let host: HTMLElement;
  let account: number;
  let saved: Record<number, Extras>;
  let reload: ReturnType<typeof useSettings>['loadSettings'];
  const writes: { owner: number; extras: Extras }[] = [];

  function Route({ visible }: { visible: boolean }) {
    reload = useSettings().loadSettings;
    const { pathname } = useLocation();
    return visible ? <><output>{pathname}</output><Page /></> : null;
  }

  // The real settings provider outlives both the route and the previous login.
  const render = (visible: boolean) => root.render(
    <MemoryRouter><SettingsProvider><Route visible={visible} /></SettingsProvider></MemoryRouter>,
  );
  const visit = async (id: number, whileLoading = false) => {
    await act(async () => render(false));
    await claimBrowserData(id);
    account = id;
    await act(async () => {
      if (whileLoading) void reload();
      else await reload();
    });
    await act(async () => render(true));
  };
  const shown = () => [...host.querySelectorAll<HTMLElement>('[data-order-id]')].map(node => node.dataset.orderId);
  const reset = () => host.querySelector<HTMLButtonElement>(`button[aria-label="${label}.actions.resetOrder"]`);
  const drag = () => act(async () => drop({ active: { id: 'shared' }, over: { id: `private-${account}` } }));
  const writesForB = () => writes.filter(write => write.owner === B).map(write => write.extras);

  beforeEach(() => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    localStorage.clear();
    account = A;
    saved = { [A]: { preference: 'A' }, [B]: { preference: 'B' } };
    writes.length = 0;
    api.list.mockReset().mockImplementation(async () => ({
      data: {
        next: null,
        data: [`private-${account}`, 'shared'].map((name, id) => ({
          id, title: name, channel_name: name, channel_id: name, playlist_id: name,
          subscriber_count: 1, video_count: 1, downloaded_count: 1, item_count: 1, progress_percent: 100,
        })),
      },
    }));
    api.get.mockReset().mockImplementation(async () => ({ data: { extra_settings: structuredClone(saved[account]) } }));
    api.post.mockReset().mockImplementation(async (_url: string, body: { extra_settings: Extras }) => {
      const extras = structuredClone(body.extra_settings);
      writes.push({ owner: account, extras });
      saved[account] = extras;
      return { data: { config: { extra_settings: structuredClone(extras) } } };
    });
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
  });

  if (Page === PlaylistsPage) {
    it('keeps failed reads distinct from empty lists and retries a failed removal', async () => {
      api.list.mockRejectedValueOnce(new Error('lost'));
      await visit(A);
      expect(host.textContent).toContain('playlists.errors.loadFailed');
      expect(host.textContent).not.toContain('playlists.empty.title');
      const retry = () => [...host.querySelectorAll('button')].find(b => b.textContent === 'activity.retry')!;
      await act(async () => retry().click());
      expect(shown()).toEqual(['private-1', 'shared']);
      api.delete.mockReset().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({});
      await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="playlistCard.actions.removePlaylist"]')!.click());
      expect(host.textContent).toContain('playlists.errors.removeFailed');
      api.list.mockResolvedValueOnce({ data: { next: null, data: [] } });
      await act(async () => retry().click());
      expect(api.delete.mock.calls).toEqual([['private-1'], ['private-1']]);
      expect(shown()).toEqual([]);
    });
  }

  if (Page === ChannelsPage) {
    const action = (key: string) => [...host.querySelectorAll('button')].find(b => b.textContent === key)!;

    it('distinguishes a failed list from an empty list and reloads on reconnect', async () => {
      api.list.mockRejectedValueOnce(new Error('offline'));
      await visit(A);
      expect(host.textContent).toContain('channels.errors.loadFailed');
      expect(host.textContent).not.toContain('channels.empty.title');
      await act(async () => { window.dispatchEvent(new Event('online')); });
      expect(shown()).toEqual(['private-1', 'shared']);
    });

    it('shows resume conflicts outside the dialog and reloads', async () => {
      api.list.mockResolvedValueOnce({ data: { next: null, data: [
        { channel_id: 'shared', channel_name: 'shared', auto_disabled: true, subscriber_count: 1, video_count: 1 },
      ] } });
      api.resume.mockRejectedValueOnce({ response: { status: 409 } });
      await visit(A);
      await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="channelCard.actions.resumeChannel"]')!.click());
      expect(host.textContent).toContain('channels.errors.resumeFailed');
      expect(api.list).toHaveBeenCalledTimes(2);
    });

    it('retries only unresolved removals after a partial batch and failed refresh', async () => {
      await visit(A);
      api.unsubscribe.mockReset().mockResolvedValueOnce({}).mockRejectedValueOnce(new Error('lost response'))
        .mockResolvedValueOnce({});
      api.list.mockRejectedValueOnce(new Error('offline'));
      await act(async () => action('channels.actions.select').click());
      await act(async () => action('channels.actions.selectAll').click());
      await act(async () => action('channels.actions.deleteSelected').click());
      expect(host.textContent).toContain('channels.errors.unsubscribeFailed');
      expect(host.textContent).toContain('channels.errors.loadFailed');
      expect(action('channels.actions.deleteSelected').disabled).toBe(true);
      api.list.mockResolvedValueOnce({ data: { next: null, data: [
        { channel_id: 'shared', channel_name: 'shared', subscriber_count: 1, video_count: 1 },
      ] } });
      await act(async () => { window.dispatchEvent(new Event('online')); });
      expect(shown()).toEqual(['shared']);
      await act(async () => action('channels.actions.deleteSelected').click());
      expect(api.unsubscribe.mock.calls).toEqual([['private-1'], ['shared'], ['shared']]);
    });

    it.each([
      [202, 'channels.messages.syncQueued'],
      [409, 'channels.messages.syncBusy'],
      [503, 'channels.errors.syncFailed'],
    ] as const)('syncs only the selected channel and reports %i without navigating', async (status, notice) => {
      await visit(A);
      let settle!: () => void;
      api.sync.mockReset().mockImplementation(() => new Promise((resolve, reject) => {
        settle = () => status === 202 ? resolve({ status }) : reject({ response: { status } });
      }));
      const controls = host.querySelectorAll<HTMLButtonElement>('button[aria-label="channelCard.actions.syncChannel"]');
      expect(controls).toHaveLength(2);
      await act(async () => controls[1].click());
      expect(api.sync).toHaveBeenCalledWith('shared');
      expect(controls[1].disabled).toBe(true);
      expect(controls[0].disabled).toBe(false);
      await act(async () => controls[1].click());
      await act(async () => settle());
      expect(api.sync).toHaveBeenCalledTimes(1);
      expect(host.textContent).toContain(notice);
      expect(host.querySelector('output')?.textContent).toBe('/');
    });
  }

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    localStorage.clear();
    vi.unstubAllGlobals();
  });

  it('does not copy A’s saved identifiers into B’s empty order on page mount', async () => {
    await visit(A);
    await drag();
    expect(saved[A][key]).toEqual(['shared', 'private-1']);
    expect(localStorage.getItem(key)).toBeNull();
    expect(localStorage.getItem(key + ':1')).toBe(JSON.stringify(saved[A][key]));
    await visit(B);
    expect(localStorage.getItem(key + ':1')).toBeNull();
    expect(writesForB()).toEqual([]);
    expect(saved[B]).toEqual({ preference: 'B' });
    expect(shown()).toEqual(['private-2', 'shared']);
    await visit(A);
    expect(shown()).toEqual(['shared', 'private-1']);
  });

  it('waits for B’s empty order before accepting edits and restores A on return', async () => {
    await visit(A);
    await drag();
    expect(shown()).toEqual(['shared', 'private-1']);
    expect(saved[A][key]).toEqual(['shared', 'private-1']);

    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    api.get.mockImplementationOnce(async () => {
      await pending;
      return { data: { extra_settings: { preference: 'B' } } };
    });
    await visit(B, true);
    await drag();
    expect(writesForB()).toEqual([]);
    await act(async () => release());
    expect(shown()).toEqual(['private-2', 'shared']);
    expect(reset()).toBeNull();
    expect(writesForB()).toEqual([]);

    await drag();
    const expected = { preference: 'B', [key]: ['shared', 'private-2'] };
    expect(writesForB()).toEqual([expected]);
    expect(saved[B]).toEqual(expected);
    await visit(A);
    expect(shown()).toEqual(['shared', 'private-1']);
  });

  it('honors B’s server order and resets only that account’s order', async () => {
    await visit(A);
    await drag();
    saved[B][key] = ['shared', 'private-2'];
    await visit(B);
    expect(shown()).toEqual(['shared', 'private-2']);
    expect(writesForB()).toEqual([]);
    localStorage.setItem(key + ':2', JSON.stringify(saved[B][key]));
    await act(async () => reset()!.click());
    expect(localStorage.getItem(key + ':2')).toBeNull();
    expect(shown()).toEqual(['private-2', 'shared']);
    expect(reset()).toBeNull();
    expect(writesForB()).toEqual([{ preference: 'B', [key]: null }]);
    await visit(A);
    expect(shown()).toEqual(['shared', 'private-1']);
    await visit(B);
    expect(shown()).toEqual(['private-2', 'shared']);
  });

  it('rolls back a failed save and never migrates the attempted order to B', async () => {
    saved[A][key] = ['shared', 'private-1'];
    await visit(A);
    api.post.mockRejectedValueOnce(new Error('save refused'));
    await drag();
    expect(api.post).toHaveBeenCalledWith('/user/config/', {
      extra_settings: { preference: 'A', [key]: ['private-1', 'shared'] },
    });
    expect(shown()).toEqual(['shared', 'private-1']);
    await visit(B);
    expect(writesForB()).toEqual([]);
    expect(saved[B]).toEqual({ preference: 'B' });
    expect(reset()).toBeNull();
    await visit(A);
    expect(shown()).toEqual(['shared', 'private-1']);
  });

  it('keeps the last confirmed order when reset fails and settings cannot reload', async () => {
    saved[A][key] = ['shared', 'private-1'];
    await visit(A);
    api.post.mockRejectedValueOnce(new Error('reset refused'));
    api.get.mockRejectedValueOnce(new Error('offline'));
    await act(async () => reset()!.click());
    expect(shown()).toEqual(['shared', 'private-1']);
    expect(localStorage.getItem(key + ':1')).toBe(JSON.stringify(saved[A][key]));
    await drag();
    expect(api.post).toHaveBeenCalledOnce();
    await visit(B);
    expect(writesForB()).toEqual([]);
    expect(shown()).toEqual(['private-2', 'shared']);
  });

  it('never uploads cached identifiers when settings are absent or explicitly reset', async () => {
    await visit(A);
    const obsolete = JSON.stringify(['shared', 'private-2']);
    localStorage.setItem(key, obsolete);
    for (const extra of [{}, { [key]: null }]) {
      localStorage.setItem(key + ':1', obsolete);
      saved[A] = extra;
      await act(async () => { await reload(); });
      expect(shown()).toEqual(['private-1', 'shared']);
      expect(reset()).toBeNull();
      expect(localStorage.getItem(key + ':1')).toBeNull();
    }
    expect(api.post).not.toHaveBeenCalled();
  });

  it('ignores drops after the browser changes owner and until a new account is verified', async () => {
    await visit(A);
    const previousDrop = drop;
    await visit(B);
    await act(async () => previousDrop({ active: { id: 'shared' }, over: { id: 'private-1' } }));
    localStorage.removeItem('soundwave_data_owner');
    await drag();
    await act(async () => { await reload(); });
    await drag();
    expect(api.post).not.toHaveBeenCalled();
    expect(saved[B]).toEqual({ preference: 'B' });
  });
});
