/**
 * Track Actions Menu Component
 * 
 * Reusable menu with actions for audio tracks:
 * - Play Next
 * - Add to Queue
 * - Add to playlist
 * - Start Radio
 * - Toggle favorite
 * - Download
 * - Go to Channel
 * - Find in Playlists
 * - Remove from this playlist, Delete from library (where the page allows it)
 */

import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  IconButton,
  Menu,
  MenuItem,
  ListItemIcon,
  ListItemText,
  Divider,
  Dialog,
  DialogTitle,
  DialogContent,
  List,
  ListItem,
  ListItemButton,
  ListItemAvatar,
  Avatar,
  Typography,
  CircularProgress,
  Box,
  Snackbar,
  Alert,
} from '@mui/material';
import MoreVertIcon from '@mui/icons-material/MoreVert';
import CallSplitIcon from '@mui/icons-material/CallSplit';
import RadioIcon from '@mui/icons-material/Radio';
import FavoriteIcon from '@mui/icons-material/Favorite';
import FavoriteBorderIcon from '@mui/icons-material/FavoriteBorder';
import PlaylistAddIcon from '@mui/icons-material/PlaylistAdd';
import PlaylistPlayIcon from '@mui/icons-material/PlaylistPlay';
import QueueMusicIcon from '@mui/icons-material/QueueMusic';
import DownloadIcon from '@mui/icons-material/Download';
import YouTubeIcon from '@mui/icons-material/YouTube';
import FolderIcon from '@mui/icons-material/Folder';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import PlaylistRemoveIcon from '@mui/icons-material/PlaylistRemove';
import StartRadioMenu from './StartRadioMenu';
import AddToPlaylistDialog from './AddToPlaylistDialog';
import ConfirmDialog from './ConfirmDialog';
import DownloadDialog from './DownloadDialog';
import TrackRating from './TrackRating';
import { HIGHEST_RATING, UNRATED, useTrackRating } from '../hooks/useTrackRating';
import { audioAPI, playlistAPI } from '../api/client';
import { useTranslation } from 'react-i18next';
import type { Audio } from '../types';

interface ContainingPlaylist {
  id: number;
  playlist_id: string;
  title: string;
  playlist_type: string;
  thumbnail_url: string;
  item_count: number;
  position: number;
}

interface TrackActionsMenuProps {
  track: Audio;
  onTrackUpdate?: (updatedTrack: Audio) => void;
  onPlayNext?: () => void;
  onAddToQueue?: () => void;
  size?: 'small' | 'medium';
  showQueueActions?: boolean;
  /** Offers "Delete from library"; called once the server has deleted the track. */
  onTrackDeleted?: (deletedTrack: Audio) => void;
  /** With `onRemovedFromPlaylist`, offers "Remove from this playlist" for a playlist the user edits. */
  editablePlaylistId?: string;
  onRemovedFromPlaylist?: (removedTrack: Audio) => void;
}

export default function TrackActionsMenu({
  track,
  onTrackUpdate,
  onPlayNext,
  onAddToQueue,
  size = 'small',
  showQueueActions = true,
  onTrackDeleted,
  editablePlaylistId,
  onRemovedFromPlaylist,
}: TrackActionsMenuProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [menuAnchor, setMenuAnchor] = useState<HTMLElement | null>(null);
  const [radioMenuAnchor, setRadioMenuAnchor] = useState<HTMLElement | null>(null);
  const [showPlaylistDialog, setShowPlaylistDialog] = useState(false);
  const [showFindInPlaylistsDialog, setShowFindInPlaylistsDialog] = useState(false);
  const [containingPlaylists, setContainingPlaylists] = useState<ContainingPlaylist[]>([]);
  const [loadingPlaylists, setLoadingPlaylists] = useState(false);
  const [isFavorite, setIsFavorite] = useState(track.is_favorite);
  const { rating, rate } = useTrackRating(track.youtube_id, track.rating, (stars) => onTrackUpdate?.({ ...track, rating: stars }));
  const [splitting, setSplitting] = useState(false);
  const [showExportDialog, setShowExportDialog] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [snackbar, setSnackbar] = useState<{ open: boolean; message: string; severity: 'success' | 'info' | 'error' }>(
    { open: false, message: '', severity: 'success' },
  );

  // "Split into tracks" is offered for long mixes or already-chaptered tracks (F3).
  const canSplit = !!track.youtube_id
    && (track.duration > 600 || (track.chapters?.length ?? 0) > 1 || track.has_multiple_chapters);

  const handleSplit = async (event: React.MouseEvent) => {
    event.stopPropagation();
    handleCloseMenu();
    if (!track.youtube_id || splitting) return;
    setSplitting(true);
    try {
      const resp = await audioAPI.splitTrack(track.youtube_id);
      // The parsed parts are persisted and (for description-sourced splits) written to
      // the track's chapters, so they render as navigable parts in the player.
      if (resp.data?.audio && onTrackUpdate) {
        onTrackUpdate(resp.data.audio as Audio);
      }
      setSnackbar({
        open: true,
        message: t('trackActionsMenu.split.success', { count: resp.data?.count ?? 0 }),
        severity: 'success',
      });
    } catch (err: any) {
      const code = err?.response?.data?.code;
      setSnackbar({
        open: true,
        message: code === 'no_tracklist'
          ? t('trackActionsMenu.split.noTracklist')
          : t('trackActionsMenu.split.error'),
        severity: code === 'no_tracklist' ? 'info' : 'error',
      });
    } finally {
      setSplitting(false);
    }
  };

  const handleOpenMenu = (event: React.MouseEvent<HTMLElement>) => {
    event.stopPropagation();
    setMenuAnchor(event.currentTarget);
  };
  
  const handleCloseMenu = () => {
    setMenuAnchor(null);
  };
  
  const handleOpenRadioMenu = (event: React.MouseEvent<HTMLElement>) => {
    event.stopPropagation();
    setRadioMenuAnchor(event.currentTarget);
    handleCloseMenu();
  };
  
  const handleCloseRadioMenu = () => {
    setRadioMenuAnchor(null);
  };
  
  const handlePlayNext = (event: React.MouseEvent) => {
    event.stopPropagation();
    if (onPlayNext) {
      onPlayNext();
    }
    handleCloseMenu();
  };
  
  const handleAddToQueue = (event: React.MouseEvent) => {
    event.stopPropagation();
    if (onAddToQueue) {
      onAddToQueue();
    }
    handleCloseMenu();
  };
  
  // The stars answer to arrow keys by themselves once one is focused; this covers the menu row.
  const handleRatingRowKey = (event: React.KeyboardEvent) => {
    if (event.target !== event.currentTarget) return;
    if (event.key === 'ArrowRight') rate(Math.min(HIGHEST_RATING, rating + 1));
    if (event.key === 'ArrowLeft') rate(Math.max(UNRATED, rating - 1));
  };

  const handleToggleFavorite = async (event: React.MouseEvent) => {
    event.stopPropagation();
    if (!track.youtube_id) return;
    
    try {
      const response = await audioAPI.toggleFavorite(track.youtube_id);
      const newIsFavorite = response.data.is_favorite;
      setIsFavorite(newIsFavorite);
      
      // Notify parent of the update
      if (onTrackUpdate) {
        onTrackUpdate({ ...track, is_favorite: newIsFavorite });
      }
    } catch (error) {
      console.error('Failed to toggle favorite:', error);
    }
    handleCloseMenu();
  };
  
  const handleAddToPlaylist = (event: React.MouseEvent) => {
    event.stopPropagation();
    setShowPlaylistDialog(true);
    handleCloseMenu();
  };
  
  const handleDownload = (event: React.MouseEvent) => {
    event.stopPropagation();
    setShowExportDialog(true);
    handleCloseMenu();
  };

  const handleGoToChannel = (event: React.MouseEvent) => {
    event.stopPropagation();
    if (track.channel_id && track.youtube_id) {
      navigate(`/channels/${track.channel_id}?highlight=${track.youtube_id}`);
    }
    handleCloseMenu();
  };

  const handleFindInPlaylists = async (event: React.MouseEvent) => {
    event.stopPropagation();
    if (!track.youtube_id) return;
    
    setShowFindInPlaylistsDialog(true);
    setLoadingPlaylists(true);
    handleCloseMenu();
    
    try {
      const response = await playlistAPI.findContaining(track.youtube_id);
      setContainingPlaylists(response.data.data || []);
    } catch (error) {
      console.error('Failed to find playlists:', error);
      setContainingPlaylists([]);
    } finally {
      setLoadingPlaylists(false);
    }
  };

  const canDelete = Boolean(onTrackDeleted && track.youtube_id);
  const canRemoveFromPlaylist = Boolean(editablePlaylistId && onRemovedFromPlaylist && track.youtube_id);

  const handleAskToDelete = (event: React.MouseEvent) => {
    event.stopPropagation();
    setConfirmingDelete(true);
    handleCloseMenu();
  };

  const handleDelete = async () => {
    if (!track.youtube_id || !onTrackDeleted) return;
    setDeleting(true);
    try {
      await audioAPI.delete(track.youtube_id);
    } catch {
      setDeleting(false);
      setConfirmingDelete(false);
      setSnackbar({ open: true, message: t('trackActionsMenu.delete.error'), severity: 'error' });
      return;
    }
    // The page drops the row, which unmounts this menu: nothing here may run after it.
    onTrackDeleted(track);
  };

  const handleRemoveFromPlaylist = async (event: React.MouseEvent) => {
    event.stopPropagation();
    handleCloseMenu();
    if (!track.youtube_id || !editablePlaylistId || !onRemovedFromPlaylist) return;
    try {
      await playlistAPI.removeItem(editablePlaylistId, track.youtube_id);
    } catch {
      setSnackbar({ open: true, message: t('trackActionsMenu.removeFromPlaylist.error'), severity: 'error' });
      return;
    }
    onRemovedFromPlaylist(track);
  };

  const handleGoToPlaylist = (playlistId: string) => {
    setShowFindInPlaylistsDialog(false);
    navigate(`/playlists/${playlistId}?highlight=${track.youtube_id}`);
  };
  
  return (
    <>
      <IconButton aria-label={t('common.moreActions')}
        size={size}
        onClick={handleOpenMenu}
        sx={{
          color: 'text.secondary',
          '&:hover': {
            color: 'text.primary',
            bgcolor: 'rgba(255, 255, 255, 0.1)',
          },
        }}
      >
        <MoreVertIcon fontSize={size} />
      </IconButton>
      
      <Menu
        anchorEl={menuAnchor}
        open={Boolean(menuAnchor)}
        onClose={handleCloseMenu}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Play Next */}
        {showQueueActions && onPlayNext && (
          <MenuItem onClick={handlePlayNext}>
            <ListItemIcon>
              <PlaylistPlayIcon fontSize="small" sx={{ color: 'primary.main' }} />
            </ListItemIcon>
            <ListItemText>{t('trackActionsMenu.actions.playNext')}</ListItemText>
          </MenuItem>
        )}
        
        {/* Add to Queue */}
        {showQueueActions && onAddToQueue && (
          <MenuItem onClick={handleAddToQueue}>
            <ListItemIcon>
              <QueueMusicIcon fontSize="small" />
            </ListItemIcon>
            <ListItemText>{t('trackActionsMenu.actions.addToQueue')}</ListItemText>
          </MenuItem>
        )}
        
        {showQueueActions && (onPlayNext || onAddToQueue) && <Divider sx={{ my: 0.5 }} />}
        
        {/* Start Radio */}
        <MenuItem onClick={handleOpenRadioMenu}>
          <ListItemIcon>
            <RadioIcon fontSize="small" sx={{ color: 'primary.main' }} />
          </ListItemIcon>
          <ListItemText>{t('trackActionsMenu.actions.startRadio')}</ListItemText>
        </MenuItem>
        
        <Divider sx={{ my: 0.5 }} />
        
        {/* Toggle Favorite - Always shown */}
        <MenuItem onClick={handleToggleFavorite}>
          <ListItemIcon>
            {isFavorite ? (
              <FavoriteIcon fontSize="small" sx={{ color: 'error.main' }} />
            ) : (
              <FavoriteBorderIcon fontSize="small" />
            )}
          </ListItemIcon>
          <ListItemText>
            {isFavorite ? t('trackActionsMenu.actions.removeFromFavorites') : t('trackActionsMenu.actions.addToFavorites')}
          </ListItemText>
        </MenuItem>
        
        {track.youtube_id && (
          <MenuItem
            disableRipple
            aria-label={`${t('trackRating.label')}: ${t('trackRating.stars', { count: rating })}`}
            onKeyDown={handleRatingRowKey}
            sx={{ cursor: 'default' }}
          >
            <TrackRating rating={rating} onRate={rate} size="medium" />
          </MenuItem>
        )}

        {/* Add to Playlist - Always shown */}
        <MenuItem onClick={handleAddToPlaylist}>
          <ListItemIcon>
            <PlaylistAddIcon fontSize="small" />
          </ListItemIcon>
          <ListItemText>{t('trackActionsMenu.actions.addToPlaylist')}</ListItemText>
        </MenuItem>

        {/* Split into tracks (F3) — long mixes / chaptered tracks */}
        {canSplit && (
          <MenuItem onClick={handleSplit} disabled={splitting}>
            <ListItemIcon>
              {splitting ? <CircularProgress size={18} /> : <CallSplitIcon fontSize="small" />}
            </ListItemIcon>
            <ListItemText>{t('trackActionsMenu.split.action')}</ListItemText>
          </MenuItem>
        )}

        {/* Download */}
        {track.file_path && track.youtube_id && (
          <MenuItem onClick={handleDownload}>
            <ListItemIcon>
              <DownloadIcon fontSize="small" />
            </ListItemIcon>
            <ListItemText>{t('trackActionsMenu.actions.download')}</ListItemText>
          </MenuItem>
        )}
        
        {/* Navigation options */}
        {track.channel_id && (
          <>
            <Divider sx={{ my: 0.5 }} />
            <MenuItem onClick={handleGoToChannel}>
              <ListItemIcon>
                <YouTubeIcon fontSize="small" sx={{ color: 'error.main' }} />
              </ListItemIcon>
              <ListItemText>{t('trackActionsMenu.actions.goToChannel')}</ListItemText>
            </MenuItem>
          </>
        )}
        
        {/* Find in Playlists */}
        {track.youtube_id && (
          <MenuItem onClick={handleFindInPlaylists}>
            <ListItemIcon>
              <FolderIcon fontSize="small" sx={{ color: 'info.main' }} />
            </ListItemIcon>
            <ListItemText>{t('trackActionsMenu.actions.findInPlaylists')}</ListItemText>
          </MenuItem>
        )}

        {(canRemoveFromPlaylist || canDelete) && <Divider sx={{ my: 0.5 }} />}

        {canRemoveFromPlaylist && (
          <MenuItem onClick={handleRemoveFromPlaylist} data-testid="track-remove-from-playlist">
            <ListItemIcon>
              <PlaylistRemoveIcon fontSize="small" />
            </ListItemIcon>
            <ListItemText>{t('trackActionsMenu.actions.removeFromPlaylist')}</ListItemText>
          </MenuItem>
        )}

        {canDelete && (
          <MenuItem onClick={handleAskToDelete} data-testid="track-delete">
            <ListItemIcon>
              <DeleteOutlineIcon fontSize="small" sx={{ color: 'error.main' }} />
            </ListItemIcon>
            <ListItemText sx={{ color: 'error.main' }}>{t('trackActionsMenu.actions.deleteFromLibrary')}</ListItemText>
          </MenuItem>
        )}
      </Menu>

      <ConfirmDialog
        open={confirmingDelete}
        title={t('trackActionsMenu.delete.title')}
        message={t('trackActionsMenu.delete.message', { title: track.title })}
        confirmLabel={t('common.delete')}
        busy={deleting}
        onConfirm={handleDelete}
        onCancel={() => setConfirmingDelete(false)}
      />
      
      {/* Radio Sub-menu */}
      <StartRadioMenu
        anchorEl={radioMenuAnchor}
        open={Boolean(radioMenuAnchor)}
        onClose={handleCloseRadioMenu}
        track={track}
      />

      {showExportDialog && track.youtube_id && (
        <DownloadDialog
          youtubeId={track.youtube_id}
          open={showExportDialog}
          onClose={() => setShowExportDialog(false)}
        />
      )}

      {/* Add to Playlist Dialog */}
      <AddToPlaylistDialog
        open={showPlaylistDialog}
        onClose={() => setShowPlaylistDialog(false)}
        track={track}
      />

      {/* Find in Playlists Dialog */}
      <Dialog
        open={showFindInPlaylistsDialog}
        onClose={() => setShowFindInPlaylistsDialog(false)}
        maxWidth="sm"
        fullWidth
      >
        <DialogTitle>
          {t('trackActionsMenu.findInPlaylists.title')}
        </DialogTitle>
        <DialogContent>
          {loadingPlaylists ? (
            <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
              <CircularProgress />
            </Box>
          ) : containingPlaylists.length === 0 ? (
            <Typography color="text.secondary" sx={{ py: 2, textAlign: 'center' }}>
              {t('trackActionsMenu.findInPlaylists.empty')}
            </Typography>
          ) : (
            <List>
              {containingPlaylists.map((playlist) => (
                <ListItem key={playlist.playlist_id} disablePadding>
                  <ListItemButton onClick={() => handleGoToPlaylist(playlist.playlist_id)}>
                    <ListItemAvatar>
                      <Avatar
                        src={playlist.thumbnail_url}
                        variant="rounded"
                        sx={{ width: 48, height: 48 }}
                      >
                        <PlaylistPlayIcon />
                      </Avatar>
                    </ListItemAvatar>
                    <ListItemText
                      primary={playlist.title}
                      secondary={t('trackActionsMenu.findInPlaylists.secondary', {
                        count: playlist.item_count,
                        position: playlist.position,
                      })}
                    />
                  </ListItemButton>
                </ListItem>
              ))}
            </List>
          )}
        </DialogContent>
      </Dialog>

      {/* Split result feedback (F3) */}
      <Snackbar
        open={snackbar.open}
        autoHideDuration={4000}
        onClose={() => setSnackbar((s) => ({ ...s, open: false }))}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      >
        <Alert
          severity={snackbar.severity}
          variant="filled"
          onClose={() => setSnackbar((s) => ({ ...s, open: false }))}
          sx={{ width: '100%' }}
        >
          {snackbar.message}
        </Alert>
      </Snackbar>
    </>
  );
}
