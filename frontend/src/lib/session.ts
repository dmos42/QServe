import type { LoginResponse, OfflineGrant, PublicKey, User } from '../types';
import { loginRequest, refreshRequest } from './api';
import { canonicalDate } from './canonical';
import { QServeDatabase } from './db';
import { bytesToBase64, deriveVaultKey, decryptJson, encryptJson, publicKeyId, randomBytes, verifySignedPayload, VAULT_ITERATIONS } from './crypto';

export class SessionManager {
  key: CryptoKey | null = null;
  user: User | null = null;
  accessToken: string | null = null;
  refreshToken: string | null = null;
  grant: OfflineGrant | null = null;
  publicKey: PublicKey | null = null;
  publicKeys: PublicKey[] = [];
  online = false;

  constructor(public readonly db: QServeDatabase, public baseUrl: string, public readonly deviceId: string) {}

  private validatedKeys(current: PublicKey, keys?: PublicKey[]): PublicKey[] {
    const ring = keys?.length ? keys : [current];
    const ids = new Set<string>();
    for (const key of ring) {
      if (key.algorithm !== 'Ed25519' || publicKeyId(key.value) !== key.key_id || ids.has(key.key_id)) throw new Error('Signing key mismatch');
      ids.add(key.key_id);
    }
    if (!ids.has(current.key_id)) throw new Error('Current signing key is missing');
    return ring;
  }

  keyFor(keyId: string): PublicKey {
    const key = this.publicKeys.find((item) => item.key_id === keyId) ?? (this.publicKey?.key_id === keyId ? this.publicKey : null);
    if (!key) throw new Error('Unknown signing key');
    return key;
  }

  private applyLogin(login: LoginResponse, key: CryptoKey): void {
    const ring = this.validatedKeys(login.public_key, login.public_keys);
    const grantKey = ring.find((item) => item.key_id === login.offline_grant.payload.key_id);
    if (!grantKey || !verifySignedPayload(grantKey.value, login.offline_grant.payload, login.offline_grant.signature)) throw new Error('Invalid offline grant signature');
    if (login.offline_grant.payload.device_id !== this.deviceId) throw new Error('Offline grant device mismatch');
    if (login.offline_grant.payload.user.id !== login.user.id || login.offline_grant.payload.user.username !== login.user.username) throw new Error('Offline grant user mismatch');
    if (Date.parse(login.offline_grant.payload.expires_at) <= Date.now()) throw new Error('Offline grant expired');
    this.key = key;
    this.user = login.user;
    this.accessToken = login.access_token;
    this.refreshToken = login.refresh_token;
    this.grant = login.offline_grant;
    this.publicKey = login.public_key;
    this.publicKeys = ring;
  }

  async loginOnline(username: string, password: string, mfaCode?: string): Promise<void> {
    const normalized = username.toLowerCase();
    const existing = await this.db.getVault(normalized, this.deviceId);
    const login = await loginRequest(this.baseUrl, username, password, this.deviceId, mfaCode);
    let salt: string;
    let iterations: number;
    let key: CryptoKey;
    if (existing) {
      salt = existing.salt;
      iterations = existing.iterations;
      key = await deriveVaultKey(password, salt, iterations);
      await decryptJson<OfflineGrant>(key, existing.encryptedGrant);
    } else {
      salt = bytesToBase64(randomBytes(16));
      iterations = VAULT_ITERATIONS;
      key = await deriveVaultKey(password, salt, iterations);
    }
    this.applyLogin(login, key);
    if (!this.key || !this.refreshToken || !this.grant || !this.publicKey || !this.user) throw new Error('Incomplete session');
    await this.db.saveVault({
      id: `${normalized}:${this.deviceId}`,
      username: normalized,
      deviceId: this.deviceId,
      salt,
      iterations,
      encryptedGrant: await encryptJson(this.key, this.grant),
      encryptedRefreshToken: await encryptJson(this.key, this.refreshToken),
      publicKey: this.publicKey,
      publicKeys: this.publicKeys,
    });
    this.online = true;
  }

  async loginOffline(username: string, password: string): Promise<void> {
    const vault = await this.db.getVault(username, this.deviceId);
    if (!vault) throw new Error('No offline vault for this user and device');
    const key = await deriveVaultKey(password, vault.salt, vault.iterations);
    const grant = await decryptJson<OfflineGrant>(key, vault.encryptedGrant);
    const refreshToken = await decryptJson<string>(key, vault.encryptedRefreshToken);
    const ring = this.validatedKeys(vault.publicKey, vault.publicKeys);
    const grantKey = ring.find((item) => item.key_id === grant.payload.key_id);
    if (!grantKey || !verifySignedPayload(grantKey.value, grant.payload, grant.signature)) throw new Error('Invalid offline grant signature');
    if (grant.payload.device_id !== this.deviceId || grant.payload.user.username !== username.toLowerCase()) throw new Error('Offline grant scope mismatch');
    if (grant.payload.offline_allowed === false || grant.payload.user.mfa_enabled) throw new Error('Offline access is disabled for this account; use online MFA login');
    if (Date.parse(grant.payload.expires_at) <= Date.now()) throw new Error('Offline grant expired');
    this.key = key;
    this.user = grant.payload.user;
    this.refreshToken = refreshToken;
    this.grant = grant;
    this.publicKey = vault.publicKey;
    this.publicKeys = ring;
    this.accessToken = null;
    this.online = false;
  }

  async refresh(): Promise<void> {
    if (!this.refreshToken) throw new Error('No refresh token');
    const login = await refreshRequest(this.baseUrl, this.refreshToken, this.deviceId);
    if (!this.key) throw new Error('Vault is locked');
    this.applyLogin(login, this.key);
    if (!this.user || !this.grant || !this.publicKey || !this.refreshToken) throw new Error('Incomplete session');
    const vault = await this.db.getVault(this.user.username, this.deviceId);
    if (!vault) throw new Error('Vault not found');
    await this.db.saveVault({
      ...vault,
      encryptedGrant: await encryptJson(this.key, this.grant),
      encryptedRefreshToken: await encryptJson(this.key, this.refreshToken),
      publicKey: this.publicKey,
      publicKeys: this.publicKeys,
    });
    this.online = true;
  }

  async authorized<T>(operation: (token: string) => Promise<T>): Promise<T> {
    if (this.accessToken) {
      try {
        return await operation(this.accessToken);
      } catch (error) {
        if (!(error instanceof Object && 'status' in error && error.status === 401)) throw error;
      }
    }
    await this.refresh();
    if (!this.accessToken) throw new Error('No access token');
    return operation(this.accessToken);
  }

  requireKey(): CryptoKey {
    if (!this.key) throw new Error('Vault is locked');
    return this.key;
  }

  requireUser(): User {
    if (!this.user) throw new Error('Authentication required');
    return this.user;
  }

  serverTime(): string { return canonicalDate(new Date()); }

  async logout(clearLocal = true): Promise<void> {
    const user = this.user;
    if (clearLocal && user) await this.db.clearUserData(user, this.deviceId);
    this.key = null;
    this.user = null;
    this.accessToken = null;
    this.refreshToken = null;
    this.grant = null;
    this.publicKey = null;
    this.publicKeys = [];
    this.online = false;
  }
}
