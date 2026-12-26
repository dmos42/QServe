import { ed25519 } from '@noble/curves/ed25519';
import { sha256 } from '@noble/hashes/sha2';
import { bytesToHex } from '@noble/hashes/utils';
import type { EncryptedPayload, JsonValue } from '../types';
import { canonicalize } from './canonical';

export const VAULT_ITERATIONS = 600_000;

export function randomBytes(length: number): Uint8Array<ArrayBuffer> {
  const value = new Uint8Array(new ArrayBuffer(length));
  crypto.getRandomValues(value);
  return value;
}

function bufferSource(value: Uint8Array): Uint8Array<ArrayBuffer> {
  return Uint8Array.from(value);
}

export function bytesToBase64(value: Uint8Array): string {
  let binary = '';
  for (let index = 0; index < value.length; index += 0x8000) {
    binary += String.fromCharCode(...value.subarray(index, index + 0x8000));
  }
  return btoa(binary);
}

export function base64ToBytes(value: string): Uint8Array<ArrayBuffer> {
  const binary = atob(value);
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

export async function deriveVaultKey(password: string, salt: string, iterations = VAULT_ITERATIONS): Promise<CryptoKey> {
  const material = await crypto.subtle.importKey('raw', new TextEncoder().encode(password), 'PBKDF2', false, ['deriveKey']);
  return crypto.subtle.deriveKey(
    { name: 'PBKDF2', hash: 'SHA-256', salt: bufferSource(base64ToBytes(salt)), iterations },
    material,
    { name: 'AES-GCM', length: 256 },
    false,
    ['encrypt', 'decrypt'],
  );
}

export async function encryptBytes(key: CryptoKey, value: Uint8Array): Promise<EncryptedPayload> {
  const iv = randomBytes(12);
  const encrypted = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, bufferSource(value));
  return { version: 1, iv: bytesToBase64(iv), data: bytesToBase64(new Uint8Array(encrypted)) };
}

export async function decryptBytes(key: CryptoKey, payload: EncryptedPayload): Promise<Uint8Array> {
  if (payload.version !== 1) throw new Error('Unsupported encryption version');
  const decrypted = await crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: bufferSource(base64ToBytes(payload.iv)) },
    key,
    bufferSource(base64ToBytes(payload.data)),
  );
  return new Uint8Array(decrypted);
}

export async function encryptJson(key: CryptoKey, value: unknown): Promise<EncryptedPayload> {
  return encryptBytes(key, new TextEncoder().encode(canonicalize(value as JsonValue)));
}

export async function decryptJson<T>(key: CryptoKey, payload: EncryptedPayload): Promise<T> {
  const decrypted = await decryptBytes(key, payload);
  return JSON.parse(new TextDecoder().decode(decrypted)) as T;
}

export function verifySignedPayload(publicKey: string, payload: unknown, signature: string): boolean {
  try {
    return ed25519.verify(
      base64ToBytes(signature),
      new TextEncoder().encode(canonicalize(payload as JsonValue)),
      base64ToBytes(publicKey),
    );
  } catch {
    return false;
  }
}

export function publicKeyId(publicKey: string): string {
  return bytesToHex(sha256(base64ToBytes(publicKey)));
}
