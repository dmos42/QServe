import { expect, type APIRequestContext, type Page } from '@playwright/test';

export const API_URL = 'http://127.0.0.1:8000';
export const PASSWORD = process.env.QSERVE_E2E_PASSWORD ?? 'E2E-StrongPassword123!';

interface LoginPayload {
  access_token: string;
}

interface ProtocolItem {
  id: string;
  code: string;
}

export async function apiToken(request: APIRequestContext, username = 'executor'): Promise<string> {
  const response = await request.post(`${API_URL}/api/auth/login`, {
    data: { username, password: PASSWORD, device_id: `e2e-api-${username}-0001` },
  });
  expect(response.status()).toBe(200);
  const payload = await response.json() as LoginPayload;
  return payload.access_token;
}

export async function apiProtocolId(request: APIRequestContext, code = 'E2E-IQOQ-001'): Promise<string> {
  const token = await apiToken(request);
  const response = await request.get(`${API_URL}/api/protocols`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(response.status()).toBe(200);
  const protocols = await response.json() as ProtocolItem[];
  const protocol = protocols.find((item) => item.code === code);
  expect(protocol).toBeDefined();
  return protocol!.id;
}

export async function uiLogin(page: Page, username = 'executor', mode: 'online' | 'offline' = 'online', protocolCode = 'E2E-IQOQ-001'): Promise<void> {
  page.setDefaultTimeout(15_000);
  await page.goto('/');
  await page.locator('select').first().selectOption('en');
  await page.getByLabel('Internal server URL', { exact: true }).fill(API_URL);
  await page.getByLabel('Username', { exact: true }).fill(username);
  await page.getByLabel('Password', { exact: true }).fill(PASSWORD);
  await page.getByRole('button', { name: mode === 'online' ? 'Online sign in' : 'Offline unlock', exact: true }).click();
  await expect(page.getByText(protocolCode, { exact: true })).toBeVisible();
}
