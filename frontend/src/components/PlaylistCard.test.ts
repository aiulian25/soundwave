import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: PlaylistCard } = await import('./PlaylistCard');

const SYNC = 'playlistCard.actions.syncPlaylist';
const RECHECK = 'playlistCard.actions.forceRecheck';
const REMOVE = 'playlistCard.actions.removePlaylist';
const PLAYLIST = {
  id: 1,
  playlist_id: 'custom-0123456789ab',
  title: 'Mine',
  channel_name: '',
  thumbnail_url: '',
  item_count: 1,
  downloaded_count: 1,
  progress_percent: 100,
  sync_status: 'success',
  last_refresh: null,
};

describe('playlist card', () => {
  let root: Root;
  let host: HTMLElement;

  const show = async (callbacks: { isOnline?: boolean; onSync?: () => void; onForceRecheck?: () => void; onDelete?: () => void }) => {
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
    await act(async () => {
      root.render(createElement(PlaylistCard, { playlist: PLAYLIST, ...callbacks }));
    });
  };
  const control = (label: string) => host.querySelector<HTMLElement>(`[aria-label="${label}"]`);

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
  });

  it('offers neither sync nor recheck for a playlist that has no YouTube list, and still offers removal', async () => {
    await show({ onDelete: vi.fn() });

    expect(control(SYNC)).toBeNull();
    expect(control(RECHECK)).toBeNull();
    expect(control(REMOVE)).not.toBeNull();
  });

  it('hides server actions offline even if callbacks were supplied', async () => {
    await show({ isOnline: false, onSync: vi.fn(), onForceRecheck: vi.fn(), onDelete: vi.fn() });
    for (const label of [SYNC, RECHECK, REMOVE]) expect(control(label)).toBeNull();
  });

  it('offers both for a YouTube playlist and runs the chosen one', async () => {
    const onSync = vi.fn();
    const onForceRecheck = vi.fn();
    await show({ onSync, onForceRecheck });

    await act(async () => control(SYNC)!.querySelector('button')!.click());
    await act(async () => control(RECHECK)!.querySelector('button')!.click());

    expect(onSync).toHaveBeenCalledTimes(1);
    expect(onForceRecheck).toHaveBeenCalledTimes(1);
  });
});
