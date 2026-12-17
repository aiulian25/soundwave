import { useCallback, useEffect, useRef, type MutableRefObject, type RefObject } from 'react';
import type { Audio } from '../types';
import { audioAPI, getCsrfToken } from '../api/client';

const MINIMUM_SAVEABLE_POSITION_SECONDS = 10;

// Order plays across player remounts without comparing clocks between devices.
// getRandomValues also works on plain HTTP LANs. The API accepts compact UUIDs.
const writerId = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
let playNumber = 0;

function newPlay() {
  return { number: ++playNumber, sequence: 0, completed: false, lastPosition: 0, lastSavedAt: 0 };
}

type Play = ReturnType<typeof newPlay>;

function report(play: Play, position: number) {
  return {
    position, completed: play.completed,
    writer_id: writerId, play_number: play.number, sequence: ++play.sequence,
  };
}

interface ProgressSavingInputs {
  audio: Audio;
  isPlaying: boolean;
  audioRef: RefObject<HTMLAudioElement>;
  /** The last known position, for when the element is already detached. */
  currentTimeRef: MutableRefObject<number>;
}

/**
 * Keeps the server's "continue listening" position current: every minute while playing, on
 * pause, and when the track changes or the player goes away. Returns the save function so the
 * player can mark a track as finished.
 */
export function usePlaybackProgressSaving({ audio, isPlaying, audioRef, currentTimeRef }: ProgressSavingInputs) {
  const playRef = useRef<Play | null>(null);

  // The element reflects a seek immediately. After detachment use the last observed time.
  const readPlaybackPosition = useCallback(
    () => audioRef.current?.currentTime ?? currentTimeRef.current,
    [audioRef, currentTimeRef]
  );

  const saveProgress = useCallback(async (completed: boolean = false) => {
    const play = playRef.current;
    if (!play || play.completed || !audio.youtube_id) return;
    // End synchronously. A pause or cleanup can run before the POST settles.
    if (completed) play.completed = true;

    // Progress saves are best effort and online only.
    if (!navigator.onLine) {
      console.debug('[Player] Skipping progress save - offline');
      return;
    }

    const position = Math.floor(readPlaybackPosition());
    if (!completed && Math.abs(position - play.lastPosition) < MINIMUM_SAVEABLE_POSITION_SECONDS) return;

    const update = report(play, position);
    try {
      await audioAPI.updateProgress(audio.youtube_id, update);
      if (play.sequence === update.sequence) {
        play.lastPosition = position;
        play.lastSavedAt = Date.now();
      }
    } catch (error) {
      // Silently fail - progress save is best effort
      console.debug('[Player] Progress save failed:', error);
    }
  }, [audio.youtube_id, readPlaybackPosition]);

  useEffect(() => {
    playRef.current = newPlay();
    const element = audioRef.current;
    // Both manual replay and repeat-one start the same element again. A seek
    // or a change of the requested playing state alone does not start a play.
    const onPlay = () => {
      if (playRef.current?.completed && element) {
        playRef.current = newPlay();
        currentTimeRef.current = element.currentTime;
      }
    };
    element?.addEventListener('play', onPlay);

    return () => {
      element?.removeEventListener('play', onPlay);
      const play = playRef.current;
      playRef.current = null;
      const elapsedSeconds = readPlaybackPosition();
      currentTimeRef.current = 0;
      if (!play || play.completed || !navigator.onLine) return;

      if (elapsedSeconds > MINIMUM_SAVEABLE_POSITION_SECONDS && audio.youtube_id) {
        // Raw fetch rather than the axios client: keepalive lets the request outlive the
        // page, which is the whole point of saving here. That bypasses the client's
        // interceptor, so the CSRF token has to be attached by hand.
        fetch(`/api/audio/${audio.youtube_id}/progress/`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken() || '',
          },
          credentials: 'include',
          body: JSON.stringify(report(play, Math.floor(elapsedSeconds))),
          keepalive: true,
        }).catch(() => {});
      }
    };
  }, [audio.id, audio.youtube_id, audioRef, currentTimeRef, readPlaybackPosition]);

  useEffect(() => {
    if (!isPlaying || !audio.youtube_id) return;
    const interval = setInterval(() => {
      const play = playRef.current;
      if (play && !play.completed && navigator.onLine && Date.now() - play.lastSavedAt > 60000) {
        saveProgress(false);
      }
    }, 30000);
    return () => clearInterval(interval);
  }, [isPlaying, audio.youtube_id, saveProgress]);

  useEffect(() => {
    if (!isPlaying && readPlaybackPosition() > MINIMUM_SAVEABLE_POSITION_SECONDS) {
      saveProgress(false);
    }
  }, [isPlaying, saveProgress, readPlaybackPosition]);

  return saveProgress;
}
