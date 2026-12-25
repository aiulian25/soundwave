import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import BulkExportWindow from '../components/BulkExportWindow';
import { exportWithRetries } from '../utils/bulkExport';
import { exportErrorMessage } from '../utils/exportErrors';
import { exportTrackToDevice, type ExportableTrack, type TrackExportOptions } from '../utils/trackExport';

export type ExportItemStatus = 'waiting' | 'running' | 'done' | 'failed';

export interface ExportItem {
  track: ExportableTrack;
  status: ExportItemStatus;
  attempt: number;
  /** Why a failed track was not saved. */
  reason?: string;
}

export interface BulkExportJob {
  label: string;
  options: TrackExportOptions;
  items: ExportItem[];
  running: boolean;
}

interface BulkExport {
  /** True while tracks are being exported; a second batch waits for the first. */
  busy: boolean;
  startExport: (label: string, tracks: ExportableTrack[], options: TrackExportOptions) => void;
}

const BulkExportContext = createContext<BulkExport>({ busy: false, startExport: () => {} });

/** Exports many tracks to the device, one at a time, while the user keeps using the app. */
export const useBulkExport = () => useContext(BulkExportContext);

export function BulkExportProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const [job, setJob] = useState<BulkExportJob | null>(null);
  const [windowOpen, setWindowOpen] = useState(false);
  const stopRequested = useRef(false);

  const failureReason = useCallback(
    async (error: any) => (await exportErrorMessage(error)) || error?.message || t('bulkExport.reasons.unknown'),
    [t],
  );

  const run = useCallback(
    async (label: string, tracks: ExportableTrack[], options: TrackExportOptions) => {
      stopRequested.current = false;
      const items: ExportItem[] = tracks.map((track) => ({ track, status: 'waiting', attempt: 1 }));
      const publish = (running: boolean) => setJob({ label, options, items: [...items], running });
      setWindowOpen(true);
      publish(true);

      for (let index = 0; index < items.length; index += 1) {
        const update = (changes: Partial<ExportItem>) => {
          items[index] = { ...items[index], ...changes };
          publish(true);
        };
        if (stopRequested.current) {
          update({ status: 'failed', reason: t('bulkExport.reasons.stopped') });
          continue;
        }
        update({ status: 'running' });
        try {
          await exportWithRetries(
            () => exportTrackToDevice(items[index].track, options),
            (attempt) => update({ attempt }),
          );
          update({ status: 'done' });
        } catch (error) {
          update({ status: 'failed', reason: await failureReason(error) });
        }
      }

      publish(false);
      setWindowOpen(true);
    },
    [failureReason, t],
  );

  const busy = job?.running ?? false;
  const startExport = useCallback<BulkExport['startExport']>(
    (label, tracks, options) => {
      if (busy || tracks.length === 0) return;
      run(label, tracks, options);
    },
    [busy, run],
  );

  const retryFailed = () => {
    if (!job || job.running) return;
    const failedTracks = job.items.filter((item) => item.status === 'failed').map((item) => item.track);
    run(job.label, failedTracks, job.options);
  };

  const value = useMemo(() => ({ busy, startExport }), [busy, startExport]);

  return (
    <BulkExportContext.Provider value={value}>
      {children}
      {job && (
        <BulkExportWindow
          job={job}
          open={windowOpen}
          onShow={() => setWindowOpen(true)}
          onHide={() => setWindowOpen(false)}
          onStop={() => { stopRequested.current = true; }}
          onRetryFailed={retryFailed}
          onDismiss={() => setJob(null)}
        />
      )}
    </BulkExportContext.Provider>
  );
}
