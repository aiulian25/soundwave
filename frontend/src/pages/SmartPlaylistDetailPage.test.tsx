import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, Route, Routes, Link } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import SmartPlaylistDetailPage from './SmartPlaylistDetailPage';

const api = vi.hoisted(() => ({ getTracks: vi.fn(), getChoices: vi.fn() }));
vi.mock('../api/client', () => ({ smartPlaylistAPI: api }));
vi.mock('../components/TrackActionsMenu', () => ({
  default: ({ onTrackUpdate, onTrackDeleted, track }: any) => <>
    <button id="rated" onClick={() => onTrackUpdate({ ...track, rating: 2 })}>Rated</button>
    <button id="deleted" onClick={() => onTrackDeleted(track)}>Deleted</button>
  </>,
}));

const response = (title: string, id = 1) => ({ data: {
  data: title ? [{ id: 1, youtube_id: title, title, duration: 60, rating: 5 }] : [],
  playlist: { id, name: 'List ' + id, color: '#123456' }, seed: 0, next: null,
} });
let root: Root;
let host: HTMLElement;
const click = (selector: string) => act(async () => host.querySelector<HTMLElement>(selector)!.click());

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  api.getChoices.mockResolvedValue({ data: {} });
  api.getTracks.mockReset().mockResolvedValueOnce(response('First'));
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/1']}>
      <Link to="/2">Next</Link>
      <Routes><Route path="/:playlistId" element={<SmartPlaylistDetailPage setCurrentAudio={vi.fn()} />} /></Routes>
    </MemoryRouter>);
  });
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

it('promotes a replacement and refreshes after deletion with the same seed', async () => {
  api.getTracks.mockResolvedValueOnce(response('Replacement')).mockResolvedValueOnce(response(''));
  await click('#rated');
  expect(host.textContent).toContain('Replacement');
  expect(host.textContent).not.toContain('First');
  await click('#deleted');
  expect(host.textContent).toContain('smartPlaylistDetail.empty.noTracksMatchRules');
  expect(api.getTracks.mock.calls.map(([, params]) => params.seed)).toEqual([undefined, 0, 0]);
});

it('does not apply a previous list refresh to a new route', async () => {
  let release!: () => void;
  api.getTracks.mockImplementationOnce(() => new Promise(resolve => { release = () => resolve(response('Late')); }))
    .mockResolvedValueOnce(response('Current', 2));
  await click('#rated');
  expect(api.getTracks).toHaveBeenCalledTimes(2);
  await click('a');
  expect(api.getTracks.mock.calls[2][1].seed).toBeUndefined();
  await act(async () => release());
  expect(host.textContent).toContain('Current');
  expect(host.textContent).not.toContain('Late');
});
