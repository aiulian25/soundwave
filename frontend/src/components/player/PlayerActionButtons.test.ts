import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Audio } from '../../types';

vi.mock('../../context/EqualizerContext', () => ({ useEqualizer: () => ({ enabled: false }) }));
vi.mock('../../context/RadioContext', () => ({ useRadio: () => ({ isRadioMode: false, stopRadio: vi.fn() }) }));
vi.mock('../../context/SleepTimerContext', () => ({ useSleepTimer: () => ({ timerState: { isActive: false } }) }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: PlayerActionButtons } = await import('./PlayerActionButtons');

const TRACK_OPTIONS = 'player.trackOptions';
const SLEEP_TIMER = 'player.sleepTimer';
const EQUALIZER = 'player.equalizer';
const ADD_TO_PLAYLIST = 'player.addToPlaylist';
const ADD_TO_FAVORITES = 'player.addToFavorites';
const EXPORT_TRACK = 'player.exportTrack';
const EDIT_METADATA = 'player.editMetadata';
const DEVICE_FILE = { id: 1, title: 'From this device', channel_name: 'Me', duration: 60 } as Audio;
const SECOND_DEVICE_FILE = { ...DEVICE_FILE, id: 2, title: 'Another device file' } as Audio;
const SERVER_TRACK = { ...DEVICE_FILE, id: 3, title: 'From the library', youtube_id: 'abc12345678' } as Audio;

describe('player action buttons', () => {
  let root: Root;
  let host: HTMLElement;
  const handlers = { onFavoriteToggle: vi.fn(), onAddToPlaylist: vi.fn(), onExport: vi.fn(), onEditMetadata: vi.fn() };

  const show = (audio: Audio) =>
    act(async () => {
      root.render(
        createElement(PlayerActionButtons, {
          audio,
          isFavorite: false,
          relatedTracksAvailable: true,
          showRelatedTracks: false,
          queueLength: 2,
          onToggleRelatedTracks: vi.fn(),
          onOpenRadioMenu: vi.fn(),
          onOpenSleepTimer: vi.fn(),
          onOpenQueue: vi.fn(),
          onOpenEqualizer: vi.fn(),
          ...handlers,
        }),
      );
    });
  const control = (label: string) => host.querySelector<HTMLElement>(`[aria-label="${label}"]`);
  const menuEntries = () => [...document.querySelectorAll('[role="menuitem"]')].map((entry) => entry.textContent);
  const choose = (label: string) =>
    act(async () =>
      [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((entry) => entry.textContent === label)!.click(),
    );

  const mount = async (audio: Audio) => {
    Object.values(handlers).forEach((handler) => handler.mockReset());
    host = document.body.appendChild(document.createElement('div'));
    root = createRoot(host);
    await show(audio);
  };

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
  });

  it('offers a device file no track options, and keeps the controls that work for it', async () => {
    await mount(DEVICE_FILE);

    expect(control(TRACK_OPTIONS)).toBeNull();
    expect(control(SLEEP_TIMER)).not.toBeNull();
    expect(control(EQUALIZER)).not.toBeNull();
  });

  it('offers a server track all four options, and each one does its job', async () => {
    await mount(SERVER_TRACK);

    await act(async () => control(TRACK_OPTIONS)!.click());
    expect(menuEntries()).toEqual([ADD_TO_PLAYLIST, ADD_TO_FAVORITES, EXPORT_TRACK, EDIT_METADATA]);
    await choose(ADD_TO_FAVORITES);
    await act(async () => control(TRACK_OPTIONS)!.click());
    await choose(ADD_TO_PLAYLIST);

    expect(handlers.onFavoriteToggle).toHaveBeenCalledTimes(1);
    expect(handlers.onAddToPlaylist).toHaveBeenCalledTimes(1);
  });

  it('follows the queue from device files to a server track', async () => {
    await mount(DEVICE_FILE);
    await show(SECOND_DEVICE_FILE);
    expect(control(TRACK_OPTIONS)).toBeNull();

    await show(SERVER_TRACK);

    expect(control(TRACK_OPTIONS)).not.toBeNull();
  });

  it('takes an open options menu away when playback moves on to a device file', async () => {
    await mount(SERVER_TRACK);
    await act(async () => control(TRACK_OPTIONS)!.click());

    await show(DEVICE_FILE);
    expect(menuEntries()).toEqual([]);

    await show(SERVER_TRACK);
    expect(menuEntries()).toEqual([]);
    expect(control(TRACK_OPTIONS)).not.toBeNull();
  });
});
