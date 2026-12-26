import type { LoginResponse, Protocol, SignedPackage, SyncEvent, SyncReceipt, User } from '../types';
import { pagedPath } from './pagination';

export class ApiError extends Error {
  constructor(public readonly status: number, public readonly body: unknown) {
    super(`API error ${status}`);
  }
}

export class OfflineError extends Error {}

async function request<T>(baseUrl: string, path: string, init: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${baseUrl}${path}`, init);
  } catch (error) {
    throw new OfflineError(error instanceof Error ? error.message : 'Network unavailable');
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null) as unknown;
    throw new ApiError(response.status, body);
  }
  if (response.status === 204) return undefined as T;
  return await response.json() as T;
}

function jsonInit(method: string, body?: unknown, token?: string): RequestInit {
  return {
    method,
    headers: {
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      'X-Request-ID': crypto.randomUUID(),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  };
}

export function loginRequest(baseUrl: string, username: string, password: string, deviceId: string, mfaCode?: string): Promise<LoginResponse> {
  return request<LoginResponse>(baseUrl, '/api/auth/login', jsonInit('POST', { username, password, device_id: deviceId, mfa_code: mfaCode || undefined }));
}

export function refreshRequest(baseUrl: string, refreshToken: string, deviceId: string): Promise<LoginResponse> {
  return request<LoginResponse>(baseUrl, '/api/auth/refresh', jsonInit('POST', { refresh_token: refreshToken, device_id: deviceId }));
}

export function protocolsRequest(baseUrl: string, token: string, siteId?: string, offset = 0, limit = 500): Promise<Protocol[]> {
  const path = pagedPath('/api/protocols', { site_id: siteId }, offset, limit);
  return request<Protocol[]>(baseUrl, path, jsonInit('GET', undefined, token));
}

export function packageRequest(baseUrl: string, token: string, protocolId: string, deviceId: string): Promise<SignedPackage> {
  return request<SignedPackage>(baseUrl, `/api/protocols/${protocolId}/offline-package?device_id=${encodeURIComponent(deviceId)}`, jsonInit('POST', undefined, token));
}

export function syncRequest(baseUrl: string, token: string, deviceId: string, idempotencyKey: string, events: SyncEvent[]): Promise<SyncReceipt> {
  return request<SyncReceipt>(baseUrl, '/api/sync', jsonInit('POST', { idempotency_key: idempotencyKey, device_id: deviceId, events }, token));
}

export async function uploadAttachmentRequest(baseUrl: string, token: string, protocolId: string, resultId: string, name: string, mediaType: string, bytes: Uint8Array): Promise<unknown> {
  const form = new FormData();
  form.append('protocol_id', protocolId);
  form.append('result_id', resultId);
  form.append('file', new Blob([Uint8Array.from(bytes)], { type: mediaType }), name);
  return request(baseUrl, '/api/attachments', { method: 'POST', headers: { Authorization: `Bearer ${token}`, 'X-Request-ID': crypto.randomUUID() }, body: form });
}

export function meRequest(baseUrl: string, token: string): Promise<User> {
  return request<User>(baseUrl, '/api/auth/me', jsonInit('GET', undefined, token));
}

export function apiRequest<T>(baseUrl: string, path: string, token: string, method = 'GET', body?: unknown): Promise<T> {
  return request<T>(baseUrl, path, jsonInit(method, body, token));
}

export function formRequest<T>(baseUrl: string, path: string, token: string, form: FormData, method = 'POST'): Promise<T> {
  return request<T>(baseUrl, path, {
    method,
    headers: { Authorization: `Bearer ${token}`, 'X-Request-ID': crypto.randomUUID() },
    body: form,
  });
}

export async function downloadRequest(baseUrl: string, path: string, token: string): Promise<Blob> {
  let response: Response;
  try {
    response = await fetch(`${baseUrl}${path}`, { headers: { Authorization: `Bearer ${token}`, 'X-Request-ID': crypto.randomUUID() } });
  } catch (error) {
    throw new OfflineError(error instanceof Error ? error.message : 'Network unavailable');
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null) as unknown;
    throw new ApiError(response.status, body);
  }
  return response.blob();
}
