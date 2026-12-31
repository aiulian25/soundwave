import { useEffect, useRef } from 'react';
import { subscriptionAPI } from '../api/client';
import { getPollingInterval } from '../utils/networkQuality';
import {
  forgetSubscription,
  pendingSubscriptions,
  SUBSCRIPTION_SETTLED_EVENT,
  SUBSCRIPTION_TRACKED_EVENT,
  type PendingSubscription,
  type SubscriptionState,
} from '../utils/subscriptionRequests';

const BASE_CHECK_INTERVAL_MS = 4000;
// A worker normally answers in seconds. Past this the request is reported as not known,
// so a stuck worker cannot keep a browser asking for a day.
const GIVE_UP_AFTER_MS = 10 * 60 * 1000;
const STILL_WAITING: SubscriptionState = 'pending';
const NOT_KNOWN: SubscriptionState = 'unknown';

const canCheckNow = () => !document.hidden && navigator.onLine;
const waitedTooLong = (request: PendingSubscription) => Date.now() - request.requestedAt > GIVE_UP_AFTER_MS;

/** The request's final state, or null while it is still worth waiting for. */
async function settledState(request: PendingSubscription): Promise<SubscriptionState | null> {
  let state: SubscriptionState = STILL_WAITING;
  try {
    const response = await subscriptionAPI.state(request.requestId);
    state = response.data?.state ?? STILL_WAITING;
  } catch {
    state = STILL_WAITING; // A check that failed says nothing about the request.
  }
  if (state !== STILL_WAITING) return state;
  return waitedTooLong(request) ? NOT_KNOWN : null;
}

/**
 * Follows every accepted subscription request to its end and reports each one once. Asks the
 * server only while a request is waiting, and not while the tab is hidden or offline.
 */
export function useSubscriptionOutcomes(onSettled: (request: PendingSubscription, state: SubscriptionState) => void) {
  const onSettledRef = useRef(onSettled);
  onSettledRef.current = onSettled;

  useEffect(() => {
    let timer: number | null = null;
    let stopped = false;
    let checking = false;

    const stopTimer = () => {
      if (timer !== null) window.clearTimeout(timer);
      timer = null;
    };

    const check = async () => {
      stopTimer();
      if (stopped || checking || !canCheckNow()) return;
      checking = true;
      for (const request of pendingSubscriptions()) {
        const state = await settledState(request);
        if (stopped) return;
        if (state === null) continue;
        forgetSubscription(request.requestId);
        onSettledRef.current(request, state);
        window.dispatchEvent(new Event(SUBSCRIPTION_SETTLED_EVENT));
      }
      checking = false;
      if (pendingSubscriptions().length > 0) {
        timer = window.setTimeout(check, getPollingInterval(BASE_CHECK_INTERVAL_MS));
      }
    };

    check();
    window.addEventListener(SUBSCRIPTION_TRACKED_EVENT, check);
    document.addEventListener('visibilitychange', check);
    window.addEventListener('online', check);
    return () => {
      stopped = true;
      stopTimer();
      window.removeEventListener(SUBSCRIPTION_TRACKED_EVENT, check);
      document.removeEventListener('visibilitychange', check);
      window.removeEventListener('online', check);
    };
  }, []);
}
