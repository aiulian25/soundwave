/**
 * Smart Radio / Auto-DJ Context and Hook
 * 
 * Provides radio functionality throughout the app including:
 * - Starting radio from any track/artist
 * - Automatic next track selection
 * - Learning from user behavior (skips/plays)
 */

import { createContext, useContext, useState, useCallback, useRef, useEffect } from 'react';
import type { ListeningSample } from '../utils/listeningTracker';
import { radioAPI } from '../api/client';
import type { Audio } from '../types';

export type RadioMode = 'track' | 'artist' | 'favorites' | 'discovery' | 'recent' | 'sonic' | 'autodj';
export type RadioCurve = 'focus' | 'party' | 'winddown';

type StartOutcome = 'started' | 'empty' | 'failed' | 'superseded';

export interface RadioSession {
  mode: RadioMode;
  seed_youtube_id: string;
  seed_channel_id: string;
  seed_title: string;
  seed_artist: string;
  is_active: boolean;
  current_youtube_id: string;
  variety_level: number;
  started_at: string;
  updated_at: string;
  seed_track: {
    id: number;
    youtube_id: string;
    title: string;
    artist: string;
    thumbnail_url: string;
    cover_art_url: string;
  } | null;
  tracks_played: number;
  tracks_skipped: number;
}

interface RadioContextValue {
  // State
  isRadioMode: boolean;
  radioSession: RadioSession | null;
  isLoading: boolean;
  currentReason: string;
  /** False while the sonic seed has no acoustic vector yet (mode degrades to metadata similarity). */
  featuresReady: boolean;
  
  varietyDraft: number | null;
  varietyFailed: boolean;
  changeVariety: (level: number) => void;

  // Actions
  startRadio: (mode: RadioMode, seedYoutubeId?: string, seedChannelId?: string, varietyLevel?: number, curve?: RadioCurve) => Promise<StartOutcome>;
  stopRadio: () => Promise<void>;
  getNextTrack: (feedback?: 'skip' | 'played', sample?: ListeningSample | null) => Promise<Audio | null>;
  reportSkip: (sample: ListeningSample) => Promise<void>;  // Simplified - uses current track info
  reportPlayed: (sample: ListeningSample) => Promise<void>;  // Simplified - uses current track info
  reportLiked: () => Promise<void>;  // Simplified - uses current track info
  setCurrentTrackInfo: (youtubeId: string, duration: number) => void;  // Set current track for reporting
  refreshStatus: (resuming?: Audio) => Promise<void>;
}

const RadioContext = createContext<RadioContextValue | null>(null);

export const RadioProvider = RadioContext.Provider;

// App owns the queue. Commit the server's selection in the same React update as
// the session, regardless of which menu started radio.
export function useRadioController(select: (track: Audio, action: 'start' | 'next') => void): RadioContextValue {
  const [radioSession, setRadioSession] = useState<RadioSession | null>(null);
  const isRadioMode = radioSession !== null;
  const [isLoading, setIsLoading] = useState(false);
  const [currentReason, setCurrentReason] = useState('');
  const [featuresReady, setFeaturesReady] = useState(true);
  const currentTrackInfoRef = useRef<{ youtubeId: string; duration: number } | null>(null);
  const revision = useRef(0);
  const pending = useRef<'start' | 'next' | 'stop' | null>(null);

  // A mix restart reuses the same server row. Drain the active write before
  // replacing it and keep only the newest queued slider position.
  const [varietyDraft, setVarietyDraft] = useState<number | null>(null);
  const [varietyFailed, setVarietyFailed] = useState(false);
  const varietyRevision = useRef(0);
  const queuedLevel = useRef<number | null>(null);
  const saving = useRef<Promise<void> | null>(null);
  const changeVariety = useCallback((level: number) => {
    if (pending.current === 'start' || pending.current === 'stop') return;
    setVarietyFailed(false);
    varietyRevision.current++;
    setVarietyDraft(level);
    queuedLevel.current = level;
    if (saving.current) return;
    saving.current = (async () => {
      while (queuedLevel.current !== null) {
        const requested = queuedLevel.current;
        queuedLevel.current = null;
        try {
          const { data } = await radioAPI.updateSettings({ variety_level: requested });
          setRadioSession(session => session && { ...session, variety_level: data.variety_level });
        } catch {
          if (queuedLevel.current === null) setVarietyFailed(true);
        }
      }
      setVarietyDraft(null);
      saving.current = null;
    })();
  }, []);

  const setCurrentTrackInfo = useCallback((youtubeId: string, duration: number) => {
    currentTrackInfoRef.current = { youtubeId, duration };
  }, []);

  useEffect(() => () => {
    revision.current++;
    queuedLevel.current = null;
  }, []);

  const stopRadio = useCallback(async () => {
    // Invalidate status, feedback and picks before waiting for the server.
    revision.current++;
    if (pending.current === 'stop' || (!pending.current && !currentTrackInfoRef.current)) return;

    // A delayed stop must not deactivate a replacement mix.
    pending.current = 'stop';
    queuedLevel.current = null;
    currentTrackInfoRef.current = null;
    setRadioSession(null);
    setCurrentReason('');
    setFeaturesReady(true);
    setIsLoading(true);
    try {
      if (saving.current) await saving.current;
      await radioAPI.stop();
    } catch (error) {
      console.error('[Radio] Failed to stop:', error);
    } finally {
      pending.current = null;
      setIsLoading(false);
    }
  }, []);

  // A radio session can belong to another device. Only attach it to a track
  // the listener actually chose to resume here.
  const refreshStatus = useCallback(async (resuming?: Audio) => {
    const id = resuming?.youtube_id ?? currentTrackInfoRef.current?.youtubeId;
    if (!id || pending.current) return;
    const request = ++revision.current;
    try {
      if (saving.current) await saving.current;
      if (request !== revision.current) return;
      const settingsRevision = varietyRevision.current;
      const { data } = await radioAPI.status();
      if (request !== revision.current || settingsRevision !== varietyRevision.current) return;
      if (data?.has_session && data.session?.is_active && data.session.current_youtube_id === id
          && data.current_track?.youtube_id === id) {
        setVarietyFailed(false);
        setRadioSession(data.session);
        setCurrentTrackInfo(id, data.current_track.duration);
      }
    } catch (error) {
      console.debug('[Radio] Failed to get status:', error);
    }
  }, [setCurrentTrackInfo]);

  const startRadio = useCallback(async (
    mode: RadioMode,
    seedYoutubeId?: string,
    seedChannelId?: string,
    varietyLevel: number = 50,
    curve?: RadioCurve
  ): Promise<StartOutcome> => {
    if (pending.current) return 'superseded';
    const request = ++revision.current;
    pending.current = 'start';
    setIsLoading(true);
    try {
      if (saving.current) await saving.current;
      if (request !== revision.current) return 'superseded';
      const { data } = await radioAPI.start({
        mode,
        seed_youtube_id: seedYoutubeId,
        seed_channel_id: seedChannelId,
        variety_level: varietyLevel,
        curve,
      });
      if (request !== revision.current) return 'superseded';
      const track = data?.first_track;
      if (!data?.session?.is_active || !track?.youtube_id || data.session.current_youtube_id !== track.youtube_id) {
        // An empty mix can still create an active server session.
        void stopRadio();
        return data?.session?.is_active && track === null ? 'empty' : 'failed';
      }
      setVarietyFailed(false);
      setRadioSession(data.session);
      setCurrentReason('Radio started');
      setFeaturesReady(data.features_ready !== false);
      setCurrentTrackInfo(track.youtube_id, track.duration);
      select(track, 'start');
      return 'started';
    } catch (error) {
      if (request !== revision.current) return 'superseded';
      console.error('[Radio] Failed to start:', error);
      return 'failed';
    } finally {
      if (request === revision.current) {
        pending.current = null;
        setIsLoading(false);
      }
    }
  }, [select, setCurrentTrackInfo, stopRadio]);

  const reportSkip = useCallback(async (sample: ListeningSample) => {
    if (!isRadioMode || !currentTrackInfoRef.current) return;
    
    const request = revision.current;
    const { youtubeId, duration } = currentTrackInfoRef.current;
    if (sample.youtube_id !== youtubeId) return;
    
    try {
      await radioAPI.skip({
        youtube_id: youtubeId,
        listen_duration: sample.duration_listened,
        track_duration: Math.floor(duration),
      });
      
      if (request === revision.current) {
        setRadioSession(session => session && { ...session, tracks_skipped: session.tracks_skipped + 1 });
      }
    } catch (error) {
      console.debug('[Radio] Failed to report skip:', error);
    }
  }, [isRadioMode]);
  
  const reportPlayed = useCallback(async (sample: ListeningSample) => {
    if (!isRadioMode || !currentTrackInfoRef.current) return;
    
    const { youtubeId, duration } = currentTrackInfoRef.current;
    if (sample.youtube_id !== youtubeId) return;
    
    try {
      await radioAPI.like({
        youtube_id: youtubeId,
        feedback_type: 'played',
        listen_duration: sample.duration_listened,
        track_duration: Math.floor(duration),
      });
    } catch (error) {
      console.debug('[Radio] Failed to report played:', error);
    }
  }, [isRadioMode]);
  
  const reportLiked = useCallback(async () => {
    if (!isRadioMode || !currentTrackInfoRef.current) return;
    
    try {
      await radioAPI.like({
        youtube_id: currentTrackInfoRef.current.youtubeId,
        feedback_type: 'liked',
      });
    } catch (error) {
      console.debug('[Radio] Failed to report liked:', error);
    }
  }, [isRadioMode]);
  
  const getNextTrack = useCallback(async (feedback?: 'skip' | 'played', sample?: ListeningSample | null): Promise<Audio | null> => {
    if (!isRadioMode || !currentTrackInfoRef.current || pending.current) return null;
    const request = ++revision.current;
    pending.current = 'next';
    setIsLoading(true);
    try {
      // The server only accepts feedback for its current pick. Keep the same
      // cancellation guard across both requests, including rapid double skips.
      if (feedback === 'skip' && sample) await reportSkip(sample);
      if (feedback === 'played' && sample) await reportPlayed(sample);
      if (request !== revision.current) return null;

      const { data } = await radioAPI.next();
      if (request !== revision.current) return null;
      const track = data?.track;
      if (!track?.youtube_id) {
        void stopRadio();
        return null;
      }
      setCurrentReason(data.reason || '');
      setRadioSession(session => session && {
        ...session, current_youtube_id: track.youtube_id, tracks_played: data.total_played,
      });
      setCurrentTrackInfo(track.youtube_id, track.duration);
      select(track, 'next');
      return track;
    } catch (error) {
      if (request === revision.current && (error as any)?.response?.status === 404) {
        void stopRadio();
      } else {
        console.error('[Radio] Failed to get next track:', error);
      }
      return null;
    } finally {
      if (request === revision.current) {
        pending.current = null;
        setIsLoading(false);
      }
    }
  }, [isRadioMode, reportPlayed, reportSkip, select, setCurrentTrackInfo, stopRadio]);

  return {
    isRadioMode,
    radioSession,
    varietyDraft,
    varietyFailed,
    changeVariety,
    isLoading,
    currentReason,
    featuresReady,
    startRadio,
    stopRadio,
    getNextTrack,
    reportSkip,
    reportPlayed,
    reportLiked,
    setCurrentTrackInfo,
    refreshStatus,
  };
}

export function useRadio() {
  const context = useContext(RadioContext);
  if (!context) {
    throw new Error('useRadio must be used within a RadioProvider');
  }
  return context;
}
