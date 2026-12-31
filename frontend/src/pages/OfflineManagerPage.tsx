import { useState, useEffect, useCallback } from 'react';
import {
  Box,
  Typography,
  Card,
  CardContent,
  Button,
  List,
  ListItem,
  ListItemText,
  IconButton,
  Chip,
  Alert,
  LinearProgress,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Divider,
  CircularProgress,
  Snackbar,
} from '@mui/material';
import {
  Delete as DeleteIcon,
  CloudDone as CloudDoneIcon,
  Storage as StorageIcon,
  Refresh as RefreshIcon,
  CloudOff as CloudOffIcon,
  CheckCircle as CheckCircleIcon,
  WarningAmber as WarningAmberIcon,
} from '@mui/icons-material';
import { usePWA } from '../context/PWAContext';
import { PlaylistRemovalBlocked, offlineAudioInventory, removeOfflinePlaylist, removeUnmatchedDownload, verifiedOfflinePlaylists } from '../utils/offlineLibrary';
import type { StoredDownload } from '../utils/audioCache';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

interface CachedPlaylist {
  id: number;
  playlist_id: string;
  title: string;
  channel_name: string;
  item_count: number;
  downloaded_count: number;
  wanted_count: number;
  missing_count: number;
  offline: boolean;
  lastSync: number;
}

const FAILURE_NOTICE_MS = 6000;

export default function OfflineManagerPage() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const { isOnline, cacheSize, updateCacheSize, removePlaylistCache } = usePWA();
  const [cachedPlaylists, setCachedPlaylists] = useState<CachedPlaylist[]>([]);
  const [audio, setAudio] = useState<{ totalBytes: number; unmatched: StoredDownload[] } | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [selectedFile, setSelectedFile] = useState<StoredDownload | null>(null);
  const [removingFile, setRemovingFile] = useState(false);
  const [loading, setLoading] = useState(true);
  const [failureNotice, setFailureNotice] = useState('');
  const [confirmDialog, setConfirmDialog] = useState<{ open: boolean; playlistId?: string; title?: string }>({
    open: false,
  });
  const [clearAllDialog, setClearAllDialog] = useState<'closed' | 'confirm' | 'clearing' | 'failed'>('closed');
  const clearing = clearAllDialog === 'clearing';
  const clearFailed = clearAllDialog === 'failed';

  const refreshInventory = useCallback(async () => {
    const { playlists, totalBytes, unmatched } = await offlineAudioInventory();
    setCachedPlaylists(playlists);
    setAudio({ totalBytes, unmatched });
    if (!unmatched.length) setReviewing(false);
  }, []);

  const loadCachedPlaylists = useCallback(async () => {
    try {
      await refreshInventory();
    } catch (err) {
      console.error('Failed to read stored audio:', err);
      setAudio(null);
      // A file with an unreadable body need not prevent playlist management.
      try {
        setCachedPlaylists(await verifiedOfflinePlaylists());
      } catch (playlistError) {
        console.error('Failed to load cached playlists:', playlistError);
      }
    } finally {
      setLoading(false);
    }
  }, [refreshInventory]);

  useEffect(() => {
    loadCachedPlaylists();
  }, [loadCachedPlaylists]);

  const handleRemoveFile = async () => {
    if (!selectedFile) return;
    setRemovingFile(true);
    try {
      if (await removeUnmatchedDownload(selectedFile)) {
        await updateCacheSize().catch(err => console.error('Failed to refresh storage estimate:', err));
      } else {
        setFailureNotice(t('offlineManager.review.inUse'));
      }
    } catch (err) {
      console.error('Failed to remove stored audio:', err);
      setFailureNotice(t('offlineManager.errors.removeOfflineDataFailed'));
    } finally {
      await loadCachedPlaylists();
      setRemovingFile(false);
      setSelectedFile(null);
    }
  };

  const handleRemovePlaylist = async (playlist: CachedPlaylist) => {
    try {
      await removeOfflinePlaylist(playlist, removePlaylistCache);

      // Reload list
      await loadCachedPlaylists();

      setConfirmDialog({ open: false });
    } catch (err) {
      console.error('Failed to remove playlist:', err);
      if (err instanceof PlaylistRemovalBlocked) setConfirmDialog({ open: false });
      setFailureNotice(err instanceof PlaylistRemovalBlocked ? t(`offlineManager.removal.${err.reason}`) : t('offlineManager.errors.removeOfflineDataFailed'));
    }
  };

  const handleClearAll = async () => {
    setClearAllDialog('clearing');
    try {
      // Each removal must see the previous one commit to release shared audio on its last use.
      for (const playlist of cachedPlaylists) {
        await removeOfflinePlaylist(playlist, removePlaylistCache);
      }
      await refreshInventory();
      setClearAllDialog('closed');
    } catch (err) {
      console.error('Failed to clear offline playlists:', err);
      // Earlier playlists and some tracks of the failed playlist may already be gone.
      await loadCachedPlaylists();
      if (err instanceof PlaylistRemovalBlocked) {
        setClearAllDialog('closed');
        setFailureNotice(t(`offlineManager.removal.${err.reason}`));
      } else {
        setClearAllDialog('failed');
      }
    }
  };

  const formatBytes = (bytes: number) => {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return Math.round(bytes / Math.pow(k, i) * 100) / 100 + ' ' + sizes[i];
  };

  const formatDate = (timestamp: number) => {
    const date = new Date(timestamp);
    return date.toLocaleDateString(i18n.language || undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  };

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: '60vh' }}>
        <CircularProgress />
      </Box>
    );
  }

  return (
    <Box>
      {/* Header */}
      <Box sx={{ mb: 4 }}>
        <Typography variant="h5" sx={{ fontWeight: 700, letterSpacing: '-0.02em', mb: 1 }}>
          {t('offlineManager.title')}
        </Typography>
        <Typography variant="body2" color="text.secondary">
          {t('offlineManager.subtitle')}
        </Typography>
      </Box>

      {/* Online Status */}
      {!isOnline && (
        <Alert severity="warning" icon={<CloudOffIcon />} sx={{ mb: 3 }}>
          {t('offlineManager.offlineWarning')}
        </Alert>
      )}

      {/* Storage Info */}
      {cacheSize && (
        <Card sx={{ mb: 3 }}>
          <CardContent>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, mb: 2 }}>
              <StorageIcon color="primary" sx={{ fontSize: 32 }} />
              <Box sx={{ flex: 1 }}>
                <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
                  {t('offlineManager.storage.used')}
                </Typography>
                <Typography variant="h5" sx={{ fontWeight: 700, color: 'primary.main' }}>
                  {formatBytes(cacheSize.usage)}
                </Typography>
              </Box>
              <Box sx={{ textAlign: 'right' }}>
                <Typography variant="caption" color="text.secondary">
                  {t('offlineManager.storage.available')}
                </Typography>
                <Typography variant="body2" sx={{ fontWeight: 600 }}>
                  {formatBytes(cacheSize.quota - cacheSize.usage)}
                </Typography>
              </Box>
            </Box>
            <LinearProgress
              variant="determinate"
              value={(cacheSize.usage / cacheSize.quota) * 100}
              sx={{ height: 8, borderRadius: 1 }}
            />
            <Typography variant="caption" color="text.secondary" sx={{ mt: 1, display: 'block' }}>
              {t('offlineManager.storage.usageOfQuota', {
                percent: ((cacheSize.usage / cacheSize.quota) * 100).toFixed(1),
                quota: formatBytes(cacheSize.quota),
              })}
            </Typography>
          </CardContent>
        </Card>
      )}

      {audio ? (
        <Card sx={{ mb: 3 }}>
          <CardContent>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
              {t('offlineManager.storage.audio', { size: formatBytes(audio.totalBytes) })}
            </Typography>
            {audio.unmatched.length > 0 && (
              <>
                <Button size="small" aria-expanded={reviewing} onClick={() => setReviewing(!reviewing)}>
                  {reviewing ? t('common.close') : t('offlineManager.review.open', { total: audio.unmatched.length })}
                </Button>
                {reviewing && (
                  <>
                    <Typography variant="body2" color="text.secondary">{t('offlineManager.review.description')}</Typography>
                    <List disablePadding>
                      {audio.unmatched.map((file, index) => (
                        <ListItem key={file.cacheName + file.request.url + index} disableGutters>
                          <ListItemText
                            sx={{ overflowWrap: 'anywhere' }}
                            primary={file.filename || file.youtubeId}
                            secondary={[file.filename && file.youtubeId, formatBytes(file.bytes)].filter(Boolean).join(' · ')}
                          />
                          <Button color="error" onClick={() => setSelectedFile(file)}>
                            {t('offlineManager.actions.remove')}
                          </Button>
                        </ListItem>
                      ))}
                    </List>
                  </>
                )}
              </>
            )}
          </CardContent>
        </Card>
      ) : (
        <Alert severity="warning" sx={{ mb: 3 }}>{t('offlineManager.review.unavailable')}</Alert>
      )}

      {/* Cached Playlists */}
      <Card>
        <CardContent>
          <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2 }}>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
              <CloudDoneIcon color="success" />
              <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
                {t('offlineManager.sections.offlinePlaylists')}
              </Typography>
              <Chip label={cachedPlaylists.length} size="small" color="success" />
            </Box>
            <Box sx={{ display: 'flex', gap: 1 }}>
              <Button
                size="small"
                startIcon={<RefreshIcon />}
                onClick={() => {
                  setLoading(true);
                  loadCachedPlaylists();
                }}
              >
                {t('offlineManager.actions.refresh')}
              </Button>
              {cachedPlaylists.length > 0 && (
                <Button
                  size="small"
                  color="error"
                  startIcon={<DeleteIcon />}
                  onClick={() => setClearAllDialog('confirm')}
                >
                  {t('offlineManager.actions.clearAll')}
                </Button>
              )}
            </Box>
          </Box>

          <Divider sx={{ mb: 2 }} />

          {cachedPlaylists.length === 0 ? (
            <Box sx={{ textAlign: 'center', py: 4 }}>
              <CloudOffIcon sx={{ fontSize: 48, color: 'text.secondary', mb: 2, opacity: 0.3 }} />
              <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                {t('offlineManager.empty.title')}
              </Typography>
              <Button variant="contained" onClick={() => navigate('/playlists')}>
                {t('offlineManager.actions.browsePlaylists')}
              </Button>
            </Box>
          ) : (
            <List disablePadding>
              {cachedPlaylists.map((playlist, index) => (
                <Box key={playlist.id}>
                  {index > 0 && <Divider />}
                  <ListItem
                    sx={{
                      py: 2,
                      gap: 1,
                      cursor: 'pointer',
                      '&:hover': {
                        bgcolor: 'rgba(255, 255, 255, 0.05)',
                      },
                    }}
                    onClick={() => navigate(`/playlists/${playlist.playlist_id}`)}
                  >
                    <ListItemText
                      sx={{ minWidth: 0 }}
                      primary={
                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 0.5 }}>
                          <Typography variant="body1" sx={{ fontWeight: 600 }}>
                            {playlist.title}
                          </Typography>
                          {playlist.missing_count > 0 ? (
                            <WarningAmberIcon sx={{ fontSize: 16, color: 'warning.main' }} />
                          ) : (
                            <CheckCircleIcon sx={{ fontSize: 16, color: 'success.main' }} />
                          )}
                        </Box>
                      }
                      secondary={
                        <Box>
                          <Typography variant="body2" color="text.secondary" sx={{ mb: 0.5 }}>
                            {playlist.channel_name}
                          </Typography>
                          <Box sx={{ display: 'flex', gap: 2, flexWrap: 'wrap' }}>
                            <Chip
                              label={
                                playlist.missing_count > 0
                                  ? t('offlineManager.partialTrackCount', { available: playlist.downloaded_count, total: playlist.wanted_count })
                                  : t('offlineManager.trackCount', { count: playlist.downloaded_count })
                              }
                              color={playlist.missing_count > 0 ? 'warning' : 'default'}
                              size="small"
                              sx={{ height: 20, fontSize: '0.7rem' }}
                            />
                            <Chip
                              label={t('offlineManager.cachedAt', { date: formatDate(playlist.lastSync) })}
                              size="small"
                              sx={{ height: 20, fontSize: '0.7rem' }}
                              variant="outlined"
                            />
                          </Box>
                        </Box>
                      }
                    />
                    {/* In-flow action (replaces absolutely-positioned ListItemSecondaryAction). */}
                    <Box sx={{ flexShrink: 0 }}>
                      <IconButton aria-label={t('common.delete')}
                        edge="end"
                        color="error"
                        onClick={(e) => {
                          e.stopPropagation();
                          setConfirmDialog({
                            open: true,
                            playlistId: playlist.playlist_id,
                            title: playlist.title,
                          });
                        }}
                      >
                        <DeleteIcon />
                      </IconButton>
                    </Box>
                  </ListItem>
                </Box>
              ))}
            </List>
          )}
        </CardContent>
      </Card>

      <Dialog open={!!selectedFile} onClose={removingFile ? undefined : () => setSelectedFile(null)}>
        <DialogTitle>{t('offlineManager.review.confirm', { name: selectedFile?.filename || selectedFile?.youtubeId })}</DialogTitle>
        <DialogContent>{t('offlineManager.review.effect')}</DialogContent>
        <DialogActions>
          <Button disabled={removingFile} onClick={() => setSelectedFile(null)}>{t('common.cancel')}</Button>
          <Button color="error" variant="contained" disabled={removingFile} onClick={handleRemoveFile}>
            {t('offlineManager.actions.remove')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Remove Confirmation Dialog */}
      <Dialog
        open={confirmDialog.open}
        onClose={() => setConfirmDialog({ open: false })}
      >
        <DialogTitle>{t('offlineManager.removeDialog.title')}</DialogTitle>
        <DialogContent>
          <Typography>
            {t('offlineManager.removeDialog.description', { title: confirmDialog.title || '' })}
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirmDialog({ open: false })}>
            {t('common.cancel')}
          </Button>
          <Button
            color="error"
            variant="contained"
            onClick={() => {
              const playlist = cachedPlaylists.find(
                (p) => p.playlist_id === confirmDialog.playlistId
              );
              if (playlist) handleRemovePlaylist(playlist);
            }}
          >
            {t('offlineManager.actions.remove')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Clear All Confirmation Dialog */}
      <Dialog open={clearAllDialog !== 'closed'} onClose={clearing ? undefined : () => setClearAllDialog('closed')}>
        <DialogTitle>{t('offlineManager.clearAllDialog.title')}</DialogTitle>
        <DialogContent>
          <Typography sx={{ mb: 2 }}>
            {t('offlineManager.clearAllDialog.description')}
          </Typography>
          <Alert severity={clearFailed ? 'error' : 'warning'}>
            {clearFailed ? t('offlineManager.errors.clearAllFailed') : t('offlineManager.clearAllDialog.warning')}
          </Alert>
        </DialogContent>
        <DialogActions>
          <Button disabled={clearing} onClick={() => setClearAllDialog('closed')}>
            {t('common.cancel')}
          </Button>
          <Button color="error" variant="contained" disabled={clearing} onClick={handleClearAll}>
            {clearFailed ? t('offlineManager.actions.retry') : t('offlineManager.actions.clearAll')}
          </Button>
        </DialogActions>
      </Dialog>
      <Snackbar
        open={failureNotice !== ''}
        autoHideDuration={FAILURE_NOTICE_MS}
        onClose={() => setFailureNotice('')}
        message={failureNotice}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      />
    </Box>
  );
}
