import { Box, Button, Typography } from '@mui/material';
import DeleteSweepIcon from '@mui/icons-material/DeleteSweep';
import { useTranslation } from 'react-i18next';
import { AUDIO_CACHE_CONFIG } from '../utils/audioCache';

interface Props {
  cacheStats?: { count: number; totalSize: number | null } | null;
  clearingCache: boolean;
  handleClearCache: () => void;
}

export default function StreamCacheStats({ cacheStats, clearingCache, handleClearCache }: Props) {
  const { t } = useTranslation();
  if (cacheStats === undefined) return null;
  if (!cacheStats) return <Typography role="status">{t('settings.playback.cacheStats.unavailable')}</Typography>;
  return (
    <Box sx={{
      mt: 2,
      p: 2,
      bgcolor: 'rgba(255,255,255,0.03)',
      borderRadius: 2,
      border: '1px solid',
      borderColor: 'divider'
    }}>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
        {t('settings.playback.cacheStats.title')}
      </Typography>
      <Box sx={{ display: 'flex', gap: 3, mb: 1.5 }}>
        <Box>
          <Typography variant="h6" fontWeight={600} color="primary.main">
            {cacheStats.count}
          </Typography>
          <Typography variant="caption" color="text.secondary">
            {t('settings.playback.cacheStats.cachedTracks')}
          </Typography>
        </Box>
        <Box>
          <Typography variant="h6" fontWeight={600} color="primary.main">
            {cacheStats.totalSize === null
              ? t('settings.playback.cacheStats.unavailable')
              : `${(cacheStats.totalSize / 1024 / 1024).toFixed(1)} MB`}
          </Typography>
          <Typography variant="caption" color="text.secondary">
            {t('settings.playback.cacheStats.cacheSize')}
          </Typography>
        </Box>
        <Box>
          <Typography variant="h6" fontWeight={600} color="text.secondary">
            {(AUDIO_CACHE_CONFIG.maxCacheSize / 1024 / 1024).toFixed(0)} MB
          </Typography>
          <Typography variant="caption" color="text.secondary">
            {t('settings.playback.cacheStats.maxSize')}
          </Typography>
        </Box>
      </Box>
      <Button
        variant="outlined"
        size="small"
        color="error"
        startIcon={<DeleteSweepIcon />}
        onClick={handleClearCache}
        disabled={clearingCache || cacheStats.count === 0}
        sx={{ mt: 1 }}
      >
        {clearingCache ? t('settings.playback.cacheStats.clearing') : t('settings.playback.cacheStats.clearButton')}
      </Button>
    </Box>
  );
}
