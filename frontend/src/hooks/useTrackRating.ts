import { saveTrackField } from './useFavoriteEdits';
import { useState } from 'react';
import { audioAPI } from '../api/client';
import { useLatestTrackEdit } from './useLatestTrackEdit';

export const UNRATED = 0;
export const HIGHEST_RATING = 5;

interface RatingEdit {
  youtubeId?: string;
  savedRating?: number;
  pending?: number;
  confirmed?: number;
}

/** A track's stars: shown at once, and put back if the server does not take them. */
export function useTrackRating(
  youtubeId: string | undefined,
  savedRating: number | undefined,
  onRated?: (rating: number) => void,
) {
  const beginEdit = useLatestTrackEdit();
  const [edit, setEdit] = useState<RatingEdit>({ youtubeId, savedRating });
  // A refreshed list supplies a new baseline. Keep only an outstanding edit
  // for that same track, so a refusal rolls back to the latest saved value.
  if (edit.youtubeId !== youtubeId || edit.savedRating !== savedRating) {
    setEdit({ youtubeId, savedRating, pending: edit.youtubeId === youtubeId ? edit.pending : undefined });
  }
  const rating = edit.pending ?? edit.confirmed ?? savedRating ?? UNRATED;

  const rate = async (stars: number) => {
    if (!youtubeId) return;
    const finish = beginEdit(youtubeId);
    setEdit(current => ({ ...current, pending: stars }));
    let confirmed: number;
    try {
      confirmed = await saveTrackField(youtubeId, () => audioAPI.setRating(youtubeId, stars),
        ({ rating }) => typeof rating === 'number' && Number.isInteger(rating)
          && rating >= UNRATED && rating <= HIGHEST_RATING ? rating : undefined);
    } catch (error) {
      if (!finish()) return;
      console.error('Failed to rate track:', error);
      setEdit(current => current.youtubeId === youtubeId ? { ...current, pending: undefined } : current);
      return;
    }
    if (!finish()) return;
    setEdit(current => current.youtubeId === youtubeId ? { ...current, pending: undefined, confirmed } : current);
    onRated?.(confirmed);
  };

  return { rating, rate };
}
