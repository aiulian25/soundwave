import { useState, useEffect, useRef } from 'react';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Button,
  FormControl,
  FormControlLabel,
  FormLabel,
  Radio,
  RadioGroup,
  Checkbox,
  Box,
  Typography,
  CircularProgress,
  Alert,
  Divider,
  Select,
  MenuItem,
  InputLabel,
  Avatar,
  Chip,
  Stack,
} from '@mui/material';
import MusicNoteIcon from '@mui/icons-material/MusicNote';
import DownloadIcon from '@mui/icons-material/Download';
import LyricsIcon from '@mui/icons-material/Lyrics';
import ImageIcon from '@mui/icons-material/Image';
import HighQualityIcon from '@mui/icons-material/HighQuality';
import { useTranslation } from 'react-i18next';
import api from '../api/client';
import { captureAccountRequest } from '../utils/accountRequests';
import { exportErrorMessage } from '../utils/exportErrors';
import { ORIGINAL_FORMAT, exportTrackToDevice, type ExportFormat, type ExportQuality } from '../utils/trackExport';

interface ArtworkSource {
  id: number;
  type: string;
  url: string;
  label: string;
  priority?: number;
}

interface ExportOptions {
  youtube_id: string;
  title: string;
  artist: string;
  album: string;
  current_format: string;
  available_formats: string[];
  has_lyrics: boolean;
  has_synced_lyrics: boolean;
  has_artwork: boolean;
  artwork_sources: ArtworkSource[];
  metadata: {
    title: string;
    artist: string;
    album: string | null;
    year: number | null;
    genre: string | null;
    track_number: number | null;
  };
}

interface DownloadDialogProps {
  open: boolean;
  onClose: () => void;
  youtubeId: string;
  title?: string;
}

export default function DownloadDialog(props: DownloadDialogProps) {
  if (!props.open || !props.youtubeId) return null;
  return <TrackDownloadDialog key={props.youtubeId} {...props} />;
}

function TrackDownloadDialog({ open, onClose, youtubeId }: DownloadDialogProps) {
  const active = useRef(false);
  const { t } = useTranslation();
  const [account] = useState(captureAccountRequest);
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState('');
  const [options, setOptions] = useState<ExportOptions | null>(null);
  
  // Export settings
  const [format, setFormat] = useState<ExportFormat>('mp3');
  const [quality, setQuality] = useState<ExportQuality>('high');
  const [exportWarnings, setExportWarnings] = useState<string[]>([]);
  const [embedLyrics, setEmbedLyrics] = useState(true);
  const [embedArtwork, setEmbedArtwork] = useState(true);
  const [selectedArtwork, setSelectedArtwork] = useState('');

  useEffect(() => {
    if (!account?.isCurrent()) return;
    active.current = true;
    let ignore = false;
    const load = async () => {
      try {
        const { data } = await api.get<ExportOptions>(`/audio/${youtubeId}/export/`, { signal: account.signal });
        if (ignore || !account.isCurrent()) return;
        if (!data || (data.youtube_id && data.youtube_id !== youtubeId)) return;
        const sources = (data.artwork_sources ?? []).filter(art =>
          Number.isSafeInteger(art.id) && art.id > 0 && art.url === `/api/audio/${youtubeId}/artwork/${art.id}/`,
        );
        setOptions({ ...data, artwork_sources: sources });
        setSelectedArtwork(sources.length ? String(sources[0].id) : '');
      } catch (err: any) {
        if (!ignore && account.isCurrent()) {
          setError(err.response?.data?.error || '');
        }
      } finally {
        if (!ignore && account.isCurrent()) setLoading(false);
      }
    };
    void load();
    return () => {
      ignore = true;
      active.current = false;
    };
  }, [account, youtubeId]);

  const isOriginal = format === ORIGINAL_FORMAT;
  const trackTitle = options?.title || t('downloadDialog.fallback.audioFilename');
  const formatLabel = (isOriginal ? options?.current_format || '' : format).toUpperCase();

  const handleExport = async () => {
    if (!options || loading || exporting || !account?.isCurrent()) return;
    try {
      setExporting(true);
      setError('');
      setExportWarnings([]);

      const { warnings } = await exportTrackToDevice(
        { youtube_id: youtubeId, title: trackTitle, audio_format: options?.current_format ?? '' },
        {
          format,
          quality: canKeepOriginal || quality !== 'original' ? quality : 'high',
          embedLyrics,
          embedArtwork,
          artworkId: selectedArtwork ? Number(selectedArtwork) : undefined,
        },
        account,
      );
      if (!active.current || !account.isCurrent()) return;
      // The file is delivered either way; stay open so anything missing from it gets read.
      if (warnings.length > 0) {
        setExportWarnings(warnings);
        return;
      }
      onClose();
    } catch (err: any) {
      if (!active.current || !account.isCurrent()) return;
      console.error('Export failed:', err);
      const message = await exportErrorMessage(err);
      if (account.isCurrent()) setError(message || t('downloadDialog.errors.exportFailed'));
    } finally {
      if (account.isCurrent()) setExporting(false);
    }
  };

  const canKeepOriginal = options?.current_format === format;

  const getQualityLabel = (q: string) => {
    switch (q) {
      case 'high':
        return t('downloadDialog.quality.high');
      case 'medium':
        return t('downloadDialog.quality.medium');
      case 'low':
        return t('downloadDialog.quality.low');
      default:
        return q;
    }
  };

  return (
    <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
        <DownloadIcon />
        {t('downloadDialog.title')}
      </DialogTitle>
      
      <DialogContent dividers>
        {loading ? (
          <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
            <CircularProgress />
          </Box>
        ) : !options ? (
          <Alert severity="error">{error || t('downloadDialog.errors.loadOptionsFailed')}</Alert>
        ) : options ? (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            {/* Track Info */}
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
              <Avatar
                src={options.artwork_sources.find(art => String(art.id) === selectedArtwork)?.url}
                variant="rounded"
                sx={{ width: 64, height: 64 }}
              >
                <MusicNoteIcon />
              </Avatar>
              <Box>
                <Typography variant="subtitle1" fontWeight={600}>
                  {options.title}
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  {options.artist}
                </Typography>
                {options.album && (
                  <Typography variant="caption" color="text.secondary">
                    {options.album}
                  </Typography>
                )}
              </Box>
            </Box>

            <Divider />

            {/* Format Selection */}
            <FormControl component="fieldset">
              <FormLabel component="legend" sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                <MusicNoteIcon fontSize="small" />
                {t('downloadDialog.sections.outputFormat')}
              </FormLabel>
              <RadioGroup
                value={format}
                onChange={(e) => setFormat(e.target.value as ExportFormat)}
              >
                <FormControlLabel
                  value="mp3"
                  control={<Radio />}
                  label={
                    <Box>
                      <Typography variant="body2">MP3</Typography>
                      <Typography variant="caption" color="text.secondary">
                        {t('downloadDialog.format.mp3Description')}
                      </Typography>
                    </Box>
                  }
                />
                <FormControlLabel
                  value="flac"
                  control={<Radio />}
                  label={
                    <Box>
                      <Typography variant="body2">FLAC</Typography>
                      <Typography variant="caption" color="text.secondary">
                        {t('downloadDialog.format.flacDescription')}
                      </Typography>
                    </Box>
                  }
                />
                <FormControlLabel
                  value={ORIGINAL_FORMAT}
                  control={<Radio />}
                  label={
                    <Box>
                      <Typography variant="body2">
                        {t('downloadDialog.format.original', { format: (options.current_format || '').toUpperCase() })}
                      </Typography>
                      <Typography variant="caption" color="text.secondary">
                        {t('downloadDialog.format.originalDescription')}
                      </Typography>
                    </Box>
                  }
                />
              </RadioGroup>
            </FormControl>

            {/* Quality (MP3 only) */}
            {format === 'mp3' && (
              <FormControl fullWidth size="small">
                <InputLabel>
                  <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                    <HighQualityIcon fontSize="small" />
                    {t('downloadDialog.sections.quality')}
                  </Box>
                </InputLabel>
                <Select
                  value={quality}
                  onChange={(e) => setQuality(e.target.value as ExportQuality)}
                  label={t('downloadDialog.sections.quality')}
                >
                  <MenuItem value="high">{getQualityLabel('high')}</MenuItem>
                  <MenuItem value="medium">{getQualityLabel('medium')}</MenuItem>
                  <MenuItem value="low">{getQualityLabel('low')}</MenuItem>
                  {canKeepOriginal && <MenuItem value="original">{t('downloadDialog.quality.original')}</MenuItem>}
                </Select>
              </FormControl>
            )}
            {!isOriginal && (
              <Typography variant="caption" color="text.secondary">
                {t(format === 'mp3' ? 'downloadDialog.qualityHelp.mp3' : 'downloadDialog.qualityHelp.flac')}
              </Typography>
            )}

            {!isOriginal && <Divider />}

            {/* Embed Options */}
            {!isOriginal && <Box>
              <Typography variant="subtitle2" gutterBottom sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                <LyricsIcon fontSize="small" />
                {t('downloadDialog.sections.lyrics')}
              </Typography>
              <FormControlLabel
                control={
                  <Checkbox
                    checked={embedLyrics}
                    onChange={(e) => setEmbedLyrics(e.target.checked)}
                    disabled={!options.has_lyrics}
                  />
                }
                label={
                  <Box>
                    <Typography variant="body2">
                      {t('downloadDialog.lyrics.embed')}
                    </Typography>
                    <Stack direction="row" spacing={1} sx={{ mt: 0.5 }}>
                      {options.has_synced_lyrics ? (
                        <Chip 
                          label={t('downloadDialog.lyrics.syncedEmbedded', { tag: format === 'mp3' ? 'SYLT' : 'LRC' })} 
                          size="small" 
                          color="success" 
                        />
                      ) : options.has_lyrics ? (
                        <Chip 
                          label={t('downloadDialog.lyrics.plainEmbedded')} 
                          size="small" 
                          color="info" 
                        />
                      ) : (
                        <Chip 
                          label={t('downloadDialog.lyrics.none')} 
                          size="small" 
                          color="default" 
                          variant="outlined"
                        />
                      )}
                    </Stack>
                  </Box>
                }
              />
            </Box>}

            {!isOriginal && <Box>
              <Typography variant="subtitle2" gutterBottom sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                <ImageIcon fontSize="small" />
                {t('downloadDialog.sections.artwork')}
              </Typography>
              <FormControlLabel
                control={
                  <Checkbox
                    checked={embedArtwork}
                    onChange={(e) => setEmbedArtwork(e.target.checked)}
                    disabled={!options.has_artwork}
                  />
                }
                label={t('downloadDialog.artwork.embed')}
              />
              
              {embedArtwork && options.artwork_sources && options.artwork_sources.length > 0 && (
                <FormControl fullWidth size="small" sx={{ mt: 1 }}>
                  <InputLabel>{t('downloadDialog.artwork.source')}</InputLabel>
                  <Select
                    value={selectedArtwork}
                    onChange={(e) => setSelectedArtwork(e.target.value)}
                    label={t('downloadDialog.artwork.source')}
                  >
                    {options.artwork_sources.map(art => (
                      <MenuItem key={art.id} value={String(art.id)}>
                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                          <Avatar
                            src={art.url}
                            variant="rounded"
                            sx={{ width: 32, height: 32 }}
                          />
                          {art.label}
                        </Box>
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>
              )}
            </Box>}

            {error && (
              <Alert severity="error" sx={{ mt: 1 }}>
                {error}
              </Alert>
            )}

            {exportWarnings.map((warning) => (
              <Alert key={warning} severity="warning" sx={{ mt: 1 }}>
                {t(`downloadDialog.warnings.${warning}`)}
              </Alert>
            ))}
          </Box>
        ) : null}
      </DialogContent>
      
      <DialogActions>
        <Button onClick={onClose} disabled={exporting}>
          {t('common.cancel')}
        </Button>
        <Button
          variant="contained"
          onClick={handleExport}
          disabled={loading || exporting || !options}
          startIcon={exporting ? <CircularProgress size={20} /> : <DownloadIcon />}
        >
          {exporting ? t('downloadDialog.actions.exporting') : t('downloadDialog.actions.exportAs', { format: formatLabel })}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
