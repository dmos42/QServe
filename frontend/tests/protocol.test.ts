import { ed25519 } from '@noble/curves/ed25519';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { OfflineGrant, Protocol, ProtocolStep, PublicKey, SignedPackage, SyncEvent, SyncReceipt, User } from '../src/types';
import { canonicalize, ZERO_HASH } from '../src/lib/canonical';
import { bytesToBase64, deriveVaultKey, publicKeyId } from '../src/lib/crypto';
import { QServeDatabase } from '../src/lib/db';
import { SessionManager } from '../src/lib/session';
import { changeProtocolStatus, createDeviation, downloadProtocol, resolveConflict, saveResult, synchronize } from '../src/lib/protocol';

const privateKey = Uint8Array.from({ length: 32 }, (_, index) => index);
const publicKey: PublicKey = {
  algorithm: 'Ed25519',
  key_id: publicKeyId(bytesToBase64(ed25519.getPublicKey(privateKey))),
  value: bytesToBase64(ed25519.getPublicKey(privateKey)),
};
const user: User = {
  id: 'user-1', username: 'executor', display_name: 'Executor', language: 'en', is_external: false, expires_at: null, roles: [],
};
const step = { key: 'temperature', type: 'number' as const, labels: { fr: 'Température', en: 'Temperature' }, acceptance: { operator: 'between' as const, min: 2, max: 8 } };
const protocol: Protocol = {
  id: 'protocol-1', code: 'IQ-OQ-001', template_id: 'template-1', template_version: 1,
  asset_id: 'asset-1', site_id: 'site-1', domain: 'equipment', status: 'in_progress', version: 1,
  content: { steps: [step], instrument_policy: 'block' }, content_hash: 'content-hash', created_by: 'author', current_step: 0, requalification_months: 12,
};
const signedPackage: SignedPackage = {
  payload: {
    package_id: 'package-1', user_id: user.id, device_id: 'device-1', protocol,
    template: { id: 'template-1', code: 'IQ-OQ', version: 1, domain: 'equipment', status: 'effective', content: { steps: [step] }, content_hash: 'content-hash' },
    asset: { id: 'asset-1', site_id: 'site-1', parent_id: null, asset_type: 'equipment', code: 'EQ-1', name: 'Equipment', domain: 'equipment', qualification_status: 'qualified', qualification_due_at: null, calibration_valid_until: null, attributes: {}, version: 1 },
    instruments: [], issued_at: '2025-01-01T00:00:00+00:00', expires_at: '2999-01-01T00:00:00+00:00', server_time: '2025-01-01T00:00:00+00:00', key_id: publicKey.key_id,
  },
  signature: '',
  public_key: publicKey,
};
signedPackage.signature = sign(signedPackage.payload);

function sign(payload: unknown): string {
  return bytesToBase64(ed25519.sign(new TextEncoder().encode(canonicalize(payload as never)), privateKey));
}

function grantWithExpiry(expiresAt: string): OfflineGrant {
  const payload = {
    grant_id: 'grant-1',
    user,
    device_id: 'device-1',
    offline_allowed: true,
    issued_at: '2025-01-01T00:00:00+00:00',
    expires_at: expiresAt,
    server_time: '2025-01-01T00:00:00+00:00',
    key_id: publicKey.key_id,
  };
  return { payload, signature: sign(payload) };
}

function receiptFor(events: SyncEvent[], batchId: string, status: SyncReceipt['status'] = 'accepted'): SyncReceipt {
  const payload = {
    batch_id: batchId,
    status,
    accepted_event_ids: status === 'accepted' ? events.map((event) => event.id) : [],
    resource_map: status === 'accepted' ? Object.fromEntries(events.map((event) => [event.id, { entity_type: event.entity_type, server_id: `server-${event.id}` }])) : {},
    failures: status === 'accepted' ? [] : [{ code: 'version_conflict', current_version: 4, entity_id: protocol.id }],
    device_last_hash: status === 'accepted' ? events.at(-1)?.client_hash ?? ZERO_HASH : ZERO_HASH,
    server_time: '2025-01-01T00:00:00+00:00',
    key_id: publicKey.key_id,
  };
  return { ...payload, receipt_signature: sign(payload) };
}

let db: QServeDatabase;
let session: SessionManager;

beforeEach(async () => {
  const initial = new QServeDatabase();
  await initial.delete();
  db = new QServeDatabase();
  await db.open();
  session = new SessionManager(db, 'http://qserve.test', 'device-1');
  session.key = await deriveVaultKey('test-password', bytesToBase64(new Uint8Array(16)), 1_000);
  session.user = user;
  session.accessToken = 'access-token';
  session.refreshToken = 'refresh-token';
  session.grant = grantWithExpiry('2999-01-01T00:00:00+00:00');
  session.publicKey = publicKey;
  session.publicKeys = [publicKey];
  session.online = true;
  await db.setLocalStatus(user.id, session.deviceId, protocol.id, 'in_progress');
});

afterEach(async () => {
  vi.unstubAllGlobals();
  await db.delete();
});

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
}

describe('offline protocol workflow', () => {
  it('verifies and stores a signed package, rejecting tampering', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(signedPackage, 201));
    vi.stubGlobal('fetch', fetchMock);
    const downloaded = await downloadProtocol(session, db, protocol.id);
    expect(downloaded.payload.protocol.id).toBe(protocol.id);
    expect(await db.listPackages(session.requireKey(), user.id, session.deviceId)).toHaveLength(1);
    const tampered = { ...signedPackage, payload: { ...signedPackage.payload, protocol: { ...protocol, code: 'TAMPERED' } } };
    fetchMock.mockResolvedValue(jsonResponse(tampered, 201));
    await expect(downloadProtocol(session, db, protocol.id)).rejects.toThrow('Invalid package signature');
  });

  it('requires a correction reason and creates chained results', async () => {
    const first = await saveResult(session, db, signedPackage, step, 5);
    expect(first.result.acceptanceStatus).toBe('conformant');
    await expect(saveResult(session, db, signedPackage, step, 6)).rejects.toThrow('Correction reason is required');
    const second = await saveResult(session, db, signedPackage, step, 6, 'Corrected after review');
    expect(second.event.previous_client_hash).toBe(first.event.client_hash);
    expect(second.result.version).toBe(2);
    await expect(saveResult(session, db, signedPackage, step, 99, 'Out of range')).resolves.toMatchObject({ result: { acceptanceStatus: 'non_conformant' } });
  });

  it('verifies receipts, maps server IDs and marks events sent', async () => {
    const { event } = await saveResult(session, db, signedPackage, step, 5);
    const fetchMock = vi.fn().mockImplementation(async (_url: string, init: RequestInit) => {
      const request = JSON.parse(String(init.body)) as { idempotency_key: string; events: SyncEvent[] };
      return jsonResponse(receiptFor(request.events, request.idempotency_key));
    });
    vi.stubGlobal('fetch', fetchMock);
    await synchronize(session, db);
    const results = await db.listResults(session.requireKey(), user.id, session.deviceId, protocol.id);
    expect(results[0]).toMatchObject({ serverId: `server-${event.id}`, synced: true });
    expect(await db.getOutbox(session.requireKey(), user.id, session.deviceId)).toHaveLength(0);
    expect((await db.outbox.toArray())[0].status).toBe('sent');
  });

  it('blocks synchronization while a conflict is unresolved and rebases an explicit correction', async () => {
    const { event } = await saveResult(session, db, signedPackage, step, 5);
    const fetchMock = vi.fn().mockImplementation(async (_url: string, init: RequestInit) => {
      const request = JSON.parse(String(init.body)) as { idempotency_key: string; events: SyncEvent[] };
      return jsonResponse(receiptFor(request.events, request.idempotency_key, 'conflict'), 409);
    });
    vi.stubGlobal('fetch', fetchMock);
    await synchronize(session, db);
    await expect(synchronize(session, db)).rejects.toThrow('Resolve conflicts before synchronizing');
    await resolveConflict(session, db, event.id, 4, 'Resolved after server review');
    const rebased = (await db.getOutbox(session.requireKey(), user.id, session.deviceId))[0].event;
    expect(rebased.base_version).toBe(4);
    expect(rebased.previous_client_hash).toBe(ZERO_HASH);
    expect(rebased.payload.correction_reason).toBe('Resolved after server review');
    fetchMock.mockImplementation(async (_url: string, init: RequestInit) => {
      const request = JSON.parse(String(init.body)) as { idempotency_key: string; events: SyncEvent[] };
      return jsonResponse(receiptFor(request.events, request.idempotency_key));
    });
    await synchronize(session, db);
    expect((await db.listResults(session.requireKey(), user.id, session.deviceId, protocol.id))[0]).toMatchObject({ version: 5, synced: true, conflict: false });
  });

  it('does not send offline approvals', async () => {
    const event = await changeProtocolStatus(session, db, signedPackage, 'results_review');
    expect(event.entity_type).toBe('protocol');
    const fetchMock = vi.fn().mockImplementation(async (_url: string, init: RequestInit) => {
      const request = JSON.parse(String(init.body)) as { idempotency_key: string; events: SyncEvent[] };
      const receipt = receiptFor(request.events, request.idempotency_key, 'rejected');
      return jsonResponse(receipt, 422);
    });
    vi.stubGlobal('fetch', fetchMock);
    await synchronize(session, db);
    expect((await db.outbox.toArray())[0].status).toBe('conflict');
  });

  it('verifies old packages only with a trusted key ring entry', async () => {
    const oldPrivate = Uint8Array.from({ length: 32 }, (_, index) => index + 32);
    const oldPublic: PublicKey = {
      algorithm: 'Ed25519',
      key_id: publicKeyId(bytesToBase64(ed25519.getPublicKey(oldPrivate))),
      value: bytesToBase64(ed25519.getPublicKey(oldPrivate)),
    };
    const oldPackage: SignedPackage = {
      ...signedPackage,
      payload: { ...signedPackage.payload, key_id: oldPublic.key_id },
      public_key: oldPublic,
      signature: '',
    };
    oldPackage.signature = bytesToBase64(ed25519.sign(new TextEncoder().encode(canonicalize(oldPackage.payload as never)), oldPrivate));
    session.publicKeys = [publicKey, oldPublic];
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(oldPackage, 201)));
    vi.stubGlobal('fetch', fetchMock);
    await expect(downloadProtocol(session, db, protocol.id)).resolves.toMatchObject({ payload: { key_id: oldPublic.key_id } });
    session.publicKeys = [publicKey];
    await expect(downloadProtocol(session, db, protocol.id)).rejects.toThrow('Unknown signing key');
  });

  it('enforces sequential prerequisites in the offline client', async () => {
    const secondStep: ProtocolStep = {
      key: 'visual',
      type: 'list',
      labels: { fr: 'Contrôle visuel', en: 'Visual check' },
      options: [{ value: 'OK', labels: { fr: 'Conforme', en: 'Conformant' } }],
    };
    const sequential: SignedPackage = {
      ...signedPackage,
      payload: {
        ...signedPackage.payload,
        protocol: {
          ...protocol,
          content: { steps: [step, secondStep], execution_order: 'sequential' },
        },
        template: {
          ...signedPackage.payload.template,
          content: { steps: [step, secondStep], execution_order: 'sequential' },
        },
      },
      signature: '',
    };
    sequential.signature = sign(sequential.payload);
    await expect(saveResult(session, db, sequential, secondStep, 'OK')).rejects.toThrow('Previous step temperature is incomplete');
    await saveResult(session, db, sequential, step, 5);
    await expect(saveResult(session, db, sequential, secondStep, 'OK')).resolves.toMatchObject({ result: { stepKey: 'visual' } });
  });

  it('rejects every new local mutation after grant expiration', async () => {
    session.grant = grantWithExpiry('2000-01-01T00:00:00+00:00');

    await expect(saveResult(session, db, signedPackage, step, 5)).rejects.toThrow('Offline grant expired');
    await expect(changeProtocolStatus(session, db, signedPackage, 'suspended')).rejects.toThrow('Offline grant expired');
    await expect(createDeviation(session, db, signedPackage, {
      description: 'Expired grant deviation',
      justification: 'Must not be written',
      impact: {},
    })).rejects.toThrow('Offline grant expired');
    expect(await db.getOutbox(session.requireKey(), user.id, session.deviceId)).toHaveLength(0);
  });

  it('rejects local results when the signed package is expired', async () => {
    const expired: SignedPackage = {
      ...signedPackage,
      payload: { ...signedPackage.payload, expires_at: '2000-01-01T00:00:00+00:00' },
      signature: '',
    };
    expired.signature = sign(expired.payload);

    await expect(saveResult(session, db, expired, step, 5)).rejects.toThrow('Package expired');
    expect(await db.getOutbox(session.requireKey(), user.id, session.deviceId)).toHaveLength(0);
  });
});
