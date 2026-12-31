import { useState, useEffect, useCallback, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Box,
  Typography,
  Button,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  TextField,
  Alert,
  Snackbar,
  IconButton,
  Tooltip,
} from '@mui/material';
import {
  Add as AddIcon,
  PlaylistPlay as PlaylistIcon,
  RestartAlt as ResetIcon,
} from '@mui/icons-material';
import {
  DndContext,
  closestCenter,
  KeyboardSensor,
  PointerSensor,
  TouchSensor,
  useSensor,
  useSensors,
} from '@dnd-kit/core';
import {
  SortableContext,
  sortableKeyboardCoordinates,
  rectSortingStrategy,
} from '@dnd-kit/sortable';
import { useTranslation } from 'react-i18next';
import { useConfirm } from '../components/ConfirmDialog';
import { playlistAPI } from '../api/client';
import { fetchAllPlaylists } from '../utils/fetchAll';
import { SUBSCRIPTION_SETTLED_EVENT, trackSubscription } from '../utils/subscriptionRequests';
import { usePWA } from '../context/PWAContext';
import { SUBSCRIPTION_ORDER } from '../utils/accountData';
import { verifiedOfflinePlaylists } from '../utils/offlineLibrary';
import ScrollToTop from '../components/ScrollToTop';
import PlaylistCard from '../components/PlaylistCard';
import { usePlaylistSyncResult, type SyncOutcome } from '../hooks/usePlaylistSyncResult';
import SortableItem from '../components/SortableItem';
import { useSortableItems } from '../hooks/useSortableItems';

interface Playlist {
  id: number;
  playlist_id: string;
  title: string;
  channel_name: string;
  thumbnail_url: string;
  subscribed: boolean;
  item_count: number;
  remote_total?: number | null;
  downloaded_count: number;
  last_refresh: string | null;
  sync_status: 'pending' | 'syncing' | 'success' | 'failed' | 'stale';
  status_display: string;
  error_message: string;
  active: boolean;
  progress_percent: number;
  playlist_type?: 'youtube' | 'custom';
}


// A sync whose result cannot be stated yet: nothing is claimed from the time that has passed.
const UNDECIDED_SYNC_MESSAGES = {
  stillRunning: 'playlists.messages.syncStillRunning',
  noResultYet: 'playlists.messages.syncNoResultYet',
  checkFailed: 'playlists.messages.syncCheckFailed',
};

const syncsWithYouTube = (playlist: Playlist) => playlist.playlist_type === 'youtube';

export default function PlaylistsPage() {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const { askToConfirm, confirmDialog } = useConfirm();
  const { isOnline } = usePWA();
  const [playlists, setPlaylists] = useState<Playlist[]>([]);
  const [loadFailed, setLoadFailed] = useState(false);
  const [failedDelete, setFailedDelete] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [loading, setLoading] = useState(true);
  const [openDialog, setOpenDialog] = useState(false);
  const [playlistUrl, setPlaylistUrl] = useState('');
  const [error, setError] = useState('');
  const [offlinePlaylists, setOfflinePlaylists] = useState<Set<number>>(new Set());
  const [syncingPlaylists, setSyncingPlaylists] = useState<Set<string>>(new Set());
  const [recheckingPlaylists, setRecheckingPlaylists] = useState<Set<string>>(new Set());
  const [snackbar, setSnackbar] = useState<{ open: boolean; message: string; severity: 'success' | 'error' | 'info' }>({ open: false, message: '', severity: 'info' });

  // Drag and drop sorting with backend persistence
  const getPlaylistId = useCallback((playlist: Playlist) => playlist.playlist_id, []);
  const { sortedItems: sortedPlaylists, handleDragEnd, resetOrder, hasCustomOrder, canSort } = useSortableItems({
    items: playlists,
    storageKey: SUBSCRIPTION_ORDER.playlist,
    getItemId: getPlaylistId,
  });

  const sensors = useSensors(
    useSensor(PointerSensor, {
      activationConstraint: {
        distance: 8,
      },
    }),
    useSensor(TouchSensor, {
      activationConstraint: {
        delay: 250,
        tolerance: 5,
      },
    }),
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
    })
  );

  const loadVersion = useRef(0);
  const loadPlaylists = async () => {
    const version = ++loadVersion.current;
    setLoading(true);
    try {
      // If offline, load from IndexedDB
      if (!isOnline) {
        console.log('[Offline] Loading playlists from cache');
        const cachedPlaylists = await verifiedOfflinePlaylists();
        if (version !== loadVersion.current) return;
        setLoadFailed(false);
        if (cachedPlaylists.length > 0) {
          // Convert cached playlists to expected format
          const offlineData = cachedPlaylists.map(p => ({
            id: p.id,
            playlist_id: p.playlist_id,
            title: p.title,
            channel_name: p.channel_name || t('playlists.offlineChannelName'),
            thumbnail_url: p.thumbnail_url,
            playlist_type: p.playlist_type,
            subscribed: p.playlist_type === 'youtube',
            item_count: p.item_count,
            downloaded_count: p.downloaded_count,
            last_refresh: null,
            sync_status: 'success' as const,
            status_display: t('playlists.status.offline'),
            error_message: '',
            active: true,
            progress_percent: p.progress_percent,
          }));
          setPlaylists(offlineData);
          // Mark all as offline available
          setOfflinePlaylists(new Set(offlineData.map(p => p.id)));
        } else {
          setPlaylists([]);
        }
        setLoading(false);
        return;
      }
      
      // Online - fetch from API
      const data = await fetchAllPlaylists();
      if (version !== loadVersion.current) return;
      setPlaylists(data);
      setLoadFailed(false);
      setFailedDelete(id => data.some(row => row.playlist_id === id) ? id : null);
      
      // Load offline status
      await loadOfflineStatus();
    } catch {
      if (version === loadVersion.current) setLoadFailed(true);
    } finally {
      if (version === loadVersion.current) setLoading(false);
    }
  };

  const loadOfflineStatus = async () => {
    try {
      const cachedPlaylists = await verifiedOfflinePlaylists();
      const offlineIds = new Set(cachedPlaylists.map(p => p.id));
      setOfflinePlaylists(offlineIds);
    } catch (err) {
      console.error('Failed to load offline status:', err);
    }
  };

  useEffect(() => {
    loadPlaylists();
  }, [isOnline]);

  // A subscription requested here or in Add Music has reached its end: show what it left.
  const loadPlaylistsRef = useRef(loadPlaylists);
  loadPlaylistsRef.current = loadPlaylists;
  useEffect(() => {
    const reload = () => loadPlaylistsRef.current();
    window.addEventListener(SUBSCRIPTION_SETTLED_EVENT, reload);
    return () => window.removeEventListener(SUBSCRIPTION_SETTLED_EVENT, reload);
  }, []);

  const handleSubscribe = async () => {
    setError('');
    setLoading(true);
    try {
      const response = await playlistAPI.create({ url: playlistUrl });
      trackSubscription({ requestId: response.data?.request_id, kind: 'playlist', link: playlistUrl });
      setPlaylistUrl('');
      setOpenDialog(false);
      setSnackbar({ open: true, message: t('playlists.messages.subscriptionStarted'), severity: 'success' });
      // Immediately reload to show pending status
      await loadPlaylistsRef.current();
      setLoading(false);
      // Refresh once more after 30 seconds to show completed status
      // No continuous polling - server handles the work in background
      setTimeout(async () => {
        await loadPlaylistsRef.current();
      }, 30000);
    } catch (err: any) {
      setLoading(false);
      setError(err.response?.data?.detail || t('playlists.errors.subscribeFailed'));
    }
  };

  const syncNotice = (outcome: SyncOutcome) => {
    if (outcome.kind === 'succeeded') {
      const counts = { downloaded: outcome.downloaded, total: outcome.total };
      return { message: t('playlists.messages.syncComplete', counts), severity: 'success' as const };
    }
    if (outcome.kind === 'failed') {
      const error = outcome.error || t('playlists.errors.unknownError');
      return { message: t('playlists.messages.syncFailed', { error }), severity: 'error' as const };
    }
    return { message: t(UNDECIDED_SYNC_MESSAGES[outcome.kind]), severity: 'info' as const };
  };

  const scheduleSyncCheck = usePlaylistSyncResult<Playlist>(fetchAllPlaylists, (playlistId, outcome, fresh) => {
    if (fresh && isOnline) setPlaylists(fresh);
    setSyncingPlaylists(prev => {
      const newSet = new Set(prev);
      newSet.delete(playlistId);
      return newSet;
    });
    setSnackbar({ open: true, ...syncNotice(outcome) });
  });

  const handleDownload = async (playlistId: string) => {
    // Add to syncing set
    setSyncingPlaylists(prev => new Set(prev).add(playlistId));
    
    try {
      const response = await playlistAPI.download(playlistId);
      console.log('[Playlist] Download started:', response.data);
      
      setSnackbar({
        open: true,
        message: t('playlists.messages.syncStarted'),
        severity: 'info'
      });

      // One look later, not continuous polling. The server says what the playlist looked like
      // when it accepted the sync; an older server does not, and the card's state stands in.
      const shownState = playlists.find(p => p.playlist_id === playlistId);
      const acceptedState = response.data?.sync_status === undefined ? shownState : response.data;
      scheduleSyncCheck({
        playlist_id: playlistId,
        sync_status: acceptedState?.sync_status ?? '',
        error_message: acceptedState?.error_message ?? '',
        last_refresh: acceptedState?.last_refresh ?? null,
      });

    } catch (err: any) {
      console.error('Failed to start download:', err);
      setSyncingPlaylists(prev => {
        const newSet = new Set(prev);
        newSet.delete(playlistId);
        return newSet;
      });
      setSnackbar({
        open: true,
        message: t('playlists.messages.syncStartFailed', { error: err.response?.data?.detail || err.message || t('playlists.errors.unknownError') }),
        severity: 'error'
      });
    }
  };

  const handleDelete = async (playlistId: string) => {
    if (!(await askToConfirm({ message: t('playlists.confirm.delete'), confirmLabel: t('common.remove') }))) return;
    
    try {
      setDeleting(true);
      await playlistAPI.delete(playlistId);
      setFailedDelete(null);
    } catch {
      setFailedDelete(playlistId);
    } finally {
      await loadPlaylistsRef.current();
      setDeleting(false);
    }
  };

  const handleForceRecheck = async (playlistId: string) => {
    setRecheckingPlaylists(prev => new Set(prev).add(playlistId));
    try {
      await playlistAPI.forceRecheck(playlistId);
      setSnackbar({
        open: true,
        message: t('playlists.messages.forceRecheckStarted'),
        severity: 'info'
      });
      setTimeout(async () => {
        await loadPlaylistsRef.current();
        setRecheckingPlaylists(prev => {
          const newSet = new Set(prev);
          newSet.delete(playlistId);
          return newSet;
        });
      }, 30000);
    } catch (err: any) {
      console.error('Failed to start force recheck:', err);
      setRecheckingPlaylists(prev => {
        const newSet = new Set(prev);
        newSet.delete(playlistId);
        return newSet;
      });
      setSnackbar({
        open: true,
        message: t('playlists.messages.forceRecheckFailed', { error: err.response?.data?.detail || err.message || t('playlists.errors.unknownError') }),
        severity: 'error'
      });
    }
  };

  return (
    <Box>
      {/* Header */}
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 3, px: 0.5 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <Typography variant="h6" sx={{ fontWeight: 700, letterSpacing: '-0.02em' }}>
            {t('playlists.title')}
          </Typography>
          {canSort && hasCustomOrder && (
            <Tooltip title={t('playlists.actions.resetOrder')}>
              <IconButton size="small" onClick={resetOrder} sx={{ opacity: 0.7 }}>
                <ResetIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
        </Box>
        <Button
          variant="contained"
          size="small"
          startIcon={<AddIcon />}
          disabled={!isOnline} onClick={() => setOpenDialog(true)}
          sx={{ borderRadius: '9999px', textTransform: 'none', fontWeight: 600 }}
        >
          {t('playlists.actions.addPlaylist')}
        </Button>
      </Box>

      {loadFailed ? (
        <Alert severity="error" action={<Button onClick={loadPlaylists} disabled={loading}>{t('activity.retry')}</Button>}>
          {t('playlists.errors.loadFailed')}
        </Alert>
      ) : failedDelete && (
        <Alert severity="error" action={
          <Button onClick={() => handleDelete(failedDelete)} disabled={loading || deleting || !isOnline}>
            {t('activity.retry')}
          </Button>
        }>
          {t('playlists.errors.removeFailed', { name: playlists.find(p => p.playlist_id === failedDelete)?.title })}
        </Alert>
      )}

      {/* Playlists Grid with Drag and Drop */}
      <DndContext
        sensors={sensors}
        collisionDetection={closestCenter}
        onDragEnd={handleDragEnd}
      >
        <SortableContext
          items={sortedPlaylists.map(p => p.playlist_id)}
          strategy={rectSortingStrategy}
        >
          <Box 
            sx={{ 
              display: 'grid',
              gridTemplateColumns: 'repeat(2, 1fr)',
              gap: { xs: 1.5, sm: 2, md: 3 },
              pb: 2,
              '@media (min-width: 900px)': {
                gridTemplateColumns: 'repeat(3, 1fr)',
              },
              '@media (min-width: 1200px)': {
                gridTemplateColumns: 'repeat(4, 1fr)',
              },
            }}
          >
            {sortedPlaylists.map((playlist) => (
              <SortableItem key={playlist.playlist_id} id={playlist.playlist_id} disabled={!canSort}>
                <PlaylistCard
                  playlist={playlist}
                  isOffline={offlinePlaylists.has(playlist.id)}
                  isOnline={isOnline && !loadFailed && !loading}
                  isSyncing={syncingPlaylists.has(playlist.playlist_id) || playlist.sync_status === 'syncing'}
                  isRechecking={recheckingPlaylists.has(playlist.playlist_id)}
                  onSync={syncsWithYouTube(playlist) ? () => handleDownload(playlist.playlist_id) : undefined}
                  onForceRecheck={
                    syncsWithYouTube(playlist) ? () => handleForceRecheck(playlist.playlist_id) : undefined
                  }
                  onDelete={() => !loadFailed && !loading && !deleting && handleDelete(playlist.playlist_id)}
                  onClick={() => navigate(`/playlists/${playlist.playlist_id}`)}
                />
              </SortableItem>
            ))}
          </Box>
        </SortableContext>
      </DndContext>

      {/* Empty State */}
      {!loading && !loadFailed && playlists.length === 0 && (
        <Box
          sx={{
            textAlign: 'center',
            py: 8,
            color: 'text.secondary',
          }}
        >
          <PlaylistIcon sx={{ fontSize: 64, mb: 2, opacity: 0.3 }} />
          <Typography variant="h6" gutterBottom>
            {t('playlists.empty.title')}
          </Typography>
          <Typography variant="body2" sx={{ mb: 3 }}>
            {t('playlists.empty.description')}
          </Typography>
          <Button
            variant="contained"
            startIcon={<AddIcon />}
            disabled={!isOnline} onClick={() => setOpenDialog(true)}
          >
            {t('playlists.actions.addPlaylist')}
          </Button>
        </Box>
      )}

      {/* Add Playlist Dialog */}
      <Dialog open={openDialog} onClose={() => setOpenDialog(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('playlists.dialog.title')}</DialogTitle>
        <DialogContent>
          {error && (
            <Alert severity="error" sx={{ mb: 2 }}>
              {error}
            </Alert>
          )}
          <TextField
            autoFocus
            margin="dense"
            label={t('playlists.dialog.urlLabel')}
            placeholder={t('playlists.dialog.urlPlaceholder')}
            fullWidth
            value={playlistUrl}
            onChange={(e) => setPlaylistUrl(e.target.value)}
            helperText={t('playlists.dialog.urlHelp')}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenDialog(false)}>{t('common.cancel')}</Button>
          <Button onClick={handleSubscribe} variant="contained" disabled={!isOnline || !playlistUrl}>
            {t('playlists.actions.addPlaylist')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Snackbar for notifications */}
      <Snackbar
        open={snackbar.open}
        autoHideDuration={5000}
        onClose={() => setSnackbar(prev => ({ ...prev, open: false }))}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      >
        <Alert 
          onClose={() => setSnackbar(prev => ({ ...prev, open: false }))} 
          severity={snackbar.severity}
          sx={{ width: '100%' }}
        >
          {snackbar.message}
        </Alert>
      </Snackbar>
      
      <ScrollToTop />
      {confirmDialog}
    </Box>
  );
}
