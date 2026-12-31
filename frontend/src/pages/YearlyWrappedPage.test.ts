import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import i18next from 'i18next';
import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({ yearlyWrapped: vi.fn() }));
const translation = vi.hoisted(() => ({ instance: null as unknown as typeof import('i18next').default }));

vi.mock('../api/client', () => ({ statsAPI: { yearlyWrapped: server.yearlyWrapped } }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: translation.instance.t, i18n: translation.instance }),
}));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: YearlyWrappedPage } = await import('./YearlyWrappedPage');

const THIS_YEAR = new Date().getFullYear();
const LAST_YEAR = THIS_YEAR - 1;
const NOT_FOUND = 404;
const localeFile = (language: string) =>
  JSON.parse(readFileSync(resolve(__dirname, `../../public/locales/${language}/translation.json`), 'utf8'));

const yearWith = (channels: number) => ({
  data: {
    year: THIS_YEAR,
    total_minutes_listened: 90,
    total_tracks_played: 12,
    total_unique_tracks: 9,
    total_unique_artists: 5,
    total_unique_channels: channels,
    longest_streak: 3,
    total_listening_days: 4,
    top_artist: null,
    top_channel: null,
    top_track: null,
    top_5_artists: [],
    top_5_tracks: [],
    listening_personality: '',
    peak_month: 'January',
    peak_day_of_week: 'Monday',
    peak_hour: 9,
    monthly_minutes: [],
    achievements_unlocked: 0,
  },
});

describe('channel total in the year in review', () => {
  let root: Root;
  let host: HTMLElement;

  const useLanguage = async (language: string) => {
    translation.instance = i18next.createInstance();
    await translation.instance.init({
      lng: language,
      resources: { [language]: { translation: localeFile(language) } },
      interpolation: { escapeValue: false },
    });
  };
  const show = async () => {
    await act(async () => root.render(createElement(YearlyWrappedPage)));
  };
  const chooseYear = async (year: number) => {
    await act(async () => {
      host.querySelector('[role="combobox"]')!.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    });
    const option = Array.from(document.querySelectorAll('[role="option"]')).find(
      (item) => item.textContent === String(year),
    );
    await act(async () => (option as HTMLElement).click());
  };

  beforeEach(async () => {
    await useLanguage('en');
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
  });

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    vi.clearAllMocks();
  });

  it('shows how many channels the year covered', async () => {
    server.yearlyWrapped.mockResolvedValue(yearWith(7));
    await show();

    expect(host.textContent).toContain('from 7 channels');
  });

  it('uses the singular for one channel', async () => {
    server.yearlyWrapped.mockResolvedValue(yearWith(1));
    await show();

    expect(host.textContent).toContain('from 1 channel');
    expect(host.textContent).not.toContain('from 1 channels');
  });

  it.each([
    [1, 'de pe 1 canal'],
    [7, 'de pe 7 canale'],
    [25, 'de pe 25 de canale'],
  ])('words %i in Romanian', async (channels, wording) => {
    await useLanguage('ro');
    server.yearlyWrapped.mockResolvedValue(yearWith(channels));
    await show();

    expect(host.textContent).toContain(wording);
  });

  it('replaces the number when another year is chosen, and shows none while it loads', async () => {
    let deliverLastYear: (answer: unknown) => void = () => undefined;
    server.yearlyWrapped.mockImplementation((year: number) =>
      year === THIS_YEAR ? Promise.resolve(yearWith(7)) : new Promise((deliver) => (deliverLastYear = deliver)),
    );
    await show();
    expect(host.textContent).toContain('from 7 channels');

    await chooseYear(LAST_YEAR);
    expect(host.textContent).not.toContain('channel');

    await act(async () => deliverLastYear(yearWith(1)));
    expect(host.textContent).toContain('from 1 channel');
    expect(host.textContent).not.toContain('from 7 channels');
  });

  it('shows no channel total for a year with no history', async () => {
    server.yearlyWrapped.mockRejectedValue({ response: { status: NOT_FOUND } });
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    await show();

    expect(host.textContent).toContain(String(THIS_YEAR));
    expect(host.textContent).not.toContain('channel');
  });
});
