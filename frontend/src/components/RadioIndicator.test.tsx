import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { RadioProvider, useRadioController } from '../context/RadioContext';
import RadioIndicator from './RadioIndicator';

const api = vi.hoisted(() => ({ updateSettings: vi.fn(), start: vi.fn(), getSettings: vi.fn() }));
vi.mock('../api/client', () => ({ radioAPI: api }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

let radio: ReturnType<typeof useRadioController>;
function Harness() {
  radio = useRadioController(() => {});
  return <RadioProvider value={radio}><RadioIndicator /></RadioProvider>;
}

let root: ReturnType<typeof createRoot>;
let saved: number;
const slider = () => document.querySelector<HTMLInputElement>('input[type=range]')!;
const open = () => act(async () => { document.querySelector<HTMLButtonElement>('button')!.click(); });
const key = () => act(async () => {
  slider().dispatchEvent(new KeyboardEvent('keydown', { key: 'PageUp', bubbles: true }));
});
const start = () => act(async () => { await radio.startRadio('recent'); });

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  api.start.mockImplementation(async () => {
    saved = 50;
    return { data: {
      session: { mode: 'recent', is_active: true, current_youtube_id: 'a', variety_level: saved },
      first_track: { youtube_id: 'a' },
    } };
  });
  api.getSettings.mockImplementation(async () => ({ data: { variety_level: saved } }));
  api.updateSettings.mockImplementation(async ({ variety_level }) => {
    saved = variety_level;
    return api.getSettings();
  });
  root = createRoot(document.body.appendChild(document.createElement('div')));
  await act(async () => root.render(<Harness />));
  await start();
  await open();
});

afterEach(() => {
  act(() => root.unmount());
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

it('serializes drag and keyboard changes and reopens with the confirmed setting', async () => {
  let finish!: () => void;
  api.updateSettings.mockImplementationOnce(() => new Promise(resolve => {
    finish = () => { saved = 79; resolve(api.getSettings()); };
  }));
  const bar = slider().closest<HTMLElement>('.MuiSlider-root')!;
  vi.spyOn(bar, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 100, 10));
  await act(async () => {
    bar.dispatchEvent(new MouseEvent('mousedown', { clientX: 80, buttons: 1, bubbles: true }));
    document.dispatchEvent(new MouseEvent('mouseup', { clientX: 80, bubbles: true }));
  });
  expect(api.updateSettings).toHaveBeenCalledWith({ variety_level: 80 });
  await key();
  expect(api.updateSettings).toHaveBeenCalledTimes(1);
  await act(async () => finish());
  expect(api.updateSettings).toHaveBeenLastCalledWith({ variety_level: 90 });
  await act(async () => {
    slider().dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  });
  expect(document.querySelector('.MuiModal-root')?.getAttribute('aria-hidden') === 'true'
    || !document.querySelector('.MuiModal-root')).toBe(true);
  await open();
  expect(slider().valueAsNumber).toBe(90);
  expect(radio.radioSession?.variety_level).toBe((await api.getSettings()).data.variety_level);
});

it('restores confirmation on failure and accepts a retry', async () => {
  api.updateSettings.mockRejectedValueOnce(new Error('offline'));
  await key();
  expect(document.querySelector('[role=alert]')).toBeTruthy();
  expect(slider().valueAsNumber).toBe(50);
  await key();
  expect(document.querySelector('[role=alert]')).toBeNull();
  expect(radio.radioSession?.variety_level).toBe(60);
});

it('orders a same-seed replacement after the outstanding save', async () => {
  let finish!: () => void;
  api.updateSettings.mockImplementationOnce(() => new Promise(resolve => {
    finish = () => { saved = 60; resolve(api.getSettings()); };
  }));
  await key();
  await act(async () => {
    const replacement = radio.startRadio('recent');
    expect(api.start).toHaveBeenCalledTimes(1);
    finish();
    await replacement;
  });
  expect(api.start).toHaveBeenCalledTimes(2);
  expect(slider().valueAsNumber).toBe(50);
  expect(saved).toBe(50);
});

it('uses the server response even when it differs from the requested position', async () => {
  api.updateSettings.mockImplementationOnce(async () => {
    saved = 59;
    return api.getSettings();
  });
  await key();
  expect(api.updateSettings).toHaveBeenCalledWith({ variety_level: 60 });
  expect(slider().valueAsNumber).toBe(59);
  expect(radio.radioSession?.variety_level).toBe(59);
});
