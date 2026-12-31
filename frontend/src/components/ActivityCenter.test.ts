import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({
  list: vi.fn(),
  status: vi.fn(),
  cookieHealth: vi.fn(),
  retry: vi.fn(),
  ignore: vi.fn(),
}));

vi.mock('../api/client', () => ({ downloadAPI: server }));
vi.mock('./CookieHealthNotice', () => ({ default: () => null }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: ActivityCenter } = await import('./ActivityCenter');

// The page size is the mock server's own; the interface never assumes one, so a small page keeps these tests quick.
const FEED_LIMIT = 20;
const OPEN = 'activity.tooltip';
const RETRY = 'activity.retry';
const DISMISS = 'activity.dismiss';
const RETRY_ALL = 'activity.retryAll';
const SHOW_MORE = 'activity.showMore';
const EMPTY = 'activity.empty';
const LOAD_ERROR = 'activity.error';
const OLD_PENDING_ID = 1;
const OLD_FAILED_ID = 2;
const FIRST_COMPLETED_ID = 1000;
const POLL_WAIT_MS = 60_000;

type Status = 'pending' | 'downloading' | 'failed' | 'completed';
const row = (id: number, status: Status) => ({ id, url: `https://example.test/${id}`, title: `Track ${id}`, status });
const rows = (count: number, status: Status, firstId: number) =>
  Array.from({ length: count }, (_, index) => row(firstId + index, status));
const NO_ROWS = { pending: [], downloading: [], failed: [], completed: [] };

describe('activity centre', () => {
  let root: Root;
  let host: HTMLElement;

  /** A server holding these rows, answering the way download/views.py does. */
  const serve = (queue: Partial<Record<Status, ReturnType<typeof row>[]>>) => {
    const stored = { ...NO_ROWS, ...queue };
    const page = (all: ReturnType<typeof row>[], offset = 0) => ({
      data: {
        data: all.slice(offset, offset + FEED_LIMIT),
        next_offset: all.length > offset + FEED_LIMIT ? offset + FEED_LIMIT : null,
      },
    });
    const newestFirst = () => [...stored.completed, ...stored.downloading, ...stored.pending, ...stored.failed].sort(
      (first, second) => second.id - first.id,
    );
    server.list.mockReset().mockImplementation(async (filter: string, offset?: number) =>
      page(filter === 'all' ? newestFirst() : stored[filter as Status], offset),
    );
    server.status.mockReset().mockImplementation(async () => ({
      data: {
        counts: {
          pending: stored.pending.length,
          downloading: stored.downloading.length,
          failed: stored.failed.length,
          completed: stored.completed.length,
        },
      },
    }));
    server.cookieHealth.mockReset().mockResolvedValue({ data: { state: 'working' } });
    server.retry.mockReset().mockResolvedValue({ data: {} });
    server.ignore.mockReset().mockResolvedValue({ data: {} });
  };

  const mount = async () => {
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
    await act(async () => {
      root.render(createElement(ActivityCenter));
    });
  };
  const labelled = (label: string) => [...document.querySelectorAll<HTMLElement>(`[aria-label="${label}"]`)];
  const button = (label: string) =>
    [...document.querySelectorAll('button')].find((candidate) => candidate.textContent === label);
  const open = () => act(async () => labelled(OPEN)[0].click());
  const badge = () => host.querySelector('.MuiBadge-badge')!.textContent;
  const shown = () => document.body.textContent ?? '';

  afterEach(() => {
    vi.useRealTimers();
    act(() => root.unmount());
    host.remove();
  });

  const twoOldJobsBehindAFullPage = {
    pending: [row(OLD_PENDING_ID, 'pending')],
    failed: [row(OLD_FAILED_ID, 'failed')],
    completed: rows(FEED_LIMIT, 'completed', FIRST_COMPLETED_ID),
  };

  it('refreshes a partially applied retry without replaying it after reconnect', async () => {
    const failed = rows(2, 'failed', 10);
    serve({ failed });
    await mount();
    await open();
    const online = vi.spyOn(navigator, 'onLine', 'get');
    try {
      server.retry.mockImplementationOnce(async () => {
        failed.shift();
        online.mockReturnValue(false);
        window.dispatchEvent(new Event('offline'));
        throw new Error('connection lost');
      });
      await act(async () => button(RETRY_ALL)!.click());
      expect(shown()).toContain('activity.actionFailed');
      expect(button(RETRY_ALL)?.disabled).toBe(true);
      online.mockReturnValue(true);
      await act(async () => { window.dispatchEvent(new Event('online')); });
      expect(shown()).not.toContain('Track 10');
      expect(shown()).toContain('Track 11');
      expect(button(RETRY_ALL)).toBeUndefined();
      expect((labelled(RETRY)[0] as HTMLButtonElement).disabled).toBe(false);
      expect(server.retry).toHaveBeenCalledTimes(1);
    } finally {
      online.mockRestore();
    }
  });

  it('reports dismissal failure independently of a successful refresh', async () => {
    serve({ failed: rows(1, 'failed', 10) });
    await mount();
    await open();
    server.ignore.mockRejectedValueOnce(new Error('failed'));
    const before = server.status.mock.calls.length;
    await act(async () => labelled(DISMISS)[0].click());
    expect(server.status.mock.calls.length).toBeGreaterThan(before);
    expect(shown()).toContain('activity.actionFailed');
    expect(shown()).not.toContain(LOAD_ERROR);
  });

  it('counts work that newer completions pushed off the first page', async () => {
    serve(twoOldJobsBehindAFullPage);
    await mount();

    expect(badge()).toBe('2');
  });

  it('lists that work and acts on the chosen job alone', async () => {
    serve(twoOldJobsBehindAFullPage);
    await mount();
    await open();

    expect(shown()).toContain(`Track ${OLD_PENDING_ID}`);
    expect(shown()).toContain(`Track ${OLD_FAILED_ID}`);

    await act(async () => labelled(RETRY)[0].click());
    expect(server.retry.mock.calls).toEqual([[OLD_FAILED_ID]]);
    await act(async () => labelled(DISMISS)[0].click());
    expect(server.ignore.mock.calls).toEqual([[OLD_FAILED_ID]]);
  });

  it('keeps refreshing while a job the first page does not show is still waiting', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    serve(twoOldJobsBehindAFullPage);
    await mount();
    await open();
    const callsAfterOpening = server.status.mock.calls.length;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_WAIT_MS);
    });

    expect(server.status.mock.calls.length).toBeGreaterThan(callsAfterOpening);
  });

  it('shows how many failures a bulk action covers and reaches the later pages', async () => {
    const failures = rows(FEED_LIMIT + 5, 'failed', 1);
    serve({ failed: failures, completed: rows(FEED_LIMIT, 'completed', FIRST_COMPLETED_ID) });
    await mount();
    await open();

    expect(badge()).toBe(String(failures.length));
    expect(shown()).toContain(String(failures.length));
    expect(button(RETRY_ALL)).toBeDefined();
    expect(shown()).not.toContain(`Track ${failures.length}`);

    await act(async () => button(SHOW_MORE)!.click());

    expect(shown()).toContain(`Track ${failures.length}`);
    expect(button(SHOW_MORE)).toBeUndefined();
  });

  it('does not ask for a status page when the first page already holds every job', async () => {
    serve({ pending: [row(OLD_PENDING_ID, 'pending')], completed: rows(3, 'completed', FIRST_COMPLETED_ID) });
    await mount();
    await open();

    expect(shown()).toContain(`Track ${OLD_PENDING_ID}`);
    expect(server.list.mock.calls.every(([filter]) => filter === 'all')).toBe(true);
  });

  it('says there is nothing when the queue is empty', async () => {
    serve({});
    await mount();
    await open();

    expect(badge()).toBe('0');
    expect(shown()).toContain(EMPTY);
  });

  it('reports a refresh that failed and recovers on the next one', async () => {
    serve(twoOldJobsBehindAFullPage);
    await mount();
    server.status.mockRejectedValueOnce(new Error('offline'));
    await open();
    expect(shown()).toContain(LOAD_ERROR);
    expect(shown()).not.toContain(EMPTY);

    await act(async () => labelled('activity.refresh')[0].click());

    expect(shown()).not.toContain(LOAD_ERROR);
    expect(shown()).toContain(`Track ${OLD_FAILED_ID}`);
  });
});
