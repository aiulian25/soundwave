import { useTrackEdits } from '../hooks/useFavoriteEdits';
import { useState, useEffect, useCallback, useRef } from 'react';
import {
  Box,
  Typography,
  IconButton,
  CircularProgress,
  Alert,
  Chip,
  LinearProgress,
  Button,
  Snackbar,
  Tooltip,
  Card,
} from '@mui/material';
import {
  PlayArrow as PlayIcon,
  ArrowBack as BackIcon,
  Download as DownloadIcon,
  Shuffle as ShuffleIcon,
  CloudDownload as CloudDownloadIcon,
  DeleteOutline as DeleteIcon,
  CloudDone as CloudDoneIcon,
  WifiOff as WifiOffIcon,
  Storage as StorageIcon,
  OfflinePin as OfflinePinIcon,
  Sync as SyncIcon,
  FolderZip as FolderZipIcon,
} from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { formatDuration } from '../utils/formatDuration';
import { useParams, useNavigate } from 'react-router-dom';
import { playlistAPI } from '../api/client';
import { downloadOriginalTracks } from '../utils/trackExport';
import { fetchPlaylistItems } from '../utils/fetchAll';
import PlaylistExportDialog from '../components/PlaylistExportDialog';
import DownloadDialog from '../components/DownloadDialog';
import { usePWA, CacheProgress } from '../context/PWAContext';
import { offlineStorage } from '../utils/offlineStorage';
import { captureAccountRequest } from '../utils/accountRequests';
import { PlaylistRemovalBlocked, offlineAudioUrl, removeOfflinePlaylist, saveOfflinePlaylist, verifiedOfflinePlaylist, withPlaylistSave } from '../utils/offlineLibrary';
import { audioCache } from '../utils/audioCache';
import TrackActionsMenu from '../components/TrackActionsMenu';
import TrackTable from '../components/TrackTable';
import type { Audio } from '../types';

interface PlaylistItem {
  id: number;
  position: number;
  added_date: string;
  audio: Audio;
  file_available?: boolean;
}

// Older servers and verified offline manifests predate the per-item flag.
const available = (item: PlaylistItem) => item.file_available ?? Boolean(item.audio.file_path);

// A playlist the user builds by hand; a subscribed one mirrors YouTube and would be refilled by sync.
const CUSTOM_PLAYLIST_TYPE = 'custom';

interface PlaylistDetail {
  id: number;
  playlist_id: string;
  title: string;
  description: string;
  channel_name: string;
  thumbnail_url: string;
  subscribed: boolean;
  offline?: boolean;
  playlist_type?: 'youtube' | 'custom';
  item_count: number;
  remote_total?: number | null;
  remote_unavailable_count?: number;
  pending?: number;
  failed?: number;
  downloaded_count: number;
  last_refresh: string | null;
  sync_status: 'pending' | 'syncing' | 'success' | 'failed' | 'stale';
  status_display: string;
  error_message: string;
  active: boolean;
  progress_percent: number;
  items?: PlaylistItem[];
}

interface PlaylistDetailPageProps {
  setCurrentAudio: (audio: Audio, queue?: Audio[]) => void;
}

export default function PlaylistDetailPage({ setCurrentAudio }: PlaylistDetailPageProps) {
  const { playlistId } = useParams<{ playlistId: string }>();
  const navigate = useNavigate();
  const { t, i18n } = useTranslation();
  const { offlineSupport, isOnline, cachePlaylist, cancelPlaylistCache, removePlaylistCache, cacheSize } = usePWA();
  const [playlist, setPlaylist] = useState<PlaylistDetail | null>(null);
  const [loading, setLoading] = useState(true);
  // A long playlist shows its first tracks at once; what needs every track waits for this.
  const [itemsComplete, setItemsComplete] = useState(false);
  const latestLoad = useRef<symbol>();
  const activeId = useRef(playlistId);
  const recheckTimer = useRef<number>();
  const [error, setError] = useState('');
  const [snackbarOpen, setSnackbarOpen] = useState(false);
  const [snackbarMessage, setSnackbarMessage] = useState('');
  const [exportDialogOpen, setExportDialogOpen] = useState(false);
  const [exportTrackId, setExportTrackId] = useState<string | null>(null);
  const [isOfflineAvailable, setIsOfflineAvailable] = useState(false);
  const [isDownloadingOffline, setIsDownloadingOffline] = useState(false);
  const [account] = useState(captureAccountRequest);
  const [offlineProgress, setOfflineProgress] = useState<CacheProgress | null>(null);
  const [offlineTracks, setOfflineTracks] = useState<Set<string>>(new Set());
  const [offlineCounts, setOfflineCounts] = useState({ available: 0, missing: 0 });

  // Check which tracks are available offline
  const checkOfflineTracks = useCallback(async () => {
    if (!playlist?.items) return;
    
    const request = latestLoad.current;
    const offlineSet = new Set<string>();
    for (const item of playlist.items) {
      if (item.audio.youtube_id) {
        const isOffline = await audioCache.isAvailableOffline(item.audio.youtube_id);
        if (isOffline) {
          offlineSet.add(item.audio.youtube_id);
        }
      }
    }
    if (request === latestLoad.current) setOfflineTracks(offlineSet);
  }, [playlist?.items]);

  useEffect(() => {
    activeId.current = playlistId;
    if (playlistId) {
      loadPlaylist();
      checkOfflineAvailability();
    }
    return () => {
      activeId.current = undefined;
      latestLoad.current = undefined;
      window.clearTimeout(recheckTimer.current);
    };
  }, [playlistId, isOnline]);

  // Check offline tracks when playlist loads or offline status changes
  useEffect(() => {
    if (playlist?.items && itemsComplete) {
      checkOfflineTracks();
    }
  }, [playlist?.items, itemsComplete, isOfflineAvailable, checkOfflineTracks]);

  const showOfflineCounts = (verified: { downloaded_count: number; missing_count: number } | null) => {
    const available = verified?.downloaded_count ?? 0;
    setOfflineCounts({ available, missing: verified?.missing_count ?? 0 });
    setIsOfflineAvailable(available > 0);
  };

  const checkOfflineAvailability = async () => {
    if (!playlistId) return;
    const request = latestLoad.current;
    try {
      const cachedPlaylist = await verifiedOfflinePlaylist(playlistId);
      if (request === latestLoad.current) showOfflineCounts(cachedPlaylist);
    } catch (err) {
      console.error('Failed to check offline status:', err);
    }
  };

  const showCachedPlaylist = (cachedPlaylist: PlaylistDetail) => {
    setPlaylist(cachedPlaylist);
    setItemsComplete(true);
  };

  const loadPlaylist = async (afterRemoval = false) => {
    if (activeId.current !== playlistId) return;
    const thisLoad = Symbol();
    latestLoad.current = thisLoad;
    const isLatestLoad = () => latestLoad.current === thisLoad;
    try {
      setLoading(true);
      setItemsComplete(false);
      
      // If offline, try to load from IndexedDB first
      if (!isOnline && !afterRemoval) {
        const cachedPlaylist = await verifiedOfflinePlaylist(playlistId!);
        if (!isLatestLoad()) return;
        if (cachedPlaylist && cachedPlaylist.items) {
          showCachedPlaylist({
            ...cachedPlaylist,
            sync_status: 'success',
            status_display: t('playlistDetail.status.offline'),
            offline: true,
          } as PlaylistDetail);
          showOfflineCounts(cachedPlaylist);
          setError('');
          return;
        } else {
          setError(t('playlistDetail.errors.notAvailableOffline'));
          return;
        }
      }
      
      // Online: the playlist first, then its tracks a page at a time
      const response = await playlistAPI.get(playlistId!);
      if (!isLatestLoad()) return;
      await fetchPlaylistItems(playlistId!, undefined, (itemsSoFar) => {
        if (!isLatestLoad()) return;
        setPlaylist({ ...response.data, items: [...itemsSoFar] });
        setLoading(false);
      });
      if (!isLatestLoad()) return;
      setItemsComplete(true);
      setError('');
    } catch (err: any) {
      if (!isLatestLoad()) return;
      // The saved offline copy can still contain the removed membership.
      if (afterRemoval) {
        setError(t('playlistDetail.errors.loadFailed'));
        return;
      }
      console.error('Failed to load playlist:', err);
      
      // If online request fails, try offline cache as fallback
      try {
        const cachedPlaylist = await verifiedOfflinePlaylist(playlistId!);
        if (!isLatestLoad()) return;
        if (cachedPlaylist && cachedPlaylist.items) {
          showCachedPlaylist({
            ...cachedPlaylist,
            sync_status: 'success',
            status_display: t('playlistDetail.status.cached'),
            offline: true,
          } as PlaylistDetail);
          showOfflineCounts(cachedPlaylist);
          setError('');
          return;
        }
      } catch (cacheErr) {
        console.error('Failed to load from cache:', cacheErr);
      }
      
      if (!isLatestLoad()) return;
      setError(err.response?.data?.detail || t('playlistDetail.errors.loadFailed'));
    } finally {
      if (isLatestLoad()) setLoading(false);
    }
  };

  const handleDownloadPlaylist = async () => {
    if (!playlist?.items || !account?.isCurrent()) return;
    const downloadedTracks = playlist.items.filter(item => available(item) && item.audio.youtube_id);
    
    if (downloadedTracks.length === 0) {
      setSnackbarMessage(t('playlistDetail.errors.noDownloadedTracksToSave'));
      setSnackbarOpen(true);
      return;
    }
    
    setSnackbarMessage(t('playlistDetail.messages.downloadingTracks', { count: downloadedTracks.length }));
    setSnackbarOpen(true);
    
    await downloadOriginalTracks(downloadedTracks.map(item => item.audio), 'audio', account);
  };

  const handleForceRecheck = async () => {
    if (!playlistId) return;
    try {
      await playlistAPI.forceRecheck(playlistId);
      setSnackbarMessage(t('playlistDetail.messages.forceRecheckStarted'));
      setSnackbarOpen(true);
      // Reload after delay to pick up new status
      if (activeId.current !== playlistId) return;
      window.clearTimeout(recheckTimer.current);
      recheckTimer.current = window.setTimeout(() => loadPlaylist(), 30000);
    } catch (err: any) {
      setSnackbarMessage(t('playlistDetail.messages.forceRecheckFailed', { error: err.response?.data?.detail || err.message || t('common.unknownError') }));
      setSnackbarOpen(true);
    }
  };

  /** The track left this list: it was deleted from the library or removed from the playlist. */
  const handleTrackGone = () => {
    if (activeId.current !== playlistId) return;
    // Invalidate any older page immediately and read both counts and membership.
    setExportTrackId(null);
    setExportDialogOpen(false);
    void loadPlaylist(true);
  };


  useTrackEdits(update => setPlaylist(prev => prev?.items ? {
    ...prev, items: prev.items.map(item => ({ ...item, audio: update(item.audio) })),
  } : prev));
  const handleTrackUpdate = (updatedTrack: Audio) => {
    // Update the local state when a track is updated
    setPlaylist(prev => {
      if (!prev?.items) return prev;
      return {
        ...prev,
        items: prev.items.map(item => 
          item.audio.id === updatedTrack.id 
            ? { ...item, audio: updatedTrack }
            : item
        )
      };
    });
  };

  const workerUnavailable = offlineSupport === 'unsupported' || offlineSupport === 'unavailable';
  const handleCacheForOffline = async () => {
    if (!playlist?.items || !isOnline) {
      setSnackbarMessage(isOnline ? t('playlistDetail.errors.noTracksToCache') : t('playlistDetail.errors.mustBeOnline'));
      setSnackbarOpen(true);
      return;
    }

    const downloadedTracks = playlist.items.filter(available);
    if (downloadedTracks.length === 0) {
      setSnackbarMessage(t('playlistDetail.errors.noTracksDownloadedYet'));
      setSnackbarOpen(true);
      return;
    }

    setIsDownloadingOffline(true);
    setOfflineProgress({ current: 0, total: downloadedTracks.length + 1, percent: 0, currentItem: t('playlistDetail.messages.starting'), status: 'downloading' });

    try {
      // Build audio URLs for caching
      const audioUrls = downloadedTracks.map(item => offlineAudioUrl(item.audio.youtube_id!));

      const manifest = {
        id: playlist.id,
        playlist_id: playlist.playlist_id,
        playlist_type: playlist.playlist_type,
        title: playlist.title,
        description: playlist.description,
        channel_name: playlist.channel_name,
        thumbnail_url: playlist.thumbnail_url,
        item_count: playlist.item_count,
        downloaded_count: downloadedTracks.length,
        items: downloadedTracks.map(item => ({
          id: item.id,
          position: item.position,
          audio: item.audio,
        })),
        offline: true,
      };
      const { result, saved } = await withPlaylistSave(async () => {
        const result = await cachePlaylist(manifest.playlist_id, audioUrls, setOfflineProgress);
        if (result.notStarted) return { result, saved: null };
        // Record only what actually arrived, including a partially completed fill.
        const saved = await saveOfflinePlaylist({ ...manifest, lastSync: Date.now() });
        return { result, saved };
      });
      if (!saved) {
        setSnackbarMessage(t(result.canceled ? 'playlistDetail.messages.cacheCanceled' : 'playlistDetail.errors.cacheFailed'));
        return;
      }
      showOfflineCounts(saved.items.length > 0 ? saved : null);
      await checkOfflineTracks();

      if (saved.items.length === 0) {
        setSnackbarMessage(t(result.canceled ? 'playlistDetail.messages.cacheCanceled' : 'playlistDetail.errors.cacheFailed'));
        return;
      }

      if (!result.canceled) {
        // Lyrics are optional, so a track without them still counts as available.
        for (const item of saved.items) {
          if (!account?.isCurrent()) break;
          try {
            const lyricsResponse = await fetch(`/api/audio/${item.audio.youtube_id}/lyrics/`, {
              credentials: 'include', signal: account.signal,
            });
            if (lyricsResponse.ok && account.isCurrent()) {
              const data = await lyricsResponse.json();
              if (account.isCurrent()) await offlineStorage.saveLyrics(item.audio.youtube_id, data, account);
            }
          } catch (err) {
            if (!account.isCurrent()) break;
            console.log('[Offline] Could not cache lyrics for:', item.audio.title);
          }
        }
      }

      if (saved.missing_count > 0) {
        setSnackbarMessage(t('playlistDetail.messages.cachePartial', { cached: saved.downloaded_count, failed: saved.missing_count }));
      } else {
        setSnackbarMessage(t('playlistDetail.messages.cacheSuccess', { count: saved.downloaded_count }));
      }
    } catch (err) {
      console.error('Failed to cache offline:', err);
      setSnackbarMessage(t('playlistDetail.errors.offlineCachingFailed'));
    } finally {
      setIsDownloadingOffline(false);
      setOfflineProgress(null);
      setSnackbarOpen(true);
    }
  };

  const handleRemoveOffline = async () => {
    if (!playlist?.items) return;

    try {
      await removeOfflinePlaylist(playlist, removePlaylistCache);

      showOfflineCounts(null);
      // A track another saved playlist needs is still available, so ask rather than assume.
      await checkOfflineTracks();
      setSnackbarMessage(t('playlistDetail.messages.offlineDataRemoved'));
      setSnackbarOpen(true);
    } catch (err) {
      console.error('Failed to remove offline data:', err);
      setSnackbarMessage(err instanceof PlaylistRemovalBlocked ? t(`offlineManager.removal.${err.reason}`) : t('playlistDetail.errors.removeOfflineFailed'));
      setSnackbarOpen(true);
    }
  };
  
  const handlePlayAll = () => {
    if (!playlist?.items) return;
    const downloadedTracks = playlist.items
      .filter(available)
      .map(item => item.audio);
    
    if (downloadedTracks.length > 0) {
      setCurrentAudio(downloadedTracks[0], downloadedTracks);
      setSnackbarMessage(t('playlistDetail.messages.playingTracks', { count: downloadedTracks.length }));
      setSnackbarOpen(true);
    } else {
      setSnackbarMessage(t('playlistDetail.errors.noDownloadedTracksToPlay'));
      setSnackbarOpen(true);
    }
  };

  const handleShuffle = () => {
    if (!playlist?.items) return;
    const downloadedTracks = playlist.items
      .filter(available)
      .map(item => item.audio);
    
    if (downloadedTracks.length > 0) {
      // Shuffle array using Fisher-Yates algorithm
      const shuffled = [...downloadedTracks];
      for (let i = shuffled.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
      }
      setCurrentAudio(shuffled[0], shuffled);
      setSnackbarMessage(t('playlistDetail.messages.shuffledTracks', { count: shuffled.length }));
      setSnackbarOpen(true);
    } else {
      setSnackbarMessage(t('playlistDetail.errors.noDownloadedTracksToShuffle'));
      setSnackbarOpen(true);
    }
  };


  const formatDate = (dateString: string) => {
    const date = new Date(dateString);
    return date.toLocaleDateString(i18n.language === 'ro' ? 'ro-RO' : 'en-US', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    });
  };

  const getStatusColor = (status: string): 'default' | 'primary' | 'success' | 'error' | 'warning' => {
    switch (status) {
      case 'syncing': return 'primary';
      case 'success': return 'success';
      case 'failed': return 'error';
      case 'stale': return 'warning';
      default: return 'default';
    }
  };

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: '60vh' }}>
        <CircularProgress />
      </Box>
    );
  }

  if (error || !playlist) {
    return (
      <Box>
        <IconButton aria-label={t('common.back')} onClick={() => navigate('/playlists')} sx={{ mb: 2 }}>
          <BackIcon />
        </IconButton>
        <Alert severity="error">{error || t('playlistDetail.errors.notFound')}</Alert>
      </Box>
    );
  }

  const offlineCardCopy = () => {
    if (!isOfflineAvailable) {
      return { title: t('playlistDetail.cacheCard.cacheTitle'), description: t('playlistDetail.cacheCard.cacheDescription') };
    }
    if (offlineCounts.missing > 0) {
      return {
        title: t('playlistDetail.cacheCard.partialTitle'),
        description: t('playlistDetail.cacheCard.partialDescription', offlineCounts),
      };
    }
    return {
      title: t('playlistDetail.cacheCard.readyTitle'),
      description: t('playlistDetail.cacheCard.readyDescription', { count: offlineCounts.available }),
    };
  };
  const { title: offlineCardTitle, description: offlineCardDescription } = offlineCardCopy();

  const live = isOnline && !playlist.offline;
  const trackTotal = playlist.remote_total ?? playlist.item_count;
  const outstandingStats = [
    { key: 'pending', count: playlist.pending ?? 0 },
    { key: 'failed', count: playlist.failed ?? 0 },
    { key: 'unavailable', count: playlist.remote_unavailable_count ?? 0 },
  ].filter(({ count }) => count > 0);

  const playlistItems = playlist.items ?? [];
  const playableQueue = playlistItems.filter(available).map(item => item.audio);
  const hasEveryDownloadedTrack = itemsComplete && playableQueue.length > 0;
  const downloaded = itemsComplete && playlistItems.length === playlist.item_count
    ? playableQueue.length : playlist.downloaded_count;
  const obtainable = trackTotal - (playlist.remote_unavailable_count ?? 0);
  const progress = downloaded === playlist.downloaded_count ? playlist.progress_percent
    : obtainable > 0 ? Math.min(100, Math.floor(downloaded * 100 / obtainable)) : 0;

  return (
    <Box>
      {/* Header with Back Button */}
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, mb: 3, flexWrap: 'wrap' }}>
        <IconButton aria-label={t('common.back')} 
          onClick={() => navigate('/playlists')}
          sx={{ 
            bgcolor: 'rgba(255, 255, 255, 0.05)',
            '&:hover': { bgcolor: 'rgba(255, 255, 255, 0.1)' }
          }}
        >
          <BackIcon />
        </IconButton>
        <Box sx={{ flex: 1, minWidth: 200 }}>
          <Typography variant="h5" sx={{ fontWeight: 700, letterSpacing: '-0.02em', mb: 0.5 }}>
            {playlist.title}
          </Typography>
          <Typography variant="body2" color="text.secondary">
            {playlist.channel_name}
          </Typography>
        </Box>
        <Chip 
          label={playlist.status_display}
          color={getStatusColor(playlist.sync_status)}
          size="small"
        />
      </Box>

      {/* Offline Status Card - PWA Feature */}
      {!isOnline && (
        <Card sx={{ mb: 3, bgcolor: 'rgba(255, 193, 7, 0.1)', border: '1px solid rgba(255, 193, 7, 0.3)' }}>
          <Box sx={{ p: 2, display: 'flex', alignItems: 'center', gap: 2 }}>
            <WifiOffIcon sx={{ color: 'warning.main' }} />
            <Box sx={{ flex: 1 }}>
              <Typography variant="subtitle2" sx={{ fontWeight: 600, color: 'warning.main' }}>
                {t('playlistDetail.offlineMode.title')}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {isOfflineAvailable 
                  ? t('playlistDetail.offlineMode.available') 
                  : t('playlistDetail.offlineMode.unavailableHint')}
              </Typography>
            </Box>
          </Box>
        </Card>
      )}

      {/* Control Buttons */}
      <Box sx={{ display: 'flex', gap: 1.5, mb: 3, flexWrap: 'wrap' }}>
        <Button
          variant="contained"
          startIcon={<PlayIcon />}
          onClick={handlePlayAll}
          disabled={!hasEveryDownloadedTrack}
          sx={{
            minWidth: { xs: '48px', sm: '120px' },
            bgcolor: 'primary.main',
            color: 'background.dark',
            fontWeight: 600,
            '&:hover': { bgcolor: 'primary.dark' },
            '&:disabled': { bgcolor: 'rgba(255, 255, 255, 0.1)' },
          }}
        >
          <Box sx={{ display: { xs: 'none', sm: 'block' } }}>{t('playlistDetail.actions.playAll')}</Box>
        </Button>
        <Button
          variant="outlined"
          startIcon={<ShuffleIcon />}
          onClick={handleShuffle}
          disabled={!hasEveryDownloadedTrack}
          sx={{
            minWidth: { xs: '48px', sm: '120px' },
            borderColor: 'primary.main',
            color: 'primary.main',
            fontWeight: 600,
            '&:hover': { 
              borderColor: 'primary.dark',
              bgcolor: 'rgba(19, 236, 106, 0.05)'
            },
            '&:disabled': { 
              borderColor: 'rgba(255, 255, 255, 0.1)',
              color: 'rgba(255, 255, 255, 0.3)'
            },
          }}
        >
          <Box sx={{ display: { xs: 'none', sm: 'block' } }}>{t('playlistDetail.actions.shuffle')}</Box>
        </Button>
        <Button
          variant="outlined"
          startIcon={<CloudDownloadIcon />}
          onClick={handleDownloadPlaylist}
          disabled={!live || !hasEveryDownloadedTrack}
          sx={{
            minWidth: { xs: '48px', sm: '150px' },
            borderColor: 'primary.main',
            color: 'primary.main',
            fontWeight: 600,
            '&:hover': { 
              borderColor: 'primary.dark',
              bgcolor: 'rgba(19, 236, 106, 0.05)'
            },
            '&:disabled': { 
              borderColor: 'rgba(255, 255, 255, 0.1)',
              color: 'rgba(255, 255, 255, 0.3)'
            },
          }}
          title={t('playlistDetail.actions.downloadAllTitle')}
        >
          <Box sx={{ display: { xs: 'none', sm: 'block' } }}>{t('playlistDetail.actions.saveAll')}</Box>
        </Button>
        {live && playlist.playlist_type === 'youtube' && (
        <Button
          variant="outlined"
          startIcon={<SyncIcon />}
          onClick={handleForceRecheck}
          sx={{
            minWidth: { xs: '48px', sm: '170px' },
            borderColor: 'warning.main',
            color: 'warning.main',
            fontWeight: 600,
            '&:hover': { 
              borderColor: 'warning.dark',
              bgcolor: 'rgba(255, 152, 0, 0.05)'
            },
          }}
          title={t('playlistDetail.actions.forceRecheckTitle')}
        >
          <Box sx={{ display: { xs: 'none', sm: 'block' } }}>{t('playlistDetail.actions.forceRecheck')}</Box>
        </Button>
        )}
        <Button
          variant="outlined"
          startIcon={<FolderZipIcon />}
          onClick={() => setExportDialogOpen(true)}
          disabled={!live || !hasEveryDownloadedTrack}
          sx={{
            minWidth: { xs: '48px', sm: '150px' },
            borderColor: 'primary.main',
            color: 'primary.main',
            fontWeight: 600,
            '&:hover': {
              borderColor: 'primary.dark',
              bgcolor: 'rgba(19, 236, 106, 0.05)',
            },
            '&:disabled': {
              borderColor: 'rgba(255, 255, 255, 0.1)',
              color: 'rgba(255, 255, 255, 0.3)',
            },
          }}
          title={t('playlistDetail.export.action')}
        >
          <Box sx={{ display: { xs: 'none', sm: 'block' } }}>{t('playlistDetail.export.action')}</Box>
        </Button>
      </Box>

      {exportTrackId && (
        <DownloadDialog youtubeId={exportTrackId} open onClose={() => setExportTrackId(null)} />
      )}

      <PlaylistExportDialog
        open={exportDialogOpen}
        onClose={() => setExportDialogOpen(false)}
        playlistId={playlist.playlist_id}
        playlistTitle={playlist.title}
        trackCount={playableQueue.length}
        onExported={() => {
          setSnackbarMessage(t('playlistDetail.export.done'));
          setSnackbarOpen(true);
        }}
      />

      {/* Offline Caching Controls - PWA Feature */}
      <Card sx={{ 
        mb: 3, 
        bgcolor: isOfflineAvailable ? 'rgba(76, 175, 80, 0.1)' : 'rgba(33, 150, 243, 0.1)',
        border: `1px solid ${isOfflineAvailable ? 'rgba(76, 175, 80, 0.3)' : 'rgba(33, 150, 243, 0.3)'}`,
      }}>
        <Box sx={{ p: 2 }}>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, mb: 2 }}>
            {isOfflineAvailable ? (
              <CloudDoneIcon sx={{ color: 'success.main' }} />
            ) : (
              <StorageIcon sx={{ color: 'info.main' }} />
            )}
            <Box sx={{ flex: 1 }}>
              <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 0.5 }}>
                {offlineCardTitle}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {offlineCardDescription}
              </Typography>
            </Box>
          </Box>

          <Box sx={{ display: 'flex', gap: 1.5, flexWrap: 'wrap' }}>
            {workerUnavailable && (
              <Typography role="status" variant="body2">{t('playlistDetail.errors.workerUnavailable')}</Typography>
            )}
            {isDownloadingOffline && (
              <Button variant="outlined" size="small" onClick={() => cancelPlaylistCache(playlist.playlist_id)}>
                {t('playlistDetail.actions.cancelCaching')}
              </Button>
            )}
            {isOfflineAvailable && offlineCounts.missing > 0 && (
              <Button
                variant="contained"
                startIcon={<CloudDownloadIcon />}
                onClick={handleCacheForOffline}
                disabled={!live || !offlineSupport || workerUnavailable || isDownloadingOffline || !itemsComplete}
                size="small"
              >
                {t('playlistDetail.actions.downloadMissing')}
              </Button>
            )}
            {!isOfflineAvailable ? (
              <Button
                variant="contained"
                startIcon={<CloudDownloadIcon />}
                onClick={handleCacheForOffline}
                disabled={!live || !offlineSupport || workerUnavailable || isDownloadingOffline || !hasEveryDownloadedTrack}
                size="small"
                sx={{
                  bgcolor: 'info.main',
                  color: 'white',
                  fontWeight: 600,
                  '&:hover': { bgcolor: 'info.dark' },
                  '&:disabled': { bgcolor: 'rgba(255, 255, 255, 0.1)' },
                }}
              >
                {isDownloadingOffline ? t('playlistDetail.actions.caching') : t('playlistDetail.actions.makeAvailableOffline')}
              </Button>
            ) : (
              <>
                <Tooltip title={t('playlistDetail.actions.removeOfflineTitle')}>
                  <Button
                    variant="outlined"
                    startIcon={<DeleteIcon />}
                    onClick={handleRemoveOffline}
                    size="small"
                    sx={{
                      borderColor: 'error.main',
                      color: 'error.main',
                      fontWeight: 600,
                      '&:hover': { 
                        borderColor: 'error.dark',
                        bgcolor: 'rgba(244, 67, 54, 0.05)'
                      },
                    }}
                  >
                    {t('playlistDetail.actions.removeOffline')}
                  </Button>
                </Tooltip>
                <Chip 
                  icon={<CloudDoneIcon />}
                  label={offlineCounts.missing > 0 ? t('playlistDetail.status.partiallyCached') : t('playlistDetail.status.cached')}
                  color={offlineCounts.missing > 0 ? 'warning' : 'success'}
                  size="small"
                  sx={{ fontWeight: 600 }}
                />
              </>
            )}
            {cacheSize && (
              <Box sx={{ ml: 'auto', display: 'flex', flexDirection: 'column', alignItems: 'flex-end' }}>
                <Typography variant="caption" color="text.secondary">
                  {t('playlistDetail.cacheCard.storageUsed')}
                </Typography>
                <Typography variant="caption" sx={{ fontWeight: 600 }}>
                  {(cacheSize.usage / 1024 / 1024).toFixed(1)} MB / {(cacheSize.quota / 1024 / 1024 / 1024).toFixed(1)} GB
                </Typography>
              </Box>
            )}
          </Box>
        </Box>
      </Card>

      {/* Progress Bar */}
      {trackTotal > 0 && progress < 100 && (
        <Box sx={{ mb: 3 }}>
          <Box sx={{ display: 'flex', justifyContent: 'space-between', mb: 1 }}>
            <Typography variant="caption" color="text.secondary">
              {t('playlistDetail.progress.title')}
            </Typography>
            <Typography variant="caption" color="text.secondary">
              {t('playlistDetail.progress.count', { downloaded, total: trackTotal })}
            </Typography>
          </Box>
          <LinearProgress
            variant="determinate"
            value={progress}
            sx={{ height: 6, borderRadius: 1 }}
          />
        </Box>
      )}

      {/* Stats */}
      <Box sx={{ display: 'flex', gap: 3, mb: 3, flexWrap: 'wrap' }}>
        <Box>
          <Typography variant="caption" color="text.secondary">
            {t('playlistDetail.stats.totalTracks')}
          </Typography>
          <Typography variant="h6" sx={{ fontWeight: 600 }}>
            {trackTotal}
          </Typography>
        </Box>
        <Box>
          <Typography variant="caption" color="text.secondary">
            {t('playlistDetail.stats.downloaded')}
          </Typography>
          <Typography variant="h6" sx={{ fontWeight: 600, color: 'primary.main' }}>
            {downloaded}
          </Typography>
        </Box>
        {outstandingStats.map(({ key, count }) => (
          <Box key={key}>
            <Typography variant="caption" color="text.secondary">
              {t(`playlistDetail.stats.${key}`)}
            </Typography>
            <Typography variant="h6" sx={{ fontWeight: 600 }}>
              {count}
            </Typography>
          </Box>
        ))}
        {playlist.last_refresh && (
          <Box>
            <Typography variant="caption" color="text.secondary">
              {t('playlistDetail.stats.lastUpdated')}
            </Typography>
            <Typography variant="body2" sx={{ fontWeight: 500 }}>
              {formatDate(playlist.last_refresh)}
            </Typography>
          </Box>
        )}
      </Box>

      {/* Tracks Table */}
      {!itemsComplete && (
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }} data-testid="playlist-loading-more">
          {t('playlistDetail.loadingTracks', { loaded: playlistItems.length, total: playlist.item_count })}
        </Typography>
      )}

      <TrackTable
        items={playlistItems}
        rowKey={(item) => item.id}
        describe={(item) => ({
          key: item.audio.youtube_id,
          title: item.audio.title,
          subtitle: item.audio.artist || item.audio.channel_name,
          artworkUrl: item.audio.thumbnail_url,
          duration: formatDuration(item.audio.duration),
          playable: available(item),
        })}
        onPlay={(item) => setCurrentAudio(item.audio, playableQueue)}
        renderTitleExtras={(item) => (
          <>
            {item.audio.youtube_id && offlineTracks.has(item.audio.youtube_id) && (
              <Tooltip title={t('playlistDetail.status.availableOffline')}>
                <OfflinePinIcon sx={{ fontSize: 14, color: 'success.main', flexShrink: 0 }} />
              </Tooltip>
            )}
            {!available(item) && (
              <Chip
                label={t('playlistDetail.status.notDownloaded')}
                size="small"
                color="warning"
                sx={{ height: 18, fontSize: '0.65rem', flexShrink: 0 }}
              />
            )}
          </>
        )}
        columns={[
          { id: 'duration', header: t('playlistDetail.columns.duration'), width: 80, align: 'right', showFrom: 'sm', render: (item) => formatDuration(item.audio.duration) },
        ]}
        actionsWidth={96}
        renderActions={(item) => (
          <>
            {live && available(item) && item.audio.youtube_id && (
              <IconButton
                size="small"
                aria-label={t('playlistDetail.actions.downloadToDevice')}
                title={t('playlistDetail.actions.downloadToDevice')}
                onClick={() => setExportTrackId(item.audio.youtube_id!)}
                sx={{ color: 'primary.main' }}
              >
                <DownloadIcon />
              </IconButton>
            )}
            <TrackActionsMenu
              track={live && available(item) ? item.audio : { ...item.audio, file_path: '' }}
              onTrackUpdate={handleTrackUpdate}
              onTrackDeleted={live ? handleTrackGone : undefined}
              editablePlaylistId={live && playlist.playlist_type === CUSTOM_PLAYLIST_TYPE ? playlist.playlist_id : undefined}
              onRemovedFromPlaylist={handleTrackGone}
            />
          </>
        )}
        emptyMessage={t('playlistDetail.empty.noTracks')}
      />

      {/* Offline Caching Progress Snackbar - Non-blocking, auto-dismisses */}
      <Snackbar
        open={isDownloadingOffline}
        autoHideDuration={2000}
        onClose={() => {}} // Don't close on click away, only auto-hide
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
        sx={{ mb: 8 }} // Above the main snackbar
      >
        <Alert 
          severity="info" 
          icon={<CloudDownloadIcon />}
          sx={{ 
            width: '100%',
            minWidth: 300,
            alignItems: 'center',
          }}
        >
          <Box>
            <Typography variant="body2" fontWeight={600}>
              {t('playlistDetail.progress.cachingForOffline')}
            </Typography>
            {offlineProgress && (
              <Box sx={{ mt: 0.5 }}>
                <Typography variant="caption" color="text.secondary">
                  {offlineProgress.itemCode === 'metadata'
                    ? t('playlistDetail.messages.metadataProgress')
                    : offlineProgress.itemCode === 'track'
                      ? t('playlistDetail.messages.trackProgress', {
                        number: offlineProgress.trackNumber, total: offlineProgress.trackTotal,
                      })
                      : offlineProgress.currentItem} ({offlineProgress.current}/{offlineProgress.total})
                </Typography>
                <LinearProgress 
                  variant="determinate" 
                  value={offlineProgress.percent} 
                  sx={{ 
                    height: 4, 
                    borderRadius: 1,
                    mt: 0.5,
                  }} 
                />
              </Box>
            )}
          </Box>
        </Alert>
      </Snackbar>

      {/* Snackbar for notifications */}
      <Snackbar
        open={snackbarOpen}
        autoHideDuration={3000}
        onClose={() => setSnackbarOpen(false)}
        message={snackbarMessage}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      />
    </Box>
  );
}
