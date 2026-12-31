import { useCallback, useEffect, useLayoutEffect, useState } from 'react';
import type { Audio } from '../types';
import { audioAPI } from '../api/client';

type FavoriteListener = (audioId: number, isFavorite: boolean) => void;
const listeners = new Set<FavoriteListener>();

function reportFavoriteEdit(audioId: number, isFavorite: boolean) {
  listeners.forEach(listener => listener(audioId, isFavorite));
}

/** Keep edits newer than a mounted list's snapshot. A fresh list starts from the server. */
export function useFavoriteEdits() {
  const [edits, setEdits] = useState<ReadonlyMap<number, boolean>>(() => new Map());
  useEffect(() => {
    const record: FavoriteListener = (id, saved) => setEdits(previous => new Map(previous).set(id, saved));
    listeners.add(record);
    return () => { listeners.delete(record); };
  }, []);
  const reset = useCallback(() => setEdits(new Map()), []);
  return { edits, reset };
}

type TrackUpdate = (track: Audio) => Audio;
const subscribers = new Set<(update: TrackUpdate) => void>();

export function useTrackEdits(listener: (update: TrackUpdate) => void) {
  useLayoutEffect(() => {
    subscribers.add(listener);
    return () => { subscribers.delete(listener); };
  }, [listener]);
}

export function reportTrackEdit(id: number, youtubeId: string, patch: { rating: number } | { is_favorite: boolean }) {
  const update = (track: Audio) => track.id === id && track.youtube_id === youtubeId
    ? { ...track, ...patch } : track;
  subscribers.forEach(listener => listener(update));
  if ('is_favorite' in patch) reportFavoriteEdit(id, patch.is_favorite);
}

// A lost response may follow a committed change. Never retry a toggle.
export async function saveTrackField<T>(
  youtubeId: string, save: () => Promise<{ data: Partial<Audio> }>,
  read: (data: Partial<Audio>) => T | undefined,
): Promise<T> {
  try {
    const value = read((await save()).data);
    if (value !== undefined) return value;
  } catch {
    // Resolve an ambiguous save with one authoritative read below.
  }
  const saved = read((await audioAPI.get(youtubeId)).data);
  if (saved === undefined) throw new Error('Missing saved track field');
  return saved;
}

export function saveFavorite(youtubeId: string) {
  return saveTrackField(youtubeId, () => audioAPI.toggleFavorite(youtubeId),
    data => typeof data.is_favorite === 'boolean' ? data.is_favorite : undefined);
}
