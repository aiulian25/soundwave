import { Alert, Button } from '@mui/material';
import { useTranslation } from 'react-i18next';

export default function ReadFailure({ retry, stale }: { retry: () => void; stale: boolean }) {
  const { t } = useTranslation();
  return (
    <Alert severity={stale ? 'warning' : 'error'} sx={{ mb: 2 }}
      action={<Button color="inherit" onClick={() => retry()}>{t('readFailure.retry')}</Button>}>
      {t(stale ? 'readFailure.stale' : 'readFailure.failed')}
    </Alert>
  );
}
