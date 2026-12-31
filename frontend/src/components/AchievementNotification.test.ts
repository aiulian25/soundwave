import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import i18next from 'i18next';
import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Achievement } from '../types';

const translation = vi.hoisted(() => ({ instance: null as unknown as typeof import('i18next').default }));

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: translation.instance.t }) }));
vi.mock('react-confetti', () => ({ default: () => null }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: AchievementNotification } = await import('./AchievementNotification');

const ARTIST = 'Maria Tănase';
const localeFile = (language: string) =>
  JSON.parse(readFileSync(resolve(__dirname, `../../public/locales/${language}/translation.json`), 'utf8'));
/** An unlocked achievement as the server sends it: its name and description are always English. */
const unlocked = (achievement_type: string, context = {}): Achievement => ({
  id: 1,
  achievement_type,
  name: 'Server name',
  icon: '🏆',
  description: 'Server description',
  unlocked_at: '2026-12-01T00:00:00Z',
  context,
  seen: false,
});

describe('the achievement popup', () => {
  let root: Root;

  const show = async (language: string, achievement: Achievement) => {
    translation.instance = i18next.createInstance();
    await translation.instance.init({
      lng: language,
      resources: { [language]: { translation: localeFile(language) } },
      interpolation: { escapeValue: false },
    });
    await act(async () => {
      root.render(
        createElement(
          MemoryRouter,
          null,
          createElement(AchievementNotification, { achievements: [achievement], onClose: vi.fn() }),
        ),
      );
    });
    return document.body.textContent ?? '';
  };

  beforeEach(() => {
    root = createRoot(document.body.appendChild(document.createElement('div')));
  });

  afterEach(() => {
    act(() => root.unmount());
    document.body.innerHTML = '';
  });

  it('keeps later batches in order and drops the queue with its account', async () => {
    const { AchievementNotificationProvider, useAchievementNotification } = await import('../context/AchievementNotificationContext');
    await show('en', unlocked('tracks_10'));
    let announce!: (awards: Achievement[]) => void;
    function Sender() {
      announce = useAchievementNotification().showAchievements;
      return null;
    }
    const render = (key: string) => act(async () => root.render(createElement(MemoryRouter, null,
      createElement(AchievementNotificationProvider, { key, children: createElement(Sender) }))));
    const award = (id: number) => ({ ...unlocked('unknown'), id, name: `Award ${id}` });
    await render('first');
    await act(async () => announce([award(1), award(2)]));
    const advance = () => act(async () => {
      [...document.querySelectorAll('button')].find(button => /Next|Awesome/.test(button.textContent ?? ''))!.click();
    });
    await advance();
    await act(async () => announce([award(3)]));
    expect(document.body.textContent).toContain('Award 2');
    await advance();
    expect(document.body.textContent).toContain('Award 3');
    const old = announce;
    await render('second');
    await act(async () => old([award(4)]));
    expect(document.body.textContent).not.toContain('Award');
  });

  it.each(['en', 'ro'])('names and describes the achievement in %s', async (language) => {
    const texts = localeFile(language).achievements.items.tracks_10;

    const shown = await show(language, unlocked('tracks_10'));

    expect(shown).toContain(texts.name);
    expect(shown).toContain(texts.description);
    expect(shown).not.toContain('Server name');
    expect(shown).not.toContain('Server description');
  });

  it('shows the artist once, as it was entered', async () => {
    const shown = await show('ro', unlocked('tracks_10', { artist: ARTIST }));

    expect(shown.split(ARTIST)).toHaveLength(2);
  });

  it('falls back to what the server sent for an achievement the app has no text for', async () => {
    const shown = await show('ro', unlocked('not_known_here'));

    expect(shown).toContain('Server name');
    expect(shown).toContain('Server description');
  });
});
