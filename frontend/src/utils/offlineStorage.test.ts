import { beforeEach, describe, expect, it, vi } from 'vitest';

// A small IndexedDB stand-in that lets a test decide how the transaction ends, which is the
// behavior in question: the request can succeed and the transaction still abort.
type Ending = 'complete' | 'abort' | 'never';

function fakeIndexedDB() {
  const rows = new Map<string, any>();
  const state = { ending: 'complete' as Ending, finishTransaction: () => undefined as void };
  const transaction = (storeName: string) => {
    if (storeName === 'missing') throw new DOMException('No such store', 'NotFoundError');
    const tx: any = { error: null };
    const finish = () => {
      if (state.ending === 'abort') {
        tx.error = new DOMException('Over quota', 'QuotaExceededError');
        tx.onabort?.();
        return;
      }
      tx.oncomplete?.();
    };
    state.finishTransaction = finish;
    let active = false;
    const request = (work: () => unknown) => {
      active = true;
      const pending: any = {};
      queueMicrotask(() => {
        if (state.ending !== 'abort') pending.result = work();
        pending.onsuccess?.();
        if (state.ending !== 'never') finish();
      });
      return pending;
    };
    tx.objectStore = () => ({
      put: (row: any) => request(() => rows.set(row.youtube_id, row)),
      get: (key: string) => request(() => rows.get(key)),
      delete: (key: string) => request(() => rows.delete(key)),
      clear: () => request(() => rows.clear()),
    });
    // A transaction with no requests completes too.
    queueMicrotask(() => { if (!active && state.ending !== 'never') finish(); });
    return tx;
  };
  const db = { close: vi.fn(), onversionchange: () => {}, objectStoreNames: { contains: () => true }, transaction };
  const open = () => {
    const pending: any = { result: db };
    queueMicrotask(() => pending.onsuccess?.());
    return pending;
  };
  return { state, rows, db, api: { open } };
}

describe('offlineStorage writes', () => {
  let database: ReturnType<typeof fakeIndexedDB>;
  let offlineStorage: any;

  beforeEach(async () => {
    localStorage.setItem('soundwave_data_owner', '1');
    vi.resetModules();
    database = fakeIndexedDB();
    vi.stubGlobal('indexedDB', database.api);
    ({ offlineStorage } = await import('./offlineStorage'));
    await offlineStorage.init();
    return () => localStorage.removeItem('soundwave_data_owner');
  });

  const writes: Array<[string, () => Promise<void>]> = [
    ['put', () => offlineStorage.put('lyrics', { youtube_id: 'X' })],
    ['delete', () => offlineStorage.delete('lyrics', 'X')],
    ['clear', () => offlineStorage.clear('lyrics')],
  ];

  it.each(writes)('%s waits for the transaction to commit', async (_name, write) => {
    database.state.ending = 'never';
    let settled = false;

    const writing = write().then(() => { settled = true; });
    await new Promise((done) => setTimeout(done, 0));
    expect(settled).toBe(false);

    database.state.finishTransaction();
    await writing;
    expect(settled).toBe(true);
  });

  it.each(writes)('%s rejects when the transaction aborts', async (_name, write) => {
    database.state.ending = 'abort';

    await expect(write()).rejects.toThrow('Over quota');
  });

  it('rejects instead of pretending a write to a missing store worked', async () => {
    await expect(offlineStorage.put('missing', {})).rejects.toThrow('No such store');
  });

  it('a lyrics save that fails reaches the caller', async () => {
    database.state.ending = 'abort';

    await expect(offlineStorage.saveLyrics('X', { plain_lyrics: 'words' })).rejects.toThrow('Over quota');
  });

  it('uses the claimed owner and requested track even if response fields disagree', async () => {
    await offlineStorage.saveLyrics('X', { youtube_id: 'Y', owner: '2', plain_lyrics: 'first' });
    expect(await offlineStorage.getLyrics('X')).toMatchObject({ owner: '1', plain_lyrics: 'first' });
    expect(database.rows.has('Y')).toBe(false);
  });

  it.each([undefined, '2'])('ignores an offline copy with owner %s', async owner => {
    database.rows.set('X', { youtube_id: 'X', owner, plain_lyrics: 'other' });
    expect(await offlineStorage.getLyrics('X')).toBeUndefined();
  });

  it('discards a cached read completed after the owner changes', async () => {
    database.rows.set('X', { youtube_id: 'X', owner: '1', plain_lyrics: 'first' });
    const pending = offlineStorage.getLyrics('X');
    localStorage.setItem('soundwave_data_owner', '2');
    expect(await pending).toBeUndefined();
  });

  it.each(['save', 'remove'])('rechecks ownership before a delayed lyrics %s transaction', async action => {
    // Let a write wait for a DB reopen, then switch owners before the transaction starts.
    database.db.onversionchange();
    const next = { youtube_id: 'X', owner: '2', plain_lyrics: 'second' };
    const pending = action === 'save'
      ? offlineStorage.saveLyrics('X', { plain_lyrics: 'first' }) : offlineStorage.removeLyrics('X');
    localStorage.setItem('soundwave_data_owner', '2');
    database.rows.set('X', next);
    await pending;
    expect(database.rows.get('X')).toEqual(next);
  });
});
