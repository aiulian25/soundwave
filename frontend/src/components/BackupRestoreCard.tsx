import { useRef, useState } from 'react';
import {
  Card,
  CardContent,
  Box,
  Typography,
  Button,
  CircularProgress,
  Snackbar,
  Alert,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  List,
  ListItem,
  ListItemText,
} from '@mui/material';
import BackupIcon from '@mui/icons-material/Backup';
import RestoreIcon from '@mui/icons-material/Restore';
import { useTranslation } from 'react-i18next';
import { useSettings } from '../context/SettingsContext';
import { settingsAPI } from '../api/client';
import { exportErrorMessage } from '../utils/exportErrors';

const MAX_V1_EXPORT_BYTES = 5 * 1024 * 1024;
const MAX_BACKUP_FILE_BYTES = 20 * 1024 * 1024;
const BACKUP_FILENAME = 'soundwave_backup.json';

async function readBackup(blob: Blob) {
  try {
    const text = new TextDecoder('utf-8', { fatal: true }).decode(await blob.arrayBuffer());
    return JSON.parse(text);
  } catch {
    return null;
  }
}

// Validate the response envelope, then download the bytes the server measured.
// Reformatting JSON can inflate its size or change numeric values.
async function isBackupExport(blob: Blob) {
  if (!blob.size || blob.size > MAX_BACKUP_FILE_BYTES) return false;
  const data = await readBackup(blob);
  if (data?.app !== 'soundwave' || typeof data.exported_at !== 'string') return false;
  if (data.schema_version === 1) {
    return blob.size <= MAX_V1_EXPORT_BYTES &&
      ['audio', 'playlists', 'smart_playlists', 'channels'].every((key) => Array.isArray(data[key]));
  }
  return data.schema_version === 2 && Array.isArray(data.omissions) &&
    typeof data.checksum === 'string' && /^[0-9a-f]{64}$/.test(data.checksum) &&
    Array.isArray(data.parts) && data.parts.length > 0 &&
    data.parts.every((part: { id: string; records: unknown }) => typeof part?.id === 'string' && Array.isArray(part.records));
}

interface RestoreSummary {
  audio_total?: number;
  audio_new?: number;
  playlists_total?: number;
  playlists_new?: number;
  smart_playlists_total?: number;
  smart_playlists_new?: number;
  channels_total?: number;
  channels_new?: number;
  downloads_to_enqueue?: number;
  legacy_recovery?: boolean;
  warnings?: string[];
  warning_codes?: string[];
}

export default function BackupRestoreCard() {
  const { t } = useTranslation();
  const { loadSettings, restorePending, loading } = useSettings();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [creating, setCreating] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [applying, setApplying] = useState(false);
  const [snackbar, setSnackbar] = useState('');
  const [error, setError] = useState('');
  const [pendingBackup, setPendingBackup] = useState<File | null>(null);
  const [summary, setSummary] = useState<RestoreSummary | null>(null);

  const handleCreateBackup = async () => {
    try {
      setCreating(true);
      setError('');
      setSnackbar('');
      const { data: blob } = await settingsAPI.createBackup();
      if (!(await isBackupExport(blob))) {
        setError(t('settings.backup.createFailed'));
        return;
      }
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = BACKUP_FILENAME;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
      setSnackbar(t('settings.backup.created'));
    } catch (err) {
      setError((await exportErrorMessage(err)) || t('settings.backup.createFailed'));
    } finally {
      setCreating(false);
    }
  };

  const handleFileSelected = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
    if (!file) {
      return;
    }
    setSnackbar('');
    if (file.size > MAX_BACKUP_FILE_BYTES) {
      setError(t('settings.backup.tooLarge'));
      return;
    }
    if (!file.name.toLowerCase().endsWith('.json') || !file.size) {
      setError(t('settings.backup.invalidFile'));
      return;
    }

    try {
      setError('');
      setPreviewing(true);
      if ((await readBackup(file))?.app !== 'soundwave') {
        setError(t('settings.backup.invalidFile'));
        return;
      }
      // Preview and apply the identical file, including older v1 files above 5 MiB.
      const response = await settingsAPI.restorePreview(file);
      if (response.data?.dry_run !== true || !response.data.summary) {
        setError(t('settings.backup.restoreFailed'));
        return;
      }
      setPendingBackup(file);
      setSummary(response.data.summary);
    } catch (err) {
      setError((await exportErrorMessage(err)) || t('settings.backup.restoreFailed'));
    } finally {
      setPreviewing(false);
    }
  };

  const handleConfirmRestore = async () => {
    if (!pendingBackup) {
      return;
    }
    try {
      setError('');
      setApplying(true);
      const response = await settingsAPI.restore(pendingBackup);
      if (response.data?.dry_run !== false || !response.data.summary) {
        setError(t('settings.backup.restoreFailed'));
        return;
      }
      setSnackbar(response.data.summary.downloads_deferred > 0
        ? t('settings.backup.downloadsDeferred')
        : t('settings.backup.restored'));
      setPendingBackup(null);
      setSummary(null);
      // The import committed. A failed GET must never replay the apply request.
      void loadSettings(true);
    } catch (err) {
      setError((await exportErrorMessage(err)) || t('settings.backup.restoreFailed'));
    } finally {
      setApplying(false);
    }
  };

  const closeDialog = () => {
    if (applying) {
      return;
    }
    setError('');
    setPendingBackup(null);
    setSummary(null);
  };

  return (
    <Card sx={{ bgcolor: 'background.paper', mb: 1.5 }}>
      <CardContent>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1 }}>
          <BackupIcon color="primary" />
          <Typography variant="subtitle1" fontWeight={600}>
            {t('settings.backup.title')}
          </Typography>
        </Box>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          {t('settings.backup.description')}
        </Typography>
        {restorePending && !loading && (
          <Alert severity="warning" sx={{ mb: 2 }} action={
            <Button color="inherit" onClick={() => loadSettings(true)}>{t('common.retry')}</Button>
          }>
            {t('settings.backup.refreshFailed')}
          </Alert>
        )}

        <Box sx={{ display: 'flex', gap: 1.5, flexWrap: 'wrap' }}>
          <Button
            variant="contained"
            startIcon={creating ? <CircularProgress size={18} /> : <BackupIcon />}
            onClick={handleCreateBackup}
            disabled={creating || previewing}
          >
            {t('settings.backup.create')}
          </Button>
          <Button
            variant="outlined"
            startIcon={previewing ? <CircularProgress size={18} /> : <RestoreIcon />}
            onClick={() => fileInputRef.current?.click()}
            disabled={creating || previewing}
          >
            {t('settings.backup.restore')}
          </Button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".json,application/json"
            style={{ display: 'none' }}
            onChange={handleFileSelected}
          />
        </Box>

        {error && !summary && (
          <Alert severity="error" sx={{ mt: 2 }} onClose={() => setError('')}>
            {error}
          </Alert>
        )}
      </CardContent>

      <Dialog open={summary !== null} onClose={closeDialog} maxWidth="xs" fullWidth>
        <DialogTitle>{t('settings.backup.summary')}</DialogTitle>
        <DialogContent dividers>
          {summary?.legacy_recovery && <Alert severity="info">{t('settings.backup.legacyRecovery')}</Alert>}
          {summary?.warnings?.map((warning, index) => (
            <Alert key={index} severity="warning" sx={{ mt: 1 }}>
              {summary.warning_codes?.[index]
                ? t(`settings.backup.warnings.${summary.warning_codes[index]}`, { defaultValue: warning })
                : warning}
            </Alert>
          ))}
          {error && <Alert severity="error" sx={{ mt: 1 }}>{error}</Alert>}
          <List dense>
            <ListItem disableGutters>
              <ListItemText primary={t('settings.backup.counts.playlists', { count: summary?.playlists_new ?? 0, total: summary?.playlists_total ?? 0 })} />
            </ListItem>
            <ListItem disableGutters>
              <ListItemText primary={t('settings.backup.counts.smartPlaylists', { count: summary?.smart_playlists_new ?? 0, total: summary?.smart_playlists_total ?? 0 })} />
            </ListItem>
            <ListItem disableGutters>
              <ListItemText primary={t('settings.backup.counts.channels', { count: summary?.channels_new ?? 0, total: summary?.channels_total ?? 0 })} />
            </ListItem>
            <ListItem disableGutters>
              <ListItemText primary={t('settings.backup.counts.tracks', { count: summary?.audio_new ?? 0, total: summary?.audio_total ?? 0 })} />
            </ListItem>
            <ListItem disableGutters>
              <ListItemText primary={t('settings.backup.counts.downloads', { count: summary?.downloads_to_enqueue ?? 0 })} />
            </ListItem>
          </List>
        </DialogContent>
        <DialogActions>
          <Button onClick={closeDialog} disabled={applying}>
            {t('common.cancel')}
          </Button>
          <Button
            variant="contained"
            onClick={handleConfirmRestore}
            disabled={applying}
            startIcon={applying ? <CircularProgress size={18} /> : <RestoreIcon />}
          >
            {t('settings.backup.confirm')}
          </Button>
        </DialogActions>
      </Dialog>

      <Snackbar
        open={!!snackbar}
        autoHideDuration={4000}
        onClose={() => setSnackbar('')}
        message={snackbar}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      />
    </Card>
  );
}
