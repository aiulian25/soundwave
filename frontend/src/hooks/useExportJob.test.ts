import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({ list: vi.fn(), get: vi.fn(), cancel: vi.fn() }));

vi.mock('../api/client', () => ({ exportJobAPI: server }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { useExportJob } = await import('./useExportJob');

const JOB_ID = 'job-1';
const PLAYLIST_ID = 'PL_exported';
const OTHER_PLAYLIST_ID = 'PL_other';
const LONGER_THAN_EVERY_RETRY_MS = 5 * 60 * 1000;
const ONE_POLL_MS = 2000;
const LONGEST_RETRY_DELAY_MS = 30_000;

const described = (status: string, tracksDone = 0) => ({
  data: { id: JOB_ID, status, tracks_done: tracksDone, tracks_total: 10, summary: {}, error: '' },
});
const unreachable = () => Promise.reject(new Error('network'));

describe('following a background export', () => {
  let root: Root | null = null;
  let hook: ReturnType<typeof useExportJob>;

  function Dialog({ playlistId, open }: { playlistId: string; open: boolean }) {
    hook = useExportJob(playlistId, open);
    return null;
  }
  const show = (playlistId = PLAYLIST_ID, open = true) =>
    act(async () => {
      root ??= createRoot(document.createElement('div'));
      root.render(createElement(Dialog, { playlistId, open }));
    });
  const wait = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  /** Each step lets React apply the last read before the next timer is due, as real time would. */
  const waitForEveryRetry = async () => {
    for (let elapsed = 0; elapsed < LONGER_THAN_EVERY_RETRY_MS; elapsed += LONGEST_RETRY_DELAY_MS) {
      await wait(LONGEST_RETRY_DELAY_MS);
    }
  };
  const follow = () => act(async () => hook.follow(JOB_ID));

  beforeEach(async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
    server.list.mockReset().mockResolvedValue({ data: { data: [] } });
    server.get.mockReset();
    server.cancel.mockReset().mockResolvedValue({});
    await show();
  });

  afterEach(async () => {
    await act(async () => {
      root?.unmount();
      root = null;
    });
    vi.useRealTimers();
  });

  it.each([false, true])('ignores an opening list after follow or discard (%s)', async discard => {
    let finish!: (value: unknown) => void;
    await show(PLAYLIST_ID, false);
    server.list.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await show();
    await follow();
    if (discard) await act(async () => hook.cancel());
    await act(async () => finish({ data: { data: discard ? [described('running').data] : [] } }));
    if (discard) expect(hook.job).toBeNull();
    else {
      expect(hook.job?.id).toBe(JOB_ID);
      server.get.mockResolvedValue(described('running', 3));
      await wait(ONE_POLL_MS);
      expect(hook.job?.tracks_done).toBe(3);
    }
  });

  it.each([false, true])('ignores a superseded cancel completion (refused=%s)', async refused => {
    await follow();
    let finish!: () => void;
    server.cancel.mockReturnValueOnce(new Promise((resolve, reject) => {
      finish = () => refused ? reject(new Error('late')) : resolve({});
    }));
    const cancel = hook.cancel();
    await act(async () => hook.follow('new'));
    await act(async () => { finish(); await cancel; });
    expect(hook.job?.id).toBe('new');
  });

  it('does not restore an overdue link from a list', async () => {
    await show(PLAYLIST_ID, false);
    const expires_at = new Date(Date.now() - 1).toISOString();
    server.list.mockResolvedValue({ data: { data: [{ ...described('ready').data, expires_at }] } });
    await show();
    expect(hook.job?.status).toBe('expired');
  });

  it('expires a ready result at the returned deadline without polling again', async () => {
    const expires_at = new Date(Date.now() + ONE_POLL_MS + 1000).toISOString();
    server.get.mockResolvedValue({ data: { ...described('ready', 10).data, expires_at } });
    await follow();
    await wait(ONE_POLL_MS);
    await wait(999);
    expect(hook.job?.status).toBe('ready');
    await wait(1);
    expect(hook.job?.status).toBe('expired');
    expect(server.get).toHaveBeenCalledOnce();
  });

  it('keeps an accepted export when the first status read fails, and recovers it', async () => {
    server.get.mockImplementation(unreachable);

    await follow();
    await wait(ONE_POLL_MS);
    expect(hook.isActive).toBe(true);
    expect(hook.job?.id).toBe(JOB_ID);

    server.get.mockResolvedValue(described('ready', 10));
    await waitForEveryRetry();

    expect(hook.job).toMatchObject({ id: JOB_ID, status: 'ready' });
    expect(hook.isActive).toBe(false);
  });

  it('goes on after a failed read between running and ready', async () => {
    server.get.mockResolvedValueOnce(described('running', 4)).mockImplementationOnce(unreachable);
    server.get.mockResolvedValue(described('ready', 10));

    await follow();
    await waitForEveryRetry();

    expect(hook.job).toMatchObject({ id: JOB_ID, status: 'ready', tracks_done: 10 });
    expect(hook.statusUnavailable).toBe(false);
  });

  it('stops asking after repeated failures, says so, and resumes on request', async () => {
    server.get.mockImplementation(unreachable);
    await follow();
    await waitForEveryRetry();
    const readsBeforeGivingUp = server.get.mock.calls.length;

    await waitForEveryRetry();
    expect(server.get.mock.calls.length).toBe(readsBeforeGivingUp);
    expect(hook.statusUnavailable).toBe(true);
    expect(hook.isActive).toBe(true);

    server.get.mockResolvedValue(described('ready', 10));
    await act(async () => hook.refresh());
    await wait(ONE_POLL_MS);

    expect(hook.statusUnavailable).toBe(false);
    expect(hook.job).toMatchObject({ id: JOB_ID, status: 'ready' });
  });

  it.each(['failed', 'expired'])('shows an export that ended as %s', async (status) => {
    server.get.mockResolvedValue(described(status));

    await follow();
    await wait(ONE_POLL_MS);

    expect(hook.job?.status).toBe(status);
    expect(hook.isActive).toBe(false);
  });

  it('stops reading once the dialog is closed, and ignores an answer that arrives afterwards', async () => {
    let answer = (_: unknown) => {};
    server.get.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    await follow();
    await wait(ONE_POLL_MS);

    await show(PLAYLIST_ID, false);
    await act(async () => answer(described('ready', 10)));
    const readsWhenClosed = server.get.mock.calls.length;
    await waitForEveryRetry();

    expect(hook.job?.status).not.toBe('ready');
    expect(server.get.mock.calls.length).toBe(readsWhenClosed);
  });

  it('drops the previous playlist\'s export when another playlist is shown', async () => {
    let answer = (_: unknown) => {};
    server.get.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    await follow();
    await wait(ONE_POLL_MS);

    await show(OTHER_PLAYLIST_ID);
    await act(async () => answer(described('ready', 10)));

    expect(hook.job).toBeNull();
    expect(server.list).toHaveBeenLastCalledWith(OTHER_PLAYLIST_ID);
  });

  it('finds a running export again when the dialog reopens', async () => {
    server.list.mockResolvedValue({ data: { data: [described('running', 3).data] } });

    await show(PLAYLIST_ID, false);
    await show(PLAYLIST_ID, true);

    expect(hook.job).toMatchObject({ id: JOB_ID, status: 'running' });
  });

  it('keeps the export and reports it when cancelling is refused', async () => {
    server.get.mockResolvedValue(described('running', 2));
    server.cancel.mockRejectedValue(new Error('refused'));
    await follow();
    await wait(ONE_POLL_MS);

    let refusal: unknown;
    await act(async () => {
      refusal = await hook.cancel().catch((error) => error);
    });

    expect(refusal).toBeInstanceOf(Error);
    expect(hook.job?.id).toBe(JOB_ID);
    expect(hook.isActive).toBe(true);
  });

  it('forgets a cancelled export even if an older status answer arrives late', async () => {
    let answer = (_: unknown) => {};
    server.get.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    await follow();
    await wait(ONE_POLL_MS);

    await act(async () => hook.cancel());
    await act(async () => answer(described('running', 9)));

    expect(hook.job).toBeNull();
    expect(server.cancel).toHaveBeenCalledWith(JOB_ID);
  });
});
