/**
 * Audio caching coordinator.
 *
 * Source of truth for offline audio is the **Service Worker Cache Storage** (see
 * public/service-worker.js), not IndexedDB:
 *   - STREAM_CACHE (evictable) — casual + prefetched /media/ streams.
 *   - AUDIO_CACHE  (pinned)    — "Make available offline" /download/ tracks.
 *
 * This module no longer stores audio Blobs in IndexedDB; it warms the SW caches and
 * answers offline-availability + stats questions against them. The legacy IndexedDB
 * blob store is deleted on init.
 */

import { Audio } from '../types';
import { captureAccountRequest } from './accountRequests';
import { downloadFilename } from './exportFilename';
import { getNetworkInfo, shouldPrefetch, getPrefetchCount, apiBackoffs } from './networkQuality';

// Legacy IndexedDB database (audio blobs) — deleted on init; kept here only so we can
// drop it from users upgrading from the IndexedDB-backed cache.
const LEGACY_DB_NAME = 'soundwave-audio-cache';

// MUST match the cache names in public/service-worker.js — the SW owns these Cache
// Storage buckets for pinned downloads and casual streams.
const SW_AUDIO_CACHE_NAME = 'soundwave-audio-v3'; // PINNED downloads
const SW_STREAM_CACHE_NAME = 'soundwave-stream-v1'; // EVICTABLE casual + prefetched streams
const SW_API_CACHE_NAME = 'soundwave-api-v3';
const PINNED_TRACK_ID_RE = /\/api\/audio\/([^/]+)\/download\/?$/;
const VERSIONED_DOWNLOAD_RE = /^\/api\/v1\/audio\/([^/]+)\/download\/?$/;

export interface StoredDownload {
  cacheName: typeof SW_AUDIO_CACHE_NAME | typeof SW_API_CACHE_NAME;
  request: Request;
  youtubeId: string;
  filename?: string;
  bytes: number;
  playlistPin: boolean;
}

// Cache configuration (surfaced to the settings UI).
const CACHE_CONFIG = {
  maxCacheSize: 500 * 1024 * 1024, // 500MB — mirrors the SW STREAM_CACHE byte budget
  // Cap concurrent prefetches so we never warm several large streams at once.
  maxConcurrentPrefetch: 1,
};

class AudioCacheManager {
  private prefetchingInProgress: Set<string> = new Set();
  private initialized = false;

  /**
   * Initialise: drop the legacy IndexedDB blob store.
   */
  async init(): Promise<void> {
    if (this.initialized) return;
    this.initialized = true;
    this.deleteLegacyDatabase();
    console.log('[AudioCache] Initialized (Service Worker cache as source of truth)');
  }

  /** Remove the obsolete IndexedDB audio-blob database from prior versions. */
  private deleteLegacyDatabase(): void {
    try {
      if (typeof indexedDB !== 'undefined') {
        indexedDB.deleteDatabase(LEGACY_DB_NAME);
      }
    } catch {
      // Best-effort cleanup; ignore failures.
    }
  }

  /**
   * Build the same /media/ URL the Player streams for a track with a known file_path.
   * Returns null when the track has no file_path (must resolve via the /player/ API).
   */
  private buildDirectUrl(audio: Audio): string | null {
    if (!audio.file_path) return null;
    const encodedPath = audio.file_path.split('/').map((part) => encodeURIComponent(part)).join('/');
    return `/media/${encodedPath}`;
  }

  /** Whether a casual/prefetched stream URL is already in the SW STREAM_CACHE. */
  private async isStreamCached(url: string): Promise<boolean> {
    try {
      if (!('caches' in window)) return false;
      const cache = await caches.open(SW_STREAM_CACHE_NAME);
      return !!(await cache.match(url));
    } catch {
      return false;
    }
  }

  /**
   * Post a message to the active Service Worker and await its reply (via MessageChannel).
   * Resolves false if there is no controller or the SW doesn't answer in time.
   */
  private postToServiceWorker(message: unknown, timeoutMs = 30000): Promise<boolean> {
    return new Promise((resolve) => {
      const controller = navigator.serviceWorker?.controller;
      if (!controller) {
        resolve(false);
        return;
      }
      const channel = new MessageChannel();
      const timer = setTimeout(() => resolve(false), timeoutMs);
      channel.port1.onmessage = (event) => {
        clearTimeout(timer);
        resolve(!!(event.data && event.data.success));
      };
      controller.postMessage(message, [channel.port2]);
    });
  }

  /**
   * Prefetch a track in the background by warming the Service Worker STREAM_CACHE.
   * Network-aware: respects connection quality and save-data mode. No audio bytes pass
   * through the JS heap — the SW fetches and caches the stream itself.
   */
  async prefetchTrack(audio: Audio, priority: 'high' | 'normal' | 'low' = 'normal', current = () => true): Promise<void> {
    const youtubeId = audio.youtube_id;

    // Skip local files (no youtube_id)
    if (!youtubeId) return;

    // Network quality check - skip prefetching on slow connections (unless high priority)
    if (priority !== 'high' && !shouldPrefetch()) {
      const networkInfo = getNetworkInfo();
      console.log(`[AudioCache] Skipping prefetch due to network: ${networkInfo.quality}, saveData: ${networkInfo.isSaveData}`);
      return;
    }

    // Check backoff state for prefetch failures
    if (!apiBackoffs.prefetch.shouldAttempt()) {
      console.log(`[AudioCache] Skipping prefetch due to backoff (failures: ${apiBackoffs.prefetch.getFailureCount()})`);
      return;
    }

    // Skip if being prefetched, or if too many are already in flight.
    if (this.prefetchingInProgress.has(youtubeId)) return;
    if (this.prefetchingInProgress.size >= CACHE_CONFIG.maxConcurrentPrefetch) return;

    // Reserve before the first await so concurrent callers see both the ID and the occupied slot.
    this.prefetchingInProgress.add(youtubeId);
    try {
      // Already durably available (pinned) — nothing to prefetch.
      if (await this.isAvailableOffline(youtubeId) || !current()) return;

      const networkInfo = getNetworkInfo();
      console.log(`[AudioCache] Prefetching (${priority}, network: ${networkInfo.quality}): ${audio.title}`);

      // Resolve the exact URL the Player will stream: the direct /media/ URL when we know
      // the file_path, otherwise the /player/ API's stream_url.
      let streamUrl = this.buildDirectUrl(audio);
      if (!streamUrl) {
        const response = await fetch(`/api/audio/${youtubeId}/player/`, { credentials: 'include' });
        if (!current()) return;
        if (!response.ok) {
          apiBackoffs.prefetch.recordFailure();
          throw new Error('Failed to get stream URL');
        }
        const data = await response.json();
        if (!current()) return;
        streamUrl = data.stream_url;
        if (!streamUrl) throw new Error('No stream URL returned');
      }

      // Already cached as a casual stream? Done.
      const cached = await this.isStreamCached(streamUrl);
      if (!current()) return;
      if (cached) {
        apiBackoffs.prefetch.recordSuccess();
        return;
      }

      // Have the SW fetch + cache the stream into the evictable STREAM_CACHE.
      const ok = await this.postToServiceWorker({ type: 'PREFETCH_STREAM', url: streamUrl });
      if (!current()) return;
      if (ok) {
        apiBackoffs.prefetch.recordSuccess();
      } else {
        apiBackoffs.prefetch.recordFailure();
      }
    } catch (error) {
      console.error(`[AudioCache] Failed to prefetch ${audio.title}:`, error);
    } finally {
      this.prefetchingInProgress.delete(youtubeId);
    }
  }

  /**
   * Intelligent prefetch based on queue position and network quality.
   */
  async prefetchUpcoming(queue: Audio[], currentIndex: number, shuffleEnabled: boolean = false, current = () => true): Promise<void> {
    if (queue.length === 0) return;

    // Get network-aware prefetch count
    const networkPrefetchCount = getPrefetchCount();
    const networkInfo = getNetworkInfo();

    // Skip all prefetching on poor connections or save-data mode
    if (networkPrefetchCount === 0) {
      console.log(`[AudioCache] Skipping prefetch - poor network (${networkInfo.quality}) or save-data enabled`);
      return;
    }

    console.log(`[AudioCache] Prefetching ${networkPrefetchCount} tracks (network: ${networkInfo.quality})`);

    const tracksToPrefetch: Audio[] = [];

    // Prefetch next N tracks based on network quality
    for (let i = 1; i <= networkPrefetchCount; i++) {
      const nextIndex = currentIndex + i;
      if (nextIndex < queue.length) {
        tracksToPrefetch.push(queue[nextIndex]);
      }
    }

    // Repeated positions can leave no extra track to warm, even in a long queue.
    if (shuffleEnabled && queue.length > 5 && tracksToPrefetch.length > 0 && networkInfo.quality === 'excellent') {
      const upcomingIds = new Set(tracksToPrefetch.map(track => track.id));
      const candidates = queue.filter((track, index) => index !== currentIndex && !upcomingIds.has(track.id));
      if (candidates.length > 0) {
        tracksToPrefetch.push(candidates[Math.floor(Math.random() * candidates.length)]);
      }
    }

    // Always prefetch one track at a time. Higher-quality networks just prefetch more.
    const fastNetwork = networkInfo.quality === 'excellent' || networkInfo.quality === 'good';
    for (let i = 0; i < tracksToPrefetch.length; i++) {
      const priority = fastNetwork ? (i === 0 ? 'high' : i < 2 ? 'normal' : 'low') : 'high';
      if (!current()) return;
      await this.prefetchTrack(tracksToPrefetch[i], priority, current);
    }
  }

  /**
   * Cache statistics for the (evictable) casual stream cache — what the settings UI shows
   * and the "clear cache" button manages. Pinned downloads are managed per-playlist.
   */
  async getCacheStats(): Promise<{ count: number; totalSize: number | null }> {
    if (!window.caches) throw new Error('Cache Storage unavailable');
    const cache = await caches.open(SW_STREAM_CACHE_NAME);
    const keys = await cache.keys();
    let totalSize = 0;
    for (const req of keys) {
      const length = (await cache.match(req))?.headers.get('content-length');
      if (!length || !/^\d+$/.test(length)) return { count: keys.length, totalSize: null };
      totalSize += Number(length);
      if (!Number.isSafeInteger(totalSize)) return { count: keys.length, totalSize: null };
    }
    return { count: keys.length, totalSize };
  }


  /**
   * Clear the casual stream cache (does not touch pinned "available offline" downloads).
   */
  async clearCache(): Promise<void> {
    if (!window.caches) throw new Error('Cache Storage unavailable');
    // A false result means the bucket was already absent. Rejections reach the caller.
    await caches.delete(SW_STREAM_CACHE_NAME);
  }

  /**
   * Whether a track is durably available offline.
   *
   * Asks the Service Worker **download** cache every time (tracks the user explicitly
   * "Made available offline"), never a remembered answer, because the browser can evict it
   * and other tabs can clear it. Casual/prefetched streams in STREAM_CACHE are deliberately
   * NOT counted: they are LRU-evictable, so a merely-prefetched track must not report as
   * durably "available offline".
   */
  async isAvailableOffline(youtubeId: string): Promise<boolean> {
    try {
      if ('caches' in window) {
        const cache = await caches.open(SW_AUDIO_CACHE_NAME);
        return !!(await cache.match(`/api/audio/${youtubeId}/download/`));
      }
    } catch {
      // Ignore errors — treat as not-offline.
    }
    return false;
  }

  /** Every track whose audio is in the download cache right now. */
  async pinnedTrackIds(): Promise<Set<string>> {
    if (!('caches' in window)) return new Set();

    const cache = await caches.open(SW_AUDIO_CACHE_NAME);
    const keys = await cache.keys();
    const trackIds = keys.map((request) => request.url.match(PINNED_TRACK_ID_RE)?.[1]);
    return new Set(trackIds.filter((id): id is string => Boolean(id)));
  }

  /** Only Offline Manager needs sizes. Keep playback and playlist checks keys-only. */
  async storedDownloads(): Promise<StoredDownload[]> {
    if (!('caches' in window)) return [];

    const downloads: StoredDownload[] = [];
    // Older workers cached /api/v1/ files alongside API metadata. These extra
    // copies don't satisfy a playlist's normal /api/audio/ playback URL.
    for (const cacheName of [SW_AUDIO_CACHE_NAME, SW_API_CACHE_NAME] as const) {
      const cache = await caches.open(cacheName);
      for (const request of await cache.keys()) {
        const { pathname } = new URL(request.url);
        const pin = cacheName === SW_AUDIO_CACHE_NAME && pathname.match(PINNED_TRACK_ID_RE);
        const youtubeId = (pin || pathname.match(VERSIONED_DOWNLOAD_RE))?.[1];
        if (!youtubeId) continue;
        const response = await cache.match(request);
        if (!response) continue; // Evicted since keys().
        const length = response.headers.get('content-length');
        // Measure older entries with no usable length one at a time.
        const bytes = length && /^\d+$/.test(length) && !response.headers.has('content-encoding')
          ? Number(length) : (await response.blob()).size;
        downloads.push({
          cacheName, request, youtubeId, bytes, playlistPin: Boolean(pin),
          filename: downloadFilename(response.headers.get('content-disposition') ?? undefined),
        });
      }
    }
    return downloads;
  }

  async removeStoredDownload(download: StoredDownload): Promise<void> {
    const cache = await caches.open(download.cacheName);
    // A legacy response can vary by request headers, even for the same URL.
    await cache.delete(download.request);
  }

  async forgetLyricsResponse(youtubeId: string, account = captureAccountRequest()): Promise<void> {
    if (!('caches' in window)) return;

    const cache = await caches.open(SW_API_CACHE_NAME);
    if (!account?.isCurrent()) return;
    await cache.delete(`/api/audio/${youtubeId}/lyrics/`);
  }
}

// Singleton instance
export const audioCache = new AudioCacheManager();

// Export configuration for settings UI
export const AUDIO_CACHE_CONFIG = CACHE_CONFIG;
