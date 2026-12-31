import { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  CircularProgress,
  IconButton,
  InputAdornment,
  List,
  ListItemButton,
  ListItemIcon,
  ListItemText,
  Paper,
  TextField,
  Typography,
} from '@mui/material';
import ArrowBackIcon from '@mui/icons-material/ArrowBack';
import DownloadIcon from '@mui/icons-material/Download';
import FilterListIcon from '@mui/icons-material/FilterList';
import { useTranslation } from 'react-i18next';
import { artistAPI } from '../api/client';
import { useBulkExport } from '../context/BulkExportContext';
import { formatDuration } from '../utils/formatDuration';
import type { ExportableTrack, TrackExportOptions } from '../utils/trackExport';
import BulkExportOptionsDialog from './BulkExportOptionsDialog';

const DISPLAY_BATCH = 50;
const BYTES_PER_MEGABYTE = 1024 * 1024;

interface ArtistTrack extends ExportableTrack {
  duration: number;
  file_size: number;
}

interface ArtistExportPickerProps {
  artistName: string;
  onBack: () => void;
}

/** One artist's tracks, to tick one, several or all of them for export. */
export default function ArtistExportPicker({ artistName, onBack }: ArtistExportPickerProps) {
  const { t } = useTranslation();
  const { busy, startExport } = useBulkExport();
  const [tracks, setTracks] = useState<ArtistTrack[] | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [visible, setVisible] = useState(DISPLAY_BATCH);
  const [filter, setFilter] = useState('');
  const [choosingOptions, setChoosingOptions] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setTracks(null);
    setLoadFailed(false);
    setFilter('');
    setVisible(DISPLAY_BATCH);
    setChoosingOptions(false);

    async function load() {
      const loaded = new Map<string, ArtistTrack>();
      let total: number | undefined;
      for (let page = 1; !signal.aborted; page++) {
        const { data } = await artistAPI.tracks(artistName, page, signal);
        if (signal.aborted) return;
        total ??= data.count;
        for (const track of data.data as ArtistTrack[]) loaded.set(track.youtube_id, track);
        if (total !== data.count || (data.page != null && data.page !== page)) {
          throw new Error('Artist list changed');
        }
        if (data.next == null) {
          if (total != null && loaded.size !== total) throw new Error('Incomplete artist list');
          setTracks([...loaded.values()]);
          setSelectedIds(new Set(loaded.keys()));
          return;
        }
        if (data.next !== page + 1 || !data.data.length || total == null || page >= total) {
          throw new Error('Invalid artist continuation');
        }
      }
    }
    load().catch(() => { if (!signal.aborted) setLoadFailed(true); });
    return () => controller.abort();
  }, [artistName]);

  const shownTracks = useMemo(() => {
    const wanted = filter.trim().toLowerCase();
    return (tracks ?? []).filter((track) => track.title.toLowerCase().includes(wanted));
  }, [tracks, filter]);
  const selectedTracks = (tracks ?? []).filter((track) => selectedIds.has(track.youtube_id));
  const selectedBytes = selectedTracks.reduce((bytes, track) => bytes + track.file_size, 0);
  // Rounded up, so a small selection never reads as "0 MB".
  const selectedMegabytes = Math.ceil(selectedBytes / BYTES_PER_MEGABYTE);
  const allShownSelected = shownTracks.length > 0 && shownTracks.every((track) => selectedIds.has(track.youtube_id));
  const someShownSelected = shownTracks.some((track) => selectedIds.has(track.youtube_id));

  const toggle = (youtubeId: string) =>
    setSelectedIds((selected) => {
      const next = new Set(selected);
      if (!next.delete(youtubeId)) next.add(youtubeId);
      return next;
    });

  const toggleAllShown = () =>
    setSelectedIds((selected) => {
      const next = new Set(selected);
      shownTracks.forEach((track) => (allShownSelected ? next.delete(track.youtube_id) : next.add(track.youtube_id)));
      return next;
    });

  const start = (options: TrackExportOptions) => {
    setChoosingOptions(false);
    startExport(artistName, selectedTracks, options);
  };

  return (
    <Box data-testid="artist-export-picker">
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 2, flexWrap: 'wrap' }}>
        <IconButton onClick={onBack} aria-label={t('common.back')}><ArrowBackIcon /></IconButton>
        <Typography variant="h6" sx={{ flex: 1, minWidth: 0 }} noWrap>{artistName}</Typography>
        <TextField
          size="small"
          value={filter}
          onChange={(event) => { setFilter(event.target.value); setVisible(DISPLAY_BATCH); }}
          placeholder={t('bulkExport.picker.filter')}
          inputProps={{ 'aria-label': t('bulkExport.picker.filter') }}
          InputProps={{ startAdornment: <InputAdornment position="start"><FilterListIcon fontSize="small" /></InputAdornment> }}
        />
      </Box>

      {loadFailed && <Alert severity="error">{t('bulkExport.picker.loadFailed')}</Alert>}
      {!tracks && !loadFailed && (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}><CircularProgress /></Box>
      )}

      {tracks && (
        <>
          <Paper variant="outlined">
            <List dense disablePadding>
              <ListItemButton onClick={toggleAllShown} divider>
                <ListItemIcon sx={{ minWidth: 40 }}>
                  <Checkbox
                    edge="start"
                    tabIndex={-1}
                    disableRipple
                    checked={allShownSelected}
                    indeterminate={someShownSelected && !allShownSelected}
                  />
                </ListItemIcon>
                <ListItemText
                  primary={t('bulkExport.picker.selectAll', { count: shownTracks.length })}
                  primaryTypographyProps={{ fontWeight: 600 }}
                />
              </ListItemButton>
              {shownTracks.slice(0, visible).map((track) => (
                <ListItemButton key={track.youtube_id} onClick={() => toggle(track.youtube_id)}>
                  <ListItemIcon sx={{ minWidth: 40 }}>
                    <Checkbox edge="start" tabIndex={-1} disableRipple checked={selectedIds.has(track.youtube_id)} />
                  </ListItemIcon>
                  <ListItemText primary={track.title} primaryTypographyProps={{ noWrap: true }} />
                  <Typography variant="caption" color="text.secondary" sx={{ whiteSpace: 'nowrap', ml: 1 }}>
                    {formatDuration(track.duration)} · {track.audio_format.toUpperCase()}
                  </Typography>
                </ListItemButton>
              ))}
            </List>
            {visible < shownTracks.length && (
              <Button onClick={() => setVisible(visible + DISPLAY_BATCH)}>{t('search.loadMore')}</Button>
            )}
          </Paper>

          <Paper
            elevation={4}
            sx={{ position: 'sticky', bottom: 8, mt: 2, px: 2, py: 1, display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}
          >
            <Typography variant="body2" sx={{ flex: 1 }} data-testid="artist-export-selection">
              {t('bulkExport.picker.selected', { count: selectedTracks.length, megabytes: selectedMegabytes })}
            </Typography>
            {busy && <Typography variant="caption" color="text.secondary">{t('bulkExport.picker.busy')}</Typography>}
            <Button onClick={() => setSelectedIds(new Set())} disabled={selectedTracks.length === 0}>
              {t('common.clear')}
            </Button>
            <Button
              variant="contained"
              startIcon={<DownloadIcon />}
              disabled={busy || selectedTracks.length === 0}
              onClick={() => setChoosingOptions(true)}
              data-testid="artist-export-next"
            >
              {t('bulkExport.picker.export', { count: selectedTracks.length })}
            </Button>
          </Paper>
        </>
      )}

      <BulkExportOptionsDialog
        open={choosingOptions}
        trackCount={selectedTracks.length}
        onClose={() => setChoosingOptions(false)}
        onStart={start}
      />
    </Box>
  );
}
