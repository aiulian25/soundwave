/**
 * Hook for intelligent audio prefetching
 * Automatically prefetches upcoming tracks based on queue position and network quality.
 */

import { useEffect, useRef, useCallback } from 'react';
import { captureAccountRequest } from '../utils/accountRequests';
import { audioCache } from '../utils/audioCache';
import { Audio } from '../types';

interface UseIntelligentPrefetchOptions {
  accountId: number | null;
  enabled: boolean;
  queue: Audio[];
  currentIndex: number;
  currentAudio: Audio | null;
  isPlaying: boolean;
  shuffleEnabled?: boolean;
}

export function useIntelligentPrefetch({
  accountId,
  enabled,
  queue,
  currentIndex,
  shuffleEnabled = false,
}: UseIntelligentPrefetchOptions) {
  const latestQueue = useRef(queue);
  useEffect(() => { latestQueue.current = queue; }, [queue]);

  // Excellent connections warm up to three successors. Shuffle may also sample the rest.
  const candidates = shuffleEnabled && queue.length > 5 ? queue : queue.slice(currentIndex + 1, currentIndex + 4);
  const selection = JSON.stringify(candidates.map(track => [track.id, track.youtube_id, track.file_path]));

  // Drop the legacy audio blob database once on initialization.
  useEffect(() => {
    if (enabled) {
      audioCache.init().catch(console.error);
    }
  }, [enabled]);

  useEffect(() => {
    if (!enabled || accountId === null || currentIndex < 0 || !latestQueue.current.length) return;
    const account = captureAccountRequest();
    if (!account || account.owner !== String(accountId)) return;

    let cancelled = false;
    const current = () => !cancelled && account.isCurrent();
    const timeoutId = setTimeout(() => {
      if (current()) void audioCache.prefetchUpcoming(latestQueue.current, currentIndex, shuffleEnabled, current);
    }, 2000);
    return () => {
      clearTimeout(timeoutId);
      cancelled = true;
    };
  }, [enabled, accountId, selection, currentIndex, shuffleEnabled]);

  // Manually trigger prefetch for a specific track
  const prefetchTrack = useCallback(async (audio: Audio): Promise<void> => {
    if (!enabled) return;
    return audioCache.prefetchTrack(audio, 'high');
  }, [enabled]);

  // Cache statistics (evictable casual stream cache)
  const getCacheStats = useCallback(async () => {
    return audioCache.getCacheStats();
  }, []);

  // Clear the casual stream cache
  const clearCache = useCallback(async () => {
    return audioCache.clearCache();
  }, []);

  return {
    prefetchTrack,
    getCacheStats,
    clearCache,
  };
}
