import Dexie, { type Table } from 'dexie';
import type { EncryptedPayload, LocalResult, PublicKey, SignedPackage, SyncEvent, SyncReceipt, User } from '../types';
import { ZERO_HASH } from './canonical';
import { decryptBytes, decryptJson, encryptBytes, encryptJson } from './crypto';

interface VaultRecord {
  id: string;
  username: string;
  deviceId: string;
  salt: string;
  iterations: number;
  encryptedGrant: EncryptedPayload;
  encryptedRefreshToken: EncryptedPayload;
  publicKey: PublicKey;
  publicKeys?: PublicKey[];
}

interface PackageRecord {
  packageId: string;
  protocolId: string;
  userId: string;
  deviceId: string;
  expiresAt: string;
  encrypted: EncryptedPayload;
}

interface OutboxRecord {
  eventId: string;
  batchId: string;
  userId: string;
  deviceId: string;
  status: 'pending' | 'sent' | 'conflict' | 'cancelled';
  sequence: number;
  chainHash: string;
  encrypted: EncryptedPayload;
}

interface ResultRecord {
  cacheId: string;
  protocolId: string;
  userId: string;
  deviceId: string;
  stepKey: string;
  version: number;
  serverId: string | null;
  synced: boolean;
  conflict: boolean;
  encrypted: EncryptedPayload;
}

interface AttachmentRecord {
  attachmentId: string;
  protocolId: string;
  userId: string;
  deviceId: string;
  resultEventId: string;
  originalName: string;
  mediaType: string;
  size: number;
  sha256: string;
  status: 'pending' | 'sent' | 'conflict';
  encrypted: EncryptedPayload;
}

interface ReceiptRecord {
  batchId: string;
  userId: string;
  deviceId: string;
  status: string;
  createdAt: string;
  encrypted: EncryptedPayload;
}

interface MetaRecord { key: string; value: string }

export interface NewAttachment {
  attachmentId: string;
  protocolId: string;
  resultEventId: string;
  originalName: string;
  mediaType: string;
  size: number;
  sha256: string;
}

export class QServeDatabase extends Dexie {
  vault!: Table<VaultRecord, string>;
  packages!: Table<PackageRecord, string>;
  outbox!: Table<OutboxRecord, string>;
  results!: Table<ResultRecord, string>;
  attachments!: Table<AttachmentRecord, string>;
  receipts!: Table<ReceiptRecord, string>;
  meta!: Table<MetaRecord, string>;

  constructor() {
    super('qserve');
    this.version(1).stores({
      vault: 'id,username,deviceId',
      packages: 'packageId,protocolId,userId,deviceId,expiresAt,[userId+deviceId]',
      outbox: 'eventId,batchId,userId,deviceId,status,sequence,[userId+deviceId],[batchId+status]',
      results: 'cacheId,protocolId,userId,stepKey,version,serverId,synced,conflict,[userId+protocolId]',
      attachments: 'attachmentId,protocolId,userId,resultEventId,status',
      receipts: 'batchId,userId,deviceId,status,createdAt,[userId+deviceId]',
      meta: 'key',
    });
    this.version(2).stores({
      results: 'cacheId,protocolId,userId,deviceId,stepKey,version,serverId,synced,conflict,[userId+deviceId+protocolId]',
      attachments: 'attachmentId,protocolId,userId,deviceId,resultEventId,status,[userId+deviceId]',
    });
  }

  async saveVault(record: VaultRecord): Promise<void> { await this.vault.put(record); }
  async getVault(username: string, deviceId: string): Promise<VaultRecord | undefined> {
    return this.vault.get(`${username.toLowerCase()}:${deviceId}`);
  }

  async savePackage(key: CryptoKey, userId: string, deviceId: string, signed: SignedPackage): Promise<void> {
    await this.packages.put({
      packageId: signed.payload.package_id,
      protocolId: signed.payload.protocol.id,
      userId,
      deviceId,
      expiresAt: signed.payload.expires_at,
      encrypted: await encryptJson(key, signed),
    });
  }

  async listPackages(key: CryptoKey, userId: string, deviceId: string): Promise<SignedPackage[]> {
    const records = await this.packages.where({ userId, deviceId }).toArray();
    return Promise.all(records.map(async (record) => decryptJson<SignedPackage>(key, record.encrypted)));
  }

  private metaKey(userId: string, deviceId: string, name: string): string { return `${userId}:${deviceId}:${name}`; }
  private async getMeta(userId: string, deviceId: string, name: string): Promise<string | undefined> {
    return (await this.meta.get(this.metaKey(userId, deviceId, name)))?.value;
  }
  private async setMeta(userId: string, deviceId: string, name: string, value: string): Promise<void> {
    await this.meta.put({ key: this.metaKey(userId, deviceId, name), value });
  }

  async getChainHash(userId: string, deviceId: string): Promise<string> {
    return (await this.getMeta(userId, deviceId, 'chainHash')) ?? ZERO_HASH;
  }
  async getServerHash(userId: string, deviceId: string): Promise<string> {
    return (await this.getMeta(userId, deviceId, 'serverHash')) ?? ZERO_HASH;
  }
  async setServerHash(userId: string, deviceId: string, value: string): Promise<void> {
    await this.setMeta(userId, deviceId, 'serverHash', value);
  }
  async getLocalStatus(userId: string, deviceId: string, protocolId: string, fallback: string): Promise<string> {
    return (await this.getMeta(userId, deviceId, `status:${protocolId}`)) ?? fallback;
  }
  async setLocalStatus(userId: string, deviceId: string, protocolId: string, value: string): Promise<void> {
    await this.setMeta(userId, deviceId, `status:${protocolId}`, value);
  }

  async appendOutbox(key: CryptoKey, userId: string, deviceId: string, event: SyncEvent): Promise<OutboxRecord> {
    const encrypted = await encryptJson(key, event);
    return this.transaction('rw', this.outbox, this.meta, async () => {
      const sequence = Number(await this.getMeta(userId, deviceId, 'sequence') ?? 0) + 1;
      let batchId = await this.getMeta(userId, deviceId, 'openBatchId');
      if (!batchId) {
        batchId = crypto.randomUUID();
        await this.setMeta(userId, deviceId, 'openBatchId', batchId);
      }
      const count = await this.outbox.where({ batchId }).filter((record) => record.status === 'pending' || record.status === 'conflict').count();
      if (count >= 100) throw new Error('Open batch is full');
      const record: OutboxRecord = {
        eventId: event.id,
        batchId,
        userId,
        deviceId,
        status: 'pending',
        sequence,
        chainHash: event.client_hash,
        encrypted,
      };
      await this.outbox.put(record);
      await this.setMeta(userId, deviceId, 'sequence', String(sequence));
      await this.setMeta(userId, deviceId, 'chainHash', event.client_hash);
      return record;
    });
  }

  async getOutbox(key: CryptoKey, userId: string, deviceId: string, batchId?: string): Promise<Array<OutboxRecord & { event: SyncEvent }>> {
    const query = this.outbox.where({ userId, deviceId });
    const records = await query.toArray();
    const filtered = records.filter((record) => record.status === 'pending' || record.status === 'conflict').filter((record) => !batchId || record.batchId === batchId).sort((a, b) => a.sequence - b.sequence);
    return Promise.all(filtered.map(async (record) => ({ ...record, event: await decryptJson<SyncEvent>(key, record.encrypted) })));
  }

  async setOutboxStatus(userId: string, deviceId: string, eventIds: string[], status: OutboxRecord['status'], batchId?: string): Promise<void> {
    await this.transaction('rw', this.outbox, this.meta, async () => {
      await this.outbox.where({ userId, deviceId }).modify((record) => {
        if (eventIds.includes(record.eventId)) {
          record.status = status;
          if (batchId) record.batchId = batchId;
        }
      });
      const openBatch = await this.getMeta(userId, deviceId, 'openBatchId');
      if (status === 'pending' && !openBatch && batchId) {
        await this.setMeta(userId, deviceId, 'openBatchId', batchId);
      }
      if ((status === 'sent' || status === 'cancelled') && openBatch) {
        const remaining = await this.outbox.where({ batchId: openBatch }).filter((record) => record.status === 'pending' || record.status === 'conflict').count();
        if (remaining === 0) await this.setMeta(userId, deviceId, 'openBatchId', '');
      }
    });
  }

  async saveResult(key: CryptoKey, userId: string, deviceId: string, result: LocalResult): Promise<void> {
    await this.results.put({
      cacheId: result.cacheId,
      protocolId: result.protocolId,
      userId,
      deviceId,
      stepKey: result.stepKey,
      version: result.version,
      serverId: result.serverId,
      synced: result.synced,
      conflict: result.conflict,
      encrypted: await encryptJson(key, result),
    });
  }

  async listResults(key: CryptoKey, userId: string, deviceId: string, protocolId: string): Promise<LocalResult[]> {
    const records = await this.results.where({ userId, deviceId, protocolId }).toArray();
    return Promise.all(records.map(async (record) => decryptJson<LocalResult>(key, record.encrypted)));
  }

  async saveAttachment(key: CryptoKey, userId: string, deviceId: string, value: NewAttachment, bytes: Uint8Array): Promise<void> {
    await this.attachments.put({
      ...value,
      userId,
      deviceId,
      status: 'pending',
      encrypted: await encryptBytes(key, bytes),
    });
  }

  async listAttachments(userId: string, deviceId: string, status?: string): Promise<AttachmentRecord[]> {
    const records = await this.attachments.where({ userId, deviceId }).toArray();
    return records.filter((record) => !status || record.status === status);
  }

  async attachmentBytes(key: CryptoKey, record: AttachmentRecord): Promise<Uint8Array> {
    return decryptBytes(key, record.encrypted);
  }

  async setAttachmentStatus(userId: string, deviceId: string, attachmentId: string, status: AttachmentRecord['status']): Promise<void> {
    await this.attachments.where({ userId, deviceId }).modify((record) => {
      if (record.attachmentId === attachmentId) record.status = status;
    });
  }

  async saveReceipt(key: CryptoKey, userId: string, deviceId: string, receipt: SyncReceipt): Promise<void> {
    await this.receipts.put({
      batchId: receipt.batch_id,
      userId,
      deviceId,
      status: receipt.status,
      createdAt: receipt.server_time,
      encrypted: await encryptJson(key, receipt),
    });
  }

  async setChainHash(userId: string, deviceId: string, value: string): Promise<void> {
    await this.setMeta(userId, deviceId, 'chainHash', value);
  }

  async replaceOutbox(key: CryptoKey, record: OutboxRecord, event: SyncEvent): Promise<void> {
    await this.outbox.put({ ...record, chainHash: event.client_hash, encrypted: await encryptJson(key, event) });
  }

  async listReceipts(key: CryptoKey, userId: string, deviceId: string): Promise<SyncReceipt[]> {
    const records = await this.receipts.where({ userId, deviceId }).toArray();
    return Promise.all(records.map(async (record) => decryptJson<SyncReceipt>(key, record.encrypted)));
  }

  async clearUserData(user: User, deviceId: string): Promise<void> {
    const userId = user.id;
    await this.transaction('rw', this.tables, async () => {
      await this.vault.delete(`${user.username.toLowerCase()}:${deviceId}`);
      await this.packages.where({ userId, deviceId }).delete();
      await this.outbox.where({ userId, deviceId }).delete();
      await this.results.where({ userId, deviceId }).delete();
      await this.attachments.where({ userId, deviceId }).delete();
      await this.receipts.where({ userId, deviceId }).delete();
      const keys = await this.meta.toCollection().primaryKeys();
      await this.meta.bulkDelete(keys.filter((key) => key.startsWith(`${userId}:${deviceId}:`)));
    });
  }
}

export type { VaultRecord, OutboxRecord, AttachmentRecord };
