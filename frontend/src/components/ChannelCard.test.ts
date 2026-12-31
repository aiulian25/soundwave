import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: ChannelCard } = await import('./ChannelCard');

const RESUME = 'channelCard.actions.resumeChannel';
const REMOVE = 'channelCard.actions.removeChannel';
const SYNC = 'channelCard.actions.syncChannel';
const PAUSED_NOTICE = 'channelCard.autoDisabled.notice';

const channel = (autoDisabled: boolean) => ({
  id: 1,
  channel_id: 'UC_card',
  channel_name: 'Card channel',
  channel_thumbnail: '',
  subscribed: !autoDisabled,
  video_count: 0,
  subscriber_count: 0,
  downloaded_count: 0,
  last_refreshed: '2026-01-01T00:00:00Z',
  sync_status: autoDisabled ? 'failed' : 'success',
  status_display: '',
  error_message: '',
  active: !autoDisabled,
  auto_disabled: autoDisabled,
  progress_percent: 0,
});

describe('channel card', () => {
  let root: Root;
  let host: HTMLElement;
  const onResume = vi.fn();
  const onDelete = vi.fn();

  const show = async (autoDisabled: boolean, syncing = false) => {
    onResume.mockReset();
    onDelete.mockReset();
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
    await act(async () => {
      root.render(createElement(ChannelCard, { channel: syncing ? { ...channel(false), sync_status: 'syncing' } : channel(autoDisabled),
        onSync: vi.fn(), onResume, onDelete }));
    });
  };
  const control = (label: string) => host.querySelector<HTMLElement>(`[aria-label="${label}"]`);

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
  });

  it('says a switched-off subscription is paused and offers to resume or remove it', async () => {
    await show(true);

    expect(host.textContent).toContain(PAUSED_NOTICE);
    expect(control(SYNC)).toBeNull();

    await act(async () => control(RESUME)!.click());
    await act(async () => control(REMOVE)!.click());

    expect(onResume).toHaveBeenCalledTimes(1);
    expect(onDelete).toHaveBeenCalledTimes(1);
  });

  it('disables sync for an active server job', async () => {
    await show(false, true);
    expect(control(SYNC)).toHaveProperty('disabled', true);
  });

  it('offers no resume on a working subscription', async () => {
    await show(false);

    expect(host.textContent).not.toContain(PAUSED_NOTICE);
    expect(control(RESUME)).toBeNull();
    expect(control(SYNC)).not.toBeNull();
  });
});
