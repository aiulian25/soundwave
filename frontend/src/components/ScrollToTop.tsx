import { useState, useEffect, useContext } from 'react';
import { PageScroll } from '../context/PageScroll';
import { Fab, Zoom, useMediaQuery } from '@mui/material';
import KeyboardArrowUpIcon from '@mui/icons-material/KeyboardArrowUp';
import { useTranslation } from 'react-i18next';

interface ScrollToTopProps {
  threshold?: number;
}

export default function ScrollToTop({ threshold = 300 }: ScrollToTopProps) {
  const { t } = useTranslation();
  const [visible, setVisible] = useState(false);

  const area = useContext(PageScroll);
  const reducedMotion = useMediaQuery('(prefers-reduced-motion: reduce)');

  useEffect(() => {
    const element = area?.current;
    if (!element) return;
    const handleScroll = () => setVisible(element.scrollTop > threshold);
    handleScroll();
    element.addEventListener('scroll', handleScroll, { passive: true });
    return () => element.removeEventListener('scroll', handleScroll);
  }, [area, threshold]);

  const scrollToTop = () => {
    area?.current?.scrollTo({ top: 0, behavior: reducedMotion ? 'instant' : 'smooth' });
  };

  return (
    <Zoom in={visible} timeout={reducedMotion ? 0 : undefined}>
      <Fab
        color="primary"
        size="medium"
        onClick={scrollToTop}
        sx={{
          position: 'fixed',
          bottom: 100, // Above the player
          right: 24,
          zIndex: 1000,
        }}
        aria-label={t('listeningHistory.actions.scrollToTop')}
      >
        <KeyboardArrowUpIcon />
      </Fab>
    </Zoom>
  );
}
