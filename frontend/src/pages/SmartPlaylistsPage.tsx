import SmartDraftControls, { smartDefinition, type DraftOptions } from '../components/SmartDraftControls';
import { useState, useEffect, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Box,
  Typography,
  Button,
  Card,
  CardContent,
  CardActionArea,
  Grid,
  CircularProgress,
  Chip,
  IconButton,
  Tooltip,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  TextField,
  Select,
  MenuItem,
  FormControl,
  InputLabel,
  Alert,
  Snackbar,
  Divider,
  Paper,
  Fade,
  RadioGroup,
  Radio,
  FormControlLabel,
} from '@mui/material';
import {
  Add as AddIcon,
  AutoAwesome as AutoAwesomeIcon,
  LocalFireDepartment as FireIcon,
  NewReleases as NewIcon,
  History as HistoryIcon,
  Explore as ExploreIcon,
  Bolt as BoltIcon,
  Album as AlbumIcon,
  Delete as DeleteIcon,
  PlayArrow as PlayIcon,
  Shuffle as ShuffleIcon,
  Tune as TuneIcon,
  Remove as RemoveIcon,
} from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { useConfirm } from '../components/ConfirmDialog';
import { smartPlaylistAPI } from '../api/client';
import { fetchSmartPlaylistTracks } from '../utils/fetchAll';
import { firstRuleError, ruleErrorsFromResponse } from '../utils/smartRuleErrors';
import {
  applicableOperators,
  choiceLabel,
  operatorTakesSecondValue,
  operatorTakesValue,
  ruleWithField,
  type RuleDraft,
} from '../utils/smartRules';
import type { SmartPlaylist, SmartPlaylistChoices, Audio } from '../types';
import ScrollToTop from '../components/ScrollToTop';

// Rule preset templates for quick creation
const RULE_PRESETS = [
  { key: 'mostPlayedTop50', rules: [{ field: 'play_count', operator: 'greater_than', value: '0' }], order_by: '-play_count', limit: 50 },
  { key: 'recentlyAdded30Days', rules: [{ field: 'downloaded_date', operator: 'in_last_days', value: '30' }], order_by: '-downloaded_date', limit: null },
  { key: 'favorites', rules: [{ field: 'is_favorite', operator: 'is_true', value: '' }], order_by: '-downloaded_date', limit: null },
  { key: 'topRated', rules: [{ field: 'rating', operator: 'greater_equal', value: '4' }], order_by: '-rating', limit: null },
  { key: 'byGenre', rules: [{ field: 'genre', operator: 'contains', value: '' }], order_by: 'title', limit: null },
  { key: 'byArtist', rules: [{ field: 'artist', operator: 'contains', value: '' }], order_by: 'title', limit: null },
  { key: 'shortTracks', rules: [{ field: 'duration', operator: 'less_than', value: '180' }], order_by: 'duration', limit: null },
  { key: 'customRules', rules: [], order_by: '-downloaded_date', limit: null },
];

const presetOptions = (index: number): DraftOptions => ({
  match_mode: 'all',
  order_by: RULE_PRESETS[index].order_by,
  limit: RULE_PRESETS[index].limit?.toString() ?? '',
});

// Icon mapping for smart playlists
const ICON_MAP: Record<string, React.ReactNode> = {
  local_fire_department: <FireIcon />,
  new_releases: <NewIcon />,
  history: <HistoryIcon />,
  explore: <ExploreIcon />,
  bolt: <BoltIcon />,
  album: <AlbumIcon />,
  auto_awesome: <AutoAwesomeIcon />,
  tune: <TuneIcon />,
};

interface SmartPlaylistsPageProps {
  setCurrentAudio: (audio: Audio, queue?: Audio[]) => void;
}

export default function SmartPlaylistsPage({ setCurrentAudio }: SmartPlaylistsPageProps) {
  const { t } = useTranslation();
  const { askToConfirm, confirmDialog } = useConfirm();
  const navigate = useNavigate();
  const [playlists, setPlaylists] = useState<SmartPlaylist[]>([]);
  const [loading, setLoading] = useState(true);
  const [createDialogOpen, setCreateDialogOpen] = useState(false);
  const [newPlaylistName, setNewPlaylistName] = useState('');
  const [newPlaylistDescription, setNewPlaylistDescription] = useState('');
  const [options, setOptions] = useState(() => presetOptions(0));
  const [selectedPreset, setSelectedPreset] = useState(0);
  const [customRuleValue, setCustomRuleValue] = useState('');
  const [choices, setChoices] = useState<SmartPlaylistChoices | null>(null);
  const [customRules, setCustomRules] = useState<RuleDraft[]>([]);
  const [snackbar, setSnackbar] = useState<{ open: boolean; message: string; severity: 'success' | 'error' | 'info' }>({
    open: false,
    message: '',
    severity: 'info',
  });

  const loadPlaylists = useCallback(async () => {
    try {
      setLoading(true);
      const response = await smartPlaylistAPI.list();
      setPlaylists(response.data.data || []);
    } catch (err) {
      console.error('Failed to load smart playlists:', err);
      setSnackbar({ open: true, message: t('smartPlaylists.errors.loadFailed'), severity: 'error' });
    } finally {
      setLoading(false);
    }
  }, []);

  const loadChoices = useCallback(async () => {
    try {
      const response = await smartPlaylistAPI.getChoices();
      setChoices(response.data);
    } catch (err) {
      console.error('Failed to load choices:', err);
    }
  }, []);

  useEffect(() => {
    loadPlaylists();
    loadChoices();
  }, [loadPlaylists, loadChoices]);

  const resetCreateDialog = () => {
    setNewPlaylistName('');
    setNewPlaylistDescription('');
    setSelectedPreset(0);
    setOptions(presetOptions(0));
    setCustomRuleValue('');
    setCustomRules([{ field: 'genre', operator: 'contains', value: '' }]);
  };

  const handleOpenCreateDialog = () => {
    resetCreateDialog();
    setCreateDialogOpen(true);
  };

  const preset = RULE_PRESETS[selectedPreset];
  const rules = preset.key === 'customRules' ? customRules : preset.rules.map(rule =>
    ['byGenre', 'byArtist'].includes(preset.key) ? { ...rule, value: customRuleValue.trim() } : rule
  );
  const definition = smartDefinition(rules, options);

  const handleCreatePlaylist = async () => {
    if (!newPlaylistName.trim()) {
      setSnackbar({ open: true, message: t('smartPlaylists.errors.enterName'), severity: 'error' });
      return;
    }

    if (!definition) return;

    // Warn if no rules (will match all tracks)
    if (rules.length === 0) {
      setSnackbar({ 
        open: true, 
        message: t('smartPlaylists.messages.noRulesWarning'), 
        severity: 'info' 
      });
    }

    try {
      const response = await smartPlaylistAPI.create({
        name: newPlaylistName,
        description: newPlaylistDescription,
        ...definition,
      });
      resetCreateDialog();
      setCreateDialogOpen(false);
      setSnackbar({ open: true, message: t('smartPlaylists.messages.created'), severity: 'success' });
      loadPlaylists();
      
      // Navigate to the new playlist to let user refine rules
      if (response.data?.id) {
        navigate(`/smart-playlist/${response.data.id}`);
      }
    } catch (err: any) {
      console.error('Failed to create smart playlist:', err);
      setSnackbar({
        open: true,
        message:
          err.response?.data?.name?.[0] ||
          firstRuleError(ruleErrorsFromResponse(err.response?.data, t)) ||
          t('smartPlaylists.errors.createFailed'),
        severity: 'error',
      });
    }
  };

  const handleDeletePlaylist = async (playlist: SmartPlaylist, event: React.MouseEvent) => {
    event.stopPropagation();
    
    if (playlist.is_system) {
      setSnackbar({ open: true, message: t('smartPlaylists.errors.cannotDeleteSystem'), severity: 'error' });
      return;
    }

    const deletion = { message: t('smartPlaylists.confirm.delete', { name: playlist.name }), confirmLabel: t('common.delete') };
    if (!(await askToConfirm(deletion))) return;

    try {
      await smartPlaylistAPI.delete(playlist.id);
      setSnackbar({ open: true, message: t('smartPlaylists.messages.deleted'), severity: 'success' });
      loadPlaylists();
    } catch (err) {
      console.error('Failed to delete smart playlist:', err);
      setSnackbar({ open: true, message: t('smartPlaylists.errors.deleteFailed'), severity: 'error' });
    }
  };

  const handlePlayPlaylist = async (playlist: SmartPlaylist, shuffle: boolean, event: React.MouseEvent) => {
    event.stopPropagation();
    
    try {
      const { tracks } = (await fetchSmartPlaylistTracks(playlist.id)) as { tracks: Audio[] };
      
      if (tracks.length === 0) {
        setSnackbar({ open: true, message: t('smartPlaylists.messages.noTracks'), severity: 'info' });
        return;
      }

      let queue = [...tracks];
      if (shuffle) {
        // Fisher-Yates shuffle
        for (let i = queue.length - 1; i > 0; i--) {
          const j = Math.floor(Math.random() * (i + 1));
          [queue[i], queue[j]] = [queue[j], queue[i]];
        }
      }

      setCurrentAudio(queue[0], queue);
      setSnackbar({
        open: true,
        message: t(shuffle ? 'smartPlaylists.messages.playingShuffled' : 'smartPlaylists.messages.playing', { count: tracks.length }),
        severity: 'success',
      });
    } catch (err) {
      console.error('Failed to play playlist:', err);
      setSnackbar({ open: true, message: t('smartPlaylists.errors.loadTracksFailed'), severity: 'error' });
    }
  };

  const getIcon = (iconName: string) => {
    return ICON_MAP[iconName] || <AutoAwesomeIcon />;
  };

  // Separate system and custom playlists
  const systemPlaylists = playlists.filter(p => p.is_system);
  const customPlaylists = playlists.filter(p => !p.is_system);

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '50vh' }}>
        <CircularProgress />
      </Box>
    );
  }

  return (
    <Box>
      <ScrollToTop />
      
      {/* Header */}
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 3 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <AutoAwesomeIcon sx={{ fontSize: 32, color: 'primary.main' }} />
          <Typography variant="h4" fontWeight="bold">
            {t('smartPlaylists.title')}
          </Typography>
        </Box>
        <Button
          variant="contained"
          startIcon={<AddIcon />}
          onClick={handleOpenCreateDialog}
        >
          {t('smartPlaylists.actions.create')}
        </Button>
      </Box>

      <Typography variant="body1" color="text.secondary" sx={{ mb: 4 }}>
        {t('smartPlaylists.description')}
      </Typography>

      {/* System Playlists */}
      {systemPlaylists.length > 0 && (
        <>
          <Typography variant="h6" sx={{ mb: 2, display: 'flex', alignItems: 'center', gap: 1 }}>
            <BoltIcon sx={{ color: 'warning.main' }} />
            {t('smartPlaylists.sections.autoPlaylists')}
          </Typography>
          <Grid container spacing={2} sx={{ mb: 4 }}>
            {systemPlaylists.map((playlist) => (
              <Grid item xs={12} sm={6} md={4} lg={3} key={playlist.id}>
                <Fade in timeout={300}>
                  <Card
                    sx={{
                      height: '100%',
                      background: `linear-gradient(135deg, ${playlist.color}22 0%, transparent 50%)`,
                      borderLeft: `4px solid ${playlist.color}`,
                      transition: 'transform 0.2s, box-shadow 0.2s',
                      '&:hover': {
                        transform: 'translateY(-4px)',
                        boxShadow: 4,
                      },
                    }}
                  >
                    <CardActionArea onClick={() => navigate(`/smart-playlist/${playlist.id}`)}>
                      <CardContent>
                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1 }}>
                          <Box sx={{ color: playlist.color }}>
                            {getIcon(playlist.icon)}
                          </Box>
                          <Typography variant="h6" noWrap sx={{ flex: 1 }}>
                            {playlist.preset_type
                              ? t(`smartPlaylists.system.${playlist.preset_type}.name`, { defaultValue: playlist.name })
                              : playlist.name}
                          </Typography>
                        </Box>
                        <Typography variant="body2" color="text.secondary" sx={{ mb: 1, minHeight: 40 }}>
                          {playlist.preset_type
                            ? t(`smartPlaylists.system.${playlist.preset_type}.description`, { defaultValue: playlist.description })
                            : playlist.description}
                        </Typography>
                        <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                          <Chip
                            label={t('smartPlaylists.trackCount', { count: playlist.track_count })}
                            size="small"
                            sx={{ bgcolor: `${playlist.color}22`, color: playlist.color }}
                          />
                          <Box sx={{ display: 'flex', gap: 0.5 }}>
                            <Tooltip title={t('smartPlaylists.actions.play')}>
                              <IconButton
                                size="small"
                                onClick={(e) => handlePlayPlaylist(playlist, false, e)}
                                sx={{ color: playlist.color }}
                              >
                                <PlayIcon />
                              </IconButton>
                            </Tooltip>
                            <Tooltip title={t('smartPlaylists.actions.shuffle')}>
                              <IconButton
                                size="small"
                                onClick={(e) => handlePlayPlaylist(playlist, true, e)}
                                sx={{ color: playlist.color }}
                              >
                                <ShuffleIcon />
                              </IconButton>
                            </Tooltip>
                          </Box>
                        </Box>
                      </CardContent>
                    </CardActionArea>
                  </Card>
                </Fade>
              </Grid>
            ))}
          </Grid>
        </>
      )}

      {/* Custom Playlists */}
      <Typography variant="h6" sx={{ mb: 2, display: 'flex', alignItems: 'center', gap: 1 }}>
        <TuneIcon sx={{ color: 'primary.main' }} />
        {t('smartPlaylists.sections.customSmartPlaylists')}
      </Typography>
      
      {customPlaylists.length === 0 ? (
        <Paper sx={{ p: 4, textAlign: 'center', bgcolor: 'background.default' }}>
          <AutoAwesomeIcon sx={{ fontSize: 64, color: 'text.secondary', opacity: 0.5, mb: 2 }} />
          <Typography variant="h6" color="text.secondary">
            {t('smartPlaylists.empty.title')}
          </Typography>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            {t('smartPlaylists.empty.description')}
          </Typography>
          <Button
            variant="outlined"
            startIcon={<AddIcon />}
            onClick={handleOpenCreateDialog}
          >
            {t('smartPlaylists.actions.createSmartPlaylist')}
          </Button>
        </Paper>
      ) : (
        <Grid container spacing={2}>
          {customPlaylists.map((playlist) => (
            <Grid item xs={12} sm={6} md={4} lg={3} key={playlist.id}>
              <Fade in timeout={300}>
                <Card
                  sx={{
                    height: '100%',
                    background: `linear-gradient(135deg, ${playlist.color}22 0%, transparent 50%)`,
                    borderLeft: `4px solid ${playlist.color}`,
                    transition: 'transform 0.2s, box-shadow 0.2s',
                    '&:hover': {
                      transform: 'translateY(-4px)',
                      boxShadow: 4,
                    },
                  }}
                >
                  <CardActionArea onClick={() => navigate(`/smart-playlist/${playlist.id}`)}>
                    <CardContent>
                      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1 }}>
                        <Box sx={{ color: playlist.color }}>
                          {getIcon(playlist.icon)}
                        </Box>
                        <Typography variant="h6" noWrap sx={{ flex: 1 }}>
                          {playlist.name}
                        </Typography>
                      </Box>
                      <Typography variant="body2" color="text.secondary" sx={{ mb: 1, minHeight: 40 }}>
                        {playlist.description || t('smartPlaylists.empty.noDescription')}
                      </Typography>
                      <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                        <Chip
                          label={t('smartPlaylists.trackCount', { count: playlist.track_count })}
                          size="small"
                          sx={{ bgcolor: `${playlist.color}22`, color: playlist.color }}
                        />
                        <Box sx={{ display: 'flex', gap: 0.5 }}>
                          <Tooltip title={t('smartPlaylists.actions.play')}>
                            <IconButton
                              size="small"
                              onClick={(e) => handlePlayPlaylist(playlist, false, e)}
                              sx={{ color: playlist.color }}
                            >
                              <PlayIcon />
                            </IconButton>
                          </Tooltip>
                          <Tooltip title={t('smartPlaylists.actions.shuffle')}>
                            <IconButton
                              size="small"
                              onClick={(e) => handlePlayPlaylist(playlist, true, e)}
                              sx={{ color: playlist.color }}
                            >
                              <ShuffleIcon />
                            </IconButton>
                          </Tooltip>
                          <Tooltip title={t('smartPlaylists.actions.delete')}>
                            <IconButton
                              size="small"
                              onClick={(e) => handleDeletePlaylist(playlist, e)}
                              sx={{ color: 'error.main' }}
                            >
                              <DeleteIcon />
                            </IconButton>
                          </Tooltip>
                        </Box>
                      </Box>
                    </CardContent>
                  </CardActionArea>
                </Card>
              </Fade>
            </Grid>
          ))}
        </Grid>
      )}

      {/* Create Dialog */}
      <Dialog open={createDialogOpen} onClose={() => setCreateDialogOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
            <AutoAwesomeIcon color="primary" />
            {t('smartPlaylists.createDialog.title')}
          </Box>
        </DialogTitle>
        <DialogContent>
          <TextField
            autoFocus
            margin="dense"
            label={t('smartPlaylists.createDialog.name')}
            fullWidth
            value={newPlaylistName}
            onChange={(e) => setNewPlaylistName(e.target.value)}
            sx={{ mb: 2 }}
          />
          <TextField
            margin="dense"
            label={t('smartPlaylists.createDialog.descriptionOptional')}
            fullWidth
            multiline
            rows={2}
            value={newPlaylistDescription}
            onChange={(e) => setNewPlaylistDescription(e.target.value)}
            sx={{ mb: 3 }}
          />
          
          <Divider sx={{ mb: 2 }} />
          
          <Typography variant="subtitle2" sx={{ mb: 1, display: 'flex', alignItems: 'center', gap: 1 }}>
            <TuneIcon fontSize="small" />
            {t('smartPlaylists.createDialog.chooseTracks')}
          </Typography>
          
          <RadioGroup
            value={selectedPreset}
            onChange={(e) => {
              setSelectedPreset(Number(e.target.value));
              setOptions(presetOptions(Number(e.target.value)));
              setCustomRuleValue('');
            }}
          >
            {RULE_PRESETS.map((preset, index) => (
              <Box key={index}>
                <FormControlLabel
                  value={index}
                  control={<Radio size="small" />}
                  label={t(`smartPlaylists.presets.${preset.key}`)}
                  sx={{ ml: 0 }}
                />
                {/* Show value input for presets that need it */}
                {selectedPreset === index && ['byGenre', 'byArtist'].includes(preset.key) && (
                  <TextField
                    size="small"
                    placeholder={preset.key === 'byGenre' ? t('smartPlaylists.placeholders.genre') : t('smartPlaylists.placeholders.artist')}
                    value={customRuleValue}
                    onChange={(e) => setCustomRuleValue(e.target.value)}
                    sx={{ ml: 4, mb: 1, width: 'calc(100% - 32px)' }}
                  />
                )}
              </Box>
            ))}
          </RadioGroup>
          
          {/* Custom rules editor */}
          {selectedPreset === RULE_PRESETS.length - 1 && choices && (
            <Box sx={{ ml: 4, mt: 1 }}>
              {customRules.map((rule, index) => (
                <Box key={index} sx={{ display: 'flex', gap: 1, mb: 1, alignItems: 'center' }}>
                  <FormControl size="small" sx={{ minWidth: 120 }}>
                      <InputLabel>{t('smartPlaylists.customRules.field')}</InputLabel>
                    <Select
                      value={rule.field}
                      label={t('smartPlaylists.customRules.field')}
                      onChange={(e) => {
                        setCustomRules(
                          customRules.map((row, i) => (i === index ? ruleWithField(choices, row, e.target.value) : row)),
                        );
                      }}
                    >
                      {choices.fields.map((field) => (
                        <MenuItem key={field.value} value={field.value}>{choiceLabel(t, 'fields', field)}</MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                  <FormControl size="small" sx={{ minWidth: 130 }}>
                    <InputLabel>{t('smartPlaylists.customRules.operator')}</InputLabel>
                    <Select
                      value={rule.operator}
                      label={t('smartPlaylists.customRules.operator')}
                      onChange={(e) => {
                        const updated = [...customRules];
                        updated[index].operator = e.target.value;
                        setCustomRules(updated);
                      }}
                    >
                      {choices.operators
                        .filter((op) => applicableOperators(choices, rule.field).includes(op.value))
                        .map((op) => (
                          <MenuItem key={op.value} value={op.value}>{choiceLabel(t, 'operators', op)}</MenuItem>
                        ))}
                    </Select>
                  </FormControl>
                  {operatorTakesValue(rule.operator) && (
                    <TextField
                      size="small"
                      placeholder={t('smartPlaylists.customRules.value')}
                      value={rule.value}
                      onChange={(e) => {
                        const updated = [...customRules];
                        updated[index].value = e.target.value;
                        setCustomRules(updated);
                      }}
                      sx={{ flex: 1 }}
                    />
                  )}
                  {operatorTakesSecondValue(rule.operator) && (
                    <TextField
                      size="small"
                      placeholder={t('smartPlaylistDetail.dialog.to')}
                      value={rule.value_2 || ''}
                      onChange={(e) => {
                        setCustomRules(
                          customRules.map((row, i) => (i === index ? { ...row, value_2: e.target.value } : row)),
                        );
                      }}
                      sx={{ flex: 1 }}
                    />
                  )}
                  <IconButton aria-label={t('common.remove')}
                    size="small"
                    onClick={() => setCustomRules(customRules.filter((_, i) => i !== index))}
                  >
                    <RemoveIcon />
                  </IconButton>
                </Box>
              ))}
              <Button
                size="small"
                startIcon={<AddIcon />}
                onClick={() => setCustomRules([...customRules, { field: 'genre', operator: 'contains', value: '' }])}
              >
                {t('smartPlaylists.actions.addRule')}
              </Button>
            </Box>
          )}
          
          {createDialogOpen && <SmartDraftControls choices={choices} options={options} onChange={setOptions}
            definition={definition} />}
          <Alert severity="info" sx={{ mt: 2 }}>
            {t('smartPlaylists.createDialog.info')}
          </Alert>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setCreateDialogOpen(false)}>{t('common.cancel')}</Button>
          <Button disabled={!definition} onClick={handleCreatePlaylist} variant="contained">
            {t('smartPlaylists.actions.create')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Snackbar */}
      <Snackbar
        open={snackbar.open}
        autoHideDuration={4000}
        onClose={() => setSnackbar({ ...snackbar, open: false })}
      >
        <Alert severity={snackbar.severity} onClose={() => setSnackbar({ ...snackbar, open: false })}>
          {snackbar.message}
        </Alert>
      </Snackbar>
      {confirmDialog}
    </Box>
  );
}
