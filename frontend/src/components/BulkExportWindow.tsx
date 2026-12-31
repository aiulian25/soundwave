import {
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
  LinearProgress,
  List,
  ListItem,
  ListItemIcon,
  ListItemText,
  Paper,
  Typography,
} from '@mui/material';
import WarningIcon from '@mui/icons-material/Warning';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import DownloadIcon from '@mui/icons-material/Download';
import ErrorOutlineIcon from '@mui/icons-material/ErrorOutline';
import ExpandLessIcon from '@mui/icons-material/ExpandLess';
import ReplayIcon from '@mui/icons-material/Replay';
import ScheduleIcon from '@mui/icons-material/Schedule';
import { useTranslation } from 'react-i18next';
import type { BulkExportJob, ExportItem } from '../context/BulkExportContext';
import { MAX_EXPORT_ATTEMPTS } from '../utils/bulkExport';

const FULL_PERCENT = 100;
const FIRST_ATTEMPT = 1;
const LIST_MAX_HEIGHT = 320;
const BAR_WIDTH = 340;
// Clear of the mobile bottom navigation and mini player.
const BAR_BOTTOM_OFFSET = { xs: 150, md: 16 };

interface BulkExportWindowProps {
  job: BulkExportJob;
  open: boolean;
  onShow: () => void;
  onHide: () => void;
  onStop: () => void;
  onRetryFailed: () => void;
  onDismiss: () => void;
}

function StatusIcon({ status }: { status: ExportItem['status'] }) {
  if (status === 'done') return <CheckCircleIcon fontSize="small" color="success" />;
  if (status === 'failed') return <ErrorOutlineIcon fontSize="small" color="error" />;
  if (status === 'running') return <CircularProgress size={18} />;
  return <ScheduleIcon fontSize="small" color="disabled" />;
}

export default function BulkExportWindow({
  job, open, onShow, onHide, onStop, onRetryFailed, onDismiss,
}: BulkExportWindowProps) {
  const { t } = useTranslation();
  const total = job.items.length;
  const doneCount = job.items.filter((item) => item.status === 'done').length;
  const failedItems = job.items.filter((item) => item.status === 'failed');
  const finishedCount = doneCount + failedItems.length;
  const percent = total ? Math.round((finishedCount / total) * FULL_PERCENT) : FULL_PERCENT;
  const shownItems = [
    ...job.previousWarnings,
    ...job.items.filter(item => job.running || item.status === 'failed' || item.warnings?.length),
  ];

  const summary = job.running
    ? t('bulkExport.progress', { done: finishedCount, total })
    : t('bulkExport.finished', { done: doneCount, total });

  const detailOf = (item: ExportItem) => {
    if (item.status === 'failed') return item.reason;
    if (item.warnings?.length) {
      return [item.filename, ...item.warnings.map(code => t(`downloadDialog.warnings.${code}`))].join(' · ');
    }
    if (item.status !== 'running') return undefined;
    if (item.attempt === FIRST_ATTEMPT) return t('bulkExport.status.saving');
    return t('bulkExport.status.retrying', { retry: item.attempt - FIRST_ATTEMPT, retries: MAX_EXPORT_ATTEMPTS - FIRST_ATTEMPT });
  };

  return (
    <>
      <Dialog open={open} onClose={onHide} maxWidth="sm" fullWidth>
        <DialogTitle sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <DownloadIcon />
          <Box component="span" sx={{ flex: 1, minWidth: 0 }}>{job.label}</Box>
        </DialogTitle>
        <DialogContent dividers>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', mb: 1 }}>
            <Typography variant="body2" sx={{ flex: 1 }} data-testid="bulk-export-summary">{summary}</Typography>
            {failedItems.length > 0 && (
              <Chip size="small" color="error" label={t('bulkExport.failedCount', { count: failedItems.length })} />
            )}
          </Box>
          <LinearProgress variant="determinate" value={percent} sx={{ mb: 1 }} />
          {!job.running && failedItems.length > 0 && failedItems.every(item => item.attempt === MAX_EXPORT_ATTEMPTS) && (
            <Typography variant="caption" color="text.secondary">
              {t('bulkExport.failedHelp', { attempts: MAX_EXPORT_ATTEMPTS })}
            </Typography>
          )}
          <List dense sx={{ maxHeight: LIST_MAX_HEIGHT, overflow: 'auto' }}>
            {shownItems.map((item) => (
              <ListItem key={item.track.youtube_id} disableGutters>
                <ListItemIcon sx={{ minWidth: 32 }}>{item.warnings?.length
                  ? <WarningIcon color="warning" fontSize="small" />
                  : <StatusIcon status={item.status} />}</ListItemIcon>
                <ListItemText
                  primary={item.track.title}
                  secondary={detailOf(item)}
                  primaryTypographyProps={{ noWrap: true }}
                />
              </ListItem>
            ))}
          </List>
        </DialogContent>
        <DialogActions>
          {job.running && <Button onClick={onStop}>{t('bulkExport.actions.stop')}</Button>}
          {job.running && <Button onClick={onHide}>{t('bulkExport.actions.hide')}</Button>}
          {!job.running && <Button onClick={onDismiss}>{t('common.close')}</Button>}
          {!job.running && !job.sessionRefused && failedItems.length > 0 && (
            <Button variant="contained" startIcon={<ReplayIcon />} onClick={onRetryFailed}>
              {t('bulkExport.actions.retryFailed', { count: failedItems.length })}
            </Button>
          )}
        </DialogActions>
      </Dialog>

      {!open && (
        <Paper
          elevation={6}
          role="button"
          tabIndex={0}
          aria-label={t('bulkExport.actions.show')}
          data-testid="bulk-export-bar"
          onClick={onShow}
          onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') onShow(); }}
          sx={{
            position: 'fixed',
            left: '50%',
            transform: 'translateX(-50%)',
            bottom: BAR_BOTTOM_OFFSET,
            width: `min(${BAR_WIDTH}px, calc(100vw - 32px))`,
            zIndex: (theme) => theme.zIndex.snackbar,
            px: 1.5,
            py: 1,
            display: 'flex',
            alignItems: 'center',
            gap: 1,
            cursor: 'pointer',
          }}
        >
          <DownloadIcon fontSize="small" color="primary" />
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Typography variant="caption" noWrap component="div">
              {summary}
              {failedItems.length > 0 && ` · ${t('bulkExport.failedCount', { count: failedItems.length })}`}
            </Typography>
            <LinearProgress variant="determinate" value={percent} color={failedItems.length > 0 && !job.running ? 'error' : 'primary'} />
          </Box>
          <IconButton size="small" tabIndex={-1} aria-hidden><ExpandLessIcon fontSize="small" /></IconButton>
        </Paper>
      )}
    </>
  );
}
