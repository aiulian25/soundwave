import { playbackKey } from '../utils/playbackKey';
/**
 * Smart Shuffle Hook - Avoids recently played songs in shuffle mode
 * Keeps track of play history and ensures better shuffle distribution
 */

import { useState, useCallback, useEffect, useRef } from 'react';
import type { Audio } from '../types';
import { dataOwner, pendingLogout, PLAY_HISTORY_KEY } from '../utils/accountData';

interface SmartShuffleOptions {
  accountId: number | null;
  historySize?: number; // Number of recently played songs to avoid
  enabled?: boolean;
}

const DEFAULT_HISTORY_SIZE = 10; // Avoid last 10 songs by default

export const useSmartShuffle = ({ accountId, historySize = DEFAULT_HISTORY_SIZE, enabled = true }: SmartShuffleOptions) => {
  const owner = accountId === null ? null : String(accountId);
  const ownsHistory = useCallback(() =>
    owner !== null && owner === dataOwner() && !pendingLogout(), [owner]);
  const [playHistory, setPlayHistory] = useState<(string | number)[]>([]);
  const historyRef = useRef<(string | number)[]>([]);

  // The app survives logout. Replace both copies even when the new owner has no history.
  useEffect(() => {
    let recent: (string | number)[] = [];
    if (ownsHistory()) {
      try {
        const saved = JSON.parse(localStorage.getItem(PLAY_HISTORY_KEY) ?? '[]');
        if (Array.isArray(saved)) recent = saved.slice(-historySize);
      } catch (e) {
        console.error('Failed to load play history:', e);
      }
    }
    historyRef.current = recent;
    setPlayHistory(recent);
  }, [ownsHistory, historySize]);

  // Only an explicit play can write history. A delayed effect must never recreate a cleared key.
  const addToHistory = useCallback((audioId: number | string) => {
    if (!ownsHistory()) return;
    const recent = [...historyRef.current.filter(id => id !== audioId), audioId].slice(-historySize);
    historyRef.current = recent;
    setPlayHistory(recent);
    try {
      localStorage.setItem(PLAY_HISTORY_KEY, JSON.stringify(recent));
    } catch (e) {
      console.error('Failed to save play history:', e);
    }
  }, [ownsHistory, historySize]);

  const clearHistory = useCallback(() => {
    if (!ownsHistory()) return;
    historyRef.current = [];
    setPlayHistory([]);
    localStorage.removeItem(PLAY_HISTORY_KEY);
  }, [ownsHistory]);

  // Get smart shuffled next track from a queue
  const getSmartShuffledNext = useCallback((
    queue: Audio[],
    currentIndex: number,
    excludeCurrentTrack: boolean = true
  ): { audio: Audio; index: number } | null => {
    if (!queue || queue.length === 0) return null;
    if (queue.length === 1) return { audio: queue[0], index: 0 };

    // Get available tracks (not in recent history)
    const currentHistory = historyRef.current;
    let availableTracks = queue.map((audio, index) => ({ audio, index }));

    // Exclude current track if requested
    if (excludeCurrentTrack && currentIndex >= 0) {
      availableTracks = availableTracks.filter(t => t.index !== currentIndex);
    }

    if (enabled && currentHistory.length > 0) {
      // Filter out recently played tracks
      const notRecentlyPlayed = availableTracks.filter(
        t => !currentHistory.includes(playbackKey(t.audio))
      );

      // If we have non-recently-played tracks, prefer those
      if (notRecentlyPlayed.length > 0) {
        availableTracks = notRecentlyPlayed;
      }
      // Otherwise, fall back to all available tracks (excluding current)
    }

    if (availableTracks.length === 0) return null;

    // Randomly select from available tracks
    const randomIndex = Math.floor(Math.random() * availableTracks.length);
    return availableTracks[randomIndex];
  }, [enabled]);

  // Generate a smart shuffled queue
  const generateSmartShuffledQueue = useCallback((
    originalQueue: Audio[],
    startWithAudio?: Audio
  ): Audio[] => {
    if (!originalQueue || originalQueue.length === 0) return [];
    if (originalQueue.length === 1) return [...originalQueue];

    const currentHistory = historyRef.current;
    const result: Audio[] = [];
    const remaining = [...originalQueue];

    // If we have a start audio, put it first
    if (startWithAudio) {
      const startIndex = remaining.findIndex(a => playbackKey(a) === playbackKey(startWithAudio));
      if (startIndex !== -1) {
        result.push(remaining.splice(startIndex, 1)[0]);
      }
    }

    // Smart shuffle the rest
    while (remaining.length > 0) {
      let selectedIndex: number;

      if (enabled && currentHistory.length > 0) {
        // Find tracks not in recent history
        const notRecentIndices = remaining
          .map((audio, index) => ({ audio, index }))
          .filter(t => !currentHistory.includes(playbackKey(t.audio)))
          .map(t => t.index);

        if (notRecentIndices.length > 0) {
          // Prefer non-recently played tracks
          selectedIndex = notRecentIndices[Math.floor(Math.random() * notRecentIndices.length)];
        } else {
          // Fall back to random
          selectedIndex = Math.floor(Math.random() * remaining.length);
        }
      } else {
        // Standard random shuffle
        selectedIndex = Math.floor(Math.random() * remaining.length);
      }

      result.push(remaining.splice(selectedIndex, 1)[0]);
    }

    return result;
  }, [enabled]);

  return {
    playHistory,
    addToHistory,
    clearHistory,
    getSmartShuffledNext,
    generateSmartShuffledQueue,
  };
};
