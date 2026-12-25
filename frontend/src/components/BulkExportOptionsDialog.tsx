import { useState } from 'react';
import {
  Box,
  Button,
  Checkbox,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  FormControlLabel,
  InputLabel,
  MenuItem,
  Radio,
  RadioGroup,
  Select,
  Typography,
} from '@mui/material';
import DownloadIcon from '@mui/icons-material/Download';
import { useTranslation } from 'react-i18next';
import { ORIGINAL_FORMAT, type ExportFormat, type ExportQuality, type TrackExportOptions } from '../utils/trackExport';

const MP3_QUALITIES: ExportQuality[] = ['high', 'medium', 'low'];

interface BulkExportOptionsDialogProps {
  open: boolean;
  trackCount: number;
  onClose: () => void;
  onStart: (options: TrackExportOptions) => void;
}

/** One set of export choices applied to every selected track. */
export default function BulkExportOptionsDialog({ open, trackCount, onClose, onStart }: BulkExportOptionsDialogProps) {
  const { t } = useTranslation();
  const [format, setFormat] = useState<ExportFormat>('mp3');
  const [quality, setQuality] = useState<ExportQuality>('high');
  const [embedLyrics, setEmbedLyrics] = useState(true);
  const [embedArtwork, setEmbedArtwork] = useState(true);
  const isOriginal = format === ORIGINAL_FORMAT;

  const formatChoice = (value: ExportFormat, title: string, description: string) => (
    <FormControlLabel
      value={value}
      control={<Radio />}
      label={
        <Box>
          <Typography variant="body2">{title}</Typography>
          <Typography variant="caption" color="text.secondary">{description}</Typography>
        </Box>
      }
    />
  );

  return (
    <Dialog open={open} onClose={onClose} maxWidth="xs" fullWidth>
      <DialogTitle>{t('bulkExport.options.title', { count: trackCount })}</DialogTitle>
      <DialogContent dividers sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
        <RadioGroup value={format} onChange={(event) => setFormat(event.target.value as ExportFormat)}>
          {formatChoice('mp3', 'MP3', t('downloadDialog.format.mp3Description'))}
          {formatChoice('flac', 'FLAC', t('downloadDialog.format.flacDescription'))}
          {formatChoice(ORIGINAL_FORMAT, t('bulkExport.options.original'), t('downloadDialog.format.originalDescription'))}
        </RadioGroup>

        {format === 'mp3' && (
          <FormControl fullWidth size="small">
            <InputLabel>{t('downloadDialog.sections.quality')}</InputLabel>
            <Select
              value={quality}
              label={t('downloadDialog.sections.quality')}
              onChange={(event) => setQuality(event.target.value as ExportQuality)}
            >
              {MP3_QUALITIES.map((choice) => (
                <MenuItem key={choice} value={choice}>{t(`downloadDialog.quality.${choice}`)}</MenuItem>
              ))}
            </Select>
          </FormControl>
        )}

        {!isOriginal && (
          <Box sx={{ display: 'flex', flexDirection: 'column' }}>
            <FormControlLabel
              control={<Checkbox checked={embedLyrics} onChange={(event) => setEmbedLyrics(event.target.checked)} />}
              label={t('bulkExport.options.embedLyrics')}
            />
            <FormControlLabel
              control={<Checkbox checked={embedArtwork} onChange={(event) => setEmbedArtwork(event.target.checked)} />}
              label={t('downloadDialog.artwork.embed')}
            />
            <Typography variant="caption" color="text.secondary">{t('bulkExport.options.metadataNote')}</Typography>
          </Box>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button
          variant="contained"
          startIcon={<DownloadIcon />}
          data-testid="bulk-export-start"
          onClick={() => onStart({ format, quality, embedLyrics, embedArtwork })}
        >
          {t('bulkExport.options.start')}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
