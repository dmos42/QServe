import { ed25519 } from '@noble/curves/ed25519';
import { describe, expect, it } from 'vitest';
import { base64ToBytes, bytesToBase64, deriveVaultKey, decryptBytes, decryptJson, encryptBytes, encryptJson, publicKeyId, randomBytes, verifySignedPayload } from '../src/lib/crypto';
import { canonicalize } from '../src/lib/canonical';

describe('vault cryptography', () => {
  it('round-trips encrypted bytes and rejects tampering', async () => {
    const key = await deriveVaultKey('correct horse', bytesToBase64(randomBytes(16)), 1_000);
    const payload = await encryptBytes(key, new TextEncoder().encode('secret'));
    expect(new TextDecoder().decode(await decryptBytes(key, payload))).toBe('secret');
    const tampered = { ...payload, data: bytesToBase64(base64ToBytes(payload.data).map((byte, index) => index === 0 ? byte ^ 1 : byte)) };
    await expect(decryptBytes(key, tampered)).rejects.toThrow();
  });

  it('rejects a wrong password and round-trips canonical JSON', async () => {
    const salt = bytesToBase64(randomBytes(16));
    const key = await deriveVaultKey('password-one', salt, 1_000);
    const other = await deriveVaultKey('password-two', salt, 1_000);
    const payload = await encryptJson(key, { text: 'valeur', number: 1.0 });
    expect(await decryptJson(key, payload)).toEqual({ text: 'valeur', number: 1 });
    await expect(decryptJson(other, payload)).rejects.toThrow();
  });

  it('verifies Ed25519 signatures over the shared canonical bytes', () => {
    const privateKey = Uint8Array.from({ length: 32 }, (_, index) => index);
    const publicKey = ed25519.getPublicKey(privateKey);
    const encodedPublicKey = bytesToBase64(publicKey);
    const payload = { z: 1.0, a: [0.1, 'é'] };
    const signature = bytesToBase64(ed25519.sign(new TextEncoder().encode(canonicalize(payload)), privateKey));
    expect(verifySignedPayload(encodedPublicKey, payload, signature)).toBe(true);
    expect(verifySignedPayload(encodedPublicKey, { ...payload, z: 2 }, signature)).toBe(false);
    expect(publicKeyId(encodedPublicKey)).toMatch(/^[0-9a-f]{64}$/);
    expect(verifySignedPayload(encodedPublicKey, payload, 'not-a-signature')).toBe(false);
  });
});
