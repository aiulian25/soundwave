import { describe, expect, it, vi } from 'vitest';
import { MAX_EXPORT_ATTEMPTS, exportWithRetries } from './bulkExport';

const noWait = () => Promise.resolve();

describe('exporting one track of a batch', () => {
  it('retries twice, then gives up with the last error', async () => {
    const exportOnce = vi.fn().mockRejectedValue(new Error('conversion failed'));
    const attempts: number[] = [];

    await expect(exportWithRetries(exportOnce, (attempt) => attempts.push(attempt), noWait)).rejects.toThrow(
      'conversion failed',
    );

    expect(MAX_EXPORT_ATTEMPTS).toBe(3);
    expect(attempts).toEqual([1, 2, 3]);
  });

  it('stops retrying as soon as an attempt succeeds', async () => {
    const exportOnce = vi.fn().mockRejectedValueOnce(new Error('busy')).mockResolvedValue(undefined);

    await exportWithRetries(exportOnce, () => {}, noWait);

    expect(exportOnce).toHaveBeenCalledTimes(2);
  });
});
