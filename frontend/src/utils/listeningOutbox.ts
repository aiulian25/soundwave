/**
 * Listening events are stored before they are sent and removed only once the server has answered,
 * so an offline play or a failed request is delivered later, with its original time. The event id
 * is what lets the server count a retry once.
 */

import { statsAPI } from '../api/client';
import { captureAccountRequest, dataOwner } from './accountRequests';
import type { Achievement } from '../types';
import type { FinishedPlay } from './listeningTracker';
import { offlineStorage } from './offlineStorage';

type AchievementsListener = (achievements: Achievement[]) => void;
type Delivery = 'done' | 'retry' | 'pause';

const failureListeners = new Set<(owner: string | null) => void>();

/** Report the account with waiting plays, or null after a clean pass. */
export function watchListeningFailures(listener: (owner: string | null) => void): () => void {
  failureListeners.add(listener);
  return () => failureListeners.delete(listener);
}

interface OutboxEvent extends FinishedPlay {
  event_id: string;
  occurred_at: string;
  owner: string | null;
}

// Answers that will never change on retry, such as a track deleted in the meantime.
const PERMANENT_REJECTIONS = new Set([400, 404]);
const UUID_V4_VERSION_NIBBLE = 0x40;
const UUID_VARIANT_BITS = 0x80;

/** crypto.randomUUID is limited to secure contexts, and this app also runs over plain LAN http. */
function newEventId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | UUID_V4_VERSION_NIBBLE;
  bytes[8] = (bytes[8] & 0x3f) | UUID_VARIANT_BITS;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

async function deliver(event: OutboxEvent, onAchievements?: AchievementsListener): Promise<Delivery> {
  const account = captureAccountRequest();
  const { owner, ...body } = event;
  if (!account || owner !== account.owner) return 'pause';
  try {
    const response = await statsAPI.recordListening(body);
    if (!account.isCurrent()) return 'pause';
    if (response.data?.new_achievements?.length) onAchievements?.(response.data.new_achievements);
    return 'done';
  } catch (error: any) {
    if (!account.isCurrent()) return 'pause';
    const status = error.response?.status;
    if (PERMANENT_REJECTIONS.has(status)) return 'done';
    // One track can cause a server error. Network, authentication and rate-limit
    // failures affect the whole queue, so wait for the next flush in those cases.
    return status >= 500 && status < 600 ? 'retry' : 'pause';
  }
}

let flushing = false;
let pendingFlush: { listener?: AchievementsListener } | null = null;

async function flushOnce(onAchievements?: AchievementsListener): Promise<void> {
  const owner = dataOwner();
  const events: OutboxEvent[] = await offlineStorage.getListeningEvents();
  events.sort((first, second) => first.occurred_at.localeCompare(second.occurred_at));

  let failed = false;
  for (const event of events) {
    if (dataOwner() !== owner) return;
    if (event.owner === owner) {
      const result = await deliver(event, onAchievements);
      if (dataOwner() !== owner || result === 'pause') return;
      if (result === 'retry') {
        if (!failed) failureListeners.forEach((listener) => listener(owner));
        failed = true;
        continue;
      }
    }
    await offlineStorage.removeListeningEvent(event.event_id);
  }
  if (!failed && dataOwner() === owner) failureListeners.forEach((listener) => listener(null));
}

/** Try each waiting play once per pass, oldest first, retaining failed plays in place. */
export async function flushListeningEvents(onAchievements?: AchievementsListener): Promise<void> {
  pendingFlush = { listener: onAchievements };
  if (flushing) return;

  flushing = true;
  try {
    while (pendingFlush) {
      const { listener } = pendingFlush;
      pendingFlush = null;
      await flushOnce(listener);
    }
  } catch (error) {
    console.error('[Listening] Could not deliver waiting events:', error);
  } finally {
    flushing = false;
  }
}

export async function recordListeningEvent(play: FinishedPlay, onAchievements?: AchievementsListener): Promise<void> {
  const event: OutboxEvent = {
    ...play,
    event_id: newEventId(),
    occurred_at: new Date().toISOString(),
    owner: dataOwner(),
  };
  try {
    await offlineStorage.saveListeningEvent(event);
  } catch (error) {
    console.error('[Listening] Could not store event, sending it once:', error);
    await deliver(event, onAchievements);
    return;
  }
  await flushListeningEvents(onAchievements);
}
