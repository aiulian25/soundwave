import { captureAccountRequest } from '../utils/accountRequests';
import { useState, useEffect, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useConfirm } from '../components/ConfirmDialog';
import { formatDuration } from '../utils/formatDuration';
import {
  Box,
  Typography,
  Button,
  IconButton,
  LinearProgress,
  Alert,
  Snackbar,
  Tooltip,
} from '@mui/material';
import {
  FolderOpen as FolderIcon,
  Delete as DeleteIcon,
  Refresh as RefreshIcon,
  Add as AddIcon,
} from '@mui/icons-material';
import { countUnclaimedFiles, LocalAudioDB, type LocalAudioFile } from '../utils/localAudioDB';
import { extractMetadata, getAudioDuration } from '../utils/id3Reader';
import { localFileUrl, releaseAllLocalFileUrls, releaseLocalFileUrl } from '../utils/localFileUrls';
import type { Audio } from '../types';
import TrackTable from '../components/TrackTable';

interface LocalFilesPageProps {
  setCurrentAudio: (audio: Audio, queue?: Audio[]) => void;
  accountId: number;
}

export default function LocalFilesPage({ setCurrentAudio, accountId }: LocalFilesPageProps) {
  const { t } = useTranslation();
  const { askToConfirm, confirmDialog } = useConfirm();
  const [audioFiles, setAudioFiles] = useState<LocalAudioFile[]>([]);
  const [loading, setLoading] = useState(false);
  const [alert, setAlert] = useState<{ message: string; severity: 'success' | 'error' | 'info' } | null>(null);

  const [unclaimedCount, setUnclaimedCount] = useState(0);
  const localAudioDB = useMemo(() => new LocalAudioDB(accountId), [accountId]);

  const loadFiles = async () => {
    try {
      const files = await localAudioDB.getAll();
      setAudioFiles(files);
      return true;
    } catch (error) {
      console.error('Error loading files:', error);
      setAlert({ severity: 'error', message: t('localFilesNew.alerts.readFailed') });
      return false;
    }
  };

  useEffect(() => {
    loadFiles();
    countUnclaimedFiles().then(setUnclaimedCount).catch((error) => {
      console.error('Error checking for unclaimed files:', error);
    });
  }, [localAudioDB]);

  const handleClaimUnclaimed = async () => {
    try {
      await localAudioDB.claimUnclaimedFiles();
      setUnclaimedCount(0);
      await loadFiles();
    } catch (error) {
      console.error('Error claiming files:', error);
      setAlert({ message: t('localFilesNew.unclaimed.failed'), severity: 'error' });
    }
  };

  const processFiles = async (files: File[]) => {
    const processedFiles: LocalAudioFile[] = [];

    for (const file of files) {
      try {
        const metadata = await extractMetadata(file);
        const duration = await getAudioDuration(file);

        const localFile: LocalAudioFile = {
          id: `${Date.now()}-${Math.random()}`,
          title: metadata.title || file.name,
          artist: metadata.artist ?? '',
          album: metadata.album || '',
          year: metadata.year || null,
          genre: metadata.genre || '',
          duration,
          file,
          fileName: file.name,
          fileSize: file.size,
          mimeType: file.type,
          coverArt: metadata.coverArt,
          addedDate: new Date(),
          playCount: 0,
        };

        processedFiles.push(localFile);
      } catch (error) {
        console.error(`Error processing ${file.name}:`, error);
      }
    }

    return processedFiles;
  };

  const importFiles = async (files: File[], skipped = 0, failed = 0) => {
    setLoading(true);
    setAlert({ message: t('localFilesNew.alerts.processingFiles', { count: files.length }), severity: 'info' });
    let added = 0;
    try {
      const processed = await processFiles(files);
      if (processed.length) {
        await localAudioDB.addFiles(processed);
        added = processed.length;
      }
    } catch (error) {
      console.error('Error saving local files:', error);
    } finally {
      failed += files.length - added;
      const summary = t('localFilesNew.alerts.importSummary', { added, skipped, failed });
      const refreshFailed = added > 0 && !await loadFiles();
      setAlert({
        message: refreshFailed ? summary + ' ' + t('localFilesNew.alerts.refreshFailed') : summary,
        severity: failed || refreshFailed ? 'error' : added ? 'success' : 'info',
      });
      setLoading(false);
    }
  };

  const handleSelectFiles = async () => {
    try {
      const input = document.createElement('input');
      input.type = 'file';
      input.multiple = true;
      input.accept = 'audio/*';

      input.onchange = async (e: Event) => {
        const target = e.target as HTMLInputElement;
        const files = Array.from(target.files || []);
        
        if (files.length === 0) return;

        await importFiles(files);
      };

      input.click();
    } catch (error) {
      console.error('Error selecting files:', error);
      setAlert({ message: t('localFilesNew.alerts.failedSelectFiles'), severity: 'error' });
      setLoading(false);
    }
  };

  const handleSelectFolder = async () => {
    try {
      // Check if File System Access API is supported
      if (!('showDirectoryPicker' in window)) {
        setAlert({ 
          message: t('localFilesNew.alerts.folderNotSupported'), 
          severity: 'error' 
        });
        return;
      }
      
      // Check if we're on HTTPS or localhost
      const isSecureContext = window.isSecureContext;
      if (!isSecureContext) {
        setAlert({ 
          message: t('localFilesNew.alerts.folderRequiresHttps'), 
          severity: 'info' 
        });
        return;
      }

      const dirHandle = await (window as any).showDirectoryPicker({
        mode: 'read',
      });

      setLoading(true);
      setAlert({ message: t('localFilesNew.alerts.scanningFolder'), severity: 'info' });

      const audioFiles: File[] = [];
      let skipped = 0;
      let failed = 0;
      const audioExtensions = ['.mp3', '.m4a', '.flac', '.wav', '.ogg', '.opus', '.aac', '.wma'];

      // Recursive function to scan directory
      async function scanDirectory(dirHandle: any, path = '') {
        for await (const entry of dirHandle.values()) {
          if (entry.kind === 'file') {
            if (!audioExtensions.some(ext => entry.name.toLowerCase().endsWith(ext))) {
              skipped++;
              continue;
            }
            try {
              audioFiles.push(await entry.getFile());
            } catch {
              failed++;
            }
          } else if (entry.kind === 'directory') {
            // Recursively scan subdirectory
            await scanDirectory(entry, `${path}/${entry.name}`);
          }
        }
      }

      await scanDirectory(dirHandle);

      if (!audioFiles.length && !skipped && !failed) {
        setLoading(false);
        setAlert({ message: t('localFilesNew.alerts.noAudioFiles'), severity: 'info' });
        return;
      }

      await importFiles(audioFiles, skipped, failed);
    } catch (error: any) {
      console.error('Error selecting folder:', error);
      if (error.name === 'AbortError') {
        setAlert({ message: t('localFilesNew.alerts.folderCancelled'), severity: 'info' });
      } else {
        setAlert({ message: t('localFilesNew.alerts.failedReadFolder'), severity: 'error' });
      }
      setLoading(false);
    }
  };

  const handlePlay = async (localFile: LocalAudioFile) => {
    try {
      const account = captureAccountRequest();
      if (!account || account.owner !== String(accountId)) return;
      await localAudioDB.updatePlayCount(localFile.id);
      if (!account.isCurrent()) return;

      const audioURL = localFileUrl(localFile);

      // Convert to Audio format expected by player
      const audio: Audio = {
        id: parseInt(localFile.id.split('-')[0]) || Date.now(),
        youtube_id: undefined,  // Local files don't have YouTube ID
        title: localFile.title,
        channel_name: localFile.artist || t('player.unknownArtist'),
        channel_id: '',
        description: `${localFile.album}${localFile.year ? ` (${localFile.year})` : ''}`,
        thumbnail_url: localFile.coverArt,
        duration: localFile.duration,
        file_size: localFile.fileSize,
        file_path: audioURL,
        media_url: audioURL,  // THIS is what Player uses for local files
        local_file_id: localFile.id,
        play_count: localFile.playCount,
        published_date: localFile.addedDate.toISOString(),
        downloaded_date: localFile.addedDate.toISOString(),
        view_count: 0,
        like_count: 0,
        audio_format: localFile.mimeType.split('/')[1] || 'mp3',
        artist: localFile.artist || t('player.unknownArtist'),
        album: localFile.album,
        cover_art_url: localFile.coverArt,
      };

      // Convert all audio files to queue format
      const queue: Audio[] = audioFiles.map(file => {
        const fileURL = localFileUrl(file);
        return {
          id: parseInt(file.id.split('-')[0]) || Date.now(),
          youtube_id: undefined,
          title: file.title,
          channel_name: file.artist || t('player.unknownArtist'),
          channel_id: '',
          description: `${file.album}${file.year ? ` (${file.year})` : ''}`,
          thumbnail_url: file.coverArt,
          duration: file.duration,
          file_size: file.fileSize,
          file_path: fileURL,
          media_url: fileURL,
          local_file_id: file.id,
          play_count: file.playCount,
          published_date: file.addedDate.toISOString(),
          downloaded_date: file.addedDate.toISOString(),
          view_count: 0,
          like_count: 0,
          audio_format: file.mimeType.split('/')[1] || 'mp3',
          artist: file.artist || t('player.unknownArtist'),
          album: file.album,
          cover_art_url: file.coverArt,
        };
      });

      setCurrentAudio(audio, queue);
    } catch (error) {
      console.error('Error playing file:', error);
      setAlert({ message: t('localFilesNew.alerts.failedPlayFile'), severity: 'error' });
    }
  };

  const handleDelete = async (id: string) => {
    const removal = { message: t('localFilesNew.confirmations.removeFile'), confirmLabel: t('common.remove') };
    if (!(await askToConfirm(removal))) return;
    
    try {
      await localAudioDB.delete(id);
      releaseLocalFileUrl(id);
      if (!await loadFiles()) return;
      setAlert({ message: t('localFilesNew.alerts.fileRemoved'), severity: 'success' });
    } catch (error) {
      console.error('Error deleting file:', error);
      setAlert({ message: t('localFilesNew.alerts.failedRemoveFile'), severity: 'error' });
    }
  };

  const handleClearAll = async () => {
    const removal = { message: t('localFilesNew.confirmations.removeAllFiles'), confirmLabel: t('common.remove') };
    if (!(await askToConfirm(removal))) return;

    try {
      await localAudioDB.clear();
      releaseAllLocalFileUrls();
      if (!await loadFiles()) return;
      setAlert({ message: t('localFilesNew.alerts.allFilesRemoved'), severity: 'success' });
    } catch (error) {
      console.error('Error clearing library:', error);
      setAlert({ message: t('localFilesNew.alerts.failedClearLibrary'), severity: 'error' });
    }
  };


  return (
    <Box>
      {/* Header */}
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 3, px: 0.5, flexWrap: 'wrap', gap: 2 }}>
        <Typography variant="h6" sx={{ fontWeight: 700, letterSpacing: '-0.02em' }}>
          {t('localFilesNew.title')}
        </Typography>
        <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
          <Button
            variant="outlined"
            size="small"
            startIcon={<RefreshIcon />}
            onClick={loadFiles}
            sx={{ 
              borderRadius: 1, 
              textTransform: 'none',
              minWidth: 'auto',
              px: 1.5,
              py: 0.5,
              fontSize: '0.813rem'
            }}
          >
            {t('localFilesNew.buttons.refresh')}
          </Button>
          {audioFiles.length > 0 && (
            <Button
              variant="outlined"
              size="small"
              color="error"
              onClick={handleClearAll}
              sx={{ 
                borderRadius: 1, 
                textTransform: 'none',
                minWidth: 'auto',
                px: 1.5,
                py: 0.5,
                fontSize: '0.813rem'
              }}
            >
              {t('localFilesNew.buttons.clearAll')}
            </Button>
          )}
          <Button
            variant="contained"
            size="small"
            startIcon={<AddIcon />}
            onClick={handleSelectFiles}
            disabled={loading}
            sx={{ 
              borderRadius: 1, 
              textTransform: 'none', 
              fontWeight: 600,
              minWidth: 'auto',
              px: 2,
              py: 0.5,
              fontSize: '0.813rem'
            }}
          >
            {t('localFilesNew.buttons.selectFiles')}
          </Button>
          <Tooltip 
            title={!window.isSecureContext 
              ? t('localFilesNew.tooltips.selectFolderHttps')
              : t('localFilesNew.tooltips.selectFolderHint')
            }
            arrow
          >
            <span>
              <Button
                variant="contained"
                size="small"
                startIcon={<FolderIcon />}
                onClick={handleSelectFolder}
                disabled={loading || !window.isSecureContext}
                color="secondary"
                sx={{ 
                  borderRadius: 1, 
                  textTransform: 'none', 
                  fontWeight: 600,
                  minWidth: 'auto',
                  px: 2,
                  py: 0.5,
                  fontSize: '0.813rem'
                }}
              >
                {t('localFilesNew.buttons.selectFolder')} {!window.isSecureContext && '🔒'}
              </Button>
            </span>
          </Tooltip>
        </Box>
      </Box>

      {unclaimedCount > 0 && (
        <Alert
          severity="warning"
          sx={{ mb: 3, borderRadius: 3 }}
          data-testid="local-files-unclaimed"
          action={
            <Button color="inherit" size="small" onClick={handleClaimUnclaimed} data-testid="local-files-claim">
              {t('localFilesNew.unclaimed.claim')}
            </Button>
          }
        >
          {t('localFilesNew.unclaimed.description', { count: unclaimedCount })}
        </Alert>
      )}

      {/* Info Alert */}
      {audioFiles.length === 0 && !loading && (
        <Alert severity="info" sx={{ mb: 3, borderRadius: 3 }}>
          <Typography variant="body2" sx={{ fontWeight: 600, mb: 0.5 }}>
            {t('localFilesNew.alerts.noFilesTitle')}
          </Typography>
          <Typography variant="caption">
            {t('localFilesNew.alerts.noFilesDescription')}
          </Typography>
        </Alert>
      )}

      {/* Loading */}
      {loading && (
        <Box sx={{ mb: 3 }}>
          <LinearProgress />
        </Box>
      )}

      {/* Files Table */}
      {audioFiles.length > 0 && (
        <TrackTable
          items={audioFiles}
          rowKey={(file) => file.id}
          describe={(file) => ({
            key: file.id,
            title: file.title,
            subtitle: file.artist || t('player.unknownArtist'),
            artworkUrl: file.coverArt,
            duration: formatDuration(file.duration),
          })}
          onPlay={(file) => handlePlay(file)}
          columns={[
            { id: 'album', header: t('localFilesNew.table.columnAlbum'), width: 160, showFrom: 'md', render: (file) => file.album || '-' },
            { id: 'duration', header: t('library.columns.duration'), width: 80, align: 'right', showFrom: 'sm', render: (file) => formatDuration(file.duration) },
          ]}
          actionsWidth={56}
          renderActions={(file) => (
            <IconButton
              aria-label={t('common.delete')}
              size="small"
              onClick={() => handleDelete(file.id)}
              sx={{ color: 'error.main' }}
            >
              <DeleteIcon fontSize="small" />
            </IconButton>
          )}
        />
      )}

      {/* Snackbar for alerts */}
      <Snackbar
        open={!!alert}
        autoHideDuration={4000}
        onClose={() => setAlert(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
      >
        <Alert onClose={() => setAlert(null)} severity={alert?.severity} sx={{ borderRadius: 2 }}>
          {alert?.message}
        </Alert>
      </Snackbar>
      {confirmDialog}
    </Box>
  );
}
