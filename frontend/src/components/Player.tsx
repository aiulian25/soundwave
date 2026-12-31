import { playbackKey } from '../utils/playbackKey';
import {
  Box,
  Typography,
  Fade,
  useMediaQuery,
  useTheme,
  Tooltip,
  Chip,
  ListItemText,
  Collapse,
  List,
  ListItemButton,
} from '@mui/material';
import CachedIcon from '@mui/icons-material/Cached';
import QueueMusicIcon from '@mui/icons-material/QueueMusic';
import { useState, useRef, useEffect, useCallback, useMemo } from 'react';
import type { Audio, Chapter } from '../types';
import { useSettings } from '../context/SettingsContext';
import { useSleepTimer } from '../context/SleepTimerContext';
import { useAchievementNotification } from '../context/AchievementNotificationContext';
import { useSwipeGesture } from '../hooks/useSwipeGesture';
import { useStreamUrl } from '../hooks/useStreamUrl';
import { useVolumeSave } from '../hooks/useVolumeSave';
import PlayerActionButtons from './player/PlayerActionButtons';
import PlayerArtwork from './player/PlayerArtwork';
import RelatedTracksOverlay from './player/RelatedTracksOverlay';
import PlayerTransportControls from './player/PlayerTransportControls';
import { currentTrackLoudness, usePlayerAudioGraph } from '../hooks/usePlayerAudioGraph';
import { usePlaybackProgressSaving } from '../hooks/usePlaybackProgressSaving';
import { usePlayerMediaSession } from '../hooks/usePlayerMediaSession';
import { saveFavorite } from '../hooks/useFavoriteEdits';
import { useTrackRating } from '../hooks/useTrackRating';
import { useLatestTrackEdit } from '../hooks/useLatestTrackEdit';
import { audioAPI } from '../api/client';
import { ListeningTracker, type ListeningSample } from '../utils/listeningTracker';
import { recordListeningEvent } from '../utils/listeningOutbox';
import AudioVisualizer from './AudioVisualizer';
import WaveformSeekBar from './WaveformSeekBar';
import { visualizerThemes } from '../config/visualizerThemes';
import MetadataEditor from './MetadataEditor';
import DownloadDialog from './DownloadDialog';
import StartRadioMenu from './StartRadioMenu';
import SleepTimerDialog from './SleepTimerDialog';
import QueueDrawer from './QueueDrawer';
import EqualizerDialog from './EqualizerDialog';
import AddToPlaylistDialog from './AddToPlaylistDialog';
import { useTranslation } from 'react-i18next';

// Import LyricsPlayer directly instead of lazy to avoid offline loading issues
import LyricsPlayer from './LyricsPlayer';
import { setPlaybackState, setPositionState } from '../utils/mediaSession';

// Below this position a track is treated as "not really started", so no progress is stored.

interface PlayerProps {
  audio: Audio;
  isPlaying: boolean;
  setIsPlaying: (playing: boolean) => void;
  onClose?: () => void;
  onMinimize?: () => void;
  onNext?: (sample: ListeningSample | null) => void;
  /** Advance after a natural end. Call replay if the next queue entry uses this stream. */
  onTrackEnded?: (replay: () => void, sample: ListeningSample | null) => void;
  /** The track cannot be played: its file failed to load, or no address for it could be found. */
  onPlaybackError?: () => void;
  onPrevious?: () => void;
  hasNext?: boolean;
  hasPrevious?: boolean;
  onFavoriteToggle?: (audioId: number, isFavorite: boolean, youtubeId: string) => void;
  onRatingChange?: (audioId: number, rating: number) => void;
  onTrackSelect?: (audio: Audio) => void;
  onTimeUpdate?: (time: number) => void;  // Callback for cross-device sync
  initialSeek?: number;  // Initial seek position for resuming playback
  isRadioMode?: boolean;  // Whether radio mode is active
  // Queue management props
  queue?: Audio[];
  currentQueueIndex?: number;
  onQueueReorder?: (fromIndex: number, toIndex: number) => void;
  onRemoveFromQueue?: (index: number) => void;
  onPlayQueueTrack?: (index: number) => void;
  onClearQueue?: () => void;
}

export default function Player({ audio, isPlaying, setIsPlaying, onClose, onMinimize, onNext: skip, onTrackEnded, onPlaybackError, onPrevious, hasNext = false, hasPrevious = false, onFavoriteToggle, onRatingChange, onTrackSelect, onTimeUpdate, initialSeek, queue = [], currentQueueIndex = 0, onQueueReorder, onRemoveFromQueue, onPlayQueueTrack, onClearQueue }: PlayerProps) {
  const { t } = useTranslation();
  const { settings, updateSetting } = useSettings();
  const { timerState: sleepTimerState, getFadeVolume, shouldStop: shouldSleepStop, onSongEnded } = useSleepTimer();
  const { showAchievements } = useAchievementNotification();
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('md'));
  const { streamUrl, loadingStream, isCachedPlayback } = useStreamUrl(audio, settings.prefetch_enabled !== false);

  // No address to play from (offline with nothing cached, or the server refused) is as much a
  // failure as a file that will not load, and must not look like a player that is just idle.
  // The callback is read through a ref so that a new function from the parent is not mistaken
  // for a new failure.
  const reportPlaybackError = useRef(onPlaybackError);
  reportPlaybackError.current = onPlaybackError;
  const trackKey = playbackKey(audio);
  const hasNoStream = !loadingStream && !streamUrl;
  useEffect(() => {
    if (hasNoStream) reportPlaybackError.current?.();
  }, [hasNoStream, trackKey]);
  const [currentTime, setCurrentTime] = useState(0);
  const [volume, setVolume] = useState(settings.volume);
  const [repeatMode, setRepeatMode] = useState<'none' | 'one' | 'all'>(settings.repeat_mode);
  const [shuffleEnabled, setShuffleEnabled] = useState(settings.shuffle_enabled);
  const [explicitMute, setExplicitMute] = useState(false);
  const isMuted = explicitMute || volume === 0;
  const lastAudible = useRef(settings.volume || 80);
  const [showLyrics, setShowLyrics] = useState(false);
  const [showRelatedTracks, setShowRelatedTracks] = useState(false);
  const [showMetadataEditor, setShowMetadataEditor] = useState(false);
  const [showDownloadDialog, setShowDownloadDialog] = useState(false);
  const [radioMenuAnchor, setRadioMenuAnchor] = useState<HTMLElement | null>(null);
  const [showSleepTimerDialog, setShowSleepTimerDialog] = useState(false);
  const [showQueueDrawer, setShowQueueDrawer] = useState(false);
  const [showEqualizerDialog, setShowEqualizerDialog] = useState(false);
  const [showAddToPlaylistDialog, setShowAddToPlaylistDialog] = useState(false);
  const [details, setDetails] = useState<Partial<Audio> | null>(null);
  const currentAudioData = useMemo(() => ({ ...audio, ...details }), [audio, details]);
  const [isBuffering, setIsBuffering] = useState(false);
  const beginFavoriteEdit = useLatestTrackEdit();
  const audioRef = useRef<HTMLAudioElement>(null);
  // Latest playback position without the re-render cost of state. Read this from
  // effects and callbacks that only need the value at the moment they run.
  const currentTimeRef = useRef(0);
  const playerContainerRef = useRef<HTMLDivElement>(null);
  const isPlayingRef = useRef(isPlaying);
  const isSeeking = useRef(false);
  const currentTrackKey = useRef(trackKey);
  const listeningTracker = useRef(new ListeningTracker());
  const pendingSeek = useRef<{ audioId: number | string; source: string; time: number } | null>(null);
  const [streamFailed, setStreamFailed] = useState(false);
  const skipTrack = useCallback(() => {
    skip?.(listeningTracker.current.sample(audioRef.current?.played));
  }, [skip]);
  const onNext = skip ? skipTrack : undefined;

  const { rating, rate } = useTrackRating(audio.youtube_id, audio.rating ?? currentAudioData.rating, (stars) => {
    if (currentTrackKey.current === trackKey) setDetails(previous => ({ ...previous, rating: stars }));
    onRatingChange?.(audio.id, stars);
  });

  useEffect(() => {
    if (!audio.youtube_id) return;
    const onSplit = (event: Event) => {
      const updated = (event as CustomEvent<Audio>).detail;
      if (playbackKey(updated) === trackKey && updated.youtube_id === audio.youtube_id && Array.isArray(updated.chapters)) {
        setDetails(previous => ({ ...previous, chapters: updated.chapters }));
      }
    };
    window.addEventListener('soundwave:track-split', onSplit);
    return () => window.removeEventListener('soundwave:track-split', onSplit);
  }, [trackKey, audio.youtube_id]);

  // Lists hand the player whatever copy of a track they hold: the homepage sections build
  // lean objects without the details fields (description, counts, published_date) or
  // chapters, and a list loaded before a track was split carries no chapters. Merging the
  // owner-scoped record for every new track keeps the details button and chapters current
  // whichever page started playback, without fattening list payloads.
  useEffect(() => {
    if (!audio.youtube_id || !navigator.onLine) {
      return;
    }
    let cancelled = false;
    audioAPI
      .get(audio.youtube_id)
      .then((response) => {
        if (!cancelled) {
          // Edits confirmed while this read was pending take precedence.
          setDetails(previous => ({ ...response.data, ...previous }));
        }
      })
      .catch(() => undefined); // non-fatal: the player keeps the list's copy
    return () => {
      cancelled = true;
    };
  }, [trackKey, audio.youtube_id]);

  // Only a committed seek can move playback. A seek never owns play/pause intent.
  const seekTo = useCallback((time: number) => {
    const element = audioRef.current;
    if (!element || !streamUrl || loadingStream || element.error || element.getAttribute('src') !== streamUrl) return;
    if (element.readyState === HTMLMediaElement.HAVE_NOTHING) {
      // Keep only the last request while this source is waiting for metadata.
      pendingSeek.current = { audioId: trackKey, source: streamUrl, time };
      return;
    }

    pendingSeek.current = null;
    element.currentTime = time;
    currentTimeRef.current = element.currentTime;
    listeningTracker.current.observeSeek(element.currentTime, element.played);
    setCurrentTime(element.currentTime);
  }, [trackKey, streamUrl, loadingStream]);

  useEffect(() => {
    // Opened for the previous track: left open, its choice would add whatever plays next.
    setShowAddToPlaylistDialog(false);
  }, [trackKey]);

  // Swipe gestures for mobile navigation
  useSwipeGesture(playerContainerRef, {
    onSwipeLeft: () => hasNext && onNext?.(),
    onSwipeRight: () => hasPrevious && onPrevious?.(),
    onSwipeDown: onMinimize || onClose,
    threshold: 80,
  });

  // Space and the seek arrows belong to the page only when nothing else has focus.
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing) return;
      // A dialog can focus its container before any of its controls receive focus.
      if (e.target !== document.body && e.target !== document.documentElement) return;
      if (document.body.isContentEditable) return;

      const element = audioRef.current;
      if (!element || !streamUrl || loadingStream) return;

      if (e.key === ' ') {
        e.preventDefault();
        setIsPlaying(!isPlaying);
      } else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault();
        const step = settings.seek_duration || 3;
        const position = pendingSeek.current?.time ?? element.currentTime;
        seekTo(e.key === 'ArrowLeft'
          ? Math.max(0, position - step)
          : Math.min(audio.duration, position + step));
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [audio.duration, streamUrl, loadingStream, isPlaying, setIsPlaying, settings.seek_duration, seekTo]);

  useEffect(() => setVolume(settings.volume), [settings.volume]);

  // Sync settings from context when they change (volume, repeat, shuffle)
  useEffect(() => {
    if (import.meta.env.DEV) console.log('[Player] Settings sync triggered - volume:', settings.volume, 'repeat:', settings.repeat_mode, 'shuffle:', settings.shuffle_enabled);
    setRepeatMode(settings.repeat_mode);
    setShuffleEnabled(settings.shuffle_enabled);
  }, [settings.volume, settings.repeat_mode, settings.shuffle_enabled]);

  // Reset stream when audio changes
  if (currentTrackKey.current !== trackKey) {
    currentTrackKey.current = trackKey;
    setDetails(null);
  }

  const showAchievementsRef = useRef(showAchievements);
  showAchievementsRef.current = showAchievements;

  const finishPlay = useCallback((completed: boolean) => {
    const play = listeningTracker.current.finish(completed, audioRef.current?.played);
    if (play) recordListeningEvent(play, showAchievementsRef.current);
  }, []);

  // One play per track, finished before the next begins. Ending the old play in this cleanup is
  // what keeps a partial listen when the user skips. Closing the page ends it too, and if the page
  // comes back from the browser's cache, what follows is a new play.
  useEffect(() => {
    const youtubeId = audio.youtube_id;
    if (!youtubeId) return undefined;

    listeningTracker.current.begin(youtubeId);
    const finishOnPageHide = () => {
      finishPlay(false);
      listeningTracker.current.begin(youtubeId, audioRef.current?.played);
    };
    window.addEventListener('pagehide', finishOnPageHide);

    return () => {
      window.removeEventListener('pagehide', finishOnPageHide);
      finishPlay(false);
    };
  }, [trackKey, audio.youtube_id, finishPlay]);

  const saveProgress = usePlaybackProgressSaving({ audio, isPlaying, audioRef, currentTimeRef });

  const restartTrack = () => {
    const element = audioRef.current;
    if (!element) return;

    // The source stays mounted. The native play event starts fresh progress
    // after completion, and listening time also needs a new starting point.
    if (audio.youtube_id) listeningTracker.current.begin(audio.youtube_id, element.played);
    element.currentTime = 0;
    currentTimeRef.current = 0;
    setCurrentTime(0);
    onTimeUpdate?.(0);
    element.play().catch(() => {
      // A late rejection must not stop a replacement track or a successful retry.
      if (audioRef.current !== element || currentTrackKey.current !== trackKey || !element.paused) return;
      isPlayingRef.current = false;
      setIsPlaying(false);
      setIsBuffering(false);
      setPlaybackState('paused');
    });
  };

  usePlayerMediaSession({
    audio, audioRef, isSeeking, isPlayingRef, setCurrentTime, setIsPlaying, hasNext, hasPrevious, onNext, onPrevious,
  });

  useEffect(() => {
    if (volume > 0) lastAudible.current = volume;
    const element = audioRef.current;
    if (!element) return;
    const applyVolume = () => {
      element.volume = (volume / 100) * getFadeVolume();
      element.muted = isMuted;
    };
    applyVolume();
    if (!sleepTimerState.isFading) return;
    const interval = setInterval(applyVolume, 500);
    return () => clearInterval(interval);
  }, [streamUrl, isMuted, volume, getFadeVolume, sleepTimerState.isFading]);

  // Sleep timer stop check
  useEffect(() => {
    if (shouldSleepStop()) {
      if (import.meta.env.DEV) console.log('[Player] Sleep timer triggered stop');
      setIsPlaying(false);
    }
  }, [shouldSleepStop, setIsPlaying]);

  const { getBars, handleVizIntensity } = usePlayerAudioGraph({
    audioRef, playerContainerRef, audio, streamUrl, loadingStream, isPlaying, loudnessLufs: currentTrackLoudness(audio, details),
  });

  const saveVolume = useVolumeSave();
  const handleVolumeChange = useCallback((_: Event, value: number | number[]) => {
    const vol = value as number;
    setVolume(vol);
    setExplicitMute(false);
    saveVolume(vol);
  }, [saveVolume]);

  const handleRepeatToggle = useCallback(() => {
    const modes: Array<'none' | 'one' | 'all'> = ['none', 'one', 'all'];
    const currentIndex = modes.indexOf(repeatMode);
    const nextMode = modes[(currentIndex + 1) % modes.length];
    setRepeatMode(nextMode);
    updateSetting('repeat_mode', nextMode);
  }, [repeatMode, updateSetting]);

  const handleShuffleToggle = useCallback(() => {
    const newShuffleState = !shuffleEnabled;
    setShuffleEnabled(newShuffleState);
    updateSetting('shuffle_enabled', newShuffleState);
  }, [shuffleEnabled, updateSetting]);

  // Handle audio source changes
  useEffect(() => {
    setStreamFailed(false);
    if (audioRef.current && streamUrl) {
      // Pause current playback before loading new source
      audioRef.current.pause();
      // Reset current time when audio changes
      setCurrentTime(0);
      // Don't call load() - just changing src is enough and causes less buffering on iOS
      // The browser will automatically start loading when src changes
      // Reset playing ref
      isPlayingRef.current = false;
    }
  }, [streamUrl]);

  // Resume uses the same pending position as a manual seek, so a newer choice wins.
  useEffect(() => {
    if (initialSeek && initialSeek > 0) seekTo(initialSeek);
    return () => { pendingSeek.current = null; };
  }, [initialSeek, seekTo]);

  // Publish the position to the OS media controller. Called on state changes only —
  // seek, play, pause and canplay — because the Media Session spec interpolates between
  // calls from playbackRate. Doing this per timeupdate was one IPC per tick for nothing.
  const publishPositionState = useCallback(() => {
    const element = audioRef.current;
    if (!element) return;
    setPositionState({
      duration: audio.duration,
      playbackRate: element.playbackRate,
      position: element.currentTime,
    });
  }, [audio.duration]);

  // Handle play/pause state
  useEffect(() => {
    if (loadingStream) return;

    if (audioRef.current && streamUrl) {
      // Check if the playing state actually changed
      if (isPlaying !== isPlayingRef.current) {
        isPlayingRef.current = isPlaying;
        
        if (isPlaying) {
          // Only play if audio is not already playing
          if (audioRef.current.paused) {
            const element = audioRef.current;
            const previousError = element.error;
            const playPromise = element.play();
            if (playPromise !== undefined) {
              playPromise
                .then(() => {
                  if (audioRef.current !== element || element.getAttribute('src') !== streamUrl || !isPlayingRef.current) return;
                  setPlaybackState('playing');
                  publishPositionState();
                })
                .catch(err => {
                  // A new media error already triggered onError's skip/stop decision.
                  // A retry of a failed file can reject without a new error event.
                  if (audioRef.current !== element || element.getAttribute('src') !== streamUrl || !isPlayingRef.current) return;
                  if (element.error && element.error !== previousError && reportPlaybackError.current) return;
                  console.error('Playback failed:', err);
                  setIsPlaying(false);
                  isPlayingRef.current = false;
                });
            }
          }
        } else {
          // Natural completion already paused the element, but the OS still needs the transition.
          if (!audioRef.current.paused) audioRef.current.pause();
          setPlaybackState('paused');
          publishPositionState();
        }
      }
    }
  }, [isPlaying, setIsPlaying, loadingStream, streamUrl, publishPositionState]);

  const handleTimeUpdate = useCallback(() => {
    if (audioRef.current && !isSeeking.current) {
      const time = audioRef.current.currentTime;
      currentTimeRef.current = time;
      setCurrentTime(time);
      listeningTracker.current.observePosition(time, audioRef.current.played);
      
      // Hand the position to App for cross-device sync. App stores it in a ref, so
      // this does not re-render the app tree.
      onTimeUpdate?.(time);
    }
  }, [onTimeUpdate]);

  const handleCanPlay = useCallback(() => {
    setStreamFailed(false);
    setIsBuffering(false);
    publishPositionState();
  }, [publishPositionState]);

  const handleSeeked = useCallback(() => {
    // Called when the audio element completes seeking - now it's safe to update from time events
    isSeeking.current = false;
    if (audioRef.current) {
      // Cleanup can run before the next timeupdate, with the element already detached.
      currentTimeRef.current = audioRef.current.currentTime;
      listeningTracker.current.observeSeek(currentTimeRef.current, audioRef.current.played);
    }
    publishPositionState();
  }, [publishPositionState]);

  const formatTime = useCallback((seconds: number) => {
    const mins = Math.floor(seconds / 60);
    const secs = Math.floor(seconds % 60);
    return `${mins}:${secs.toString().padStart(2, '0')}`;
  }, []);

  // --- Chapters (F2) ---------------------------------------------------------
  const chapters: Chapter[] = useMemo(
    () => (Array.isArray(currentAudioData.chapters) ? currentAudioData.chapters : []),
    [currentAudioData.chapters],
  );
  const [chaptersOpen, setChaptersOpen] = useState(false);
  // Index of the chapter currently playing (last chapter whose start <= currentTime).
  const currentChapterIndex = useMemo(() => {
    if (chapters.length < 2) return -1;
    let idx = -1;
    for (let i = 0; i < chapters.length; i++) {
      const s = chapters[i].start;
      if (typeof s === 'number' && s <= currentTime + 0.001) idx = i;
    }
    return idx;
  }, [chapters, currentTime]);
  const currentChapter = currentChapterIndex >= 0 ? chapters[currentChapterIndex] : null;

  const toggleMute = useCallback(() => {
    if (volume === 0) {
      setVolume(lastAudible.current);
      saveVolume(lastAudible.current);
    }
    setExplicitMute(!isMuted);
  }, [isMuted, volume, saveVolume]);

  // Both the player and the related lists must wait for the saved value.
  const toggleFavorite = useCallback(async (track: Audio) => {
    if (!track.youtube_id) {
      console.warn('Cannot toggle favorite for files without youtube_id');
      return;
    }

    const finish = beginFavoriteEdit(track.youtube_id);
    let isFavorite: boolean;
    try {
      isFavorite = await saveFavorite(track.youtube_id);
    } catch (error) {
      if (finish()) console.error('Failed to toggle favorite:', error);
      return;
    }
    if (!finish() || typeof isFavorite !== 'boolean') return;
    onFavoriteToggle?.(track.id, isFavorite, track.youtube_id);
  }, [beginFavoriteEdit, onFavoriteToggle]);

  // Handle visualizer theme cycling on click
  const handleVisualizerClick = useCallback(() => {
    const currentIndex = visualizerThemes.findIndex(t => t.id === settings.visualizer_theme);
    const nextIndex = (currentIndex + 1) % visualizerThemes.length;
    updateSetting('visualizer_theme', visualizerThemes[nextIndex].id);
  }, [settings.visualizer_theme, updateSetting]);

  // Handed to memoized children: an inline arrow would be a fresh identity on every
  // render, so their shallow prop comparison could never bail out.
  const handleQueueDrawerClose = useCallback(() => setShowQueueDrawer(false), []);
  const handleQueuePlayTrack = useCallback((index: number) => {
    onPlayQueueTrack?.(index);
    setShowQueueDrawer(false);
  }, [onPlayQueueTrack]);
  const handleQueueRemoveTrack = useCallback((index: number) => onRemoveFromQueue?.(index), [onRemoveFromQueue]);
  const handleQueueReorderTrack = useCallback((from: number, to: number) => onQueueReorder?.(from, to), [onQueueReorder]);
  const handleQueueClear = useCallback(() => {
    onClearQueue?.();
    setShowQueueDrawer(false);
  }, [onClearQueue]);

  const handleLyricsClose = useCallback(() => setShowLyrics(false), []);

  // Visualizer component with AudioVisualizer and theme support
  const VisualizerComponent = useMemo(() => {
    if (!settings.visualizer_enabled) {
      return null;
    }
    
    return (
      <Box 
        onClick={handleVisualizerClick}
        sx={{ 
          cursor: 'pointer',
          '&:hover': {
            opacity: 0.9,
          },
          transition: 'opacity 0.2s ease',
        }}
        title={t('player.visualizerThemeHint', {
          themeName: visualizerThemes.find((theme) => theme.id === settings.visualizer_theme)?.name || t('player.classicBars'),
        })}
      >
        <AudioVisualizer
          getData={getBars}
          onIntensity={handleVizIntensity}
          isPlaying={isPlaying}
          themeId={settings.visualizer_theme}
          height={120}
          // Canvas shadow blur is a Gaussian pass per stroke and disproportionately
          // expensive on phone GPUs, so the glow is skipped on small screens.
          showGlow={settings.visualizer_glow && !isMobile}
        />
      </Box>
    );
  }, [t, isMobile, getBars, handleVizIntensity, isPlaying, settings.visualizer_theme, settings.visualizer_enabled, settings.visualizer_glow, handleVisualizerClick]);

  return (
    <Box
      ref={playerContainerRef}
      sx={{
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        position: 'relative',
        overflow: 'hidden',
        touchAction: 'pan-y', // Allow vertical scrolling but enable horizontal swipe detection
      }}
    >
      {/* Background Blur Image */}
      <Box
        sx={{
          position: 'absolute',
          inset: 0,
          zIndex: 0,
        }}
      >
        <Box
          sx={{
            position: 'absolute',
            inset: 0,
            background: (theme) => {
              const isDark = theme.palette.mode === 'dark';
              return isDark
                ? `linear-gradient(to bottom, ${theme.palette.background.paper} 0%, ${theme.palette.background.paper}e6 50%, ${theme.palette.background.default} 100%)`
                : `linear-gradient(to bottom, ${theme.palette.background.paper}f0 0%, ${theme.palette.background.paper}f5 50%, ${theme.palette.background.default}ff 100%)`;
            },
            zIndex: 10,
          }}
        />
        {/* Audio-reactive glow. Opacity is driven by the --sw-viz-intensity CSS
            variable that the visualizer updates each frame (no React re-render). */}
        {settings.visualizer_enabled && settings.visualizer_glow && !isMobile && <Box
          sx={(theme) => ({
            position: 'absolute',
            inset: 0,
            background: `radial-gradient(ellipse at center, ${theme.palette.primary.main} 0%, transparent 70%)`,
            opacity:
              theme.palette.mode === 'dark'
                ? 'calc(var(--sw-viz-intensity, 0) * 0.18)'
                : 'calc(var(--sw-viz-intensity, 0) * 0.07)',
            zIndex: 11,
            transition: 'opacity 0.15s ease',
            pointerEvents: 'none',
          })}
        />}
        <Box
          sx={{
            width: '100%',
            height: '100%',
            backgroundImage: audio.cover_art_url || audio.thumbnail_url
              ? `url(${audio.cover_art_url || audio.thumbnail_url})`
              : 'none',
            backgroundSize: 'cover',
            backgroundPosition: 'center',
            filter: 'blur(60px)',
            opacity: 0.3,
            // Overscan so the blur's faded edges fall outside the viewport.
            transform: 'scale(1.5)',
            // Promote to its own compositor layer. Nothing here animates, but the glow layer
            // directly above rewrites its opacity every frame; without promotion that dirties
            // this one and re-runs a full-screen Gaussian each time. Promoted, the blur is
            // rasterized once per artwork change and thereafter only composited.
            willChange: 'transform',
          }}
        />
      </Box>

      {/* Content */}
      <Box
        sx={{
          position: 'relative',
          zIndex: 20,
          display: 'flex',
          flexDirection: 'column',
          height: '100%',
          p: 3,
          justifyContent: 'space-between',
        }}
      >
        {streamUrl ? (
          <audio
            ref={audioRef}
            src={streamUrl}
            preload="auto"
            playsInline
            x-webkit-airplay="allow"
            onLoadedMetadata={() => {
              const pending = pendingSeek.current;
              if (pending?.audioId === trackKey && pending.source === streamUrl) seekTo(pending.time);
            }}
            onTimeUpdate={handleTimeUpdate}
            onSeeking={({ currentTarget }) => listeningTracker.current.observeSeek(currentTarget.currentTime, currentTarget.played)}
            onSeeked={handleSeeked}
            onWaiting={() => setIsBuffering(true)}
            onCanPlay={handleCanPlay}
            onPlaying={() => setIsBuffering(false)}
            onStalled={() => {
              console.warn('[Player] Audio stalled');
              setIsBuffering(true);
              // Don't call load() on stall - it causes more buffering
              // Just wait for the browser to recover
            }}
            onEnded={() => {
              const sample = listeningTracker.current.sample(audioRef.current?.played);
              finishPlay(true);
              // Mark progress as completed
              saveProgress(true);
              
              // Notify sleep timer that song ended and check if we should stop
              const sleepTimerShouldStop = onSongEnded();
              
              // If sleep timer says stop, don't proceed to next track
              if (sleepTimerShouldStop) {
                if (import.meta.env.DEV) console.log('[Player] Sleep timer triggered stop - not playing next track');
                setIsPlaying(false);
                return;
              }
              
              if (repeatMode === 'one') {
                restartTrack();
              } else if ((hasNext || repeatMode === 'all') && (onTrackEnded || skip)) {
                if (onTrackEnded) onTrackEnded(restartTrack, sample);
                else skip?.(sample);
              } else {
                setIsPlaying(false);
              }
            }}
            onError={() => {
              pendingSeek.current = null;
              setStreamFailed(true);
              onPlaybackError?.();
            }}
          />
        ) : (
          <audio ref={audioRef} />
        )}

        {/* Top: Visualizer */}
        {VisualizerComponent}

        {/* Middle: Album Art & Song Info */}
        <Box sx={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', py: 4 }}>
          <PlayerArtwork
            key={trackKey}
            audio={audio}
            isPlaying={isPlaying}
            isBuffering={isBuffering}
            onToggleLyrics={() => audio.youtube_id && setShowLyrics(!showLyrics)}
          />
          <Typography variant="h5" sx={{ fontWeight: 700, mb: 0.5, textAlign: 'center', px: 2, color: 'text.primary' }}>
            {audio.title}
          </Typography>
          {currentChapter?.title && (
            <Typography
              variant="body2"
              sx={{ textAlign: 'center', color: 'text.secondary', mb: 0.5, px: 2 }}
              noWrap
            >
              {t('player.chapters.current', { title: currentChapter.title })}
            </Typography>
          )}
          <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 1, flexWrap: 'wrap' }}>
            <Typography variant="body1" sx={{ fontWeight: 500, color: 'primary.main' }}>
              {currentAudioData.artist || audio.channel_name}
            </Typography>
            {currentAudioData.album && (
              <Typography variant="body2" color="text.secondary">
                • {currentAudioData.album} {currentAudioData.year && `(${currentAudioData.year})`}
              </Typography>
            )}
            {isCachedPlayback && (
              <Tooltip title={t('player.playingFromCache')}>
                <CachedIcon sx={{ fontSize: 16, color: 'success.main' }} />
              </Tooltip>
            )}
          </Box>
          <PlayerActionButtons
            audio={audio}
            isFavorite={Boolean(audio.is_favorite ?? details?.is_favorite)}
            relatedTracksAvailable={Boolean(onTrackSelect)}
            showRelatedTracks={showRelatedTracks}
            queueLength={queue.length}
            onMinimize={onMinimize}
            onFavoriteToggle={() => toggleFavorite(audio)}
            onToggleRelatedTracks={() => setShowRelatedTracks(!showRelatedTracks)}
            onAddToPlaylist={() => setShowAddToPlaylistDialog(true)}
            onExport={() => setShowDownloadDialog(true)}
            onEditMetadata={() => setShowMetadataEditor(true)}
            onOpenRadioMenu={setRadioMenuAnchor}
            onOpenSleepTimer={() => setShowSleepTimerDialog(true)}
            onOpenQueue={() => setShowQueueDrawer(true)}
            onOpenEqualizer={() => setShowEqualizerDialog(true)}
          />
        </Box>

        {/* Bottom: Player Controls */}
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
          {/* Waveform Progress Bar */}
          <WaveformSeekBar
            key={trackKey}
            currentTime={currentTime}
            duration={audio.duration}
            disabled={loadingStream || !streamUrl || streamFailed}
            onSeekCommitted={seekTo}
            streamUrl={streamUrl}
            chapters={chapters}
          />

          {/* Chapter list (F2) — accessible, touch/keyboard-friendly navigation */}
          {chapters.length >= 2 && (
            <Box>
              <Chip
                icon={<QueueMusicIcon />}
                label={`${t('player.chapters.title')} (${chapters.length})`}
                onClick={() => setChaptersOpen((o) => !o)}
                variant="outlined"
                size="small"
                aria-expanded={chaptersOpen}
                sx={{ mb: chaptersOpen ? 1 : 0 }}
              />
              <Collapse in={chaptersOpen}>
                <List dense disablePadding sx={{ maxHeight: 220, overflowY: 'auto' }}>
                  {chapters.map((ch, i) => (
                    <ListItemButton
                      key={i}
                      selected={i === currentChapterIndex}
                      onClick={() => seekTo(typeof ch.start === 'number' ? ch.start : 0)}
                      sx={{ borderRadius: 1, py: 0.25 }}
                    >
                      <ListItemText
                        primary={ch.title || `${i + 1}`}
                        secondary={typeof ch.start === 'number' ? formatTime(ch.start) : undefined}
                        primaryTypographyProps={{ noWrap: true, fontSize: '0.85rem' }}
                        secondaryTypographyProps={{ fontSize: '0.7rem', sx: { fontVariantNumeric: 'tabular-nums' } }}
                      />
                    </ListItemButton>
                  ))}
                </List>
              </Collapse>
            </Box>
          )}

          <PlayerTransportControls
            isPlaying={isPlaying}
            loadingStream={loadingStream}
            hasNext={hasNext}
            hasPrevious={hasPrevious}
            shuffleEnabled={shuffleEnabled}
            repeatMode={repeatMode}
            isMuted={isMuted}
            volume={volume}
            onPlayPause={() => setIsPlaying(!isPlaying)}
            onNext={onNext}
            onPrevious={onPrevious}
            onShuffleToggle={handleShuffleToggle}
            onRepeatToggle={handleRepeatToggle}
            onToggleMute={toggleMute}
            onVolumeChange={handleVolumeChange}
          />

        </Box>
      </Box>

      {/* Related Tracks Overlay */}
      {showRelatedTracks && audio.youtube_id && onTrackSelect && (
        <RelatedTracksOverlay
          audio={audio}
          onClose={() => setShowRelatedTracks(false)}
          onTrackSelect={onTrackSelect}
          toggleFavorite={toggleFavorite}
        />
      )}

      {/* Lyrics Overlay */}
      {showLyrics && audio.youtube_id && (
        <Fade in={showLyrics}>
          <Box
            sx={{
              position: 'absolute',
              inset: 0,
              // See the related-tracks overlay above: invisible at this opacity, recomputed
              // every frame because the player behind it animates.
              bgcolor: 'rgba(0, 0, 0, 0.95)',
              zIndex: 20,
              overflow: 'auto',
            }}
          >
            <LyricsPlayer
              youtubeId={audio.youtube_id}
              currentTime={currentTime}
              duration={audio.duration}
              onClose={handleLyricsClose}
              embedded={true}
              visualizerTheme={settings.visualizer_theme}
              isLightMode={theme.palette.mode === 'light'}
              description={currentAudioData.description}
              viewCount={currentAudioData.view_count}
              likeCount={currentAudioData.like_count}
              publishedDate={currentAudioData.published_date}
              rating={rating}
              onRate={rate}
              onSeek={seekTo}
            />
          </Box>
        </Fade>
      )}

      {/* Metadata Editor Dialog */}
      {audio.youtube_id && (
        <MetadataEditor
          audio={currentAudioData}
          open={showMetadataEditor}
          onClose={() => setShowMetadataEditor(false)}
          onUpdate={(updatedAudio) => {
            if (currentTrackKey.current === playbackKey(updatedAudio)) setDetails(updatedAudio);
          }}
        />
      )}

      {/* Download/Export Dialog */}
      {audio.youtube_id && (
        <DownloadDialog
          youtubeId={audio.youtube_id}
          title={audio.title}
          open={showDownloadDialog}
          onClose={() => setShowDownloadDialog(false)}
        />
      )}

      {/* Start Radio Menu */}
      <StartRadioMenu
        anchorEl={radioMenuAnchor}
        open={Boolean(radioMenuAnchor)}
        onClose={() => setRadioMenuAnchor(null)}
        track={audio}
      />

      {/* Sleep Timer Dialog */}
      <SleepTimerDialog
        open={showSleepTimerDialog}
        onClose={() => setShowSleepTimerDialog(false)}
      />

      {/* Queue Drawer */}
      <QueueDrawer
        open={showQueueDrawer}
        onClose={handleQueueDrawerClose}
        queue={queue}
        currentIndex={currentQueueIndex}
        onPlayTrack={handleQueuePlayTrack}
        onRemoveTrack={handleQueueRemoveTrack}
        onReorderTrack={handleQueueReorderTrack}
        onClearQueue={handleQueueClear}
      />

      {/* Equalizer Dialog */}
      <EqualizerDialog
        open={showEqualizerDialog}
        onClose={() => setShowEqualizerDialog(false)}
      />

      {/* Add to Playlist Dialog */}
      <AddToPlaylistDialog
        open={showAddToPlaylistDialog}
        onClose={() => setShowAddToPlaylistDialog(false)}
        track={audio}
      />
    </Box>
  );
}
