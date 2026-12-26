import { sha256 } from '@noble/hashes/sha2';
import { bytesToHex, hexToBytes, utf8ToBytes } from '@noble/hashes/utils';
import type { JsonValue } from '../types';

export const ZERO_HASH = '0'.repeat(64);
const MAX_SAFE_INTEGER = Number.MAX_SAFE_INTEGER;

function fixed17(value: number): string {
  const text = value.toPrecision(17);
  const match = /^(-?)(\d+)(?:\.(\d+))?[eE]([+-]?\d+)$/.exec(text);
  if (!match) {
    return text.includes('.') ? text.replace(/0+$/, '').replace(/\.$/, '') : text;
  }
  const [, sign, integer, fraction = '', exponentText] = match;
  const digits = integer + fraction;
  const position = 1 + Number(exponentText);
  let result: string;
  if (position <= 0) result = `0.${'0'.repeat(-position)}${digits}`;
  else if (position >= digits.length) result = digits + '0'.repeat(position - digits.length);
  else result = `${digits.slice(0, position)}.${digits.slice(position)}`;
  if (result.includes('.')) result = result.replace(/0+$/, '').replace(/\.$/, '');
  return sign + result;
}

function canonicalNumber(value: number): string {
  if (!Number.isFinite(value)) throw new Error('Non-finite numbers cannot be canonicalized');
  if (value === 0) return '0';
  if (Number.isSafeInteger(value)) return String(value);
  if (Number.isInteger(value) && Math.abs(value) > MAX_SAFE_INTEGER) return fixed17(value);
  return fixed17(value);
}

function compareCodePoints(left: string, right: string): number {
  const a = Array.from(left);
  const b = Array.from(right);
  const length = Math.min(a.length, b.length);
  for (let index = 0; index < length; index += 1) {
    const difference = a[index].codePointAt(0)! - b[index].codePointAt(0)!;
    if (difference !== 0) return difference;
  }
  return a.length - b.length;
}

export function canonicalize(value: JsonValue): string {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') {
    return JSON.stringify(value);
  }
  if (typeof value === 'number') return canonicalNumber(value);
  if (Array.isArray(value)) return `[${value.map((item) => canonicalize(item)).join(',')}]`;
  if (typeof value === 'object') {
    return `{${Object.keys(value).sort(compareCodePoints).map((key) => `${JSON.stringify(key)}:${canonicalize(value[key])}`).join(',')}}`;
  }
  throw new Error('Unsupported canonical value');
}

export function sha256Hex(value: string | Uint8Array): string {
  return bytesToHex(sha256(typeof value === 'string' ? utf8ToBytes(value) : value));
}

export function chainHash(previousHash: string, value: JsonValue): string {
  const previous = hexToBytes(previousHash);
  const canonical = utf8ToBytes(canonicalize(value));
  const joined = new Uint8Array(previous.length + canonical.length);
  joined.set(previous);
  joined.set(canonical, previous.length);
  return sha256Hex(joined);
}

export function canonicalDate(value: Date | string): string {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) throw new Error('Invalid date');
  const iso = date.toISOString();
  if (date.getUTCMilliseconds() === 0) return iso.replace('.000Z', '+00:00');
  return iso.replace('Z', '000+00:00');
}

export function syncEventBody(event: Omit<import('../types').SyncEvent, 'client_hash'>): JsonValue {
  return {
    id: event.id,
    entity_type: event.entity_type,
    entity_id: event.entity_id,
    base_version: event.base_version,
    payload: event.payload,
    device_time: event.device_time,
    previous_client_hash: event.previous_client_hash,
  };
}
