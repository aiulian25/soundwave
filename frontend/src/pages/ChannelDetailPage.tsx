import { useTrackEdits } from '../hooks/useFavoriteEdits';
import { useState, useEffect, useRef } from 'react';
import {
  Box,
  Typography,
  IconButton,
  CircularProgress,
  Alert,
  Chip,
  Button,
  Snackbar,
  Tooltip,
  Card,
  Avatar,
  Paper,
  FormControl,
  InputLabel,
  Select,
  MenuItem,
} from '@mui/material';
import type { SelectChangeEvent } from '@mui/material';
import {
  ArrowBack as BackIcon,
  Download as DownloadIcon,
  Shuffle as ShuffleIcon,
  YouTube as YouTubeIcon,
  PlaylistPlay as PlayAllIcon,
  Sync as SyncIcon,
} from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { formatDuration } from '../utils/formatDuration';
import { useParams, useNavigate } from 'react-router-dom';
import { channelAPI, audioAPI } from '../api/client';
import TrackActionsMenu from '../components/TrackActionsMenu';
import TrackTable from '../components/TrackTable';
import DownloadDialog from '../components/DownloadDialog';
import type { Audio } from '../types';
import { captureAccountRequest } from '../utils/accountRequests';
import { bindExport, downloadOriginalTracks } from '../utils/trackExport';

interface ChannelDetail {
  id: number;
  channel_id: string;
  channel_name: string;
  channel_thumbnail: string;
  subscribed: boolean;
  video_count: number;
  subscriber_count: number;
  downloaded_count: number;
  pending?: number;
  failed?: number;
  last_refreshed: string;
  sync_status: 'pending' | 'syncing' | 'success' | 'failed' | 'stale';
  sync_depth: number;
  status_display: string;
  error_message: string;
  active: boolean;
  auto_disabled?: boolean;
  progress_percent: number;
  audio_files: Audio[];
  audio_count: number;
  highlighted_audio?: Audio;
  next: number | null;
}

// Only explicit whole-channel actions follow every continuation. Keep those
// extra rows out of the table and never hand the player a partial queue.
async function readChannelTracks(channel: ChannelDetail, all: boolean, signal: AbortSignal) {
  let next = channel.next;
  const added: Audio[] = [];
  if (next === null) return { added, next };
  const ids = new Set(channel.audio_files.map(track => track.id));
  while (next !== null) {
    const { data } = await audioAPI.list({ channel: channel.channel_id, compact: true, page: next }, { signal });
    signal.throwIfAborted();
    if (data.count !== channel.audio_count || data.page !== next || !Array.isArray(data.data)
      || !data.data.length || (data.next !== null && data.next !== next + 1)) {
      throw new Error('Invalid channel continuation');
    }
    for (const track of data.data) {
      if (ids.has(track.id)) throw new Error('Channel order changed');
      ids.add(track.id);
      added.push(track);
    }
    next = data.next;
    if (ids.size > channel.audio_count || (next === null) !== (ids.size === channel.audio_count)) {
      throw new Error('Incomplete channel page');
    }
    if (!all) break;
  }
  return { added, next };
}

interface ChannelDetailPageProps {
  setCurrentAudio: (audio: Audio, queue?: Audio[]) => void;
}

export default function ChannelDetailPage({ setCurrentAudio }: ChannelDetailPageProps) {
  const { t, i18n } = useTranslation();
  const { channelId } = useParams<{ channelId: string }>();
  const navigate = useNavigate();
  const [channel, setChannel] = useState<ChannelDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [account] = useState(captureAccountRequest);
  const active = useRef<AbortController | null>(null);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [pageFailed, setPageFailed] = useState(false);
  const [snackbarOpen, setSnackbarOpen] = useState(false);
  const [snackbarMessage, setSnackbarMessage] = useState('');
  const [exportTrackId, setExportTrackId] = useState<string | null>(null);

  const refresh = () => setRevision(value => value + 1);

  useEffect(() => {
    if (!channelId) return;
    const controller = new AbortController();
    active.current = controller;
    const { signal } = controller;
    setLoading(true);
    setBusy(false);
    setPageFailed(false);
    // Sample the link on entry. Clearing its highlight must not reload the table.
    const highlight = new URLSearchParams(window.location.search).get('highlight');
    channelAPI.get(channelId, { page: 1, highlight, signal }).then(({ data }) => {
      if (signal.aborted) return;
      // A pre-pagination server ignores page and returns the complete v1 array.
      const next = data.audio_version === 2 ? data.next : null;
      if (!Array.isArray(data.audio_files) || data.channel_id !== channelId) {
        throw new Error('Invalid channel page');
      }
      const shown = data.audio_files.length;
      if (next === null ? shown !== data.audio_count : next !== 2 || !shown || shown >= data.audio_count) {
        throw new Error('Invalid channel page');
      }
      setChannel({ ...data, next });
      setError('');
    }).catch(err => {
      if (!signal.aborted) setError(err.response?.data?.detail || t('channelDetail.errors.loadFailed'));
    }).finally(() => {
      if (!signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [channelId, revision, t]);

  const handleSyncDepthChange = async (event: SelectChangeEvent<number>) => {
    const signal = active.current?.signal;
    if (!channel || !signal) {
      return;
    }
    const nextDepth = Number(event.target.value);
    const previousDepth = channel.sync_depth;
    setChannel({ ...channel, sync_depth: nextDepth });
    try {
      await channelAPI.updateSyncDepth(channel.channel_id, nextDepth);
      if (signal.aborted) return;
      setSnackbarMessage(t('channelDetail.syncDepth.saved'));
      setSnackbarOpen(true);
    } catch {
      if (signal.aborted) return;
      setChannel(prev => prev && { ...prev, sync_depth: previousDepth });
      setSnackbarMessage(t('channelDetail.syncDepth.saveFailed'));
      setSnackbarOpen(true);
    }
  };

  const handleBackfill = async () => {
    const signal = active.current?.signal;
    if (!channel || !signal) {
      return;
    }
    try {
      await channelAPI.sync(channel.channel_id);
      if (signal.aborted) return;
      setSnackbarMessage(t('channelDetail.syncDepth.backfillStarted'));
      setSnackbarOpen(true);
      refresh();
    } catch {
      if (signal.aborted) return;
      setSnackbarMessage(t('channelDetail.syncDepth.backfillFailed'));
      setSnackbarOpen(true);
    }
  };

  const handleResume = async () => {
    const signal = active.current?.signal;
    if (!channel || !signal) {
      return;
    }
    try {
      await channelAPI.resume(channel.channel_id);
      if (signal.aborted) return;
      setSnackbarMessage(t('channels.messages.resumed'));
      setSnackbarOpen(true);
      refresh();
    } catch {
      if (signal.aborted) return;
      setSnackbarMessage(t('channels.errors.resumeFailed'));
      setSnackbarOpen(true);
    }
  };

  const handleTracks = async (action: 'more' | 'play' | 'shuffle' | 'download', selected?: Audio) => {
    const pageSignal = active.current?.signal;
    if (!channel || !pageSignal || pageSignal.aborted || busy) return;
    const batch = action === 'download' && account ? bindExport(account, pageSignal) : null;
    if (action === 'download' && !batch?.isCurrent()) return;
    const signal = batch?.signal ?? pageSignal;
    setBusy(true);
    setPageFailed(false);
    let page;
    try {
      page = await readChannelTracks(channel, action !== 'more', signal);
    } catch {
      if (!signal.aborted) setPageFailed(true);
      return;
    } finally {
      if (!signal.aborted) setBusy(false);
    }
    if (signal.aborted) return;
    const { added, next } = page;
    if (action === 'more') {
      setChannel(prev => prev && { ...prev, audio_files: prev.audio_files.concat(added), next });
      return;
    }
    const tracks = channel.audio_files.concat(added);
    if (batch) return handleDownloadAll(tracks, batch);
    if (action === 'shuffle') tracks.sort(() => Math.random() - 0.5);
    setCurrentAudio(selected ?? tracks[0], tracks);
    if (!selected) {
      const message = action === 'shuffle' ? 'channelDetail.messages.shuffling' : 'channelDetail.messages.playingAll';
      setSnackbarMessage(t(message, { count: tracks.length, channel: channel.channel_name }));
      setSnackbarOpen(true);
    }
  };

  const handleDownloadAll = async (tracks: Audio[], batch: ReturnType<typeof bindExport>) => {
    if (!batch.isCurrent()) return;
    const downloadableTracks = tracks.filter(audio => audio.file_path && audio.youtube_id);
    
    if (downloadableTracks.length === 0) {
      setSnackbarMessage(t('channelDetail.errors.noDownloadedTracks'));
      setSnackbarOpen(true);
      return;
    }
    
    setSnackbarMessage(t('channelDetail.messages.downloadingTracks', { count: downloadableTracks.length }));
    setSnackbarOpen(true);
    
    await downloadOriginalTracks(downloadableTracks, t('channelDetail.fallback.audioFilename'), batch);
  };

  const handleTrackGone = (goneTrack: Audio) => {
    // A deletion shifts the offset of every later page.
    if (channel?.next) {
      refresh();
      return;
    }
    setChannel(prev => {
      if (!prev?.audio_files) return prev;
      const audio_files = prev.audio_files.filter(item => item.id !== goneTrack.id);
      return { ...prev, audio_files, audio_count: audio_files.length };
    });
  };


  useTrackEdits(update => setChannel(prev => prev ? {
    ...prev,
    highlighted_audio: prev.highlighted_audio && update(prev.highlighted_audio),
    audio_files: prev.audio_files.map(update),
  } : prev));
  const handleTrackUpdate = (updatedTrack: Audio) => {
    // Update the local state when a track is updated
    setChannel(prev => {
      if (!prev?.audio_files) return prev;
      return {
        ...prev,
        highlighted_audio: prev.highlighted_audio?.id === updatedTrack.id ? updatedTrack : prev.highlighted_audio,
        audio_files: prev.audio_files.map(item => 
          item.id === updatedTrack.id ? updatedTrack : item
        )
      };
    });
  };


  const formatNumber = (num: number) => {
    if (num >= 1000000) return `${(num / 1000000).toFixed(1)}M`;
    if (num >= 1000) return `${(num / 1000).toFixed(1)}K`;
    return num.toString();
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
      <Box display="flex" justifyContent="center" alignItems="center" minHeight="50vh">
        <CircularProgress />
      </Box>
    );
  }

  if (error || !channel) {
    return (
      <Box>
        <Box sx={{ display: 'flex', alignItems: 'center', mb: 2 }}>
          <IconButton aria-label={t('common.back')} onClick={() => navigate('/channels')}>
            <BackIcon />
          </IconButton>
          <Typography variant="h5">{t('channelDetail.title')}</Typography>
        </Box>
        <Alert severity="error">{error || t('channelDetail.errors.notFound')}</Alert>
      </Box>
    );
  }

  // The linked track joins the ordered list only when its actual page arrives.
  const linked = channel.highlighted_audio;
  const visibleTracks = linked && channel.next && !channel.audio_files.some(track => track.id === linked.id)
    ? channel.audio_files.concat(linked) : channel.audio_files;

  return (
    <Box>
      {/* Header */}
      <Box sx={{ display: 'flex', alignItems: 'center', mb: 3 }}>
        <IconButton aria-label={t('common.back')} onClick={() => navigate('/channels')} sx={{ mr: 1 }}>
          <BackIcon />
        </IconButton>
        <Typography variant="h4" fontWeight="bold">
          {t('channelDetail.title')}
        </Typography>
      </Box>

      {/* Channel Info Card */}
      <Card sx={{ mb: 3, p: 3 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
          <Avatar
            src={channel.channel_thumbnail}
            sx={{ width: 80, height: 80 }}
          >
            <YouTubeIcon sx={{ fontSize: 40 }} />
          </Avatar>
          
          <Box sx={{ flex: 1 }}>
            <Typography variant="h5" fontWeight="bold" gutterBottom>
              {channel.channel_name}
            </Typography>
            
            <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', mb: 2 }}>
              <Chip
                label={channel.status_display}
                color={getStatusColor(channel.sync_status)}
                size="small"
              />
              <Chip 
                label={t('channelDetail.stats.subscribers', { count: formatNumber(channel.subscriber_count) })} 
                variant="outlined" 
                size="small" 
              />
              <Chip 
                label={t('channelDetail.stats.tracks', { count: channel.audio_count || 0 })} 
                variant="outlined" 
                size="small" 
              />
              <Chip 
                label={t('channelDetail.stats.downloaded', { count: channel.downloaded_count })} 
                variant="outlined" 
                size="small" 
              />
              {Boolean(channel.pending) && (
                <Chip
                  label={t('channelDetail.stats.pending', { count: channel.pending })}
                  variant="outlined"
                  size="small"
                />
              )}
              {Boolean(channel.failed) && (
                <Chip
                  label={t('channelDetail.stats.failed', { count: channel.failed })}
                  variant="outlined"
                  size="small"
                  color="error"
                />
              )}
            </Box>

            {/* Action Buttons */}
            <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
              {channel.audio_files.length > 0 && (
                <>
                  <Button
                    variant="contained"
                    startIcon={<PlayAllIcon />}
                    disabled={busy}
                    onClick={() => handleTracks('play')}
                  >
                    {t('channelDetail.actions.playAll')}
                  </Button>
                  <Button
                    variant="outlined"
                    startIcon={<ShuffleIcon />}
                    disabled={busy}
                    onClick={() => handleTracks('shuffle')}
                  >
                    {t('channelDetail.actions.shuffle')}
                  </Button>
                  <Button
                    variant="outlined"
                    startIcon={<DownloadIcon />}
                    disabled={busy}
                    onClick={() => handleTracks('download')}
                  >
                    {t('channelDetail.actions.downloadAll')}
                  </Button>
                  {busy && <CircularProgress size={24} />}
                </>
              )}
            </Box>

            {channel.auto_disabled && (
              <Alert
                severity="warning"
                sx={{ mt: 2 }}
                action={
                  <Button color="inherit" size="small" onClick={handleResume}>
                    {t('channelCard.actions.resumeChannel')}
                  </Button>
                }
              >
                {t('channelCard.autoDisabled.notice')}
              </Alert>
            )}

            {/* Sync depth + manual backfill */}
            <Box sx={{ display: 'flex', gap: 1.5, flexWrap: 'wrap', alignItems: 'center', mt: 2 }}>
              <FormControl size="small" sx={{ minWidth: 180 }}>
                <InputLabel id="channel-sync-depth-label">{t('channelDetail.syncDepth.label')}</InputLabel>
                <Select
                  labelId="channel-sync-depth-label"
                  label={t('channelDetail.syncDepth.label')}
                  value={channel.sync_depth}
                  onChange={handleSyncDepthChange}
                >
                  <MenuItem value={25}>{t('channelDetail.syncDepth.options.25')}</MenuItem>
                  <MenuItem value={50}>{t('channelDetail.syncDepth.options.50')}</MenuItem>
                  <MenuItem value={100}>{t('channelDetail.syncDepth.options.100')}</MenuItem>
                  <MenuItem value={200}>{t('channelDetail.syncDepth.options.200')}</MenuItem>
                  <MenuItem value={0}>{t('channelDetail.syncDepth.options.all')}</MenuItem>
                </Select>
              </FormControl>
              <Button
                variant="outlined"
                startIcon={<SyncIcon />}
                onClick={handleBackfill}
                disabled={channel.sync_status === 'syncing' || Boolean(channel.auto_disabled)}
              >
                {t('channelDetail.syncDepth.backfill')}
              </Button>
            </Box>
          </Box>
        </Box>
      </Card>

      {/* Audio Files Table */}
      {channel.audio_files.length > 0 ? (
        <TrackTable
          items={visibleTracks}
          rowKey={(audio) => audio.id}
          describe={(audio) => ({
            key: audio.youtube_id,
            title: audio.title,
            subtitle: t('channelDetail.stats.views', { count: formatNumber(audio.view_count || 0) }),
            artworkUrl: audio.thumbnail_url,
            duration: formatDuration(audio.duration),
          })}
          onPlay={audio => handleTracks('play', audio)}
          columns={[
            { id: 'duration', header: t('channelDetail.columns.duration'), width: 80, align: 'right', showFrom: 'sm', render: (audio) => formatDuration(audio.duration) },
            { id: 'published', header: t('channelDetail.columns.published'), width: 120, showFrom: 'lg', render: (audio) => (audio.published_date ? new Date(audio.published_date).toLocaleDateString(i18n.language === 'ro' ? 'ro-RO' : 'en-US') : t('channelDetail.notAvailable')) },
            { id: 'plays', header: t('channelDetail.columns.plays'), width: 72, align: 'right', showFrom: 'md', render: (audio) => audio.play_count },
          ]}
          actionsWidth={96}
          renderActions={(audio) => (
            <>
              <Tooltip title={t('channelDetail.actions.download')}>
                <IconButton
                  size="small"
                  aria-label={t('channelDetail.actions.download')}
                  onClick={() => setExportTrackId(audio.youtube_id!)}
                >
                  <DownloadIcon fontSize="small" />
                </IconButton>
              </Tooltip>
              <TrackActionsMenu track={audio} onTrackUpdate={handleTrackUpdate} onTrackDeleted={handleTrackGone} />
            </>
          )}
        />
      ) : (
        <Paper sx={{ p: 4, textAlign: 'center' }}>
          <YouTubeIcon sx={{ fontSize: 64, mb: 2, opacity: 0.3 }} />
          <Typography variant="h6" color="text.secondary" gutterBottom>
            {t('channelDetail.empty.noAudioTitle')}
          </Typography>
          <Typography variant="body2" color="text.secondary">
            {t('channelDetail.empty.noAudioDescription')}
          </Typography>
        </Paper>
      )}

      {channel.next !== null && (
        <Box display="flex" justifyContent="center" py={2}>
          <Button variant="outlined" disabled={busy} onClick={() => handleTracks('more')}>
            {t('search.loadMore')}
          </Button>
        </Box>
      )}
      {exportTrackId && (
        <DownloadDialog youtubeId={exportTrackId} open onClose={() => setExportTrackId(null)} />
      )}

      <Snackbar open={pageFailed} onClose={() => setPageFailed(false)}>
        <Alert severity="error" action={<Button onClick={refresh}>{t('common.refresh')}</Button>}>
          {t('channelDetail.errors.loadFailed')}
        </Alert>
      </Snackbar>

      {/* Success Snackbar */}
      <Snackbar
        open={snackbarOpen}
        autoHideDuration={4000}
        onClose={() => setSnackbarOpen(false)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      >
        <Alert 
          onClose={() => setSnackbarOpen(false)} 
          severity="success" 
          sx={{ width: '100%' }}
        >
          {snackbarMessage}
        </Alert>
      </Snackbar>
    </Box>
  );
}
