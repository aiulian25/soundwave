// Requests to subscribe that the server accepted and a worker has yet to settle. They are kept
// in this browser so a reload can pick them up, and cleared with the account's other data.

export type SubscriptionKind = 'playlist' | 'channel';
export type SubscriptionState = 'pending' | 'created' | 'already_present' | 'limit_reached' | 'failed' | 'unknown';

export interface PendingSubscription {
  requestId: string;
  kind: SubscriptionKind;
  link: string;
  requestedAt: number;
}

export const SUBSCRIPTION_REQUESTS_KEY = 'soundwave_subscription_requests';
/** Fired when a request is added, so the follow-up starts without waiting for a reload. */
export const SUBSCRIPTION_TRACKED_EVENT = 'soundwave:subscription-tracked';
/** Fired when a request reaches its end, so open lists can reload. */
export const SUBSCRIPTION_SETTLED_EVENT = 'soundwave:subscription-settled';

export function pendingSubscriptions(): PendingSubscription[] {
  try {
    const stored = JSON.parse(localStorage.getItem(SUBSCRIPTION_REQUESTS_KEY) ?? '[]');
    return Array.isArray(stored) ? stored : [];
  } catch {
    return [];
  }
}

const keep = (requests: PendingSubscription[]) =>
  localStorage.setItem(SUBSCRIPTION_REQUESTS_KEY, JSON.stringify(requests));

/** Remembers an accepted request. A response without an id (an older server) leaves nothing to follow. */
export function trackSubscription(request: { requestId?: string; kind: SubscriptionKind; link: string }): void {
  if (!request.requestId) return;
  const tracked = { requestId: request.requestId, kind: request.kind, link: request.link, requestedAt: Date.now() };
  keep([...pendingSubscriptions(), tracked]);
  window.dispatchEvent(new Event(SUBSCRIPTION_TRACKED_EVENT));
}

export function forgetSubscription(requestId: string): void {
  keep(pendingSubscriptions().filter((request) => request.requestId !== requestId));
}
