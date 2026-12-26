import { ApiError } from './api';
import type { User } from '../types';
import type { Language } from '../i18n';

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.body && typeof error.body === 'object' && 'detail' in error.body) {
      const detail = (error.body as { detail: unknown }).detail;
      return typeof detail === 'string' ? detail : JSON.stringify(detail);
    }
    return `API ${error.status}`;
  }
  return error instanceof Error ? error.message : String(error);
}

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function displayDate(value: string | null | undefined, language: Language): string {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(language === 'fr' ? 'fr-FR' : 'en-GB');
}

export function hasPermission(user: User, permission: string): boolean {
  const now = Date.now();
  return user.roles.some((assignment) => {
    if (assignment.expires_at && Date.parse(assignment.expires_at) <= now) return false;
    return assignment.permissions.some((item) => item === '*' || item === permission || (item.endsWith('.*') && permission.startsWith(item.slice(0, -1))));
  });
}
