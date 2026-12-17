import { useCallback, useEffect, useState } from 'react';

type FavoriteListener = (audioId: number, isFavorite: boolean) => void;
const listeners = new Set<FavoriteListener>();

/** Publish only saves confirmed by the player, including its related tracks. */
export function reportFavoriteEdit(audioId: number, isFavorite: boolean) {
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
