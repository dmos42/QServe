import type { JsonValue, LocalResult, ProtocolStep, SignedPackage, SyncEvent, SyncReceipt } from '../types';
import { ApiError, OfflineError, packageRequest, syncRequest, uploadAttachmentRequest } from './api';
import { evaluateAcceptance, validateAcceptanceRule } from './acceptance';
import { validateFieldValue, validateProtocolContent } from './fields';
import { canonicalDate, chainHash, sha256Hex, syncEventBody, ZERO_HASH } from './canonical';
import { publicKeyId, verifySignedPayload } from './crypto';
import type { AttachmentRecord, OutboxRecord, QServeDatabase } from './db';
import type { SessionManager } from './session';

function eventBody(event: SyncEvent): Omit<SyncEvent, 'client_hash'> {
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

function assertPackage(session: SessionManager, signed: SignedPackage, protocolId?: string): void {
  const user = session.requireUser();
  const publicKey = session.keyFor(signed.payload.key_id);
  if (!verifySignedPayload(publicKey.value, signed.payload, signed.signature)) throw new Error('Invalid package signature');
  if (publicKeyId(publicKey.value) !== publicKey.key_id || signed.public_key.key_id !== publicKey.key_id || signed.public_key.value !== publicKey.value) throw new Error('Package key mismatch');
  if (signed.payload.user_id !== user.id || signed.payload.device_id !== session.deviceId) throw new Error('Package scope mismatch');
  if (Date.parse(signed.payload.expires_at) <= Date.now()) throw new Error('Package expired');
  if (protocolId && signed.payload.protocol.id !== protocolId) throw new Error('Protocol mismatch');
  if (signed.payload.protocol.asset_id !== signed.payload.asset.id) throw new Error('Asset mismatch');
  if (signed.payload.protocol.content_hash !== signed.payload.template.content_hash) throw new Error('Template snapshot mismatch');
  validateProtocolContent(signed.payload.template.content);
  validateProtocolContent(signed.payload.protocol.content);
  const keys = new Set<string>();
  for (const step of signed.payload.protocol.content.steps) {
    if (keys.has(step.key)) throw new Error('Invalid protocol step');
    keys.add(step.key);
    if (step.acceptance) validateAcceptanceRule(step.acceptance);
    if (signed.payload.protocol.prefill_values && Object.prototype.hasOwnProperty.call(signed.payload.protocol.prefill_values, step.key)) {
      validateFieldValue(step, signed.payload.protocol.prefill_values[step.key]);
    }
  }
}

function assertCurrentGrant(session: SessionManager): void {
  const grant = session.grant;
  if (!grant) throw new Error('Offline grant required');
  const user = session.requireUser();
  const publicKey = session.keyFor(grant.payload.key_id);
  if (!verifySignedPayload(publicKey.value, grant.payload, grant.signature)) throw new Error('Invalid offline grant signature');
  if (grant.payload.user.id !== user.id || grant.payload.user.username !== user.username || grant.payload.device_id !== session.deviceId) throw new Error('Offline grant scope mismatch');
  if (grant.payload.offline_allowed === false || user.mfa_enabled) throw new Error('Offline access is disabled for this account; use online MFA login');
  if (Date.parse(grant.payload.expires_at) <= Date.now()) throw new Error('Offline grant expired');
}

function assertOfflineAccess(session: SessionManager, signed: SignedPackage, protocolId?: string): void {
  assertPackage(session, signed, protocolId);
  assertCurrentGrant(session);
}

export async function downloadProtocol(session: SessionManager, db: QServeDatabase, protocolId: string): Promise<SignedPackage> {
  const signed = await session.authorized((token) => packageRequest(session.baseUrl, token, protocolId, session.deviceId));
  assertOfflineAccess(session, signed, protocolId);
  const expired = signed.payload.instruments.filter((instrument) => !instrument.attributes.calibration_not_required && (!instrument.calibration_valid_until || Date.parse(instrument.calibration_valid_until) <= Date.now()));
  if (expired.length > 0 && signed.payload.protocol.content.instrument_policy !== 'warning') throw new Error(`Expired calibration: ${expired.map((item) => item.code).join(', ')}`);
  await db.savePackage(session.requireKey(), session.requireUser().id, session.deviceId, signed);
  return signed;
}

export async function storedProtocols(session: SessionManager, db: QServeDatabase): Promise<SignedPackage[]> {
  const packages = await db.listPackages(session.requireKey(), session.requireUser().id, session.deviceId);
  for (const signed of packages) assertOfflineAccess(session, signed);
  return packages;
}

async function localStatus(session: SessionManager, db: QServeDatabase, signed: SignedPackage): Promise<string> {
  return db.getLocalStatus(session.requireUser().id, session.deviceId, signed.payload.protocol.id, signed.payload.protocol.status);
}

export async function changeProtocolStatus(session: SessionManager, db: QServeDatabase, signed: SignedPackage, target: 'in_progress' | 'suspended' | 'results_review', reason?: string): Promise<SyncEvent> {
  assertOfflineAccess(session, signed);
  const user = session.requireUser();
  const key = session.requireKey();
  const previousHash = await db.getChainHash(user.id, session.deviceId);
  const body: Omit<SyncEvent, 'client_hash'> = {
    id: crypto.randomUUID(),
    entity_type: 'protocol',
    entity_id: signed.payload.protocol.id,
    base_version: signed.payload.protocol.version,
    payload: { target, ...(reason ? { reason } : {}) },
    device_time: canonicalDate(new Date()),
    previous_client_hash: previousHash,
  };
  const event: SyncEvent = { ...body, client_hash: chainHash(previousHash, syncEventBody(body)) };
  await db.appendOutbox(key, user.id, session.deviceId, event);
  await db.setLocalStatus(user.id, session.deviceId, signed.payload.protocol.id, target);
  return event;
}

export async function saveResult(session: SessionManager, db: QServeDatabase, signed: SignedPackage, step: ProtocolStep, value: JsonValue, correctionReason?: string): Promise<{ event: SyncEvent; result: LocalResult }> {
  assertOfflineAccess(session, signed);
  const user = session.requireUser();
  const key = session.requireKey();
  const status = await localStatus(session, db, signed);
  if (status !== 'in_progress') throw new Error('Protocol is not in execution');
  const existing = (await db.listResults(key, user.id, session.deviceId, signed.payload.protocol.id)).filter((item) => !item.cancelled).sort((a, b) => b.version - a.version);
  if (signed.payload.protocol.content.execution_order === 'sequential') {
    const position = signed.payload.protocol.content.steps.findIndex((item) => item.key === step.key);
    for (const previous of signed.payload.protocol.content.steps.slice(0, position)) {
      if (!existing.some((item) => item.stepKey === previous.key)) {
        throw new Error(`Previous step ${previous.key} is incomplete`);
      }
    }
  }
  validateFieldValue(step, value);
  const acceptanceStatus = evaluateAcceptance(step.acceptance, value);
  if (acceptanceStatus === 'error') throw new Error('Invalid value or acceptance rule');
  const latest = existing.find((item) => item.stepKey === step.key);
  if (latest && !correctionReason) throw new Error('Correction reason is required');
  const baseVersion = latest?.version ?? 0;
  const previousHash = await db.getChainHash(user.id, session.deviceId);
  const body: Omit<SyncEvent, 'client_hash'> = {
    id: crypto.randomUUID(),
    entity_type: 'result',
    entity_id: signed.payload.protocol.id,
    base_version: baseVersion,
    payload: {
      step_key: step.key,
      value,
      is_complete: true,
      ...(correctionReason ? { correction_reason: correctionReason } : {}),
    },
    device_time: canonicalDate(new Date()),
    previous_client_hash: previousHash,
  };
  const event: SyncEvent = { ...body, client_hash: chainHash(previousHash, syncEventBody(body)) };
  await db.appendOutbox(key, user.id, session.deviceId, event);
  const result: LocalResult = {
    cacheId: `${signed.payload.protocol.id}:${step.key}:${event.id}`,
    protocolId: signed.payload.protocol.id,
    stepKey: step.key,
    version: baseVersion + 1,
    value,
    acceptanceStatus,
    correctionReason: correctionReason ?? null,
    eventId: event.id,
    serverId: null,
    synced: false,
    conflict: false,
    cancelled: false,
  };
  await db.saveResult(key, user.id, session.deviceId, result);
  return { event, result };
}

export async function createDeviation(session: SessionManager, db: QServeDatabase, signed: SignedPackage, input: { stepKey?: string; description: string; justification: string; impact: Record<string, JsonValue>; externalReference?: string; dueAt?: string }): Promise<SyncEvent> {
  assertOfflineAccess(session, signed);
  const user = session.requireUser();
  const key = session.requireKey();
  const status = await localStatus(session, db, signed);
  if (!['in_progress', 'suspended', 'results_review'].includes(status)) throw new Error('Protocol does not accept deviations');
  const previousHash = await db.getChainHash(user.id, session.deviceId);
  const body: Omit<SyncEvent, 'client_hash'> = {
    id: crypto.randomUUID(),
    entity_type: 'deviation',
    entity_id: signed.payload.protocol.id,
    base_version: signed.payload.protocol.version,
    payload: {
      step_key: input.stepKey ?? null,
      description: input.description,
      justification: input.justification,
      impact: input.impact,
      external_reference: input.externalReference ?? null,
      due_at: input.dueAt ?? null,
    },
    device_time: canonicalDate(new Date()),
    previous_client_hash: previousHash,
  };
  const event: SyncEvent = { ...body, client_hash: chainHash(previousHash, syncEventBody(body)) };
  await db.appendOutbox(key, user.id, session.deviceId, event);
  return event;
}

export async function saveAttachment(session: SessionManager, db: QServeDatabase, protocolId: string, resultEventId: string, file: File): Promise<void> {
  assertCurrentGrant(session);
  if (file.size > 25 * 1024 * 1024) throw new Error('File too large');
  const bytes = new Uint8Array(await file.arrayBuffer());
  await db.saveAttachment(session.requireKey(), session.requireUser().id, session.deviceId, {
    attachmentId: crypto.randomUUID(),
    protocolId,
    resultEventId,
    originalName: file.name,
    mediaType: file.type || 'application/octet-stream',
    size: file.size,
    sha256: sha256Hex(bytes),
  }, bytes);
}

function verifyReceipt(session: SessionManager, receipt: SyncReceipt): void {
  const publicKey = session.keyFor(receipt.key_id);
  const payload = { ...receipt } as Partial<SyncReceipt>;
  delete payload.receipt_signature;
  delete payload.replayed;
  if (!verifySignedPayload(publicKey.value, payload, receipt.receipt_signature)) throw new Error('Invalid receipt signature');
}

async function updateAcceptedResults(session: SessionManager, db: QServeDatabase, records: Array<OutboxRecord & { event: SyncEvent }>, receipt: SyncReceipt): Promise<void> {
  const user = session.requireUser();
  const key = session.requireKey();
  for (const record of records) {
    const mapping = receipt.resource_map[record.event.id];
    if (!mapping) continue;
    const results = await db.listResults(key, user.id, session.deviceId, record.event.entity_id);
    const result = results.find((item) => item.eventId === record.event.id);
    if (result && mapping.entity_type === 'result') {
      await db.saveResult(key, user.id, session.deviceId, { ...result, serverId: mapping.server_id, synced: true, conflict: false, cancelled: false });
    }
  }
}

async function uploadPendingAttachments(session: SessionManager, db: QServeDatabase): Promise<void> {
  const user = session.requireUser();
  const key = session.requireKey();
  const attachments = await db.listAttachments(user.id, session.deviceId, 'pending');
  for (const attachment of attachments) {
    const results = await db.listResults(key, user.id, session.deviceId, attachment.protocolId);
    const result = results.find((item) => item.eventId === attachment.resultEventId && item.serverId);
    if (!result?.serverId) continue;
    const bytes = await db.attachmentBytes(key, attachment);
    await session.authorized((token) => uploadAttachmentRequest(session.baseUrl, token, attachment.protocolId, result.serverId as string, attachment.originalName, attachment.mediaType, bytes));
    await db.setAttachmentStatus(user.id, session.deviceId, attachment.attachmentId, 'sent');
  }
}

async function markConflicts(session: SessionManager, db: QServeDatabase, records: Array<OutboxRecord & { event: SyncEvent }>, receipt: SyncReceipt): Promise<void> {
  const user = session.requireUser();
  const key = session.requireKey();
  const eventIds = records.map((record) => record.event.id);
  await db.setOutboxStatus(user.id, session.deviceId, eventIds, 'conflict', receipt.batch_id);
  await db.setServerHash(user.id, session.deviceId, receipt.device_last_hash);
  for (const record of records) {
    const results = await db.listResults(key, user.id, session.deviceId, record.event.entity_id);
    const result = results.find((item) => item.eventId === record.event.id);
    if (result) await db.saveResult(key, user.id, session.deviceId, { ...result, conflict: true, synced: false });
  }
}

export async function synchronize(session: SessionManager, db: QServeDatabase): Promise<SyncReceipt | null> {
  const user = session.requireUser();
  const outstanding = await db.getOutbox(session.requireKey(), user.id, session.deviceId);
  if (outstanding.some((record) => record.status === 'conflict')) throw new Error('Resolve conflicts before synchronizing');
  const records = outstanding.filter((record) => record.status === 'pending');
  if (records.length === 0) {
    await uploadPendingAttachments(session, db);
    return null;
  }
  const groups = new Map<string, Array<OutboxRecord & { event: SyncEvent }>>();
  for (const record of records) {
    const group = groups.get(record.batchId) ?? [];
    group.push(record);
    groups.set(record.batchId, group);
  }
  for (const [batchId, group] of groups) {
    let receipt: SyncReceipt;
    try {
      receipt = await session.authorized((token) => syncRequest(session.baseUrl, token, session.deviceId, batchId, group.map((record) => record.event)));
    } catch (error) {
      if (error instanceof OfflineError) {
        session.online = false;
        throw error;
      }
      if (error instanceof ApiError && error.body && typeof error.body === 'object') {
        receipt = error.body as SyncReceipt;
      } else {
        throw error;
      }
    }
    verifyReceipt(session, receipt);
    await db.saveReceipt(session.requireKey(), user.id, session.deviceId, receipt);
    if (receipt.status !== 'accepted') {
      await markConflicts(session, db, group, receipt);
      return receipt;
    }
    await updateAcceptedResults(session, db, group, receipt);
    await db.setOutboxStatus(user.id, session.deviceId, group.map((record) => record.event.id), 'sent', batchId);
    await db.setServerHash(user.id, session.deviceId, receipt.device_last_hash);
    await uploadPendingAttachments(session, db);
  }
  return null;
}

async function rebasePending(session: SessionManager, db: QServeDatabase): Promise<void> {
  const user = session.requireUser();
  const key = session.requireKey();
  const records = await db.getOutbox(key, user.id, session.deviceId);
  let previous = await db.getServerHash(user.id, session.deviceId);
  for (const record of records) {
    const body = { ...eventBody(record.event), previous_client_hash: previous };
    const event: SyncEvent = { ...body, client_hash: chainHash(previous, syncEventBody(body)) };
    await db.replaceOutbox(key, record, event);
    previous = event.client_hash;
  }
  await db.setChainHash(user.id, session.deviceId, previous || ZERO_HASH);
}

export async function resolveConflict(session: SessionManager, db: QServeDatabase, eventId: string, currentVersion: number, correctionReason?: string): Promise<void> {
  const user = session.requireUser();
  const key = session.requireKey();
  const records = await db.getOutbox(key, user.id, session.deviceId);
  const target = records.find((record) => record.event.id === eventId);
  if (!target) throw new Error('Conflict event not found');
  if (target.event.entity_type === 'result' && !correctionReason?.trim()) throw new Error('Correction reason is required');
  const event: SyncEvent = {
    ...target.event,
    base_version: currentVersion,
    payload: target.event.entity_type === 'result'
      ? { ...target.event.payload, correction_reason: correctionReason!.trim() }
      : target.event.payload,
  };
  await db.replaceOutbox(key, target, event);
  await db.setOutboxStatus(user.id, session.deviceId, [eventId], 'pending', target.batchId);
  if (target.event.entity_type === 'result') {
    const results = await db.listResults(key, user.id, session.deviceId, target.event.entity_id);
    const result = results.find((item) => item.eventId === eventId);
    if (result) await db.saveResult(key, user.id, session.deviceId, {
      ...result,
      version: currentVersion + 1,
      correctionReason: correctionReason?.trim() ?? null,
      conflict: false,
      cancelled: false,
      synced: false,
    });
  }
  await rebasePending(session, db);
}

export async function cancelConflict(session: SessionManager, db: QServeDatabase, eventId: string): Promise<void> {
  const user = session.requireUser();
  const key = session.requireKey();
  const records = await db.getOutbox(key, user.id, session.deviceId);
  const target = records.find((record) => record.event.id === eventId);
  if (!target) throw new Error('Conflict event not found');
  await db.setOutboxStatus(user.id, session.deviceId, [eventId], 'cancelled');
  if (target.event.entity_type === 'result') {
    const results = await db.listResults(key, user.id, session.deviceId, target.event.entity_id);
    const result = results.find((item) => item.eventId === eventId);
    if (result) await db.saveResult(key, user.id, session.deviceId, { ...result, conflict: false, cancelled: true, synced: false });
  }
  await rebasePending(session, db);
}

export async function pendingAttachments(db: QServeDatabase, userId: string, deviceId: string): Promise<AttachmentRecord[]> {
  return db.listAttachments(userId, deviceId, 'pending');
}
