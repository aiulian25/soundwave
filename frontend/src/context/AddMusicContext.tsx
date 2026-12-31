import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { Button, Snackbar } from '@mui/material';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import AddMusicDialog from '../components/AddMusicDialog';
import { notifyActivityChanged } from '../hooks/useActivityCenter';
import { useSubscriptionOutcomes } from '../hooks/useSubscriptionOutcomes';
import type { AddMusicOutcome } from '../utils/addMusic';
import { firstLinkIn } from '../utils/musicLink';

const OUTCOME_VISIBLE_MS = 6000;
const RETRYABLE_STATE = 'failed';
const CREATED_STATE = 'created';

/** What the notice says, and the link to offer again when trying once more makes sense. */
interface OutcomeNotice {
  message: string;
  retryLink?: string;
}
// What another app's share sheet fills in; where the link lands varies by app.
const SHARED_FIELDS = ['url', 'text', 'title'];

type OpenAddMusic = (link?: string) => void;

const AddMusicContext = createContext<OpenAddMusic>(() => {});

/** Opens the one place where anything is added: a track, a playlist or a channel. */
export const useAddMusic = () => useContext(AddMusicContext);

export function AddMusicProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const [link, setLink] = useState<string | null>(null);
  const [notice, setNotice] = useState<OutcomeNotice | null>(null);

  const openAddMusic = useCallback<OpenAddMusic>((initialLink = '') => setLink(initialLink), []);
  const close = () => setLink(null);
  const reportOutcome = (result: AddMusicOutcome) => {
    close();
    setNotice({ message: t(`addMusic.outcome.${result}`) });
    notifyActivityChanged();
  };

  useSubscriptionOutcomes((request, state) => {
    setNotice({
      message: t(`addMusic.subscription.${state}`),
      retryLink: state === RETRYABLE_STATE ? request.link : undefined,
    });
    if (state === CREATED_STATE) notifyActivityChanged();
  });

  const retry = (retryLink: string) => {
    setNotice(null);
    openAddMusic(retryLink);
  };

  return (
    <AddMusicContext.Provider value={openAddMusic}>
      {children}
      <AddMusicDialog open={link !== null} initialLink={link ?? ''} onClose={close} onAdded={reportOutcome} />
      <Snackbar
        open={notice !== null}
        autoHideDuration={OUTCOME_VISIBLE_MS}
        onClose={() => setNotice(null)}
        message={notice?.message ?? ''}
        action={
          notice?.retryLink && (
            <Button color="inherit" size="small" onClick={() => retry(notice.retryLink!)}>
              {t('addMusic.subscription.tryAgain')}
            </Button>
          )
        }
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
        data-testid="add-music-outcome"
      />
    </AddMusicContext.Provider>
  );
}

/** Where the installed app lands when a link is shared to it: opens the dialog with the link. */
export function SharedLinkRoute() {
  const [shared] = useSearchParams();
  const openAddMusic = useAddMusic();
  const navigate = useNavigate();

  useEffect(() => {
    const sharedText = SHARED_FIELDS.map((field) => shared.get(field) ?? '').join(' ');
    openAddMusic(firstLinkIn(sharedText));
    navigate('/', { replace: true });
  }, [shared, openAddMusic, navigate]);

  return null;
}
