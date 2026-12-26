import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import type { LocalResult, SyncEvent, User } from '../src/types';
import { chainHash, syncEventBody, ZERO_HASH } from '../src/lib/canonical';
import { bytesToBase64, deriveVaultKey } from '../src/lib/crypto';
import { QServeDatabase } from '../src/lib/db';

const user: User = {
  id: 'user-1', username: 'operator', display_name: 'Operator', language: 'fr', is_external: false, expires_at: null, roles: [],
};
let db: QServeDatabase;
let key: CryptoKey;

beforeEach(async () => {
  const initial = new QServeDatabase();
  await initial.delete();
  db = new QServeDatabase();
  await db.open();
  key = await deriveVaultKey('test-password', bytesToBase64(new Uint8Array(16)), 1_000);
});

afterEach(async () => {
  await db.delete();
});

function makeEvent(previousHash: string, value: number): SyncEvent {
  const body = {
    id: crypto.randomUUID(),
    entity_type: 'result' as const,
    entity_id: 'protocol-1',
    base_version: 0,
    payload: { step_key: 'step-1', value },
    device_time: '2025-01-01T00:00:00+00:00',
    previous_client_hash: previousHash,
  };
  return { ...body, client_hash: chainHash(previousHash, syncEventBody(body)) };
}

function makeResult(eventId: string, protocolId = 'protocol-1'): LocalResult {
  return {
    cacheId: `${protocolId}:step-1:${eventId}`, protocolId, stepKey: 'step-1', version: 1,
    value: 42, acceptanceStatus: 'conformant', correctionReason: null, eventId,
    serverId: null, synced: false, conflict: false,
  };
}

describe('encrypted offline database', () => {
  it('stores only encrypted events and preserves chain order', async () => {
    const first = makeEvent(ZERO_HASH, 1);
    const second = makeEvent(first.client_hash, 2);
    await db.appendOutbox(key, user.id, 'device-1', first);
    await db.appendOutbox(key, user.id, 'device-1', second);
    const raw = await db.outbox.toArray();
    expect(raw).toHaveLength(2);
    expect(JSON.stringify(raw)).not.toContain('step-1');
    const events = await db.getOutbox(key, user.id, 'device-1');
    expect(events.map((record) => record.event.id)).toEqual([first.id, second.id]);
    expect(events[1].event.previous_client_hash).toBe(first.client_hash);
    expect(await db.getChainHash(user.id, 'device-1')).toBe(second.client_hash);
  });

  it('scopes results, attachments, metadata and logout to one device', async () => {
    const first = makeEvent(ZERO_HASH, 1);
    const other = makeEvent(ZERO_HASH, 2);
    await db.saveResult(key, user.id, 'device-1', makeResult(first.id));
    await db.saveResult(key, user.id, 'device-2', makeResult(other.id));
    await db.saveAttachment(key, user.id, 'device-1', {
      attachmentId: 'attachment-1', protocolId: 'protocol-1', resultEventId: first.id,
      originalName: 'photo.txt', mediaType: 'text/plain', size: 4, sha256: 'abc',
    }, new TextEncoder().encode('data'));
    await db.saveAttachment(key, user.id, 'device-2', {
      attachmentId: 'attachment-2', protocolId: 'protocol-1', resultEventId: other.id,
      originalName: 'other.txt', mediaType: 'text/plain', size: 5, sha256: 'def',
    }, new TextEncoder().encode('other'));
    await db.setLocalStatus(user.id, 'device-1', 'protocol-1', 'suspended');
    expect(await db.getLocalStatus(user.id, 'device-1', 'protocol-1', 'approved')).toBe('suspended');
    expect(await db.getLocalStatus(user.id, 'device-2', 'protocol-1', 'approved')).toBe('approved');
    expect(await db.listResults(key, user.id, 'device-1', 'protocol-1')).toHaveLength(1);
    expect(await db.listResults(key, user.id, 'device-2', 'protocol-1')).toHaveLength(1);
    expect(await db.listAttachments(user.id, 'device-1')).toHaveLength(1);
    await db.clearUserData(user, 'device-1');
    expect(await db.listResults(key, user.id, 'device-1', 'protocol-1')).toHaveLength(0);
    expect(await db.listResults(key, user.id, 'device-2', 'protocol-1')).toHaveLength(1);
    expect(await db.listAttachments(user.id, 'device-2')).toHaveLength(1);
  });

  it('closes a batch only after all outstanding events are sent or cancelled', async () => {
    const first = makeEvent(ZERO_HASH, 1);
    const second = makeEvent(first.client_hash, 2);
    await db.appendOutbox(key, user.id, 'device-1', first);
    await db.appendOutbox(key, user.id, 'device-1', second);
    const batchId = (await db.getOutbox(key, user.id, 'device-1'))[0].batchId;
    await db.setOutboxStatus(user.id, 'device-1', [first.id], 'sent');
    const third = makeEvent(second.client_hash, 3);
    await db.appendOutbox(key, user.id, 'device-1', third);
    expect((await db.getOutbox(key, user.id, 'device-1')).find((record) => record.event.id === third.id)?.batchId).toBe(batchId);
    await db.setOutboxStatus(user.id, 'device-1', [second.id, third.id], 'sent');
    const fourth = makeEvent(third.client_hash, 4);
    await db.appendOutbox(key, user.id, 'device-1', fourth);
    expect((await db.getOutbox(key, user.id, 'device-1'))[0].batchId).not.toBe(batchId);
  });

  it('enforces the 100-event batch bound', async () => {
    let previous = ZERO_HASH;
    for (let index = 0; index < 100; index += 1) {
      const event = makeEvent(previous, index);
      await db.appendOutbox(key, user.id, 'device-1', event);
      previous = event.client_hash;
    }
    await expect(db.appendOutbox(key, user.id, 'device-1', makeEvent(previous, 101))).rejects.toThrow('Open batch is full');
  });
});
