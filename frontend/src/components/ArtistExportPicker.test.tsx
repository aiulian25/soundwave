import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import ArtistExportPicker from './ArtistExportPicker';

const api = vi.hoisted(() => ({ tracks: vi.fn(), startExport: vi.fn() }));
vi.mock('../api/client', () => ({ artistAPI: api }));
vi.mock('../context/BulkExportContext', () => ({ useBulkExport: () => api }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({
  t: (key: string, options?: { count: number }) => key + (options?.count ?? ''),
}) }));
vi.mock('./BulkExportOptionsDialog', () => ({
  default: ({ open, onStart }: { open: boolean; onStart: () => void }) =>
    open ? <button onClick={() => onStart()}>Start</button> : null,
}));

const host = document.createElement('div');
let root: ReturnType<typeof createRoot>;
const show = () => act(async () => {
  root.render(<ArtistExportPicker artistName="Band" onBack={vi.fn()} />);
});
const click = (text: string) => act(() => {
  const button = [...host.querySelectorAll<HTMLElement>('button,[role="button"]')]
    .find(item => item.textContent?.startsWith(text));
  expect(button, text).toBeDefined();
  button!.click();
});
const track = (id: number) => ({
  youtube_id: String(id), title: id === 5001 ? 'Final' : 'Same', audio_format: 'opus', duration: 10, file_size: 1,
});

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.resetAllMocks();
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  vi.unstubAllGlobals();
});

it('filters the final page and exports only the chosen IDs across pages', async () => {
  api.tracks.mockResolvedValueOnce({ data: {
    count: 5001, next: 2, data: Array.from({ length: 5000 }, (_, i) => track(i + 1)),
  } }).mockResolvedValueOnce({ data: { count: 5001, next: null, data: [track(5001)] } });
  await show();
  expect(api.tracks).toHaveBeenLastCalledWith('Band', 2, expect.anything());
  expect(host.textContent).toContain('bulkExport.picker.selected5001');
  click('common.clear');
  click('Same');
  const input = host.querySelector('input')!;
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'Final');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  click('Final');
  click('bulkExport.picker.export2');
  click('Start');
  expect(api.startExport.mock.calls[0][1]).toEqual([track(1), track(5001)]);
});

it('never offers an incomplete export if the next page fails', async () => {
  api.tracks.mockResolvedValueOnce({ data: { count: 2, next: 2, data: [track(1)] } })
    .mockRejectedValueOnce(new Error('offline'));
  await show();
  expect(host.textContent).toContain('bulkExport.picker.loadFailed');
  expect(host.querySelector('[data-testid="artist-export-next"]')).toBeNull();
});
