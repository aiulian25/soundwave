import { providerError } from './providerError';
import { useState, useLayoutEffect, useRef } from 'react';
import {
  Box,
  Button,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  TextField,
  Typography,
  List,
  ListItem,
  ListItemText,
  IconButton,
  CircularProgress,
  Chip,
  Alert,
  Divider,
  Tooltip,
  LinearProgress,
} from '@mui/material';
import {
  Search as SearchIcon,
  AutoAwesome as AutoIcon,
  Check as CheckIcon,
  Edit as EditIcon,
  Album as AlbumIcon,
  Person as PersonIcon,
  CalendarMonth as CalendarIcon,
  MusicNote as MusicIcon,
  Close as CloseIcon,
} from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { audioAPI } from '../api/client';
import type { Audio } from '../types';
import ScrollingText from './ScrollingText';

interface MetadataResult {
  title: string | null;
  artist: string | null;
  album: string | null;
  year: number | null;
  genre: string | null;
  track_number: number | null;
  cover_art_url: string | null;
  musicbrainz_id: string | null;
  source: string;
  confidence: number;
}

const APPLIED_OUTCOME = 'applied';
const LOW_CONFIDENCE_OUTCOME = 'low_confidence';

interface MetadataEditorProps {
  audio: Audio;
  open: boolean;
  onClose: () => void;
  onUpdate?: (updatedAudio: Audio) => void;
}

export default function MetadataEditor(props: MetadataEditorProps) {
  if (!props.open) return null;
  return <TrackMetadata key={`${props.audio.id}:${props.audio.youtube_id}`} {...props} />;
}

function TrackMetadata({ audio, open, onClose, onUpdate }: MetadataEditorProps) {
  const { t } = useTranslation();
  const [loading, setLoading] = useState(false);
  const [searching, setSearching] = useState(false);
  const [results, setResults] = useState<MetadataResult[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  
  // Manual edit fields
  const [editMode, setEditMode] = useState(false);
  const [artist, setArtist] = useState(audio.artist || '');
  const [album, setAlbum] = useState(audio.album || '');
  const [year, setYear] = useState<string>(audio.year?.toString() || '');
  const [genre, setGenre] = useState(audio.genre || '');
  
  // Search parameters
  const [searchTitle, setSearchTitle] = useState(audio.title);
  const [searchArtist, setSearchArtist] = useState(audio.artist || audio.channel_name || '');

  // Same-track parent updates preserve the form and the save notice.
  const searchRevision = useRef(0);
  const saveRevision = useRef(0);
  useLayoutEffect(() => () => {
    searchRevision.current++;
    saveRevision.current++;
  }, []);

  const invalidateSearch = () => {
    searchRevision.current++;
    setSearching(false);
    setResults([]);
    setError(null);
  };

  const reportSave = (status: string | undefined, message: string) => {
    if (status === 'failed') {
      setError(t('metadataEditor.errors.tagsFailed'));
    } else {
      setSuccess(message);
    }
  };

  const handleSearch = async () => {
    if (!audio.youtube_id) return;
    
    const request = ++searchRevision.current;
    setSearching(true);
    setError(null);
    setResults([]);
    
    try {
      const response = await audioAPI.searchMetadata(audio.youtube_id, {
        title: searchTitle,
        artist: searchArtist,
      });
      if (request !== searchRevision.current) return;
      setResults(response.data.results || []);
      if (response.data.results.length === 0) {
        setError(t('metadataEditor.errors.noMatches'));
      }
    } catch (err) {
      if (request !== searchRevision.current) return;
      setError(t(providerError(err) ?? 'metadataEditor.errors.searchFailed'));
      console.error('Metadata search error:', err);
    } finally {
      if (request === searchRevision.current) setSearching(false);
    }
  };

  const handleAutoFetch = async () => {
    if (!audio.youtube_id) return;
    
    const request = ++saveRevision.current;
    setLoading(true);
    setError(null);
    setSuccess(null);
    
    try {
      const response = await audioAPI.autoFetchMetadata(audio.youtube_id);
      if (request !== saveRevision.current) return;
      // Every answer carries the track, so only the stated outcome says whether it changed.
      const { outcome, audio: updated, best_match: closest } = response.data;
      if (outcome === LOW_CONFIDENCE_OUTCOME) {
        setError(t('metadataEditor.errors.lowConfidence', { title: closest?.title ?? '', artist: closest?.artist ?? '' }));
        return;
      }
      if (outcome !== APPLIED_OUTCOME || !updated) {
        setError(t('metadataEditor.errors.noMetadataFound'));
        return;
      }
      reportSave(response.data.tag_status, t('metadataEditor.messages.foundMatch', {
        artist: updated.artist || t('metadataEditor.unknown.artist'),
        album: updated.album || t('metadataEditor.unknown.album'),
        year: updated.year || '?',
      }));
      onUpdate?.(updated);
      // Update local state
      setArtist(updated.artist || '');
      setAlbum(updated.album || '');
      setYear(updated.year?.toString() || '');
      setGenre(updated.genre || '');
    } catch (err) {
      if (request !== saveRevision.current) return;
      setError(t(providerError(err) ?? 'metadataEditor.errors.autoFetchFailed'));
      console.error('Auto-fetch error:', err);
    } finally {
      if (request === saveRevision.current) setLoading(false);
    }
  };

  const handleApplyResult = async (result: MetadataResult) => {
    if (!audio.youtube_id || !result.musicbrainz_id) return;
    
    const request = ++saveRevision.current;
    setLoading(true);
    setError(null);
    setSuccess(null);
    
    try {
      console.log('[MetadataEditor] Applying result:', result);
      const response = await audioAPI.applyMetadata(audio.youtube_id, {
        musicbrainz_id: result.musicbrainz_id,
      });
      if (request !== saveRevision.current) return;
      console.log('[MetadataEditor] Apply response:', response.data);
      if (response.data.audio) {
        const updated = response.data.audio;
        reportSave(response.data.tag_status, t('metadataEditor.messages.applied', {
          artist: updated.artist || t('metadataEditor.unknown.artist'),
          album: updated.album || t('metadataEditor.unknown.album'),
          year: updated.year || '?',
        }));
        onUpdate?.(updated);
        setArtist(updated.artist || '');
        setAlbum(updated.album || '');
        setYear(updated.year?.toString() || '');
        setGenre(updated.genre || '');
      }
    } catch (err) {
      if (request !== saveRevision.current) return;
      setError(t(providerError(err) ?? 'metadataEditor.errors.applyFailed'));
      console.error('Apply metadata error:', err);
    } finally {
      if (request === saveRevision.current) setLoading(false);
    }
  };

  const handleSaveManual = async () => {
    if (!audio.youtube_id) return;
    
    const releaseYear = year === '' ? null : Number(year);
    if (releaseYear !== null && !Number.isSafeInteger(releaseYear)) {
      setSuccess(null);
      setError(t('metadataEditor.errors.saveFailed'));
      return;
    }

    const request = ++saveRevision.current;
    setLoading(true);
    setError(null);
    setSuccess(null);
    
    try {
      const response = await audioAPI.applyMetadata(audio.youtube_id, {
        artist,
        album,
        year: releaseYear,
        genre,
        source: 'manual',
      });
      if (request !== saveRevision.current) return;
      if (response.data.audio) {
        reportSave(response.data.tag_status, t('metadataEditor.messages.saved'));
        onUpdate?.(response.data.audio);
        setEditMode(false);
      }
    } catch (err) {
      if (request !== saveRevision.current) return;
      setError(t('metadataEditor.errors.saveFailed'));
      console.error('Save metadata error:', err);
    } finally {
      if (request === saveRevision.current) setLoading(false);
    }
  };

  return (
    <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <MusicIcon color="primary" />
          <Typography variant="h6">{t('metadataEditor.title')}</Typography>
        </Box>
        <IconButton aria-label={t('common.close')} onClick={onClose} size="small">
          <CloseIcon />
        </IconButton>
      </DialogTitle>
      
      <DialogContent dividers>
        {loading && <LinearProgress sx={{ mb: 2 }} />}
        
        {error && (
          <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError(null)}>
            {error}
          </Alert>
        )}
        
        {success && (
          <Alert severity="success" sx={{ mb: 2 }} onClose={() => setSuccess(null)}>
            {success}
          </Alert>
        )}
        
        {/* Current Track Info */}
        <Box sx={{ mb: 3 }}>
          <Typography variant="subtitle2" color="text.secondary" gutterBottom>
            {t('metadataEditor.sections.track')}
          </Typography>
          <ScrollingText variant="body1" fontWeight={500}>
            {audio.title}
          </ScrollingText>
          <Typography variant="body2" color="text.secondary">
            {audio.channel_name}
          </Typography>
        </Box>
        
        {/* Current Metadata */}
        <Box sx={{ mb: 3, p: 2, bgcolor: 'background.default', borderRadius: 1 }}>
          <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 1 }}>
            <Typography variant="subtitle2" color="text.secondary">
              {t('metadataEditor.sections.currentMetadata')}
            </Typography>
            <Button
              size="small"
              startIcon={<EditIcon />}
              onClick={() => setEditMode(!editMode)}
            >
              {editMode ? t('metadataEditor.actions.cancelEdit') : t('metadataEditor.actions.editManually')}
            </Button>
          </Box>
          
          {editMode ? (
            <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2, mt: 2 }}>
              <TextField
                label={t('metadataEditor.fields.artist')}
                value={artist}
                onChange={(e) => setArtist(e.target.value)}
                size="small"
                fullWidth
              />
              <TextField
                label={t('metadataEditor.fields.album')}
                value={album}
                onChange={(e) => setAlbum(e.target.value)}
                size="small"
                fullWidth
              />
              <Box sx={{ display: 'flex', gap: 2 }}>
                <TextField
                  label={t('metadataEditor.fields.year')}
                  value={year}
                  onChange={(e) => setYear(e.target.value)}
                  size="small"
                  type="number"
                  sx={{ width: 120 }}
                />
                <TextField
                  label={t('metadataEditor.fields.genre')}
                  value={genre}
                  onChange={(e) => setGenre(e.target.value)}
                  size="small"
                  fullWidth
                />
              </Box>
              <Button
                variant="contained"
                onClick={handleSaveManual}
                disabled={loading}
              >
                {t('metadataEditor.actions.saveChanges')}
              </Button>
            </Box>
          ) : (
            <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1 }}>
              {audio.artist && (
                <Chip icon={<PersonIcon />} label={audio.artist} size="small" />
              )}
              {audio.album && (
                <Chip icon={<AlbumIcon />} label={audio.album} size="small" />
              )}
              {audio.year && (
                <Chip icon={<CalendarIcon />} label={audio.year} size="small" />
              )}
              {audio.genre && (
                <Chip icon={<MusicIcon />} label={audio.genre} size="small" />
              )}
              {!audio.artist && !audio.album && !audio.year && !audio.genre && (
                <Typography variant="body2" color="text.secondary">
                  {t('metadataEditor.empty.noMetadata')}
                </Typography>
              )}
              {audio.metadata_source && (
                <Typography variant="caption" color="text.secondary" sx={{ width: '100%', mt: 1 }}>
                  {t('metadataEditor.sourceLabel')}: {audio.metadata_source}
                </Typography>
              )}
            </Box>
          )}
        </Box>
        
        <Divider sx={{ my: 2 }} />
        
        {/* Auto-fetch button */}
        <Box sx={{ mb: 3 }}>
          <Button
            variant="contained"
            color="primary"
            startIcon={<AutoIcon />}
            onClick={handleAutoFetch}
            disabled={loading || !audio.youtube_id}
            fullWidth
          >
            {t('metadataEditor.actions.autoFetchBestMatch')}
          </Button>
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1, textAlign: 'center' }}>
            {t('metadataEditor.helpers.autoFetchDescription')}
          </Typography>
        </Box>
        
        <Divider sx={{ my: 2 }} />
        
        {/* Search Section */}
        <Box sx={{ mb: 2 }}>
          <Typography variant="subtitle2" color="text.secondary" gutterBottom>
            {t('metadataEditor.sections.searchMusicBrainz')}
          </Typography>
          <Box sx={{ display: 'flex', gap: 1, mb: 2 }}>
            <TextField
              label={t('metadataEditor.fields.title')}
              value={searchTitle}
              onChange={(e) => { invalidateSearch(); setSearchTitle(e.target.value); }}
              size="small"
              fullWidth
            />
            <TextField
              label={t('metadataEditor.fields.artist')}
              value={searchArtist}
              onChange={(e) => { invalidateSearch(); setSearchArtist(e.target.value); }}
              size="small"
              fullWidth
            />
          </Box>
          <Button
            variant="outlined"
            startIcon={searching ? <CircularProgress size={16} /> : <SearchIcon />}
            onClick={handleSearch}
            disabled={searching || !audio.youtube_id}
            fullWidth
          >
            {searching ? t('metadataEditor.actions.searching') : t('metadataEditor.actions.search')}
          </Button>
        </Box>
        
        {/* Search Results */}
        {results.length > 0 && (
          <List dense sx={{ bgcolor: 'background.default', borderRadius: 1, maxHeight: 300, overflow: 'auto' }}>
            {results.map((result, index) => (
              <ListItem
                key={index}
                sx={{
                  gap: 1,
                  borderBottom: '1px solid',
                  borderColor: 'divider',
                  '&:last-child': { borderBottom: 'none' },
                }}
              >
                <ListItemText
                  sx={{ minWidth: 0 }}
                  primary={
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
                      <Typography variant="body2" fontWeight={500}>
                        {result.title || t('metadataEditor.unknown.title')}
                      </Typography>
                      <Chip
                        label={`${Math.round(result.confidence * 100)}%`}
                        size="small"
                        color={result.confidence >= 0.8 ? 'success' : result.confidence >= 0.5 ? 'warning' : 'default'}
                        sx={{ height: 20 }}
                      />
                    </Box>
                  }
                  secondary={
                    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.5, mt: 0.5 }}>
                      {result.artist && (
                        <Typography variant="caption" color="text.secondary">
                          {t('metadataEditor.labels.artist')}: {result.artist}
                        </Typography>
                      )}
                      {result.album && (
                        <Typography variant="caption" color="text.secondary">
                          {t('metadataEditor.labels.album')}: {result.album} {result.year && `(${result.year})`}
                        </Typography>
                      )}
                    </Box>
                  }
                />
                {/* In-flow action (replaces absolutely-positioned ListItemSecondaryAction). */}
                <Box sx={{ flexShrink: 0 }}>
                  <Tooltip title={t('metadataEditor.actions.applyThisMetadata')}>
                    <span>
                      <IconButton
                        edge="end"
                        onClick={() => handleApplyResult(result)}
                        disabled={loading || !result.musicbrainz_id}
                        color="primary"
                      >
                        <CheckIcon />
                      </IconButton>
                    </span>
                  </Tooltip>
                </Box>
              </ListItem>
            ))}
          </List>
        )}
      </DialogContent>
      
      <DialogActions>
        <Button onClick={onClose}>{t('common.close')}</Button>
      </DialogActions>
    </Dialog>
  );
}
