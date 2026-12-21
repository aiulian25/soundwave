import { useState, type FormEvent } from 'react';
import { Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, TextField, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';

const AUTHENTICATOR_CODE_LENGTH = 6;

const FIELD_BY_KIND = {
  password: { type: 'password', autoComplete: 'current-password', minLength: 1, maxLength: undefined },
  code: {
    type: 'text',
    autoComplete: 'one-time-code',
    minLength: AUTHENTICATOR_CODE_LENGTH,
    maxLength: AUTHENTICATOR_CODE_LENGTH,
  },
} as const;

interface TwoFactorProofDialogProps {
  title: string;
  prompt: string;
  label: string;
  kind: keyof typeof FIELD_BY_KIND;
  error: string;
  onConfirm: (proof: string) => Promise<void>;
  onClose: () => void;
}

/** Asks for the password or a current code. Render it only while asking, so what was typed goes with it. */
export default function TwoFactorProofDialog({
  title, prompt, label, kind, error, onConfirm, onClose,
}: TwoFactorProofDialogProps) {
  const { t } = useTranslation();
  const [proof, setProof] = useState('');
  const [checking, setChecking] = useState(false);
  const field = FIELD_BY_KIND[kind];
  const canConfirm = proof.length >= field.minLength && !checking;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!canConfirm) return;
    setChecking(true);
    await onConfirm(proof);
    setChecking(false);
  };

  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="xs">
      <form onSubmit={handleSubmit}>
        <DialogTitle>{title}</DialogTitle>
        <DialogContent>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            {prompt}
          </Typography>
          {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
          <TextField
            autoFocus
            fullWidth
            size="small"
            type={field.type}
            autoComplete={field.autoComplete}
            label={label}
            value={proof}
            onChange={(event) => setProof(event.target.value)}
            inputProps={{ maxLength: field.maxLength }}
            sx={{ mt: 1 }}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button type="submit" variant="contained" disabled={!canConfirm}>
            {t('settings.twoFactor.proofDialog.continue')}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
}
