import { ed25519 } from '@noble/curves/ed25519';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { LocalResult, OfflineGrant, PublicKey, User } from '../src/types';
import { canonicalize } from '../src/lib/canonical';
import {
  bytesToBase64,
  deriveVaultKey,
  encryptJson,
  publicKeyId,
} from '../src/lib/crypto';
import { QServeDatabase } from '../src/lib/db';
import { SessionManager } from '../src/lib/session';

const privateKey = Uint8Array.from({ length: 32 }, (_, index) => index);
const publicKey: PublicKey = {
  algorithm: 'Ed25519',
  key_id: publicKeyId(bytesToBase64(ed25519.getPublicKey(privateKey))),
  value: bytesToBase64(ed25519.getPublicKey(privateKey)),
};
const deviceId = 'shared-device-0001';
const issuedAt = Date.parse('2026-01-01T00:00:00.000Z');
const expiresAt = issuedAt + 168 * 60 * 60 * 1000;

function user(id: string, username: string): User {
  return {
    id,
    username,
    display_name: username,
    language: 'en',
    is_external: false,
    expires_at: null,
    roles: [],
    mfa_enabled: false,
  };
}

function sign(payload: unknown): string {
  return bytesToBase64(ed25519.sign(new TextEncoder().encode(canonicalize(payload as never)), privateKey));
}

function grantFor(account: User, expires = expiresAt): OfflineGrant {
  const payload = {
    grant_id: `grant-${account.username}`,
    user: account,
    device_id: deviceId,
    offline_allowed: true,
    issued_at: new Date(issuedAt).toISOString(),
    expires_at: new Date(expires).toISOString(),
    server_time: new Date(issuedAt).toISOString(),
    key_id: publicKey.key_id,
  };
  return { payload, signature: sign(payload) };
}

async function saveVault(account: User, password: string): Promise<CryptoKey> {
  const key = await deriveVaultKey(password, bytesToBase64(new TextEncoder().encode(`salt-${account.username}`)), 1_000);
  const grant = grantFor(account);
  await db.saveVault({
    id: `${account.username}:${deviceId}`,
    username: account.username,
    deviceId,
    salt: bytesToBase64(new TextEncoder().encode(`salt-${account.username}`)),
    iterations: 1_000,
    encryptedGrant: await encryptJson(key, grant),
    encryptedRefreshToken: await encryptJson(key, `refresh-${account.username}`),
    publicKey,
    publicKeys: [publicKey],
  });
  return key;
}

function resultFor(account: User, value: string): LocalResult {
  return {
    cacheId: `${account.id}:result`,
    protocolId: 'protocol-shared',
    stepKey: 'visual',
    version: 1,
    value,
    acceptanceStatus: 'conformant',
    correctionReason: null,
    eventId: `event-${account.id}`,
    serverId: null,
    synced: false,
    conflict: false,
    cancelled: false,
  };
}

let db: QServeDatabase;

beforeEach(async () => {
  const initial = new QServeDatabase();
  await initial.delete();
  db = new QServeDatabase();
  await db.open();
});

afterEach(async () => {
  vi.restoreAllMocks();
  await db.delete();
});

describe('offline session expiration and shared devices', () => {
  it('accepts a grant before seven days and rejects it at expiration', async () => {
    const account = user('user-operator', 'operator');
    await saveVault(account, 'operator-password');
    const now = vi.spyOn(Date, 'now').mockReturnValue(issuedAt + 167 * 60 * 60 * 1000);
    const session = new SessionManager(db, 'http://qserve.test', deviceId);

    await session.loginOffline(account.username, 'operator-password');
    expect(session.requireUser().id).toBe(account.id);
    await session.logout(false);

    now.mockReturnValue(expiresAt);
    await expect(session.loginOffline(account.username, 'operator-password')).rejects.toThrow('Offline grant expired');
  });

  it('isolates vaults and results between users on one shared device', async () => {
    const first = user('user-first', 'first');
    const second = user('user-second', 'second');
    const firstKey = await saveVault(first, 'first-password');
    const secondKey = await saveVault(second, 'second-password');
    await db.saveResult(firstKey, first.id, deviceId, resultFor(first, 'first-result'));
    await db.saveResult(secondKey, second.id, deviceId, resultFor(second, 'second-result'));
    vi.spyOn(Date, 'now').mockReturnValue(issuedAt + 60 * 60 * 1000);
    const firstSession = new SessionManager(db, 'http://qserve.test', deviceId);
    await firstSession.loginOffline(first.username, 'first-password');

    await firstSession.logout(true);

    expect(await db.getVault(first.username, deviceId)).toBeUndefined();
    expect(await db.getVault(second.username, deviceId)).toBeDefined();
    expect(await db.listResults(firstKey, first.id, deviceId, 'protocol-shared')).toHaveLength(0);
    expect(await db.listResults(secondKey, second.id, deviceId, 'protocol-shared')).toHaveLength(1);
    const secondSession = new SessionManager(db, 'http://qserve.test', deviceId);
    await expect(secondSession.loginOffline(second.username, 'first-password')).rejects.toThrow();
    await secondSession.loginOffline(second.username, 'second-password');
    const records = await db.listResults(secondSession.requireKey(), second.id, deviceId, 'protocol-shared');
    expect(records.map((record) => record.value)).toEqual(['second-result']);
  });
});
