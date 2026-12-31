import { useCallback, useEffect, useRef, useState } from 'react';
import { exportJobAPI } from '../api/client';

const POLL_INTERVAL_MS = 2000;
const MAX_RETRY_DELAY_MS = 30_000;
// Reads that may fail in a row before asking stops and the dialog offers to check again.
const MAX_FAILED_READS = 4;
const ACTIVE_STATUSES = ['queued', 'running'];
const NOT_FOUND_STATUS = 404;

export interface ExportJob {
  id: string;
  status: 'queued' | 'running' | 'ready' | 'failed' | 'canceled' | 'expired';
  expires_at?: string | null;
  tracks_done: number;
  tracks_total: number;
  summary: { omitted?: unknown[]; warnings?: unknown[] };
  error: string;
}

/** An export the server has just accepted: known by its id before any status has been read. */
const acceptedJob = (id: string): ExportJob => ({
  id,
  status: 'queued',
  tracks_done: 0,
  tracks_total: 0,
  summary: {},
  error: '',
});

const delayBeforeRead = (failedReads: number) => Math.min(POLL_INTERVAL_MS * 2 ** failedReads, MAX_RETRY_DELAY_MS);

function checkExpiry(job: ExportJob | null): ExportJob | null {
  if (job?.status === 'ready' && job.expires_at && Date.parse(job.expires_at) <= Date.now()) {
    return { ...job, status: 'expired' };
  }
  return job;
}

/**
 * Follows a background export while the dialog is open; the export itself runs on regardless.
 * A status read that fails is tried again, a little later each time. After MAX_FAILED_READS in a
 * row the hook stops asking and reports `statusUnavailable`, and `refresh` starts it again.
 */
export function useExportJob(playlistId: string, open: boolean) {
  const generation = useRef<symbol | null>(null);
  const [job, setJob] = useState<ExportJob | null>(null);
  const [failedReads, setFailedReads] = useState(0);

  // Another playlist's export is not this one's.
  useEffect(() => {
    setJob(null);
    setFailedReads(0);
  }, [playlistId]);

  // Coming back to the dialog finds an export started earlier.
  useEffect(() => {
    if (!open) return undefined;
    const request = Symbol();
    generation.current = request;
    exportJobAPI
      .list(playlistId)
      .then((response) => {
        if (request !== generation.current) return;
        setFailedReads(0);
        setJob(checkExpiry(response.data.data?.[0] ?? null));
      })
      .catch(console.error);
    return () => {
      generation.current = null;
    };
  }, [open, playlistId]);

  const follow = useCallback((jobId: string) => {
    setFailedReads(0);
    generation.current = null;
    setJob(acceptedJob(jobId));
  }, []);

  const refresh = useCallback(() => setFailedReads(0), []);

  const jobId = job?.id;
  const isActive = Boolean(job && ACTIVE_STATUSES.includes(job.status));
  const statusUnavailable = isActive && failedReads >= MAX_FAILED_READS;

  useEffect(() => {
    if (!open || !isActive || !jobId || statusUnavailable) return undefined;

    // Closing, another playlist, a cancel or a newer state makes this read's answer obsolete.
    let isCurrent = true;
    const readStatus = async () => {
      try {
        const response = await exportJobAPI.get(jobId);
        if (!isCurrent) return;
        setFailedReads(0);
        setJob(checkExpiry(response.data));
      } catch (error: any) {
        if (!isCurrent) return;
        const jobIsGone = error?.response?.status === NOT_FOUND_STATUS;
        if (jobIsGone) {
          setJob(null);
          return;
        }
        setFailedReads((count) => count + 1);
      }
    };
    const timer = setTimeout(readStatus, delayBeforeRead(failedReads));
    return () => {
      isCurrent = false;
      clearTimeout(timer);
    };
  }, [open, isActive, jobId, statusUnavailable, failedReads, job]);

  useEffect(() => {
    if (!open || job?.status !== 'ready' || !job.expires_at) return;
    const remaining = Date.parse(job.expires_at) - Date.now();
    if (!Number.isFinite(remaining)) return;
    const timer = setTimeout(() => {
      setJob(current => current === job ? { ...job, status: 'expired' } : current);
    }, Math.max(0, remaining));
    return () => clearTimeout(timer);
  }, [job, open]);

  const cancel = useCallback(async () => {
    if (!jobId) return;
    const request = Symbol();
    generation.current = request;
    try {
      await exportJobAPI.cancel(jobId);
    } catch (error) {
      if (request === generation.current) throw error;
      return;
    }
    if (request !== generation.current) return;
    setFailedReads(0);
    setJob(null);
  }, [jobId]);

  return { job, isActive, statusUnavailable, follow, refresh, cancel };
}
