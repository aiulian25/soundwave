import { playbackKey } from './utils/playbackKey';
import type { ListeningSample } from './utils/listeningTracker';
import { useState, useEffect, useCallback, useRef, lazy, Suspense } from 'react';
import { Routes, Route, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { Alert, Button, ButtonBase, Box, IconButton, Snackbar, Typography, useMediaQuery, useTheme } from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import PauseIcon from '@mui/icons-material/Pause';
import LoginPage from './pages/LoginPage';
import ForcePasswordChangePage from './pages/ForcePasswordChangePage';
import ConfirmEmailPage from './pages/ConfirmEmailPage';
import HomePage from './pages/HomePage';
import LibraryPage from './pages/LibraryPage';
import SearchPage from './pages/SearchPage';
import FavoritesPage from './pages/FavoritesPage';
// Rare / heavy routes are code-split so they stay out of the first-paint bundle.
const ChannelsPage = lazy(() => import('./pages/ChannelsPage'));
const ChannelDetailPage = lazy(() => import('./pages/ChannelDetailPage'));
const PlaylistsPage = lazy(() => import('./pages/PlaylistsPage'));
// Offline documents need both saved-playlist routes in the cached entry graph.
import PlaylistDetailPage from './pages/PlaylistDetailPage';
const SmartPlaylistsPage = lazy(() => import('./pages/SmartPlaylistsPage'));
const SmartPlaylistDetailPage = lazy(() => import('./pages/SmartPlaylistDetailPage'));
const SettingsPage = lazy(() => import('./pages/SettingsPage'));
const LocalFilesPage = lazy(() => import('./pages/LocalFilesPageNew'));
const AdminUsersPage = lazy(() => import('./pages/AdminUsersPage'));
import OfflineManagerPage from './pages/OfflineManagerPage';
const AnalyticsPage = lazy(() => import('./pages/AnalyticsPage'));
const AchievementsPage = lazy(() => import('./pages/AchievementsPage'));
const YearlyWrappedPage = lazy(() => import('./pages/YearlyWrappedPage'));
const ListeningHistoryPage = lazy(() => import('./pages/ListeningHistoryPage'));
import AdminRoute from './components/AdminRoute';
import { PageScroll } from './context/PageScroll';
import LazyRouteBoundary from './components/LazyRouteBoundary';
import Sidebar from './components/Sidebar';
import TopBar from './components/TopBar';
import Player from './components/Player';
import PWAPrompts from './components/PWAPrompts';
import ResumePlaybackDialog from './components/ResumePlaybackDialog';
import RadioIndicator from './components/RadioIndicator';
import { useSmartShuffle } from './hooks/useSmartShuffle';
import { reportTrackEdit, useTrackEdits } from './hooks/useFavoriteEdits';
import { useIntelligentPrefetch } from './hooks/useIntelligentPrefetch';
import { useSettings } from './context/SettingsContext';
import { EqualizerProvider } from './context/EqualizerContext';
import { SleepTimerProvider } from './context/SleepTimerContext';
import { RadioProvider, useRadioController } from './context/RadioContext';
import { NowPlayingProvider, getTrackKey } from './context/NowPlayingContext';
import { AddMusicProvider, SharedLinkRoute } from './context/AddMusicContext';
import { BulkExportProvider } from './context/BulkExportContext';
import { loadResumedQueue, usePlaybackResume, usePlaybackSyncWriter, useRemotePlayback, type PlaybackSession } from './hooks/usePlaybackSync';
import RemotePlaybackBanner from './components/RemotePlaybackBanner';
import StatsTabs from './components/StatsTabs';
import BottomNav, { BOTTOM_NAV_OFFSET } from './components/BottomNav';
import ConfirmDialog from './components/ConfirmDialog';
import { audioCache } from './utils/audioCache';
import { useTranslation } from 'react-i18next';
import {
  beginLogout, claimBrowserData, clearAccountDataForSignIn, finishLogout, onlyLocalCleanupLeft,
  pendingLogout, watchDataOwner, watchLogout,
} from './utils/accountData';
import { AchievementNotificationProvider, useAchievementNotification } from './context/AchievementNotificationContext';
import { flushListeningEvents, watchListeningFailures } from './utils/listeningOutbox';
import { audioAPI, playbackSyncAPI, userAPI, confirmLogout, ensureCsrfCookie, setAuthEventsEnabled } from './api/client';
import type { Audio } from './types';

const UNAVAILABLE_NOTICE_MS = 6000;
// One broken file should not end a listening session, but a dead connection should not skip
// through a whole queue either.
const MAX_CONSECUTIVE_PLAYBACK_FAILURES = 3;
// Resuming starts a little early, so the listener hears where they were.
const RESUME_REWIND_SECONDS = 5;

function ListeningSync({ accountId }: { accountId: number | null }) {
  const { t } = useTranslation();
  const { showAchievements } = useAchievementNotification();
  const [failedListeningOwner, setFailedListeningOwner] = useState<string | null>(null);
  // Waiting plays go out when the app opens and when the connection returns.
  useEffect(() => {
    if (!accountId) return undefined;

    const flush = () => { void flushListeningEvents(showAchievements); };
    const unsubscribe = watchListeningFailures(setFailedListeningOwner);
    flush();
    window.addEventListener('online', flush);
    return () => {
      unsubscribe();
      window.removeEventListener('online', flush);
    };
  }, [accountId, showAchievements]);

  if (failedListeningOwner !== String(accountId)) return null;
  return (
    <Alert
      severity="warning"
      data-testid="listening-sync-warning"
      action={<Button color="inherit" onClick={() => flushListeningEvents(showAchievements)}>{t('listeningHistory.actions.retry')}</Button>}
    >
      {t('listeningHistory.syncFailed')}
    </Alert>
  );
}

function App() {
  const { t } = useTranslation();
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [accountId, setAccountId] = useState<number | null>(null);
  const [logoutId, setLogoutId] = useState(pendingLogout);
  const [retryingLogout, setRetryingLogout] = useState(false);
  const pageScroll = useRef<HTMLDivElement>(null);
  const activeLogout = useRef<string | null>(null);
  const authRevision = useRef(0);
  const [mustChangePassword, setMustChangePassword] = useState(false);
  const [currentAudio, setCurrentAudio] = useState<Audio | null>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false);
  const [playerMinimized, setPlayerMinimized] = useState(false);
  const [{ tracks: queue, index: currentQueueIndex }, setQueue] = useState<{ tracks: Audio[], index: number }>({
    tracks: [], index: 0,
  });
  // Playback position for the sync effects below. A ref, not state: the position
  // changes several times a second and nothing in App's render output uses it.
  const currentTimeRef = useRef(0);
  const theme = useTheme();
  const isDesktop = useMediaQuery(theme.breakpoints.up('lg'));
  const navigate = useNavigate();
  const { pathname } = useLocation();
  
  // Playback sync state
  const pendingResume = useRef<PlaybackSession | null>(null);
  const [unavailableOnResume, setUnavailableOnResume] = useState(0);
  const [playbackNotice, setPlaybackNotice] = useState('');
  const [offlineTracksAtLogout, setOfflineTracksAtLogout] = useState(0);
  const consecutivePlaybackFailures = useRef(0);
  
  const settingsContext = useSettings();

  // Updating the selected track's metadata must never request playback.
  const playTrack = useCallback((track: Audio) => {
    setCurrentAudio(track);
    setIsPlaying(true);
  }, []);
  
  // A mix owns a fresh queue. A pick belongs at the end of the actual queue,
  // even if the listener removed history while the server was choosing it.
  const selectRadioTrack = useCallback((track: Audio, action: 'start' | 'next') => {
    pendingResume.current = null;
    setQueue(previous => {
      const tracks = action === 'start' ? [track] : [...previous.tracks, track];
      return { tracks, index: tracks.length - 1 };
    });
    currentTimeRef.current = 0;
    playTrack(track);
  }, [playTrack]);
  const radio = useRadioController(selectRadioTrack);
  const { isRadioMode, getNextTrack, stopRadio, refreshStatus } = radio;
  const leaveRadio = useCallback(() => {
    pendingResume.current = null;
    void stopRadio();
  }, [stopRadio]);

  // Smart shuffle hook with settings
  const smartShuffle = useSmartShuffle({
    accountId,
    historySize: settingsContext?.settings?.smart_shuffle_history_size ?? 10,
    enabled: settingsContext?.settings?.smart_shuffle_enabled ?? true,
  });

  // Intelligent prefetch hook for caching upcoming tracks
  useIntelligentPrefetch({
    accountId,
    enabled: settingsContext?.settings?.prefetch_enabled !== false && isAuthenticated,
    queue,
    currentIndex: currentQueueIndex,
    currentAudio,
    isPlaying,
    shuffleEnabled: settingsContext?.settings?.shuffle_enabled ?? false,
  });

  // The account's settings first: a session is only read when sync is allowed.
  const loadSettings = settingsContext?.loadSettings;
  const clearSettings = settingsContext?.clearSettings;

  const lockAccount = useCallback(() => {
    authRevision.current++;
    clearSettings?.();
    setAuthEventsEnabled(false);
    leaveRadio();
    currentTimeRef.current = 0;
    consecutivePlaybackFailures.current = 0;
    setUnavailableOnResume(0);
    setPlaybackNotice('');
    setCurrentAudio(null);
    setQueue({ tracks: [], index: 0 });
    setIsPlaying(false);
    setPlayerMinimized(false);
    setMobileDrawerOpen(false);
    setOfflineTracksAtLogout(0);
    setIsAuthenticated(false);
    setMustChangePassword(false);
    setAccountId(null);
    setLogoutId(pendingLogout());
  }, [clearSettings, leaveRadio]);

  const retryLogout = useCallback(async (id: string) => {
    if (pendingLogout() !== id || activeLogout.current === id) return;
    activeLogout.current = id;
    setRetryingLogout(true);
    try {
      await finishLogout(id, async signal => {
        await ensureCsrfCookie(signal);
        if (signal.aborted || pendingLogout() !== id) return false;
        return confirmLogout(signal);
      });
    } finally {
      if (activeLogout.current === id) {
        activeLogout.current = null;
        setLogoutId(pendingLogout());
        setRetryingLogout(false);
      }
    }
  }, []);

  const handleLogout = useCallback(() => {
    const id = beginLogout();
    lockAccount();
    navigate('/', { replace: true });
    void retryLogout(id);
  }, [lockAccount, navigate, retryLogout]);

  useEffect(() => {
    let active = true;
    const revision = authRevision.current;
    const stale = () => !active || revision !== authRevision.current || !!pendingLogout();
    const bootstrapAuth = async () => {
      try {
        await ensureCsrfCookie();
        if (stale()) return;
        const accountRes = await userAPI.account();
        if (stale()) return;
        await claimBrowserData(accountRes.data.id, { adoptUnknown: true });
        if (stale()) return;
        setAccountId(accountRes.data.id);
        setIsAuthenticated(true);
        setAuthEventsEnabled(true);

        // APP-01: if the account still requires a password change, gate the app
        // and skip the rest of the post-auth bootstrap until it's resolved.
        if (accountRes.data?.password_change_required) {
          setMustChangePassword(true);
          return;
        }

        await loadSettings?.();
      } catch {
        if (stale()) return;
        setIsAuthenticated(false);
        setAuthEventsEnabled(false);
      }
    };

    // Never bootstrap from a still-valid session or a cached account during sign-out.
    const stopWatching = watchLogout(lockAccount);
    const pending = pendingLogout();
    setLogoutId(pending);
    if (pending) void retryLogout(pending);
    else void bootstrapAuth();
    const reconnect = () => {
      const id = pendingLogout();
      if (id) void retryLogout(id);
    };
    window.addEventListener('online', reconnect);

    return () => {
      active = false;
      stopWatching();
      window.removeEventListener('online', reconnect);
    };
  }, [lockAccount, loadSettings, retryLogout]);
    
  useEffect(() => {
    // Listen for token expiry events from API client
    const handleAuthRequired = (event: CustomEvent) => {
      console.log('[App] Auth required:', event.detail?.message);
      // Trigger logout to clean up state
      handleLogout();
    };
    
    window.addEventListener('auth-required', handleAuthRequired as EventListener);
    
    return () => {
      window.removeEventListener('auth-required', handleAuthRequired as EventListener);
    };
  }, [handleLogout]);

  // Another tab signed out or switched account: this tab must not keep showing the old one.
  useEffect(() => watchDataOwner(accountId, () => {
    if (!pendingLogout()) window.location.reload();
  }), [accountId]);

  const owner = isAuthenticated && !mustChangePassword && accountId !== null
    && settingsContext?.confirmedSettings?.owner === String(accountId) ? String(accountId) : null;
  const resume = usePlaybackResume(owner, settingsContext?.playbackSyncEnabled ?? false);
  const playbackAccount = resume.account;
  // Only while nothing plays here: this device's own playback always comes first.
  const remotePlayback = useRemotePlayback(!!playbackAccount && !currentAudio, playbackAccount);

  // Cross-device playback sync; can be disabled in settings to reduce battery/data usage.
  usePlaybackSyncWriter({
    enabled: !!playbackAccount,
    account: playbackAccount,
    audio: currentAudio,
    isPlaying,
    queue,
    queueIndex: currentQueueIndex,
    volume: settingsContext?.settings?.volume ?? 100,
    positionRef: currentTimeRef,
  });

  // Update current time from Player (via callback). Writing a ref rather than state
  // keeps the whole App tree from reconciling on every timeupdate event.
  const handleTimeUpdate = useCallback((time: number) => {
    currentTimeRef.current = time;
    if (time > 0) consecutivePlaybackFailures.current = 0;
  }, []);

  // The queue and selection can both change while a save is in flight.
  const playerYoutubeId = currentAudio?.youtube_id;
  useTrackEdits(update => {
    setCurrentAudio(current => current && update(current));
    setQueue(previous => ({ ...previous, tracks: previous.tracks.map(update) }));
  });

  const handlePlayerFavoriteToggle = (audioId: number, isFavorite: boolean, youtubeId: string) => {
    reportTrackEdit(audioId, youtubeId, { is_favorite: isFavorite });
  };

  const handlePlayerRatingChange = (audioId: number, rating: number) => {
    if (playerYoutubeId) reportTrackEdit(audioId, playerYoutubeId, { rating });
  };

  // Handle track selection from related tracks
  const handleRelatedTrackSelect = (audio: Audio) => {
    leaveRadio();
    setQueue(({ tracks, index }) => {
      if (isRadioMode || !tracks.length) return { tracks: [audio], index: 0 };
      // Prefer this occurrence or the next one, wrapping only after the tail.
      const matches = (item: Audio) => item.youtube_id === audio.youtube_id && item.id === audio.id;
      const upcoming = tracks.findIndex((item, i) => i >= index && matches(item));
      const existing = upcoming < 0 ? tracks.findIndex(matches) : upcoming;
      if (existing >= 0) return { tracks, index: existing };
      const updated = [...tracks];
      updated.splice(index + 1, 0, audio);
      return { tracks: updated, index: index + 1 };
    });
    playTrack(audio);
  };

  const handleLoginSuccess = async (passwordChangeRequired = false, loggedInAccountId?: number) => {
    if (pendingLogout()) return;
    const revision = ++authRevision.current;
    // Before anything renders: the previous account's data must not be readable by this one.
    // Either call throws BrowserDataNotCleared, which leaves this account signed out here.
    if (loggedInAccountId === undefined) {
      await clearAccountDataForSignIn();
    } else {
      await claimBrowserData(loggedInAccountId);
    }
    if (revision !== authRevision.current || pendingLogout()) return;
    setAccountId(loggedInAccountId ?? null);
    setIsAuthenticated(true);
    setAuthEventsEnabled(true);

    // APP-01: a forced password change blocks the rest of the app until resolved.
    if (passwordChangeRequired) {
      setMustChangePassword(true);
      return;
    }

    await loadSettings?.();
  };

  // Called when the forced password change completes successfully.
  const handlePasswordChanged = async () => {
    setMustChangePassword(false);
    await loadSettings?.();
  };

  // Handle resume playback from another device
  // Starts the session's track here, from `position`, with its saved queue.
  const resumeFrom = async (session: PlaybackSession, position: number) => {
    if (!playbackAccount?.isCurrent()) return;
    pendingResume.current = session;
    try {
      const response = await audioAPI.get(session.youtube_id, playbackAccount.signal);
      if (!playbackAccount.isCurrent() || pendingResume.current !== session) return;
      const audio = response.data;
      
      if (audio) {
        const resumePosition = Math.max(0, position - RESUME_REWIND_SECONDS);
        
        const resumed = await loadResumedQueue(audio, playbackAccount.signal);
        if (!playbackAccount.isCurrent() || pendingResume.current !== session) return;
        // The saved queue can have changed since the resume offer was shown.
        setQueue(resumed.tracks[resumed.index]?.youtube_id === audio.youtube_id
          ? { tracks: resumed.tracks, index: resumed.index }
          : { tracks: [audio], index: 0 });
        void refreshStatus(audio);
        setUnavailableOnResume(resumed.missing);

        // Set the audio with initial seek position
        playTrack({ ...audio, _initialSeek: resumePosition } as Audio & { _initialSeek: number });
      }
    } catch (error) {
      if (playbackAccount.isCurrent()) console.error('[App] Failed to resume playback:', error);
    } finally {
      if (pendingResume.current === session) pendingResume.current = null;
    }
  };

  const handleResumePlayback = async () => {
    if (!resume.session?.audio_details) return;
    await resumeFrom(resume.session, resume.session.position);
    if (playbackAccount?.isCurrent()) resume.close();
  };

  // The other device kept playing since its last report: carry on from where it is now,
  // so the usual rewind is added back.
  const playRemoteHere = (session: PlaybackSession) =>
    resumeFrom(session, session.position + session.seconds_since_update + RESUME_REWIND_SECONDS);

  const handleDismissResume = () => {
    if (!resume.session || !playbackAccount?.isCurrent()) return;
    pendingResume.current = null;
    resume.close();
    // Only deliberate dismissal clears the server session.
    playbackSyncAPI.clearSession(playbackAccount.signal).catch(() => {});
  };

  // Logging out clears what this device saved for offline listening, so that is asked first.
  const requestLogout = async () => {
    const revision = authRevision.current;
    const savedForOffline = await audioCache.pinnedTrackIds().catch(() => new Set<string>());
    if (revision !== authRevision.current || pendingLogout()) return;
    if (savedForOffline.size === 0) {
      handleLogout();
      return;
    }
    setOfflineTracksAtLogout(savedForOffline.size);
  };

  const toggleMobileDrawer = () => {
    setMobileDrawerOpen(!mobileDrawerOpen);
  };

  // Add current track to play history when it starts playing
  const playingAudioId = currentAudio && playbackKey(currentAudio);
  const { addToHistory } = smartShuffle;
  useEffect(() => {
    if (playingAudioId != null && isPlaying) {
      addToHistory(playingAudioId);
    }
  }, [playingAudioId, isPlaying, addToHistory]);

  const advanceToNext = useCallback(async (feedback?: 'skip' | 'played', sample?: ListeningSample | null, replay?: () => void) => {
    if (isRadioMode) {
      await getNextTrack(feedback, sample);
      return;
    }

    leaveRadio();
    if (queue.length === 0) return;
    
    const shuffleEnabled = settingsContext?.settings?.shuffle_enabled ?? false;
    const smartShuffleEnabled = settingsContext?.settings?.smart_shuffle_enabled ?? true;
    const repeatMode = settingsContext?.settings?.repeat_mode ?? 'none';

    const select = (index: number) => {
      setQueue({ tracks: queue, index });
      // The cursor can move to a new occurrence without changing the stream.
      // In that case the ended element needs an explicit restart.
      if (replay && playbackKey(queue[index]) === playingAudioId) {
        replay();
      } else {
        playTrack(queue[index]);
      }
    };
    
    // Smart shuffle mode
    if (shuffleEnabled && smartShuffleEnabled) {
      const result = smartShuffle.getSmartShuffledNext(queue, currentQueueIndex);
      if (result) {
        select(result.index);
        return;
      }
    }
    
    // Regular shuffle (random)
    if (shuffleEnabled && !smartShuffleEnabled) {
      const availableIndices = queue
        .map((_, i) => i)
        .filter(i => i !== currentQueueIndex);
      if (availableIndices.length > 0) {
        const randomIdx = availableIndices[Math.floor(Math.random() * availableIndices.length)];
        select(randomIdx);
        return;
      }
    }
    
    // Normal sequential playback
    if (currentQueueIndex < queue.length - 1) {
      select(currentQueueIndex + 1);
    } else if (repeatMode === 'all') {
      // At end of queue with repeat all - wrap to beginning
      select(0);
    }
  }, [queue, currentQueueIndex, playingAudioId, settingsContext?.settings?.shuffle_enabled, settingsContext?.settings?.smart_shuffle_enabled, settingsContext?.settings?.repeat_mode, smartShuffle, isRadioMode, getNextTrack, leaveRadio, playTrack]);

  const playPrevious = () => {
    if (queue.length > 0 && currentQueueIndex > 0) {
      leaveRadio();
      const prevIndex = currentQueueIndex - 1;
      setQueue({ tracks: queue, index: prevIndex });
      playTrack(queue[prevIndex]);
    }
  };

  // Hiding the player would drop keyboard focus to nowhere, so it moves with the player: the
  // mini player takes it when it appears, and the minimize button gets it back here.
  const wasMinimized = useRef(false);
  useEffect(() => {
    if (wasMinimized.current && !playerMinimized) {
      document.querySelector<HTMLElement>('[data-testid="player-minimize"]')?.focus();
    }
    wasMinimized.current = playerMinimized;
  }, [playerMinimized]);

  const handleSkip = useCallback((sample: ListeningSample | null) => advanceToNext('skip', sample), [advanceToNext]);

  const handleTrackEnded = useCallback((replay: () => void, sample: ListeningSample | null) => {
    // If radio is exhausted the player should stay stopped. A fresh pick starts it again.
    if (isRadioMode) setIsPlaying(false);
    return advanceToNext('played', sample, replay);
  }, [isRadioMode, advanceToNext]);

  const hasNextTrack = isRadioMode || queue.length > 1 && (
    Boolean(settingsContext?.settings?.shuffle_enabled)
    || settingsContext?.settings?.repeat_mode === 'all'
    || currentQueueIndex < queue.length - 1
  );

  // The player could not play the current track: say which one, and move on if that can help.
  const handlePlaybackError = useCallback(() => {
    if (!currentAudio) return;

    consecutivePlaybackFailures.current += 1;
    const failedTooOften = consecutivePlaybackFailures.current >= MAX_CONSECUTIVE_PLAYBACK_FAILURES;
    if (failedTooOften) {
      setIsPlaying(false);
      setPlaybackNotice(t('player.errors.stoppedAfterSeveral'));
      return;
    }
    if (!hasNextTrack) {
      setIsPlaying(false);
      setPlaybackNotice(t('player.errors.cannotPlay', { title: currentAudio.title }));
      return;
    }
    setPlaybackNotice(t('player.errors.cannotPlaySkipping', { title: currentAudio.title }));
    advanceToNext();
  }, [currentAudio, hasNextTrack, advanceToNext, t]);

  const setAudioWithQueue = (audio: Audio, audioQueue?: Audio[]) => {
    leaveRadio();
    playTrack(audio);
    const tracks = audioQueue?.length ? audioQueue : [audio];
    const occurrence = tracks.indexOf(audio);
    const index = occurrence >= 0 ? occurrence : tracks.findIndex(item => playbackKey(item) === playbackKey(audio));
    setQueue({ tracks, index: Math.max(0, index) });
  };

  // Queue management handlers
  const handleQueueReorder = useCallback((fromIndex: number, toIndex: number) => {
    if (fromIndex === toIndex) return;
    setQueue(previous => {
      const tracks = [...previous.tracks];
      const [removed] = tracks.splice(fromIndex, 1);
      tracks.splice(toIndex, 0, removed);
      let index = previous.index;
      if (fromIndex === index) index = toIndex;
      else if (fromIndex < index && toIndex >= index) index--;
      else if (fromIndex > index && toIndex <= index) index++;
      return { tracks, index };
    });
  }, []);

  const handleRemoveFromQueue = useCallback((index: number) => {
    setQueue(previous => {
      if (index === previous.index) return previous;
      const tracks = [...previous.tracks];
      tracks.splice(index, 1);
      return { tracks, index: index < previous.index ? previous.index - 1 : previous.index };
    });
  }, []);

  const handlePlayQueueTrack = useCallback((index: number) => {
    if (index >= 0 && index < queue.length) {
      leaveRadio();
      setQueue({ tracks: queue, index });
      playTrack(queue[index]);
    }
  }, [queue, leaveRadio, playTrack]);

  const handleClearQueue = useCallback(() => {
    if (currentAudio) setQueue({ tracks: [currentAudio], index: 0 });
  }, [currentAudio]);

  // Public route: email-change confirmation, reachable from the emailed link even
  // when logged out / on another device (APP-10).
  if (window.location.pathname === '/confirm-email') {
    return <ConfirmEmailPage />;
  }

  if (logoutId) {
    return (
      <Box sx={{ minHeight: '100dvh', display: 'grid', placeItems: 'center', p: 3 }}>
        <Alert severity="warning" data-testid="logout-pending" sx={{ maxWidth: 480 }}>
          {t(onlyLocalCleanupLeft(logoutId) ? 'topbar.logoutCleanup' : 'topbar.logoutPending')}
          <Box sx={{ mt: 1 }}>
            <Button
              color="inherit" variant="outlined" data-testid="logout-retry"
              disabled={retryingLogout} onClick={() => void retryLogout(logoutId)}
            >
              {t(retryingLogout ? 'topbar.logoutChecking' : 'topbar.logoutRetry')}
            </Button>
          </Box>
        </Alert>
      </Box>
    );
  }

  if (!isAuthenticated) {
    return <LoginPage onLoginSuccess={handleLoginSuccess} />;
  }

  // APP-01: block the entire app behind a forced password change when required.
  if (mustChangePassword) {
    return <ForcePasswordChangePage onChanged={handlePasswordChanged} onLogout={handleLogout} />;
  }

  return (
    <SleepTimerProvider key={accountId}>
    <AchievementNotificationProvider>
    <EqualizerProvider>
    <RadioProvider value={radio}>
    <AddMusicProvider>
    <BulkExportProvider>
    <Box sx={{ display: 'flex', height: '100vh', backgroundColor: 'background.default' }}>
      {/* Sidebar - Desktop Permanent, Mobile Drawer */}
      <Sidebar mobileOpen={mobileDrawerOpen} onMobileClose={() => setMobileDrawerOpen(false)} />

      {/* Main Content */}
      <Box sx={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', position: 'relative' }}>
        {/* Top Gradient Fade */}
        <Box
          sx={{
            position: 'absolute',
            top: 0,
            left: 0,
            right: 0,
            height: '96px',
            background: (theme) =>
              `linear-gradient(to bottom, ${theme.palette.background.default} 0%, transparent 100%)`,
            zIndex: 10,
            pointerEvents: 'none',
          }}
        />
        
        {/* Top Bar */}
        <TopBar onLogout={requestLogout} onMenuClick={toggleMobileDrawer} />

        <ListeningSync accountId={accountId} />

        {/* Radio Indicator - Shows when radio mode is active */}
        {isRadioMode && (
          <Box sx={{ px: 4, pt: 1 }}>
            <RadioIndicator />
          </Box>
        )}

        {/* Page Content */}
        <Box ref={pageScroll} data-testid="page-scroll"
          sx={{
            flex: 1,
            overflow: 'auto',
            px: 4,
            py: 2,
            pb: 3,
            '&::-webkit-scrollbar': {
              display: 'none',
            },
            msOverflowStyle: 'none',
            scrollbarWidth: 'none',
          }}
        >
          <LazyRouteBoundary key={pathname}>
          <Suspense
            fallback={
              <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: '50vh' }}>
                <Box sx={{ width: 36, height: 36, borderRadius: '50%', border: '3px solid', borderColor: 'divider', borderTopColor: 'primary.main', animation: 'spin 0.8s linear infinite', '@keyframes spin': { to: { transform: 'rotate(360deg)' } } }} />
              </Box>
            }
          >
          <NowPlayingProvider
            trackKey={getTrackKey(currentAudio) ?? remotePlayback?.youtube_id ?? null}
            isPlaying={currentAudio ? isPlaying : Boolean(remotePlayback)}
          >
          {remotePlayback && (
            <RemotePlaybackBanner session={remotePlayback} onPlayHere={() => playRemoteHere(remotePlayback)} />
          )}
          <PageScroll.Provider value={pageScroll}>
          <Routes>
            <Route path="/" element={<HomePage setCurrentAudio={setAudioWithQueue} />} />
            <Route path="/search" element={<SearchPage setCurrentAudio={setAudioWithQueue} />} />
            <Route path="/library" element={<LibraryPage setCurrentAudio={setAudioWithQueue} />} />
            <Route path="/favorites" element={<FavoritesPage setCurrentAudio={setAudioWithQueue} />} />
            <Route path="/channels" element={<ChannelsPage />} />
            <Route path="/channels/:channelId" element={<ChannelDetailPage setCurrentAudio={setAudioWithQueue} />} />
            <Route path="/playlists" element={<PlaylistsPage />} />
            <Route path="/playlists/:playlistId" element={<PlaylistDetailPage setCurrentAudio={setAudioWithQueue} />} />
            <Route path="/smart-playlists" element={<SmartPlaylistsPage setCurrentAudio={setAudioWithQueue} />} />
            <Route path="/smart-playlist/:playlistId" element={<SmartPlaylistDetailPage setCurrentAudio={setAudioWithQueue} />} />
            <Route path="/analytics" element={<><StatsTabs /><AnalyticsPage /></>} />
            <Route path="/achievements" element={<><StatsTabs /><AchievementsPage /></>} />
            <Route path="/wrapped" element={<><StatsTabs /><YearlyWrappedPage /></>} />
            <Route path="/history" element={<><StatsTabs /><ListeningHistoryPage onTrackSelect={setAudioWithQueue} /></>} />
            <Route path="/local-files" element={accountId !== null && <LocalFilesPage setCurrentAudio={setAudioWithQueue} accountId={accountId} />} />
            <Route path="/offline" element={<OfflineManagerPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="/share" element={<SharedLinkRoute />} />
            <Route path="/settings/users" element={<AdminRoute><AdminUsersPage /></AdminRoute>} />
            <Route path="/admin/users" element={<Navigate to="/settings/users" replace />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
          </PageScroll.Provider>
          </NowPlayingProvider>
          </Suspense>
          </LazyRouteBoundary>
        </Box>

        <BottomNav />
      </Box>

      {/* Keep the audio element and play tracker mounted across breakpoints. */}
      {currentAudio && (
        <>
          {/* Backdrop - Click outside to minimize */}
          {!isDesktop && !playerMinimized && (
            <Box
              onClick={() => setPlayerMinimized(true)}
              sx={{
                position: 'fixed',
                top: 0,
                left: 0,
                right: 0,
                bottom: 0,
                bgcolor: 'rgba(0, 0, 0, 0.5)',
                zIndex: 999,
                backdropFilter: 'blur(4px)',
              }}
            />
          )}

          <Box
            sx={isDesktop ? {
              width: 380,
              display: 'flex',
              flexDirection: 'column',
              bgcolor: 'background.paper',
              borderLeft: '1px solid',
              borderColor: 'rgba(255, 255, 255, 0.05)',
              position: 'relative',
              overflow: 'hidden',
            } : {
              position: 'fixed',
              bottom: 0,
              left: 0,
              right: 0,
              zIndex: 1000,
              maxHeight: '85vh',
              overflowY: 'auto',
              transform: playerMinimized ? 'translateY(100%)' : 'translateY(0)',
              transition: 'transform 0.3s ease-in-out',
              visibility: playerMinimized ? 'hidden' : 'visible',
            }}
          >
            <Player 
              audio={currentAudio} 
              isPlaying={isPlaying} 
              setIsPlaying={setIsPlaying} 
              onClose={() => {
                setCurrentAudio(null);
                leaveRadio();
              }}
              onMinimize={isDesktop ? undefined : () => setPlayerMinimized(true)}
              onNext={handleSkip}
              onTrackEnded={handleTrackEnded}
              onPlaybackError={handlePlaybackError}
              onPrevious={playPrevious}
              hasNext={hasNextTrack}
              hasPrevious={currentQueueIndex > 0}
              onFavoriteToggle={handlePlayerFavoriteToggle}
              onRatingChange={handlePlayerRatingChange}
              onTrackSelect={handleRelatedTrackSelect}
              onTimeUpdate={handleTimeUpdate}
              initialSeek={(currentAudio as any)._initialSeek}
              isRadioMode={isRadioMode}
              queue={queue}
              currentQueueIndex={currentQueueIndex}
              onQueueReorder={handleQueueReorder}
              onRemoveFromQueue={handleRemoveFromQueue}
              onPlayQueueTrack={handlePlayQueueTrack}
              onClearQueue={handleClearQueue}
            />
          </Box>

          {/* Minimized Player Bar */}
          {!isDesktop && playerMinimized && (
            <Box
              sx={{
                display: { xs: 'flex', lg: 'none' },
                position: 'fixed',
                bottom: { xs: BOTTOM_NAV_OFFSET, md: 0 },
                left: 0,
                right: 0,
                height: 72,
                bgcolor: 'background.paper',
                borderTop: '1px solid',
                borderColor: 'rgba(255, 255, 255, 0.1)',
                alignItems: 'center',
                px: 2,
                gap: 2,
                zIndex: 1000,
              }}
            >
              <ButtonBase
                autoFocus
                onClick={() => setPlayerMinimized(false)}
                aria-label={t('player.a11y.restore', { title: currentAudio.title })}
                sx={{
                  flex: 1,
                  minWidth: 0,
                  height: '100%',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'flex-start',
                  textAlign: 'left',
                  gap: 2,
                  transition: 'all 0.2s ease',
                  '&:active': {
                    bgcolor: 'rgba(255, 255, 255, 0.05)',
                  },
                  '&:focus-visible': {
                    outline: '2px solid',
                    outlineColor: 'primary.main',
                  },
                }}
              >
              {/* Album Art */}
              <Box
                component="img"
                src={currentAudio.cover_art_url || '/img/icons/icon-192x192.png'}
                alt={currentAudio.title}
                sx={{
                  width: 48,
                  height: 48,
                  borderRadius: 1,
                  objectFit: 'cover',
                  flexShrink: 0,
                }}
              />
              
              {/* Track Info */}
              <Box sx={{ flex: 1, minWidth: 0 }}>
                <Typography 
                  variant="body2" 
                  sx={{ 
                    fontWeight: 600, 
                    color: 'text.primary',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                  }}
                >
                  {currentAudio.title}
                </Typography>
                <Typography 
                  variant="caption" 
                  sx={{ 
                    color: 'text.secondary',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                    display: 'block',
                  }}
                >
                  {currentAudio.artist || t('player.unknownArtist')}
                </Typography>
              </Box>
              </ButtonBase>

              {/* Play/Pause Button */}
              <IconButton
                onClick={() => setIsPlaying(!isPlaying)}
                aria-label={isPlaying ? t('player.a11y.pause') : t('player.a11y.play')}
                sx={{
                  bgcolor: 'primary.main',
                  color: 'background.dark',
                  width: 40,
                  height: 40,
                  flexShrink: 0,
                  '&:hover': {
                    bgcolor: 'primary.main',
                    transform: 'scale(1.05)',
                  },
                }}
              >
                {isPlaying ? <PauseIcon /> : <PlayArrowIcon />}
              </IconButton>
            </Box>
          )}
        </>
      )}

      {/* Resume Playback Dialog - Shows when user has an active session from another device */}
      <Snackbar
        open={unavailableOnResume > 0}
        autoHideDuration={UNAVAILABLE_NOTICE_MS}
        onClose={() => setUnavailableOnResume(0)}
        message={t('resumePlayback.tracksUnavailable', { count: unavailableOnResume })}
      />
      <Snackbar
        open={playbackNotice !== ''}
        autoHideDuration={UNAVAILABLE_NOTICE_MS}
        onClose={() => setPlaybackNotice('')}
        message={playbackNotice}
        anchorOrigin={{ vertical: 'top', horizontal: 'center' }}
        data-testid="playback-notice"
      />
      <ResumePlaybackDialog
        open={!!resume.session}
        session={resume.session}
        onResume={handleResumePlayback}
        onDismiss={handleDismissResume}
      />

      <ConfirmDialog
        open={offlineTracksAtLogout > 0}
        title={t('topbar.logoutConfirm.title')}
        message={t('topbar.logoutConfirm.message', { count: offlineTracksAtLogout })}
        confirmLabel={t('topbar.logout')}
        onConfirm={() => {
          setOfflineTracksAtLogout(0);
          handleLogout();
        }}
        onCancel={() => setOfflineTracksAtLogout(0)}
      />

      {/* PWA Prompts */}
      <PWAPrompts />
    </Box>
    </BulkExportProvider>
    </AddMusicProvider>
    </RadioProvider>
    </EqualizerProvider>
    </AchievementNotificationProvider>
    </SleepTimerProvider>
  );
}

export default App;
