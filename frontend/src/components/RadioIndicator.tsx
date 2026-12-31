/**
 * Radio Indicator Component
 * 
 * Shows when radio mode is active with the current seed info
 * and provides controls to stop radio.
 */

import {
  Box,
  Typography,
  IconButton,
  Chip,
  Tooltip,
  LinearProgress,
  Menu,
  MenuItem,
  Slider,
  Divider,
} from '@mui/material';
import RadioIcon from '@mui/icons-material/Radio';
import CloseIcon from '@mui/icons-material/Close';
import TuneIcon from '@mui/icons-material/Tune';
import AutoAwesomeIcon from '@mui/icons-material/AutoAwesome';
import HourglassEmptyIcon from '@mui/icons-material/HourglassEmpty';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useRadio, type RadioMode } from '../context/RadioContext';
import { radioAPI } from '../api/client';

const modeIcons: Record<RadioMode, string> = {
  track: '🎵',
  artist: '🎤',
  favorites: '❤️',
  discovery: '🔍',
  recent: '✨',
  sonic: '🎛️',
  autodj: '🎚️',
};

interface RadioIndicatorProps {
  compact?: boolean;
}

export default function RadioIndicator({ compact = false }: RadioIndicatorProps) {
  const { t } = useTranslation();
  const { isRadioMode, radioSession, stopRadio, currentReason, featuresReady, isLoading } = useRadio();
  const [settingsAnchor, setSettingsAnchor] = useState<null | HTMLElement>(null);
  const { varietyDraft, varietyFailed, changeVariety } = useRadio();
  const modeLabels: Record<RadioMode, string> = {
    track: t('radioIndicator.modes.track'),
    artist: t('radioIndicator.modes.artist'),
    favorites: t('radioIndicator.modes.favorites'),
    discovery: t('radioIndicator.modes.discovery'),
    recent: t('radioIndicator.modes.recent'),
    sonic: t('radioIndicator.modes.sonic'),
    autodj: t('radioIndicator.modes.autodj'),
  };
  
  if (!isRadioMode || !radioSession) return null;
  
  const handleOpenSettings = (event: React.MouseEvent<HTMLElement>) => {
    setSettingsAnchor(event.currentTarget);
  };
  
  const handleCloseSettings = () => {
    setSettingsAnchor(null);
  };
  
  const handleResetLearning = async () => {
    try {
      await radioAPI.updateSettings({ reset_learning: true });
      handleCloseSettings();
    } catch (error) {
      console.error('Failed to reset learning:', error);
    }
  };
  
  if (compact) {
    return (
      <Tooltip title={`${modeLabels[radioSession.mode]}: ${radioSession.seed_title}`}>
        <Chip
          icon={<RadioIcon sx={{ fontSize: 16 }} />}
          label={t('player.radio')}
          size="small"
          color="primary"
          onDelete={stopRadio}
          deleteIcon={<CloseIcon sx={{ fontSize: 14 }} />}
          sx={{
            animation: 'pulse 2s ease-in-out infinite',
            '@keyframes pulse': {
              '0%, 100%': { opacity: 1 },
              '50%': { opacity: 0.7 },
            },
          }}
        />
      </Tooltip>
    );
  }
  
  return (
    <Box
      sx={{
        display: 'flex',
        alignItems: 'center',
        gap: 1.5,
        px: 2,
        py: 1,
        borderRadius: 2,
        bgcolor: 'primary.main',
        color: 'primary.contrastText',
        background: (theme) =>
          `linear-gradient(135deg, ${theme.palette.primary.main} 0%, ${theme.palette.secondary.main} 100%)`,
      }}
    >
      <RadioIcon 
        sx={{ 
          fontSize: 20,
          animation: 'pulse 2s ease-in-out infinite',
          '@keyframes pulse': {
            '0%, 100%': { transform: 'scale(1)' },
            '50%': { transform: 'scale(1.1)' },
          },
        }} 
      />
      
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
          <Typography variant="caption" sx={{ fontWeight: 600, textTransform: 'uppercase', letterSpacing: 1 }}>
            {modeIcons[radioSession.mode]} {modeLabels[radioSession.mode]}
          </Typography>
        </Box>
        
        <Typography variant="body2" noWrap sx={{ opacity: 0.9 }}>
          {radioSession.seed_title}
        </Typography>
        
        {currentReason && (
          <Typography
            variant="caption"
            sx={{ opacity: 0.7, display: 'flex', alignItems: 'flex-start', gap: 0.5 }}
          >
            <AutoAwesomeIcon sx={{ fontSize: 12, flexShrink: 0, mt: '2px' }} />
            {currentReason}
          </Typography>
        )}

        {/* Sonic seed has no acoustic vector yet: say why the picks are metadata-based. */}
        {!featuresReady && (
          <Typography
            variant="caption"
            sx={{ opacity: 0.7, display: 'flex', alignItems: 'flex-start', gap: 0.5 }}
          >
            <HourglassEmptyIcon sx={{ fontSize: 12, flexShrink: 0, mt: '2px' }} />
            {t('radio.sonic.featuresPending')}
          </Typography>
        )}
        
        <Typography variant="caption" sx={{ opacity: 0.7 }}>
          {t('radioIndicator.sessionStats', {
            played: radioSession.tracks_played,
            skipped: radioSession.tracks_skipped,
          })}
        </Typography>
      </Box>
      
      <Tooltip title={t('radioIndicator.actions.settings')}>
        <IconButton size="small" onClick={handleOpenSettings} sx={{ color: 'inherit' }}>
          <TuneIcon fontSize="small" />
        </IconButton>
      </Tooltip>
      
      <Tooltip title={t('radioIndicator.actions.stop')}>
        <IconButton size="small" onClick={stopRadio} sx={{ color: 'inherit' }}>
          <CloseIcon fontSize="small" />
        </IconButton>
      </Tooltip>
      
      {isLoading && (
        <LinearProgress
          sx={{
            position: 'absolute',
            bottom: 0,
            left: 0,
            right: 0,
            height: 2,
            borderBottomLeftRadius: 8,
            borderBottomRightRadius: 8,
          }}
        />
      )}
      
      {/* Settings Menu */}
      <Menu
        anchorEl={settingsAnchor}
        open={Boolean(settingsAnchor)}
        onClose={handleCloseSettings}
        PaperProps={{
          sx: { width: 280, p: 1 }
        }}
      >
        <Box sx={{ px: 2, py: 1 }}>
          <Typography variant="subtitle2" gutterBottom>
            {t('radioIndicator.settings.varietyLevel')}
          </Typography>
          <Typography variant="caption" color="text.secondary" gutterBottom sx={{ display: 'block', mb: 1 }}>
            {t('radioIndicator.settings.varietyHelp')}
          </Typography>
          {varietyFailed && (
            <Typography role="alert" color="error" variant="caption">
              {t('radioIndicator.settings.saveFailed')}
            </Typography>
          )}
          <Slider
            aria-label={t('radioIndicator.settings.varietyLevel')}
            value={varietyDraft ?? radioSession.variety_level}
            disabled={isLoading}
            onChange={(_, value) => { if (typeof value === 'number') changeVariety(value); }}
            min={0}
            max={100}
            valueLabelDisplay="auto"
            marks={[
              { value: 0, label: t('radioIndicator.settings.marks.similar') },
              { value: 50, label: t('radioIndicator.settings.marks.balanced') },
              { value: 100, label: t('radioIndicator.settings.marks.varied') },
            ]}
          />
        </Box>
        
        <Divider sx={{ my: 1 }} />
        
        <MenuItem onClick={handleResetLearning} sx={{ whiteSpace: 'normal' }}>
          {t('radioIndicator.settings.resetLearningData')}
        </MenuItem>
      </Menu>
    </Box>
  );
}
