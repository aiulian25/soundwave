/** The first try plus two retries. */
export const MAX_EXPORT_ATTEMPTS = 3;
const RETRY_DELAY_MS = 2000;

const pause = (milliseconds: number) => new Promise((resolve) => setTimeout(resolve, milliseconds));

/**
 * Runs one track's export until it succeeds or its attempts run out, then throws the last error.
 * `onAttempt` hears each attempt's number, starting at 1.
 */
export async function exportWithRetries(
  exportOnce: () => Promise<unknown>,
  onAttempt: (attempt: number) => void,
  wait: (milliseconds: number) => Promise<unknown> = pause,
): Promise<void> {
  for (let attempt = 1; ; attempt += 1) {
    onAttempt(attempt);
    try {
      await exportOnce();
      return;
    } catch (error) {
      if (attempt === MAX_EXPORT_ATTEMPTS) throw error;
      await wait(RETRY_DELAY_MS);
    }
  }
}
