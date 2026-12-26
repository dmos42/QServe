import { describe, expect, it } from 'vitest';
import { evaluateAcceptance, evaluateExpression, validateAcceptanceRule, validateExpression } from '../src/lib/acceptance';
import type { AcceptanceRule, JsonValue } from '../src/types';
import cases from './acceptance-cases.json';
import ruleCases from './acceptance-rules.json';

interface AcceptanceCase {
  expression: string;
  value: JsonValue;
  expected?: JsonValue;
  error?: boolean;
}

const acceptanceCases = cases as AcceptanceCase[];
const acceptanceRules = ruleCases as unknown as {
  valid: AcceptanceRule[];
  invalid: AcceptanceRule[];
  evaluation: { rule: AcceptanceRule; value: JsonValue; expected: string }[];
};

describe('acceptance expressions', () => {
  it('short-circuits boolean operators like the backend', () => {
    expect(evaluateExpression('value >= 2 and value < 4', 3)).toBe(true);
    expect(evaluateExpression('value >= 2 and value < 4', 5)).toBe(false);
    expect(evaluateExpression('false and (1 / 0 > 0)', 1)).toBe(false);
    expect(evaluateExpression('true or (1 % 0 > 0)', 1)).toBe(true);
    expect(evaluateAcceptance({ expression: 'value > 0 and 10 / value > 1' }, 0)).toBe('non_conformant');
    expect(evaluateAcceptance({ expression: 'value == 0 or 10 / value > 1' }, 0)).toBe('conformant');
  });

  it('uses Python-compatible rounding and arithmetic errors', () => {
    expect(evaluateExpression('round(2.5)', 1)).toBe(2);
    expect(evaluateExpression('round(3.5)', 1)).toBe(4);
    expect(evaluateExpression('round(-2.5)', 1)).toBe(-2);
    expect(evaluateExpression('round(2.675, 2)', 1)).toBe(2.67);
    expect(evaluateExpression('-5 % 3', 1)).toBe(1);
    expect(() => evaluateExpression('1 / 0', 1)).toThrow();
    expect(() => evaluateExpression('1 % 0', 1)).toThrow();
  });

  it('validates rules and maps failures to an error status', () => {
    expect(() => validateExpression('value > 0')).not.toThrow();
    expect(() => validateExpression('__import__("os")')).toThrow();
    expect(evaluateAcceptance({ operator: 'between', min: 2, max: 4 }, 3)).toBe('conformant');
    expect(evaluateAcceptance({ operator: 'between', min: 2, max: 4 }, 5)).toBe('non_conformant');
    expect(evaluateAcceptance({ operator: 'gt', value: 2 }, 'not-a-number')).toBe('error');
    expect(evaluateAcceptance({ expression: 'value > 0' }, -1)).toBe('non_conformant');
  });

  it('matches every shared backend acceptance case', () => {
    for (const item of acceptanceCases) {
      if (item.error) {
        expect(() => evaluateExpression(item.expression, item.value), item.expression).toThrow();
      } else {
        expect(evaluateExpression(item.expression, item.value), item.expression).toEqual(item.expected);
      }
    }
  });

  it('requires text on both sides of contains', () => {
    expect(evaluateAcceptance({ operator: 'contains', value: 'OK' }, 'OKAY')).toBe('conformant');
    expect(evaluateAcceptance({ operator: 'contains', value: 'OK' }, 'KO')).toBe('non_conformant');
    expect(evaluateAcceptance({ operator: 'contains', value: '1' }, 1)).toBe('error');
    expect(evaluateAcceptance({ operator: 'contains', value: 1 }, '1')).toBe('error');
  });

  it('accepts valid shared rules and rejects every malformed one', () => {
    for (const rule of acceptanceRules.valid) {
      expect(() => validateAcceptanceRule(rule), JSON.stringify(rule)).not.toThrow();
    }
    for (const rule of acceptanceRules.invalid) {
      expect(() => validateAcceptanceRule(rule), JSON.stringify(rule)).toThrow();
      expect(evaluateAcceptance(rule, 1), JSON.stringify(rule)).toBe('error');
    }
  });

  it('matches shared deep equality and JSON truthiness cases', () => {
    for (const item of acceptanceRules.evaluation) {
      expect(evaluateAcceptance(item.rule, item.value), JSON.stringify(item)).toBe(item.expected);
    }
  });
});
