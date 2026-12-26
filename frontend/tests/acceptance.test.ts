import { describe, expect, it } from 'vitest';
import { evaluateAcceptance, evaluateExpression, validateExpression } from '../src/lib/acceptance';

describe('acceptance expressions', () => {
  it('evaluates boolean operators without skipping the right-hand side', () => {
    expect(evaluateExpression('value >= 2 and value < 4', 3)).toBe(true);
    expect(evaluateExpression('value >= 2 and value < 4', 5)).toBe(false);
    expect(() => evaluateExpression('false and (1 / 0 > 0)', 1)).toThrow();
    expect(() => evaluateExpression('true or (1 % 0 > 0)', 1)).toThrow();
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
});
