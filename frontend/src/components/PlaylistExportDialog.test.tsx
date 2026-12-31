import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DATA_OWNER_KEY, retireAccountRequests } from '../utils/accountRequests';
import PlaylistExportDialog from './PlaylistExportDialog';

const server = vi.hoisted(() => ({ export: vi.fn(), list: vi.fn(), get: vi.fn(), cancel: vi.fn() }));
vi.mock('../api/client', () => ({
  playlistAPI: { export: server.export },
  exportJobAPI: { list: server.list, get: server.get, cancel: server.cancel },
}));
vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const archive = () => ({ status: 200, data: new Blob(['archive']), headers: {} });

describe('playlist export dialog', () => {
  let root: Root;
  const onExported = vi.fn();
  const savedNames: string[] = [];

  const startExport = () => act(async () => {
    const buttons = [...document.querySelectorAll('button')];
    buttons.find((button) => button.textContent === 'playlistDetail.export.action')!.click();
  });

  beforeEach(async () => {
    localStorage.setItem(DATA_OWNER_KEY, '1');
    server.list.mockResolvedValue({ data: { data: [] } });
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:zip');
    vi.spyOn(URL, 'revokeObjectURL').mockReturnValue();
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      savedNames.push(this.download);
    });
    root = createRoot(document.body.appendChild(document.createElement('div')));
    await act(async () => root.render(
      <PlaylistExportDialog open playlistId="list-1" playlistTitle="Mix" trackCount={2}
        onClose={vi.fn()} onExported={onExported} />,
    ));
  });

  afterEach(() => {
    act(() => root.unmount());
    localStorage.removeItem(DATA_OWNER_KEY);
    document.body.innerHTML = '';
    savedNames.length = 0;
    vi.restoreAllMocks();
    vi.clearAllMocks();
  });

  it('saves the synchronous ZIP once for the current account', async () => {
    server.export.mockResolvedValueOnce(archive());
    await startExport();
    expect(savedNames).toEqual(['Mix.zip']);
    expect(onExported).toHaveBeenCalledTimes(1);
  });

  it.each([
    { owner: '1', retired: true },
    { owner: '2', retired: false },
  ])('drops a late ZIP after switching sessions (owner $owner, retired $retired)', async ({ owner, retired }) => {
    let deliver!: (response: ReturnType<typeof archive>) => void;
    server.export.mockReturnValueOnce(new Promise((resolve) => { deliver = resolve; }));
    await startExport();
    expect(server.export).toHaveBeenCalledTimes(1);

    // Test session retirement and an owner change without a local abort independently.
    if (retired) retireAccountRequests();
    localStorage.setItem(DATA_OWNER_KEY, owner);
    await act(async () => deliver(archive()));

    expect(savedNames).toEqual([]);
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(onExported).not.toHaveBeenCalled();
    if (retired) expect(server.export.mock.calls[0][2]).toMatchObject({ aborted: true });
  });

  it('follows an accepted job and leaves it running at sign-out', async () => {
    server.export.mockResolvedValueOnce({ status: 202, data: new Blob([JSON.stringify({ job_id: 'job-1' })]) });
    await startExport();
    expect(document.body.textContent).toContain('playlistDetail.export.jobContinues');
    retireAccountRequests();
    await act(async () => root.render(null));
    expect(server.cancel).not.toHaveBeenCalled();
    expect(savedNames).toEqual([]);
    expect(onExported).not.toHaveBeenCalled();
  });
});
