/** The first try plus two retries. */
export const MAX_EXPORT_ATTEMPTS = 3;
const RETRY_DELAY_MS = 2000;

export function pause(milliseconds: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    signal?.throwIfAborted();
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', cancel);
      resolve();
    }, milliseconds);
    function cancel() {
      clearTimeout(timer);
      reject(signal?.reason);
    }
    signal?.addEventListener('abort', cancel, { once: true });
  });
}

/** Native file requests carry the status directly, Axios conversions on the response. */
export function isSessionRefusal(error: unknown): boolean {
  const failure = error as { status?: number; response?: { status?: number } } | null;
  const status = failure?.response?.status ?? failure?.status;
  return status === 401 || status === 403;
}

/**
 * Runs one track's export until it succeeds or its attempts run out, then throws the last error.
 * `onAttempt` hears each attempt's number, starting at 1.
 */
export async function exportWithRetries<T>(
  exportOnce: () => Promise<T>,
  onAttempt: (attempt: number) => void,
  wait: (milliseconds: number, signal?: AbortSignal) => Promise<unknown> = pause,
  signal?: AbortSignal,
): Promise<T> {
  for (let attempt = 1; ; attempt += 1) {
    signal?.throwIfAborted();
    onAttempt(attempt);
    try {
      return await exportOnce();
    } catch (error) {
      if (signal?.aborted || (error instanceof DOMException && error.name === 'AbortError')
        || isSessionRefusal(error) || attempt === MAX_EXPORT_ATTEMPTS) throw error;
      await wait(RETRY_DELAY_MS, signal);
    }
  }
}
