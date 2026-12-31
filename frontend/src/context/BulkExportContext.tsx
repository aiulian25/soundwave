import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import BulkExportWindow from '../components/BulkExportWindow';
import { captureAccountRequest } from '../utils/accountRequests';
import { exportWithRetries, isSessionRefusal } from '../utils/bulkExport';
import { exportErrorMessage } from '../utils/exportErrors';
import { bindExport, exportTrackToDevice, type ExportableTrack, type TrackExportOptions } from '../utils/trackExport';

export type ExportItemStatus = 'waiting' | 'running' | 'done' | 'failed';

export interface ExportItem {
  track: ExportableTrack;
  status: ExportItemStatus;
  attempt: number;
  /** Why a failed track was not saved. */
  reason?: string;
  filename?: string;
  warnings?: string[];
}

export interface BulkExportJob {
  label: string;
  options: TrackExportOptions;
  items: ExportItem[];
  running: boolean;
  sessionRefused?: boolean;
  previousWarnings: ExportItem[];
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
  const [account] = useState(captureAccountRequest);
  const active = useRef<AbortController | null>(null);

  useEffect(() => () => {
    active.current?.abort();
    active.current = null;
  }, []);

  const failureReason = useCallback(
    async (error: any) => (await exportErrorMessage(error)) || error?.message || t('bulkExport.reasons.unknown'),
    [t],
  );

  const run = useCallback(
    async (label: string, tracks: ExportableTrack[], options: TrackExportOptions, previousWarnings: ExportItem[] = []) => {
      if (!account?.isCurrent() || active.current || !tracks.length) return;
      const controller = new AbortController();
      active.current = controller;
      const batch = bindExport(account, controller.signal);
      let sessionRefused = false;
      const items: ExportItem[] = tracks.map((track) => ({ track, status: 'waiting', attempt: 1 }));
      const publish = (running: boolean) => setJob({ label, options, items: [...items], running, sessionRefused, previousWarnings });
      setWindowOpen(true);
      publish(true);

      for (let index = 0; index < items.length; index += 1) {
        const update = (changes: Partial<ExportItem>) => {
          items[index] = { ...items[index], ...changes };
          publish(true);
        };
        update({ status: 'running' });
        try {
          const saved = await exportWithRetries(
            () => exportTrackToDevice(items[index].track, options, batch),
            (attempt) => update({ attempt }),
            undefined,
            batch.signal,
          );
          if (!batch.isCurrent()) break;
          update({ status: 'done', ...saved });
        } catch (error) {
          if (!batch.isCurrent()) break;
          sessionRefused = isSessionRefusal(error);
          const reason = await failureReason(error);
          if (!batch.isCurrent()) break;
          update({ status: 'failed', reason });
          if (sessionRefused) break;
        }
      }

      if (active.current !== controller) return;
      active.current = null;
      if (!account.isCurrent()) return;
      if (controller.signal.aborted || sessionRefused) {
        for (const [index, item] of items.entries()) {
          if (item.status === 'waiting' || item.status === 'running') {
            items[index] = { ...item, status: 'failed', reason: t('bulkExport.reasons.stopped') };
          }
        }
      }
      publish(false);
      setWindowOpen(true);
    },
    [account, failureReason, t],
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
    if (!job || job.running || job.sessionRefused) return;
    const failedTracks = job.items.filter((item) => item.status === 'failed').map((item) => item.track);
    run(job.label, failedTracks, job.options, [...job.previousWarnings, ...job.items.filter(item => item.warnings?.length)]);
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
          onStop={() => active.current?.abort()}
          onRetryFailed={retryFailed}
          onDismiss={() => setJob(null)}
        />
      )}
    </BulkExportContext.Provider>
  );
}
