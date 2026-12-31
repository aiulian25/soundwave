// What a smart playlist rule row may hold, shared by the create dialog and the rule editor.
// The server stays the judge of a rule (playlist/smart_rules.py); this only shapes the form.

import type { TFunction } from 'i18next';
import type { SmartPlaylistChoices } from '../types';

const VALUELESS_OPERATORS = ['is_true', 'is_false', 'is_set', 'is_not_set'];
const RANGE_OPERATOR = 'between';

type ChoiceKind = 'fields' | 'operators' | 'orderBy';
interface Choice {
  value: string;
  label: string;
}

/** A choice's name in the reader's language, found by its stable value. One the app has no text for keeps the server's label. */
export const choiceLabel = (t: TFunction, kind: ChoiceKind, choice: Choice): string =>
  t(`smartRules.${kind}.${choice.value}`, { defaultValue: choice.label });

export interface RuleDraft {
  field: string;
  operator: string;
  value: string;
  value_2?: string;
}

export const operatorTakesValue = (operator: string): boolean => !VALUELESS_OPERATORS.includes(operator);

export const operatorTakesSecondValue = (operator: string): boolean => operator === RANGE_OPERATOR;

export function applicableOperators(choices: SmartPlaylistChoices | null, field: string): string[] {
  if (!choices) return [];
  return choices.operator_groups[choices.field_types[field]] || [];
}

/** The rule on another field. An operator that field lacks gives way to its first one, and the values go with it. */
export function ruleWithField<Rule extends RuleDraft>(
  choices: SmartPlaylistChoices | null,
  rule: Rule,
  field: string,
): Rule {
  const operators = applicableOperators(choices, field);
  const operatorStillFits = operators.includes(rule.operator) || operators.length === 0;
  if (operatorStillFits) return { ...rule, field };
  return { ...rule, field, operator: operators[0], value: '', value_2: '' };
}
