import { expect, test } from '@playwright/test';
import { API_URL, apiToken, uiLogin } from './helpers';
import type { InspectionSnapshot, Protocol, RawDataSet, Report, User, WorkflowTask } from '../src/types';

test.use({ serviceWorkers: 'block' });

test('global search finds records beyond the loaded protocol page', async ({ page, request }) => {
  await uiLogin(page, 'admin');
  const token = await apiToken(request, 'admin');
  const response = await request.get(`${API_URL}/api/protocols?limit=1`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const source = (await response.json()) as Protocol[];
  expect(source.length).toBe(1);
  await page.route('**/api/protocols?*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
  });
  let searchCalls = 0;
  await page.route('**/api/search?*', async (route) => {
    searchCalls += 1;
    const url = new URL(route.request().url());
    expect(url.searchParams.get('q')).toBe('REMOTE-ONLY');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        query: 'REMOTE-ONLY',
        count: 1,
        results: [{
          type: 'protocol',
          id: source[0].id,
          code: 'REMOTE-ONLY',
          label: source[0].status,
          scope: { site_id: source[0].site_id, domain: source[0].domain },
          record: { ...source[0], code: 'REMOTE-ONLY' },
        }],
      }),
    });
  });
  await page.locator('.section-heading').getByRole('button', { name: 'Refresh', exact: true }).click();
  await expect(page.locator('.protocol-card')).toHaveCount(0);
  await page.getByLabel('Search', { exact: true }).fill('REMOTE-ONLY');
  await expect(page.getByText('REMOTE-ONLY', { exact: true })).toBeVisible();
  expect(searchCalls).toBe(1);
});

test('workflow inbox shows only actionable my tasks with overdue state', async ({ page, request }) => {
  await uiLogin(page, 'approver');
  const token = await apiToken(request, 'approver');
  const meResponse = await request.get(`${API_URL}/api/auth/me`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const user = (await meResponse.json()) as User;
  const task: WorkflowTask = {
    id: '11111111-1111-4111-8111-111111111111',
    protocol_id: '22222222-2222-4222-8222-222222222222',
    protocol_code: 'E2E-IQOQ-001',
    stage: 'in_review',
    step_key: 'qa-review',
    position: 0,
    assignee_id: user.id,
    status: 'pending',
    mode: 'parallel',
    delegable: true,
    signature_required: true,
    definition: {},
    due_at: '2020-01-01T00:00:00Z',
    completed_at: null,
    completion_reason: null,
    version: 1,
    created_by: user.id,
    created_at: '2020-01-01T00:00:00Z',
    updated_at: '2020-01-01T00:00:00Z',
  };
  await page.route('**/api/tasks?*', async (route) => {
    const url = new URL(route.request().url());
    expect(url.searchParams.get('protocol_id')).toBeNull();
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([task]) });
  });
  await page.getByRole('button', { name: 'Workflows', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'My tasks', exact: true })).toBeVisible();
  await expect(page.getByText('E2E-IQOQ-001', { exact: true })).toBeVisible();
  await expect(page.getByText('Overdue', { exact: true })).toBeVisible();
});

test('raw data viewer pages beyond the first hundred records', async ({ page }) => {
  await uiLogin(page, 'executor');
  await page.locator('.protocol-card').filter({ has: page.getByRole('heading', { name: 'E2E-IQOQ-001', exact: true }) }).getByRole('button', { name: 'Download', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'E2E-IQOQ-001', exact: true })).toBeVisible();
  const item: RawDataSet = {
    id: 'raw-1',
    protocol_id: 'protocol-1',
    result_id: null,
    attachment_id: 'attachment-1',
    format: 'csv',
    unit: 'C',
    records_sha256: 'a'.repeat(64),
    record_count: 250,
    metadata: {},
    created_by: 'user-1',
    created_at: '2026-01-01T00:00:00Z',
  };
  await page.route('**/api/raw-data?*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([item]) });
  });
  let importCalls = 0;
  await page.route('**/api/raw-data', async (route) => {
    importCalls += 1;
    await route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"Unexpected import"}' });
  });
  await page.route('**/api/raw-data/raw-1/records?*', async (route) => {
    const url = new URL(route.request().url());
    const offset = Number(url.searchParams.get('offset'));
    const limit = Number(url.searchParams.get('limit'));
    const records = Array.from({ length: Math.min(limit, 250 - offset) }, (_, index) => ({ record: offset + index }));
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ records, offset, limit, total: 250, sha256: item.records_sha256 }),
    });
  });
  await page.getByRole('button', { name: 'Operations', exact: true }).click();
  const panel = page.locator('.panel').filter({ hasText: 'Protocol raw data' });
  await expect(panel.getByRole('button', { name: /View .*records/ })).toHaveAttribute('type', 'button');
  await expect(panel.getByRole('button', { name: 'Original source', exact: true })).toHaveAttribute('type', 'button');
  await panel.locator('input[type="file"]').setInputFiles({
    name: 'evidence.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from('record\n1\n'),
  });
  await panel.getByRole('button', { name: /View .*records/ }).click();
  await expect(page.getByText('1–100 of 250', { exact: true })).toBeVisible();
  expect(importCalls).toBe(0);
  await expect(page.getByRole('button', { name: 'Previous', exact: true })).toHaveAttribute('type', 'button');
  await expect(page.getByRole('button', { name: 'Next', exact: true })).toHaveAttribute('type', 'button');
  await page.getByRole('button', { name: 'Next', exact: true }).click();
  await expect(page.getByText('101–200 of 250', { exact: true })).toBeVisible();
  await expect(panel.locator('pre')).toContainText('"record": 100');
  expect(importCalls).toBe(0);
});

test('draft report downloads are disabled with an explanation', async ({ page }) => {
  await uiLogin(page, 'admin');
  const report: Report = {
    id: 'report-draft',
    protocol_id: 'protocol-1',
    version: 1,
    language: 'en',
    status: 'draft',
    pdf_sha256: 'b'.repeat(64),
    manifest: {},
    created_by: 'user-1',
    approved_by: null,
    approved_at: null,
    created_at: '2026-01-01T00:00:00Z',
  };
  await page.route('**/api/reports/protocols/*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([report]) });
  });
  await page.locator('.protocol-card').filter({ has: page.getByRole('heading', { name: 'E2E-IQOQ-001', exact: true }) }).getByRole('button', { name: 'Download', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'E2E-IQOQ-001', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Download report', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Download inspection dossier', exact: true })).toBeDisabled();
  await expect(page.getByText('Final approval is required before download.', { exact: true })).toBeVisible();
});

test('scanner traps focus, closes with Escape and restores focus', async ({ page }) => {
  await uiLogin(page, 'executor');
  const opener = page.getByRole('button', { name: 'Scan a code', exact: true });
  await opener.click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  const manual = dialog.locator('input');
  await expect(manual).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(dialog.getByRole('button', { name: 'Close', exact: true })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(opener).toBeFocused();
});

test('traceability matrix navigates from protocol to result evidence', async ({ page, request }) => {
  await uiLogin(page, 'admin');
  const token = await apiToken(request, 'admin');
  const listResponse = await request.get(`${API_URL}/api/protocols?limit=500`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const protocols = await listResponse.json() as Protocol[];
  const protocol = protocols.find((item) => item.code === 'E2E-IQOQ-001');
  expect(protocol).toBeDefined();
  const inspectionResponse = await request.get(`${API_URL}/api/inspection/protocols/${protocol!.id}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(inspectionResponse.status()).toBe(200);
  const snapshot = await inspectionResponse.json() as InspectionSnapshot;
  snapshot.results.push({ id: 'result-trace', step_key: 'temperature', version: 1, acceptance_status: 'conformant' });
  snapshot.tasks.push({ id: 'task-trace', stage: 'in_review', step_key: 'qa-review', status: 'pending', due_at: null });
  snapshot.signatures.push({
    id: 'signature-trace',
    entity_type: 'result',
    entity_id: 'result-trace',
    meaning: 'verification',
    signer_id: 'user-trace',
    signed_at: '2026-01-01T00:00:00Z',
  });
  snapshot.audit_trail.push({
    id: 999999,
    event_id: 'audit-trace',
    entity_type: 'protocol_result',
    entity_id: 'result-trace',
    action: 'result.created',
    occurred_at: '2026-01-01T00:00:00Z',
    hash: 'a'.repeat(64),
  });
  await page.route('**/api/inspection/protocols/*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(snapshot) });
  });
  await page.locator('.protocol-card').filter({ has: page.getByRole('heading', { name: 'E2E-IQOQ-001', exact: true }) }).getByRole('button', { name: 'Download', exact: true }).click();
  await page.getByRole('button', { name: 'Load traceability matrix', exact: true }).click();
  const entities = page.locator('#traceability-entities');
  await expect(entities.getByRole('button', { name: 'qa-review', exact: true })).toBeVisible();
  await entities.getByRole('button', { name: 'temperature v1', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Result details', exact: true })).toBeVisible();
  await expect(page.getByText('verification', { exact: true })).toBeVisible();
  await expect(page.getByText('result.created', { exact: true })).toBeVisible();
});
