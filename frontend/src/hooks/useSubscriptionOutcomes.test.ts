import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({ state: vi.fn() }));

vi.mock('../api/client', () => ({ subscriptionAPI: server }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { useSubscriptionOutcomes } = await import('./useSubscriptionOutcomes');
const { pendingSubscriptions, trackSubscription, SUBSCRIPTION_SETTLED_EVENT } = await import(
  '../utils/subscriptionRequests'
);

const LINK = 'https://www.youtube.com/@someone';
const LONGER_THAN_ANY_POLL_MS = 60_000;
const LONGER_THAN_THE_WAIT_MS = 11 * 60 * 1000;
const REQUEST = { requestId: 'request-1', kind: 'channel' as const, link: LINK };

describe('following up subscription requests', () => {
  let root: Root | null = null;
  const settled = vi.fn();
  const answer = (state: string) => server.state.mockResolvedValue({ data: { state } });

  function Watcher() {
    useSubscriptionOutcomes(settled);
    return null;
  }
  const mount = () =>
    act(async () => {
      root = createRoot(document.createElement('div'));
      root.render(createElement(Watcher));
    });
  const unmount = () =>
    act(async () => {
      root?.unmount();
      root = null;
    });
  const wait = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
    localStorage.clear();
    settled.mockReset();
    server.state.mockReset();
  });

  afterEach(async () => {
    await unmount();
    vi.useRealTimers();
  });

  it('asks the server nothing while no request is waiting', async () => {
    await mount();
    await wait(LONGER_THAN_ANY_POLL_MS);

    expect(server.state).not.toHaveBeenCalled();
  });

  it.each(['created', 'already_present', 'limit_reached', 'failed'])(
    'reports %s once and stops asking',
    async (state) => {
      answer('pending');
      await mount();
      await act(async () => trackSubscription(REQUEST));
      await wait(LONGER_THAN_ANY_POLL_MS);
      expect(settled).not.toHaveBeenCalled();
      const announced = vi.fn();
      window.addEventListener(SUBSCRIPTION_SETTLED_EVENT, announced);

      answer(state);
      await wait(LONGER_THAN_ANY_POLL_MS);
      const callsWhenSettled = server.state.mock.calls.length;
      await wait(LONGER_THAN_ANY_POLL_MS);
      window.removeEventListener(SUBSCRIPTION_SETTLED_EVENT, announced);

      expect(settled.mock.calls).toEqual([[expect.objectContaining(REQUEST), state]]);
      expect(announced).toHaveBeenCalledTimes(1);
      expect(server.state.mock.calls.length).toBe(callsWhenSettled);
      expect(pendingSubscriptions()).toEqual([]);
    },
  );

  it('picks a waiting request up again after a reload', async () => {
    answer('pending');
    await mount();
    await act(async () => trackSubscription(REQUEST));
    await wait(LONGER_THAN_ANY_POLL_MS);
    await unmount();

    answer('created');
    await mount();
    await wait(LONGER_THAN_ANY_POLL_MS);

    expect(settled.mock.calls).toEqual([[expect.objectContaining(REQUEST), 'created']]);
  });

  it('keeps a request through a failed check', async () => {
    server.state.mockRejectedValue(new Error('offline'));
    await mount();
    await act(async () => trackSubscription(REQUEST));
    await wait(LONGER_THAN_ANY_POLL_MS);
    expect(settled).not.toHaveBeenCalled();

    answer('created');
    await wait(LONGER_THAN_ANY_POLL_MS);

    expect(settled).toHaveBeenCalledTimes(1);
  });

  it('gives up on a request that never finishes and says it does not know', async () => {
    answer('pending');
    await mount();
    await act(async () => trackSubscription(REQUEST));

    await wait(LONGER_THAN_THE_WAIT_MS);

    expect(settled.mock.calls).toEqual([[expect.objectContaining(REQUEST), 'unknown']]);
    expect(pendingSubscriptions()).toEqual([]);
  });
});
