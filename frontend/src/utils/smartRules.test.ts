import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import i18next, { type TFunction } from 'i18next';
import { describe, expect, it } from 'vitest';
import { applicableOperators, choiceLabel, operatorTakesSecondValue, operatorTakesValue, ruleWithField } from './smartRules';

const CHOICES = {
  fields: [],
  operators: [],
  order_by_options: [],
  field_types: { genre: 'text', album: 'text', duration: 'numeric' },
  operator_groups: { text: ['contains', 'is_not_set'], numeric: ['greater_than', 'between'] },
};

describe('smart playlist rule rows', () => {
  it.each([
    ['is_set', false],
    ['is_not_set', false],
    ['is_true', false],
    ['is_false', false],
    ['contains', true],
    ['between', true],
  ])('%s takes a value: %s', (operator, takesValue) => {
    expect(operatorTakesValue(operator)).toBe(takesValue);
  });

  it('asks for a second value only for a range', () => {
    expect(operatorTakesSecondValue('between')).toBe(true);
    expect(operatorTakesSecondValue('greater_than')).toBe(false);
  });

  it('lists the operators of the field type, and none before the choices load', () => {
    expect(applicableOperators(CHOICES, 'duration')).toEqual(['greater_than', 'between']);
    expect(applicableOperators(CHOICES, 'unknown')).toEqual([]);
    expect(applicableOperators(null, 'duration')).toEqual([]);
  });

  it('keeps the operator and value when the new field has that operator', () => {
    const rule = { field: 'genre', operator: 'contains', value: 'rock' };
    expect(ruleWithField(CHOICES, rule, 'album')).toEqual({ field: 'album', operator: 'contains', value: 'rock' });
  });

  it('starts over when the new field lacks the operator', () => {
    const rule = { field: 'genre', operator: 'contains', value: 'rock' };
    expect(ruleWithField(CHOICES, rule, 'duration')).toEqual({
      field: 'duration',
      operator: 'greater_than',
      value: '',
      value_2: '',
    });
  });
});

const LANGUAGES = ['en', 'ro'];
const SERVER_MODEL = readFileSync(resolve(__dirname, '../../../backend/playlist/models_smart.py'), 'utf8');
const localeFile = (language: string) =>
  JSON.parse(readFileSync(resolve(__dirname, `../../public/locales/${language}/translation.json`), 'utf8'));

/** The values the server offers in one of its choice lists, read from where it defines them. */
const serverValues = (listName: string): string[] => {
  const list = SERVER_MODEL.split(`${listName} = [`)[1].split('\n    ]')[0];
  return [...list.matchAll(/\(('(-?\w+)'|RATING_FIELD), /g)].map((match) => match[2] ?? 'rating');
};
const translatorFor = async (language: string): Promise<TFunction> => {
  const instance = i18next.createInstance();
  await instance.init({ lng: language, resources: { [language]: { translation: localeFile(language) } } });
  return instance.t;
};

describe('naming rule choices in the reader\'s language', () => {
  it.each([
    ['fields', 'FIELD_CHOICES', 12],
    ['operators', 'OPERATOR_CHOICES', 19],
    ['orderBy', 'ORDER_BY_CHOICES', 19],
  ] as const)('has a text in both languages for every one of the server\'s %s', (kind, listName, howMany) => {
    const values = serverValues(listName);

    expect(values).toHaveLength(howMany);
    for (const language of LANGUAGES) {
      expect(Object.keys(localeFile(language).smartRules[kind]).sort()).toEqual([...values].sort());
    }
  });

  it('names a choice by its value, whatever label the server sent', async () => {
    const romanian = await translatorFor('ro');
    const english = await translatorFor('en');
    const choice = { value: 'not_contains', label: 'Does not contain' };

    expect(choiceLabel(romanian, 'operators', choice)).toBe('Nu conține');
    expect(choiceLabel(english, 'operators', choice)).toBe('Does not contain');
    expect(choiceLabel(romanian, 'orderBy', { value: '-play_count', label: 'x' })).toBe(
      'Număr de redări (cele mai redate)',
    );
  });

  it('keeps the server\'s label for a choice the app has no text for', async () => {
    const romanian = await translatorFor('ro');

    expect(choiceLabel(romanian, 'fields', { value: 'bpm', label: 'Tempo' })).toBe('Tempo');
  });
});
