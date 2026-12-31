import { useCallback, useEffect, useRef } from 'react';
import { useSettings } from '../context/SettingsContext';

/** Coalesce slider changes only within this player and this account's settings load. */
export function useVolumeSave() {
  const { confirmedSettings, updateSetting } = useSettings();
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);
  const owner = confirmedSettings?.owner;

  useEffect(() => () => {
    if (pending.current !== null) clearTimeout(pending.current);
    pending.current = null;
  }, [owner, confirmedSettings?.revision]);

  return useCallback((volume: number) => {
    if (!owner) return;
    if (pending.current !== null) clearTimeout(pending.current);
    pending.current = setTimeout(() => {
      pending.current = null;
      // updateSetting rechecks the owner and revision, including before React unmounts.
      void updateSetting('volume', volume);
    }, 300);
  }, [owner, updateSetting]);
}
