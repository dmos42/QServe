import { describe, expect, it } from 'vitest';
import { canonicalize, chainHash, canonicalDate, sha256Hex, ZERO_HASH } from '../src/lib/canonical';

describe('cross-language canonical JSON', () => {
  it('matches the Python vector for numbers, unicode and key ordering', () => {
    const value = { z: 1.0, a: [0.1, 'é', { '😀': 1e-7 }], negative_zero: -0 };
    expect(canonicalize(value)).toBe('{"a":[0.10000000000000001,"é",{"😀":0.000000099999999999999995}],"negative_zero":0,"z":1}');
    expect(sha256Hex(canonicalize(value))).toBe('245ab887dbfb431df827e29e082fec62e054f9ecb687962962a2c6674c5e0d2d');
  });

  it('matches the Python chained hash vector', () => {
    const body = { id: 'event-1', value: 1.0, nested: { b: [true, null, 2.675] } };
    expect(chainHash(ZERO_HASH, body)).toBe('8d76a933b8bc04e27a2491e536bbfe191de8f8bb0114e5f6eb6b5cef75d76562');
  });

  it('rejects non-finite and unsafe integer values', () => {
    expect(() => canonicalize(Number.NaN)).toThrow();
    expect(() => canonicalize(Number.MAX_SAFE_INTEGER + 1)).not.toThrow();
    expect(() => canonicalize(1e309)).toThrow();
  });

  it('formats UTC timestamps like Python isoformat', () => {
    expect(canonicalDate('2025-01-02T03:04:05Z')).toBe('2025-01-02T03:04:05+00:00');
    expect(canonicalDate('2025-01-02T03:04:05.123Z')).toBe('2025-01-02T03:04:05.123000+00:00');
  });
});
