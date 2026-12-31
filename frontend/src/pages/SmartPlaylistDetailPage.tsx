import { useTrackEdits } from '../hooks/useFavoriteEdits';
import SmartDraftControls, { smartDefinition, type DraftOptions } from '../components/SmartDraftControls';
import { useState, useEffect, useRef, useCallback } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import {
  Box,
  Typography,
  IconButton,
  CircularProgress,
  Alert,
  Chip,
  Button,
  Snackbar,
  Card,
  CardContent,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  TextField,
  Select,
  MenuItem,
  FormControl,
  FormHelperText,
  InputLabel,
  Paper,
  Divider,
} from '@mui/material';
import {
  PlayArrow as PlayIcon,
  ArrowBack as BackIcon,
  Shuffle as ShuffleIcon,
  Add as AddIcon,
  AutoAwesome as AutoAwesomeIcon,
  Tune as TuneIcon,
  Remove as RemoveIcon,
} from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { formatDuration } from '../utils/formatDuration';
import { smartPlaylistAPI } from '../api/client';
import { fetchSmartPlaylistTracks } from '../utils/fetchAll';
import { ruleWithField, applicableOperators, choiceLabel, operatorTakesSecondValue, operatorTakesValue } from '../utils/smartRules';
import { ruleErrorsFromResponse, type RuleFieldErrors } from '../utils/smartRuleErrors';
import TrackActionsMenu from '../components/TrackActionsMenu';
import TrackTable from '../components/TrackTable';
import type { Audio, SmartPlaylist, SmartPlaylistRule, SmartPlaylistChoices } from '../types';

interface SmartPlaylistDetailPageProps {
  setCurrentAudio: (audio: Audio, queue?: Audio[]) => void;
}

export default function SmartPlaylistDetailPage({ setCurrentAudio }: SmartPlaylistDetailPageProps) {
  const { t } = useTranslation();
  const { playlistId } = useParams<{ playlistId: string }>();
  const navigate = useNavigate();
  const [playlist, setPlaylist] = useState<SmartPlaylist | null>(null);
  const [tracks, setTracks] = useState<Audio[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [snackbarOpen, setSnackbarOpen] = useState(false);
  const [snackbarMessage, setSnackbarMessage] = useState('');
  
  // Rule editor state
  const [editDialogOpen, setEditDialogOpen] = useState(false);
  const [choices, setChoices] = useState<SmartPlaylistChoices | null>(null);
  const [editingRules, setEditingRules] = useState<SmartPlaylistRule[]>([]);
  const [options, setOptions] = useState<DraftOptions>({ match_mode: 'all', order_by: '-downloaded_date', limit: '' });
  const definition = smartDefinition(editingRules, options);
  const [saveFailed, setSaveFailed] = useState(false);
  const [ruleErrors, setRuleErrors] = useState<RuleFieldErrors[]>([]);

  const activeList = useRef<string>();
  const request = useRef<AbortController>();
  const seed = useRef<number | null>(null);

  const loadPlaylist = useCallback(async () => {
    if (!playlistId || activeList.current !== playlistId) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    try {
      setLoading(true);
      const result = await fetchSmartPlaylistTracks(Number(playlistId), controller.signal, seed.current);
      if (controller.signal.aborted) return;
      seed.current = result.seed;
      setPlaylist(result.playlist);
      setTracks(result.tracks);
      setError('');
    } catch (err: any) {
      if (controller.signal.aborted) return;
      setError(err.response?.data?.detail || t('smartPlaylistDetail.errors.loadFailed'));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [playlistId, t]);

  useEffect(() => {
    activeList.current = playlistId;
    seed.current = null;
    setEditDialogOpen(false);
    loadPlaylist();
    loadChoices();
    return () => {
      activeList.current = undefined;
      request.current?.abort();
    };
  }, [playlistId, loadPlaylist]);
  useTrackEdits(() => { void loadPlaylist(); });

  const loadChoices = async () => {
    try {
      const response = await smartPlaylistAPI.getChoices();
      setChoices(response.data);
    } catch (err) {
      console.error('Failed to load choices:', err);
    }
  };

  const handlePlay = (startIndex: number = 0, shuffle: boolean = false) => {
    if (tracks.length === 0) return;
    
    let queue = [...tracks];
    if (shuffle) {
      // Fisher-Yates shuffle
      for (let i = queue.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [queue[i], queue[j]] = [queue[j], queue[i]];
      }
      startIndex = 0;
    }
    
    setCurrentAudio(queue[startIndex], queue);
  };

  const openEditDialog = async () => {
    if (!playlist) return;
    
    try {
      const response = await smartPlaylistAPI.get(playlist.id);
      if (activeList.current !== playlistId) return;
      const fullPlaylist = response.data as SmartPlaylist;
      setEditingRules(fullPlaylist.rules || []);
      setOptions({
        match_mode: fullPlaylist.match_mode,
        order_by: fullPlaylist.order_by,
        limit: fullPlaylist.limit?.toString() ?? '',
      });
      setRuleErrors([]);
      setEditDialogOpen(true);
    } catch (err) {
      console.error('Failed to load playlist details:', err);
    }
  };

  const handleAddRule = () => {
    setEditingRules([
      ...editingRules,
      { field: 'genre', operator: 'contains', value: '', order: editingRules.length },
    ]);
  };

  const handleRemoveRule = (index: number) => {
    setRuleErrors([]);
    setEditingRules(editingRules.filter((_, i) => i !== index));
  };

  const handleRuleChange = (index: number, field: keyof SmartPlaylistRule, value: string) => {
    setRuleErrors((errors) => errors.map((ruleError, i) => (i === index ? {} : ruleError)));
    setEditingRules(
      editingRules.map((rule, i) =>
        i !== index ? rule : field === 'field' ? ruleWithField(choices, rule, value) : { ...rule, [field]: value }
      )
    );
  };

  const handleSaveRules = async () => {
    if (!playlist || !definition) return;

    try {
      await smartPlaylistAPI.update(playlist.id, definition);
      setSaveFailed(false);
      setEditDialogOpen(false);
      setSnackbarMessage(t('smartPlaylistDetail.messages.rulesUpdated'));
      setSnackbarOpen(true);
      loadPlaylist(); // Reload to get updated tracks
    } catch (err: any) {
      setSaveFailed(true);
      setRuleErrors(ruleErrorsFromResponse(err.response?.data, t));
      setSnackbarMessage(err.response?.data?.limit?.[0] || t('smartPlaylistDetail.errors.saveRulesFailed'));
      setSnackbarOpen(true);
    }
  };

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '50vh' }}>
        <CircularProgress />
      </Box>
    );
  }

  if (error) {
    return (
      <Box sx={{ p: 3 }}>
        <Alert severity="error">{error}</Alert>
        <Button startIcon={<BackIcon />} onClick={() => navigate('/smart-playlists')} sx={{ mt: 2 }}>
          {t('smartPlaylistDetail.actions.backToSmartPlaylists')}
        </Button>
      </Box>
    );
  }

  if (!playlist) return null;

  return (
    <Box>
      {/* Header */}
      <Box sx={{ mb: 3 }}>
        <Button
          startIcon={<BackIcon />}
          onClick={() => navigate('/smart-playlists')}
          sx={{ mb: 2 }}
>
          {t('smartPlaylistDetail.actions.backToSmartPlaylists')}
        </Button>

        <Card
          sx={{
            background: `linear-gradient(135deg, ${playlist.color}33 0%, transparent 50%)`,
            borderLeft: `4px solid ${playlist.color}`,
          }}
        >
          <CardContent>
            <Box sx={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', flexWrap: 'wrap', gap: 2 }}>
              <Box>
                <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1 }}>
                  <AutoAwesomeIcon sx={{ color: playlist.color, fontSize: 32 }} />
                  <Typography variant="h4" fontWeight="bold">
                    {playlist.name}
                  </Typography>
                  {playlist.is_system && (
                    <Chip label={t('smartPlaylistDetail.badges.auto')} size="small" color="warning" />
                  )}
                </Box>
                <Typography variant="body1" color="text.secondary" sx={{ mb: 2 }}>
                  {playlist.description}
                </Typography>
                <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
                  <Chip
                    label={t('smartPlaylistDetail.trackCount', { count: tracks.length })}
                    sx={{ bgcolor: `${playlist.color}22`, color: playlist.color }}
                  />
                </Box>
                {Boolean(playlist.invalid_rule_ids?.length) && (
                  <Alert severity="warning" sx={{ mt: 1 }}>
                    {t('smartPlaylistDetail.invalidRulesWarning')}
                  </Alert>
                )}
              </Box>

              <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
                <Button
                  variant="contained"
                  startIcon={<PlayIcon />}
                  onClick={() => handlePlay(0, false)}
                  disabled={tracks.length === 0}
                  sx={{ bgcolor: playlist.color, '&:hover': { bgcolor: playlist.color, filter: 'brightness(0.9)' } }}
>
                  {t('smartPlaylistDetail.actions.playAll')}
                </Button>
                <Button
                  variant="outlined"
                  startIcon={<ShuffleIcon />}
                  onClick={() => handlePlay(0, true)}
                  disabled={tracks.length === 0}
                  sx={{ borderColor: playlist.color, color: playlist.color }}
>
                  {t('smartPlaylistDetail.actions.shuffle')}
                </Button>
                {!playlist.is_system && (
                  <Button
                    variant="outlined"
                    startIcon={<TuneIcon />}
                    onClick={openEditDialog}
>
                    {t('smartPlaylistDetail.actions.editRules')}
                  </Button>
                )}
              </Box>
            </Box>
          </CardContent>
        </Card>
      </Box>

      {/* Track List */}
      {tracks.length === 0 ? (
        <Paper sx={{ p: 4, textAlign: 'center' }}>
          <AutoAwesomeIcon sx={{ fontSize: 64, color: 'text.secondary', opacity: 0.5, mb: 2 }} />
          <Typography variant="h6" color="text.secondary">
            {t('smartPlaylistDetail.empty.noTracksMatchRules')}
          </Typography>
          {!playlist.is_system && (
            <Button
              variant="outlined"
              startIcon={<TuneIcon />}
              onClick={openEditDialog}
              sx={{ mt: 2 }}
>
              {t('smartPlaylistDetail.actions.editRules')}
            </Button>
          )}
        </Paper>
      ) : (
        <TrackTable
          items={tracks}
          rowKey={(track) => track.id}
          describe={(track) => ({
            key: track.youtube_id,
            title: track.title,
            subtitle: track.artist || track.channel_name,
            artworkUrl: track.thumbnail_url,
            duration: formatDuration(track.duration),
          })}
          onPlay={(_track, index) => handlePlay(index, false)}
          columns={[
            { id: 'plays', header: t('library.columns.plays'), width: 72, align: 'right', showFrom: 'md', render: (track) => track.play_count },
          ]}
          actionsWidth={56}
          renderActions={(track) => (
            <TrackActionsMenu
              track={track}
              onTrackUpdate={loadPlaylist}
              onTrackDeleted={loadPlaylist}
            />
          )}
        />
      )}

      {/* Edit Rules Dialog */}
      <Dialog open={editDialogOpen} onClose={() => setEditDialogOpen(false)} maxWidth="md" fullWidth>
        <DialogTitle>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
            <TuneIcon />
            {t('smartPlaylistDetail.dialog.editRulesTitle')}
          </Box>
        </DialogTitle>
        <DialogContent dividers>
          {/* Rules */}
          <Typography variant="subtitle2" sx={{ mb: 1 }}>{t('smartPlaylistDetail.dialog.rules')}</Typography>
          {editingRules.length === 0 ? (
            <Alert severity="info" sx={{ mb: 2 }}>
              {t('smartPlaylistDetail.dialog.noRulesDefined')}
            </Alert>
          ) : (
            <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
              {editingRules.map((rule, index) => (
                <Box key={index} sx={{ display: 'flex', gap: 1, mb: 1, alignItems: 'center', flexWrap: 'wrap' }}>
                  <FormControl size="small" sx={{ minWidth: 140 }} error={Boolean(ruleErrors[index]?.field)}>
                    <InputLabel>{t('smartPlaylistDetail.dialog.field')}</InputLabel>
                    <Select
                      value={rule.field}
                      onChange={(e) => handleRuleChange(index, 'field', e.target.value)}
                      label={t('smartPlaylistDetail.dialog.field')}
                    >
                      {choices?.fields.map((f) => (
                        <MenuItem key={f.value} value={f.value}>{choiceLabel(t, 'fields', f)}</MenuItem>
                      ))}
                    </Select>
                    {ruleErrors[index]?.field && <FormHelperText>{ruleErrors[index].field}</FormHelperText>}
                  </FormControl>

                  <FormControl size="small" sx={{ minWidth: 160 }} error={Boolean(ruleErrors[index]?.operator)}>
                    <InputLabel>{t('smartPlaylistDetail.dialog.operator')}</InputLabel>
                    <Select
                      value={rule.operator}
                      onChange={(e) => handleRuleChange(index, 'operator', e.target.value)}
                      label={t('smartPlaylistDetail.dialog.operator')}
                    >
                      {choices?.operators
                        .filter((op) => applicableOperators(choices, rule.field).includes(op.value))
                        .map((op) => (
                          <MenuItem key={op.value} value={op.value}>{choiceLabel(t, 'operators', op)}</MenuItem>
                        ))}
                    </Select>
                    {ruleErrors[index]?.operator && <FormHelperText>{ruleErrors[index].operator}</FormHelperText>}
                  </FormControl>

                  {operatorTakesValue(rule.operator) && (
                    <TextField
                      size="small"
                      label={t('smartPlaylistDetail.dialog.value')}
                      value={rule.value}
                      onChange={(e) => handleRuleChange(index, 'value', e.target.value)}
                      error={Boolean(ruleErrors[index]?.value)}
                      helperText={ruleErrors[index]?.value}
                      sx={{ minWidth: 120 }}
                    />
                  )}

                  {operatorTakesSecondValue(rule.operator) && (
                    <TextField
                      size="small"
                      label={t('smartPlaylistDetail.dialog.to')}
                      value={rule.value_2 || ''}
                      onChange={(e) => handleRuleChange(index, 'value_2', e.target.value)}
                      error={Boolean(ruleErrors[index]?.value_2)}
                      helperText={ruleErrors[index]?.value_2}
                      sx={{ width: 80 }}
                    />
                  )}

                  <IconButton aria-label={t('common.remove')} size="small" onClick={() => handleRemoveRule(index)} color="error">
                    <RemoveIcon />
                  </IconButton>
                </Box>
              ))}
            </Paper>
          )}

          <Button startIcon={<AddIcon />} onClick={handleAddRule} size="small">
            {t('smartPlaylistDetail.dialog.addRule')}
          </Button>

          <Divider sx={{ my: 3 }} />

          {editDialogOpen && <SmartDraftControls choices={choices} options={options} onChange={setOptions}
            definition={definition} onErrors={setRuleErrors} />}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setEditDialogOpen(false)}>{t('common.cancel')}</Button>
          <Button disabled={!definition} onClick={handleSaveRules} variant="contained">
            {t('smartPlaylistDetail.actions.saveRules')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Snackbar */}
      <Snackbar
        open={snackbarOpen}
        autoHideDuration={4000}
        onClose={() => setSnackbarOpen(false)}
      >
        <Alert severity={saveFailed ? 'error' : 'success'} onClose={() => setSnackbarOpen(false)}>
          {snackbarMessage}
        </Alert>
      </Snackbar>
    </Box>
  );
}
