import { describe, expect, it } from 'vitest';
import { validateFieldValue, validateProtocolContent } from '../src/lib/fields';
import type { JsonValue, ProtocolStep } from '../src/types';
import cases from './field-cases.json';
import templateCases from './template-cases.json';

interface FieldCase {
  name: string;
  step: ProtocolStep;
  value: JsonValue;
  allow_null?: boolean;
  valid: boolean;
}

describe('shared regulated field validation', () => {
  it('matches every backend field case', () => {
    for (const item of cases as FieldCase[]) {
      const verify = () => validateFieldValue(item.step, item.value, item.allow_null ?? false);
      if (item.valid) expect(verify, item.name).not.toThrow();
      else expect(verify, item.name).toThrow();
    }
  });

  it('matches every backend template definition case', () => {
    for (const content of templateCases.valid) expect(() => validateProtocolContent(content)).not.toThrow();
    for (const content of templateCases.invalid) expect(() => validateProtocolContent(content)).toThrow();
  });
});
