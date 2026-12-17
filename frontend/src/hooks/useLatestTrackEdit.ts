import { useCallback, useEffect, useRef } from 'react';

/** One instance per field. Starting an edit supersedes only edits to that same track. */
export function useLatestTrackEdit() {
  const pending = useRef<Map<string, symbol> | null>(null);

  useEffect(() => () => { pending.current = null; }, []);

  return useCallback((youtubeId: string) => {
    const token = Symbol();
    pending.current ??= new Map();
    pending.current.set(youtubeId, token);
    // Both success and failure must own the latest request to change state.
    return () => pending.current?.get(youtubeId) === token && pending.current.delete(youtubeId);
  }, []);
}
