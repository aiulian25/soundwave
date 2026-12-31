import { useEffect, useRef, useState } from 'react';
import { Alert, Box, Button, FormControl, InputLabel, MenuItem, Select, TextField, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import { smartPlaylistAPI } from '../api/client';
import type { SmartPlaylistChoices } from '../types';
import { choiceLabel, type RuleDraft } from '../utils/smartRules';
import { firstRuleError, ruleErrorsFromResponse, type RuleFieldErrors } from '../utils/smartRuleErrors';

export interface DraftOptions {
  match_mode: 'all' | 'any';
  order_by: string;
  limit: string;
}

export function smartDefinition(rules: RuleDraft[], options: DraftOptions) {
  const text = options.limit.trim();
  if (text && (!/^\d+$/.test(text) || Number(text) < 1 || Number(text) > 1_000_000)) return null;
  return {
    ...options,
    limit: text ? Number(text) : null,
    rules: rules.map(({ field, operator, value, value_2 }) => ({ field, operator, value, value_2 })),
  };
}

interface Props {
  choices: SmartPlaylistChoices | null;
  options: DraftOptions;
  onChange: (options: DraftOptions) => void;
  definition: ReturnType<typeof smartDefinition>;
  onErrors?: (errors: RuleFieldErrors[]) => void;
}

export default function SmartDraftControls({ choices, options, onChange, definition, onErrors }: Props) {
  const { t } = useTranslation();
  const label = (key: string) => t(`smartPlaylistDetail.dialog.${key}`);
  return (
    <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 2, mt: 2 }}>
      <FormControl size="small" sx={{ flex: '1 1 160px' }}>
        <InputLabel id="draft-mode">{label('matchMode')}</InputLabel>
        <Select labelId="draft-mode" label={label('matchMode')} value={options.match_mode}
          onChange={e => onChange({ ...options, match_mode: e.target.value as DraftOptions['match_mode'] })}>
          <MenuItem value="all">{label('matchAllRules')}</MenuItem>
          <MenuItem value="any">{label('matchAnyRules')}</MenuItem>
        </Select>
      </FormControl>
      <FormControl size="small" sx={{ flex: '1 1 160px' }}>
        <InputLabel id="draft-sort">{label('orderBy')}</InputLabel>
        <Select labelId="draft-sort" label={label('orderBy')} value={options.order_by}
          onChange={e => onChange({ ...options, order_by: e.target.value })}>
          {choices?.order_by_options.map(opt => (
            <MenuItem key={opt.value} value={opt.value}>{choiceLabel(t, 'orderBy', opt)}</MenuItem>
          ))}
        </Select>
      </FormControl>
      <TextField size="small" label={label('limit')} value={options.limit} inputProps={{ inputMode: 'numeric' }}
        onChange={e => onChange({ ...options, limit: e.target.value })}
        error={!definition} helperText={!definition && t('smartPlaylistDetail.errors.invalidLimit')} />
      {/* Only the preview remounts on edits, invalidating its count and outstanding response. */}
      <Preview key={JSON.stringify(definition)} definition={definition} onErrors={onErrors} />
    </Box>
  );
}

function Preview({ definition, onErrors }: Pick<Props, 'definition' | 'onErrors'>) {
  const { t } = useTranslation();
  const [count, setCount] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);

  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const preview = async () => {
    if (!definition || pending) return;
    setCount(null);
    setError('');
    setPending(true);
    try {
      const response = await smartPlaylistAPI.preview(definition);
      if (!mounted.current) return;
      setCount(response.data.total_count);
      onErrors?.([]);
    } catch (err: any) {
      if (!mounted.current) return;
      const errors = ruleErrorsFromResponse(err.response?.data, t);
      onErrors?.(errors);
      setError(firstRuleError(errors) || t('smartPlaylistDetail.errors.previewFailed'));
    } finally {
      if (mounted.current) setPending(false);
    }
  };

  return (
    <Box sx={{ width: '100%', display: 'flex', gap: 2, alignItems: 'center' }}>
      <Button variant="outlined" disabled={!definition || pending}
        onClick={preview}>
        {t('smartPlaylistDetail.dialog.preview')}
      </Button>
      {count !== null && <Typography>{t('smartPlaylistDetail.dialog.previewMatchCount', { count })}</Typography>}
      {error && <Alert severity="error">{error}</Alert>}
    </Box>
  );
}
