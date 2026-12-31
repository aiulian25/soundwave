import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const server = vi.hoisted(() => ({ list: vi.fn(), getChoices: vi.fn(), create: vi.fn(), preview: vi.fn(), update: vi.fn(), getTracks: vi.fn(), get: vi.fn() }));

vi.mock('../api/client', () => ({ smartPlaylistAPI: server }));
vi.mock('react-router-dom', async original => ({
  ...await original<typeof import('react-router-dom')>(), useParams: () => ({ playlistId: '8' }),
}));
vi.mock('../components/ScrollToTop', () => ({ default: () => null }));

vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

const { default: SmartPlaylistsPage } = await import('./SmartPlaylistsPage');

const CREATE = 'smartPlaylists.actions.create';
const ADD_RULE = 'smartPlaylists.actions.addRule';
const NAME = 'smartPlaylists.createDialog.name';
const CUSTOM_RULES = 'smartPlaylists.presets.customRules';
const CREATED = 'smartPlaylists.messages.created';
const VALUE_REQUIRED = 'smartPlaylists.ruleErrors.valueRequired';
const VALUE = 'smartPlaylists.customRules.value';
const SECOND_VALUE = 'smartPlaylistDetail.dialog.to';
const FIELD_SELECT = 0;
const OPERATOR_SELECT = 1;
const SELECTS_PER_RULE = 2;
const TEXT_OPERATORS = ['contains', 'is_set', 'is_not_set'];
const NUMERIC_OPERATORS = ['greater_than', 'between'];
const CHOICES = {
  fields: [
    { value: 'genre', label: 'Genre' },
    { value: 'duration', label: 'Duration' },
  ],
  operators: [...TEXT_OPERATORS, ...NUMERIC_OPERATORS].map((value) => ({ value, label: value })),
  order_by_options: [{ value: '-downloaded_date', label: 'Recent' }, { value: 'title', label: 'Title' }],
  field_types: { genre: 'text', duration: 'numeric' },
  operator_groups: { text: TEXT_OPERATORS, numeric: NUMERIC_OPERATORS },
};

describe('creating a smart playlist from custom rules', () => {
  let root: Root;
  let page: HTMLElement;

  const button = (label: string, scope = '') =>
    [...document.querySelectorAll(`${scope} button`)].find(
      (candidate): candidate is HTMLButtonElement => candidate.textContent === label,
    )!;
  const press = (label: string) => act(async () => button(label, '[role="dialog"]').click());
  const typeInto = (input: HTMLInputElement, text: string) =>
    act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, text);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
  const labelled = (label: string) => {
    const caption = [...document.querySelectorAll('[role="dialog"] label')].find(
      (candidate) => candidate.textContent === label,
    )!;
    return document.getElementById(caption.getAttribute('for')!) as HTMLInputElement;
  };
  const placeholders = (text: string) =>
    [...document.querySelectorAll<HTMLInputElement>(`[role="dialog"] input[placeholder="${text}"]`)];
  const select = (rule: number, which: number) =>
    document.querySelectorAll<HTMLElement>('[role="dialog"] [role="combobox"]')[rule * SELECTS_PER_RULE + which];
  const options = () => [...document.querySelectorAll<HTMLElement>('[role="listbox"] [role="option"]')];
  const openSelect = (rule: number, which: number) =>
    act(async () => {
      select(rule, which).dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }));
    });
  const choose = async (rule: number, which: number, value: string) => {
    await openSelect(rule, which);
    await act(async () => options().find((option) => option.dataset.value === value)!.click());
  };
  const submittedRules = () => server.create.mock.calls[0][0].rules;

  beforeEach(async () => {
    server.preview.mockReset().mockResolvedValue({ data: { total_count: 12 } });
    server.list.mockResolvedValue({ data: { data: [] } });
    server.getChoices.mockResolvedValue({ data: CHOICES });
    server.create.mockReset().mockResolvedValue({ data: {} });
    page = document.body.appendChild(document.createElement('div'));
    root = createRoot(page);
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(SmartPlaylistsPage, { setCurrentAudio: vi.fn() })));
    });
    await act(async () => button(CREATE).click());
    await typeInto(labelled(NAME), 'Untagged');
    await act(async () =>
      [...document.querySelectorAll('[role="dialog"] label')]
        .find((candidate) => candidate.textContent === CUSTOM_RULES)!
        .querySelector('input')!
        .click(),
    );
  });

  afterEach(() => {
    act(() => root.unmount());
    page.remove();
    document.body.innerHTML = '';
  });

  const preview = 'smartPlaylistDetail.dialog.preview';
  const count = 'smartPlaylistDetail.dialog.previewMatchCount';
  const limit = 'smartPlaylistDetail.dialog.limit';

  it('previews and saves the same unsaved any-mode draft', async () => {
    await typeInto(placeholders(VALUE)[0], 'rock');
    await choose(1, 0, 'any');
    await choose(1, 1, 'title');
    await typeInto(labelled(limit), '18');
    await press(preview);
    expect(document.body.textContent).toContain(count);
    expect(server.create).not.toHaveBeenCalled();
    const draft = server.preview.mock.calls[0][0];
    expect(draft).toMatchObject({ match_mode: 'any', limit: 18, order_by: 'title' });
    await press(CREATE);
    expect(server.create.mock.calls[0][0]).toMatchObject(draft);
  });

  it('rejects invalid limits without converting them to blank or truncating them', async () => {
    for (const value of ['0', '-1', '1.5', '1000001']) {
      await typeInto(labelled(limit), value);
      await press(preview);
      await press(CREATE);
      expect(document.body.textContent).toContain('smartPlaylistDetail.errors.invalidLimit');
    }
    expect(server.preview).not.toHaveBeenCalled();
    expect(server.create).not.toHaveBeenCalled();
    await typeInto(labelled(limit), '');
    await press(preview);
    expect(server.preview.mock.calls[0][0].limit).toBeNull();
  });

  it('drops stale counts on edits and failures and ignores late results', async () => {
    let finish!: () => void;
    server.preview.mockImplementationOnce(() => new Promise(resolve => {
      finish = () => resolve({ data: { total_count: 41 } });
    }));
    await press(preview);
    await typeInto(placeholders(VALUE)[0], 'rock');
    await act(async () => finish());
    expect(document.body.textContent).not.toContain(count);
    await press(preview);
    expect(document.body.textContent).toContain(count);
    await typeInto(labelled(limit), '3');
    expect(document.body.textContent).not.toContain(count);
    await press(preview);
    server.preview.mockRejectedValueOnce(new Error('offline'));
    await press(preview);
    expect(document.body.textContent).not.toContain(count);
    expect(document.body.textContent).toContain('smartPlaylistDetail.errors.previewFailed');
  });

  it('resets incompatible edit operators and shows failed saves as errors', async () => {
    const { default: Detail } = await import('./SmartPlaylistDetailPage');
    const playlist = { id: 8, name: 'Mix', rules: [{ field: 'genre', operator: 'contains', value: 'rock' }],
      match_mode: 'all', order_by: 'title', limit: 5, color: '#123456' };
    server.getTracks.mockResolvedValue({ data: { playlist, data: [], next: null } });
    server.get.mockResolvedValue({ data: playlist });
    server.update.mockRejectedValue(new Error('offline'));
    await act(async () => {
      root.render(createElement(MemoryRouter, null, createElement(Detail, { setCurrentAudio: vi.fn() })));
    });
    await act(async () => button('smartPlaylistDetail.actions.editRules').click());
    const field = [...document.querySelectorAll<HTMLElement>('[role="dialog"] [role="combobox"]')]
      .find(node => node.textContent?.includes('genre') || node.textContent?.includes('Genre'))!;
    await act(async () => { field.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 })); });
    await act(async () => options().find(option => option.dataset.value === 'duration')!.click());
    await press(preview);
    expect(server.preview.mock.calls[0][0].rules[0]).toMatchObject({ field: 'duration', operator: 'greater_than', value: '' });
    await press('smartPlaylistDetail.actions.saveRules');
    expect(document.querySelector('.MuiAlert-standardError')?.textContent).toContain('smartPlaylistDetail.errors.saveRulesFailed');
  });

  it('sends a rule that needs no value', async () => {
    await choose(0, OPERATOR_SELECT, 'is_not_set');
    await press(CREATE);

    expect(submittedRules()).toEqual([expect.objectContaining({ field: 'genre', operator: 'is_not_set' })]);
  });

  it('sends every rule of a mixed set', async () => {
    await typeInto(placeholders(VALUE)[0], 'rock');
    await press(ADD_RULE);
    await choose(1, OPERATOR_SELECT, 'is_not_set');
    await press(CREATE);

    expect(submittedRules().map((rule: { operator: string }) => rule.operator)).toEqual(['contains', 'is_not_set']);
  });

  it('shows the refusal of an unfinished rule and no success', async () => {
    server.create.mockRejectedValue({ response: { data: { rules: { 0: { value: ['value_required'] } } } } });
    await press(CREATE);

    expect(submittedRules()).toEqual([expect.objectContaining({ field: 'genre', operator: 'contains', value: '' })]);
    expect(document.body.textContent).toContain(VALUE_REQUIRED);
    expect(document.body.textContent).not.toContain(CREATED);
  });

  it('creates an unrestricted playlist only once every rule is removed', async () => {
    await act(async () => document.querySelector<HTMLElement>('[role="dialog"] [aria-label="common.remove"]')!.click());
    // Mode and sort remain after the last field and operator selectors are removed.
    expect(document.querySelectorAll('[role="dialog"] [role="combobox"]')).toHaveLength(2);
    expect(placeholders(VALUE)).toHaveLength(0);
    await press(CREATE);

    expect(submittedRules()).toEqual([]);
  });

  it('offers a field only the operators that fit it, with both bounds of a range', async () => {
    await choose(0, FIELD_SELECT, 'duration');
    await openSelect(0, OPERATOR_SELECT);
    expect(options().map((option) => option.dataset.value)).toEqual(NUMERIC_OPERATORS);
    await act(async () => options().find((option) => option.dataset.value === 'between')!.click());

    await typeInto(placeholders(VALUE)[0], '60');
    await typeInto(placeholders(SECOND_VALUE)[0], '180');
    await press(CREATE);

    expect(submittedRules()).toEqual([{ field: 'duration', operator: 'between', value: '60', value_2: '180' }]);
  });
});
