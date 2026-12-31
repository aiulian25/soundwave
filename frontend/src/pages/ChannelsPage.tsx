import { useState, useEffect, useCallback, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Box,
  Typography,
  Button,
  Grid,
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
  YouTube as YouTubeIcon,
  CheckBox as CheckBoxIcon,
  CheckBoxOutlineBlank as CheckBoxOutlineBlankIcon,
  DeleteSweep as DeleteSweepIcon,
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
import { channelAPI } from '../api/client';
import { fetchAllChannels } from '../utils/fetchAll';
import { SUBSCRIPTION_SETTLED_EVENT, trackSubscription } from '../utils/subscriptionRequests';
import { SUBSCRIPTION_ORDER } from '../utils/accountData';
import ScrollToTop from '../components/ScrollToTop';
import ChannelCard from '../components/ChannelCard';
import SortableItem from '../components/SortableItem';
import { useSortableItems } from '../hooks/useSortableItems';

interface Channel {
  id: number;
  channel_id: string;
  channel_name: string;
  channel_thumbnail: string;
  subscribed: boolean;
  video_count: number;
  subscriber_count: number;
  downloaded_count: number;
  last_refreshed: string;
  sync_status: 'pending' | 'syncing' | 'success' | 'failed' | 'stale';
  status_display: string;
  error_message: string;
  active: boolean;
  auto_disabled?: boolean;
  progress_percent: number;
}

export default function ChannelsPage() {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const { askToConfirm, confirmDialog } = useConfirm();
  const [channels, setChannels] = useState<Channel[]>([]);
  const [loading, setLoading] = useState(true);
  const generation = useRef(0);
  const [loadFailed, setLoadFailed] = useState(false);
  const [changing, setChanging] = useState(false);
  const [openDialog, setOpenDialog] = useState(false);
  const [channelUrl, setChannelUrl] = useState('');
  const [error, setError] = useState('');
  const [selectedChannels, setSelectedChannels] = useState<Set<string>>(new Set());
  const [selectionMode, setSelectionMode] = useState(false);
  const [subscribing, setSubscribing] = useState(false);
  const [notice, setNotice] = useState<{ message: string; severity: 'success' | 'info' | 'error' } | null>(null);
  const showSuccess = (message: string) => setNotice({ message, severity: 'success' });
  const [pendingTasks, setPendingTasks] = useState<string[]>([]);

  // Drag and drop sorting with backend persistence
  const getChannelId = useCallback((channel: Channel) => channel.channel_id, []);
  const { sortedItems: sortedChannels, handleDragEnd, resetOrder, hasCustomOrder, canSort } = useSortableItems({
    items: channels,
    storageKey: SUBSCRIPTION_ORDER.channel,
    getItemId: getChannelId,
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

  const loadChannels = async () => {
    const request = ++generation.current;
    setLoading(true);
    try {
      const data = await fetchAllChannels();
      if (request !== generation.current) return;
      setChannels(data);
      setLoadFailed(false);
      const present = new Set(data.map(channel => channel.channel_id));
      setSelectedChannels(previous => new Set([...previous].filter(id => present.has(id))));
      if (!data.length) setSelectionMode(false);
    } catch {
      if (request === generation.current) setLoadFailed(true);
    } finally {
      if (request === generation.current) setLoading(false);
    }
  };

  useEffect(() => {
    const reload = () => void loadChannels();
    reload();
    window.addEventListener('online', reload);
    window.addEventListener(SUBSCRIPTION_SETTLED_EVENT, reload);
    return () => {
      window.removeEventListener('online', reload);
      window.removeEventListener(SUBSCRIPTION_SETTLED_EVENT, reload);
    };
  }, []);

  const handleSubscribe = async () => {
    setError('');
    setSubscribing(true);
    try {
      const response = await channelAPI.subscribe({ url: channelUrl });
      trackSubscription({ requestId: response.data?.request_id, kind: 'channel', link: channelUrl });
      const taskId = response.data?.task_id;
      
      // Extract channel name from URL for better UX
      const urlMatch = channelUrl.match(/@([^/?]+)/);
      const channelName = urlMatch ? `@${urlMatch[1]}` : t('channels.genericChannelName');
      
      showSuccess(t('channels.messages.subscribingToChannel', { channelName }));
      setChannelUrl('');
      setOpenDialog(false);
      
      // Add task to pending list (auto-clear after 30s since we don't poll)
      if (taskId) {
        setPendingTasks(prev => [...prev, taskId]);
        setTimeout(() => {
          setPendingTasks(prev => prev.filter(id => id !== taskId));
          loadChannels(); // Refresh once when indicator clears
        }, 30000);
      }
      
      // Reload channels after a short delay to show the new channel
      setTimeout(() => {
        loadChannels();
      }, 2000);
    } catch (err: any) {
      setError(err.response?.data?.error || err.response?.data?.detail || t('channels.errors.subscribeFailed'));
    } finally {
      setSubscribing(false);
    }
  };

  const handleUnsubscribe = async (channelId: string) => {
    const unsubscribe = { message: t('channels.confirm.unsubscribeOne'), confirmLabel: t('channels.actions.unsubscribe') };
    if (!(await askToConfirm(unsubscribe))) return;
    await removeChannels([channelId]);
  };

  const removeChannels = async (ids: string[]) => {
    setChanging(true);
    const results = await Promise.allSettled(ids.map(async id => channelAPI.unsubscribe(id)));
    const failed = ids.filter((_, index) => results[index].status === 'rejected');
    if (failed.length) {
      setNotice({ message: t('channels.errors.unsubscribeFailed'), severity: 'error' });
    }
    if (selectionMode) {
      setSelectedChannels(new Set(failed));
      if (!failed.length) setSelectionMode(false);
    }
    await loadChannels();
    setChanging(false);
  };

  const handleSync = async (channel: Channel) => {
    const name = channel.channel_name;
    try {
      await channelAPI.sync(channel.channel_id);
      showSuccess(t('channels.messages.syncQueued', { name }));
    } catch (err: any) {
      if (err.response?.status === 409) {
        setNotice({ message: t('channels.messages.syncBusy', { name }), severity: 'info' });
      } else {
        setNotice({ message: t('channels.errors.syncFailed', { name }), severity: 'error' });
      }
    }
    await loadChannels();
  };

  const handleResume = async (channelId: string) => {
    setChanging(true);
    try {
      await channelAPI.resume(channelId);
      showSuccess(t('channels.messages.resumed'));
    } catch {
      setNotice({ message: t('channels.errors.resumeFailed'), severity: 'error' });
    }
    await loadChannels();
    setChanging(false);
  };

  const handleBulkDelete = async () => {
    if (selectedChannels.size === 0) return;
    
    const unsubscribeAll = {
      message: t('channels.confirm.unsubscribeMany', { count: selectedChannels.size }),
      confirmLabel: t('channels.actions.unsubscribe'),
    };
    if (!(await askToConfirm(unsubscribeAll))) return;
    await removeChannels([...selectedChannels]);
  };

  const toggleChannelSelection = (channelId: string) => {
    const newSelection = new Set(selectedChannels);
    if (newSelection.has(channelId)) {
      newSelection.delete(channelId);
    } else {
      newSelection.add(channelId);
    }
    setSelectedChannels(newSelection);
  };

  const toggleSelectAll = () => {
    if (selectedChannels.size === channels.length) {
      setSelectedChannels(new Set());
    } else {
      setSelectedChannels(new Set(channels.map(c => c.channel_id)));
    }
  };

  const toggleSelectionMode = () => {
    setSelectionMode(!selectionMode);
    setSelectedChannels(new Set());
  };

  return (
    <Box>
      {/* Header */}
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <Typography variant="h4" fontWeight="bold">
            {t('channels.title')}
          </Typography>
          {canSort && hasCustomOrder && (
            <Tooltip title={t('channels.actions.resetOrder')}>
              <IconButton size="small" onClick={resetOrder} sx={{ opacity: 0.7 }}>
                <ResetIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
        </Box>
        <Box sx={{ display: 'flex', gap: 1 }}>
          {channels.length > 0 && (
            <Button
              variant={selectionMode ? "contained" : "outlined"}
              size="small"
              startIcon={selectionMode ? <CheckBoxIcon /> : <CheckBoxOutlineBlankIcon />}
              onClick={toggleSelectionMode}
              color={selectionMode ? "primary" : "inherit"}
            >
              {selectionMode ? t('channels.actions.cancel') : t('channels.actions.select')}
            </Button>
          )}
          <Button
            variant="contained"
            size="small"
            startIcon={<AddIcon />}
            onClick={() => setOpenDialog(true)}
          >
            {t('channels.actions.subscribeToChannel')}
          </Button>
        </Box>
      </Box>

      {/* Active Tasks Status */}
      {pendingTasks.length > 0 && (
        <Alert severity="info" sx={{ mb: 2 }}>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
            <Typography variant="body2">
              {t('channels.pending.processing', { count: pendingTasks.length })}
            </Typography>
            <Typography variant="caption" sx={{ opacity: 0.7 }}>
              {t('channels.pending.description')}
            </Typography>
          </Box>
        </Alert>
      )}

      {/* Bulk Actions Bar */}
      {selectionMode && (
        <Box sx={{ 
          mb: 2, 
          p: 2, 
          bgcolor: 'primary.main', 
          color: 'primary.contrastText',
          borderRadius: 2,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
        }}>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
            <Button
              variant="outlined"
              size="small"
              onClick={toggleSelectAll}
              sx={{ 
                color: 'inherit', 
                borderColor: 'currentColor',
                '&:hover': {
                  borderColor: 'currentColor',
                  bgcolor: 'rgba(255,255,255,0.1)',
                }
              }}
            >
              {selectedChannels.size === channels.length ? t('channels.actions.deselectAll') : t('channels.actions.selectAll')}
            </Button>
            <Typography variant="body2">
              {t('channels.selection.selectedCount', { selected: selectedChannels.size, total: channels.length })}
            </Typography>
          </Box>
          <Button
            variant="contained"
            color="error"
            size="small"
            startIcon={<DeleteSweepIcon />}
            onClick={handleBulkDelete}
            disabled={selectedChannels.size === 0 || changing || loadFailed || loading}
          >
            {t('channels.actions.deleteSelected')}
          </Button>
        </Box>
      )}

      {loadFailed && (
        <Alert severity="error" action={<Button onClick={loadChannels} disabled={loading}>{t('activity.retry')}</Button>}>
          {t('channels.errors.loadFailed')}
        </Alert>
      )}

      {/* Channels Grid with Drag and Drop */}
      <DndContext
        sensors={sensors}
        collisionDetection={closestCenter}
        onDragEnd={handleDragEnd}
      >
        <SortableContext
          items={sortedChannels.map(c => c.channel_id)}
          strategy={rectSortingStrategy}
        >
          <Grid container spacing={3} ref={(node: HTMLDivElement | null) => { node?.toggleAttribute('inert', changing || loadFailed || loading); }}>
            {sortedChannels.map((channel) => (
              <Grid item xs={12} sm={6} md={4} lg={3} key={channel.channel_id}>
                <SortableItem id={channel.channel_id} disabled={selectionMode || !canSort}>
                  <ChannelCard
                    channel={channel}
                    selectionMode={selectionMode}
                    isSelected={selectedChannels.has(channel.channel_id)}
                    onSync={() => handleSync(channel)}
                    onResume={() => handleResume(channel.channel_id)}
                    onDelete={() => handleUnsubscribe(channel.channel_id)}
                    onClick={() => navigate(`/channels/${channel.channel_id}`)}
                    onToggleSelect={() => toggleChannelSelection(channel.channel_id)}
                  />
                </SortableItem>
              </Grid>
            ))}
          </Grid>
        </SortableContext>
      </DndContext>

      {/* Empty State */}
      {!loading && !loadFailed && channels.length === 0 && (
        <Box
          sx={{
            textAlign: 'center',
            py: 8,
            color: 'text.secondary',
          }}
        >
          <YouTubeIcon sx={{ fontSize: 64, mb: 2, opacity: 0.3 }} />
          <Typography variant="h6" gutterBottom>
            {t('channels.empty.title')}
          </Typography>
          <Typography variant="body2" sx={{ mb: 3 }}>
            {t('channels.empty.description')}
          </Typography>
          <Button
            variant="contained"
            startIcon={<AddIcon />}
            onClick={() => setOpenDialog(true)}
          >
            {t('channels.actions.subscribeToChannel')}
          </Button>
        </Box>
      )}

      {/* Subscribe Dialog */}
      <Dialog open={openDialog} onClose={() => setOpenDialog(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('channels.dialog.title')}</DialogTitle>
        <DialogContent>
          {error && (
            <Alert severity="error" sx={{ mb: 2 }}>
              {error}
            </Alert>
          )}
          <TextField
            autoFocus
            margin="dense"
            label={t('channels.dialog.channelUrlLabel')}
            placeholder={t('channels.dialog.channelUrlPlaceholder')}
            fullWidth
            value={channelUrl}
            onChange={(e) => setChannelUrl(e.target.value)}
            helperText={t('channels.dialog.channelUrlHelp')}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpenDialog(false)} disabled={subscribing}>{t('channels.actions.cancel')}</Button>
          <Button 
            onClick={handleSubscribe} 
            variant="contained" 
            disabled={!channelUrl || subscribing}
          >
            {subscribing ? t('channels.actions.subscribing') : t('channels.actions.subscribe')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Channel action feedback */}
      <Snackbar
        open={!!notice}
        autoHideDuration={6000}
        onClose={() => setNotice(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      >
        <Alert 
          onClose={() => setNotice(null)}
          severity={notice?.severity}
          sx={{ width: '100%' }}
        >
          {notice?.message}
        </Alert>
      </Snackbar>
      
      <ScrollToTop />
      {confirmDialog}
    </Box>
  );
}
