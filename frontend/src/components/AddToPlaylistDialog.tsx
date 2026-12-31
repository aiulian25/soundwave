/**
 * Add to Playlist Dialog Component
 * 
 * Shows a dialog to:
 * - Select an existing playlist to add a track
 * - Create a new playlist and add the track
 */

import { useState, useEffect, useCallback, useRef } from 'react';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Button,
  List,
  ListItem,
  ListItemButton,
  ListItemIcon,
  ListItemText,
  TextField,
  Typography,
  CircularProgress,
  Divider,
  Box,
  Alert,
  Snackbar,
} from '@mui/material';
import {
  PlaylistAdd as PlaylistAddIcon,
  Add as AddIcon,
  QueueMusic as QueueMusicIcon,
  Check as CheckIcon,
} from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { playlistAPI } from '../api/client';
import type { Audio } from '../types';
import ScrollingText from './ScrollingText';

interface Playlist {
  id: number;
  playlist_id: string;
  title: string;
  item_count: number;
  playlist_type: string;
}

interface AddToPlaylistDialogProps {
  open: boolean;
  onClose: () => void;
  track: Audio | null;
  onSuccess?: (playlistTitle: string) => void;
}

export default function AddToPlaylistDialog({
  open,
  onClose,
  track,
  onSuccess,
}: AddToPlaylistDialogProps) {
  const { t } = useTranslation();
  const [playlists, setPlaylists] = useState<Playlist[]>([]);
  const [loadFailed, setLoadFailed] = useState(false);
  const [created, setCreated] = useState<Playlist | null>(null);
  const generation = useRef(0);
  const [loading, setLoading] = useState(true);
  const [adding, setAdding] = useState<string | null>(null);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [newPlaylistName, setNewPlaylistName] = useState('');
  const [creating, setCreating] = useState(false);
  const [snackbar, setSnackbar] = useState<{ open: boolean; message: string; severity: 'success' | 'error' }>({
    open: false,
    message: '',
    severity: 'success',
  });

  const loadPlaylists = useCallback(async () => {
    const current = generation.current;
    try {
      setLoading(true);
      const response = await playlistAPI.list();
      if (current !== generation.current) return;
      setLoadFailed(false);
      // Filter to only show custom playlists (not YouTube playlists)
      const customPlaylists = (response.data.data || []).filter(
        (p: Playlist) => p.playlist_type === 'custom'
      );
      setPlaylists(customPlaylists);
    } catch {
      if (current === generation.current) setLoadFailed(true);
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      setCreated(null);
      setCreating(false);
      setAdding(null);
      loadPlaylists();
      setShowCreateForm(false);
      setNewPlaylistName('');
    }
    const current = generation.current;
    return () => { generation.current = current + 1; };
  }, [open, track?.youtube_id, loadPlaylists]);

  const handleAddToPlaylist = async (playlist: Playlist, justCreated = false) => {
    const id = track?.youtube_id;
    if (!id) return;
    const current = generation.current;
    const containsTrack = async () => {
      const response = await playlistAPI.findContaining(id);
      return response.data.data.some((row: Playlist) => row.playlist_id === playlist.playlist_id);
    };
    setAdding(playlist.playlist_id);
    try {
      // A lost response can hide a committed membership. Check before retrying.
      if (!created || !(await containsTrack())) {
        if (current !== generation.current) return;
        try {
          await playlistAPI.addItem(playlist.playlist_id, id);
        } catch (error) {
          if (!(await containsTrack())) throw error;
        }
      }
    } catch {
      if (current === generation.current && !justCreated) {
        setSnackbar({ open: true, message: t('addToPlaylist.errors.addFailed'), severity: 'error' });
      }
      return;
    } finally {
      if (current === generation.current) setAdding(null);
    }
    if (current !== generation.current) return;
    setSnackbar({
      open: true,
      message: t(justCreated ? 'addToPlaylist.messages.createdAndAdded' : 'addToPlaylist.messages.addedTo',
        { playlist: playlist.title }),
      severity: 'success',
    });
    onSuccess?.(playlist.title);
    onClose();
  };

  const handleCreatePlaylist = async () => {
    if (!newPlaylistName.trim() || !track?.youtube_id || creating || created) return;
    const current = generation.current;
    setCreating(true);
    let playlist: Playlist;
    try {
      const response = await playlistAPI.create({ name: newPlaylistName.trim(), playlist_type: 'custom' });
      playlist = response.data;
    } catch {
      if (current === generation.current) {
        setSnackbar({ open: true, message: t('addToPlaylist.errors.createFailed'), severity: 'error' });
        setShowCreateForm(false);
        await loadPlaylists();
      }
      return;
    } finally {
      if (current === generation.current) setCreating(false);
    }
    if (current !== generation.current) return;
    setCreated(playlist);
    await handleAddToPlaylist(playlist, true);
  };

  const handleClose = () => {
    setShowCreateForm(false);
    setNewPlaylistName('');
    onClose();
  };

  return (
    <>
      <Dialog open={open} onClose={handleClose} maxWidth="xs" fullWidth>
        <DialogTitle sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <PlaylistAddIcon color="primary" />
          {t('addToPlaylist.title')}
        </DialogTitle>
        <DialogContent dividers>
          {track && (
            <Box sx={{ mb: 2, p: 1.5, bgcolor: 'action.hover', borderRadius: 1 }}>
              <ScrollingText variant="body2" fontWeight="medium">
                {track.title}
              </ScrollingText>
              <Typography variant="caption" color="text.secondary" noWrap>
                {track.artist || track.channel_name}
              </Typography>
            </Box>
          )}
          
          {loading ? (
            <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
              <CircularProgress size={32} />
            </Box>
          ) : loadFailed ? (
            <Alert severity="error" action={<Button onClick={loadPlaylists}>{t('activity.retry')}</Button>}>
              {t('playlists.errors.loadFailed')}
            </Alert>
          ) : created ? (
            adding ? <CircularProgress size={24} /> : (
              <Alert severity="warning" action={
                <Button onClick={() => handleAddToPlaylist(created, true)}>{t('addToPlaylist.actions.retryAdd')}</Button>
              }>
                {t('addToPlaylist.errors.createdButNotAdded', { playlist: created.title })}
              </Alert>
            )
          ) : showCreateForm ? (
            <Box sx={{ py: 1 }}>
              <TextField
                autoFocus
                fullWidth
                label={t('addToPlaylist.fields.playlistName')}
                value={newPlaylistName}
                onChange={(e) => setNewPlaylistName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && newPlaylistName.trim()) {
                    handleCreatePlaylist();
                  }
                }}
                disabled={creating}
                sx={{ mb: 2 }}
              />
              <Box sx={{ display: 'flex', gap: 1 }}>
                <Button
                  variant="outlined"
                  onClick={() => setShowCreateForm(false)}
                  disabled={creating}
                >
                  {t('common.back')}
                </Button>
                <Button
                  variant="contained"
                  onClick={handleCreatePlaylist}
                  disabled={!newPlaylistName.trim() || creating}
                  startIcon={creating ? <CircularProgress size={16} /> : <CheckIcon />}
                >
                  {creating ? t('addToPlaylist.actions.creating') : t('addToPlaylist.actions.createAndAdd')}
                </Button>
              </Box>
            </Box>
          ) : (
            <>
              {/* Create new playlist button */}
              <ListItem disablePadding>
                <ListItemButton onClick={() => setShowCreateForm(true)}>
                  <ListItemIcon>
                    <AddIcon color="primary" />
                  </ListItemIcon>
                  <ListItemText 
                    primary={t('addToPlaylist.actions.createNewPlaylist')} 
                    primaryTypographyProps={{ color: 'primary', fontWeight: 'medium' }}
                  />
                </ListItemButton>
              </ListItem>
              
              {playlists.length > 0 && <Divider sx={{ my: 1 }} />}
              
              {/* Existing playlists */}
              {playlists.length === 0 ? (
                <Typography variant="body2" color="text.secondary" sx={{ py: 2, textAlign: 'center' }}>
                  {t('addToPlaylist.empty.noCustomPlaylists')}
                </Typography>
              ) : (
                <List disablePadding>
                  {playlists.map((playlist) => (
                    <ListItem key={playlist.playlist_id} disablePadding>
                      <ListItemButton
                        onClick={() => handleAddToPlaylist(playlist)}
                        disabled={adding !== null}
                      >
                        <ListItemIcon>
                          {adding === playlist.playlist_id ? (
                            <CircularProgress size={24} />
                          ) : (
                            <QueueMusicIcon />
                          )}
                        </ListItemIcon>
                        <ListItemText 
                          primary={playlist.title}
                          secondary={t('addToPlaylist.trackCount', { count: playlist.item_count })}
                        />
                      </ListItemButton>
                    </ListItem>
                  ))}
                </List>
              )}
            </>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={handleClose}>{t('common.cancel')}</Button>
        </DialogActions>
      </Dialog>
      
      {/* Success/Error Snackbar */}
      <Snackbar
        open={snackbar.open}
        autoHideDuration={3000}
        onClose={() => setSnackbar({ ...snackbar, open: false })}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      >
        <Alert 
          severity={snackbar.severity} 
          onClose={() => setSnackbar({ ...snackbar, open: false })}
        >
          {snackbar.message}
        </Alert>
      </Snackbar>
    </>
  );
}
