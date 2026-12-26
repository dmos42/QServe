import { expect, test } from '@playwright/test';
import { API_URL, apiToken, uiLogin } from './helpers';
import type { Asset, ConclusionProposal, Deviation, InspectionSnapshot, Protocol, RawDataSet, Report, User, WorkflowTask } from '../src/types';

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

test('global search loads cursor pages and deduplicates by type and id', async ({ page }) => {
  await uiLogin(page, 'admin');
  const first = {
    type: 'asset', id: 'asset-1', code: 'PAGE-1', label: 'First page',
    scope: { site_id: 'site-1', domain: 'equipment' }, record: {},
  };
  const second = {
    type: 'asset', id: 'asset-2', code: 'PAGE-2', label: 'Second page',
    scope: { site_id: 'site-1', domain: 'equipment' }, record: {},
  };
  const cursors: Array<string | null> = [];
  await page.route('**/api/search?*', async (route) => {
    const url = new URL(route.request().url());
    expect(url.searchParams.get('q')).toBe('PAGED');
    const after = url.searchParams.get('after');
    cursors.push(after);
    const results = after === 'cursor-1' ? [first, second] : [first];
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        query: 'PAGED', count: results.length, results,
        has_more: after === null,
        next_after: after === null ? 'cursor-1' : null,
      }),
    });
  });
  await page.getByLabel('Search', { exact: true }).fill('PAGED');
  await expect(page.getByText('PAGE-1', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Load 100 more', exact: true }).click();
  await expect(page.getByText('PAGE-2', { exact: true })).toBeVisible();
  await expect(page.locator('.search-results article')).toHaveCount(2);
  expect(cursors).toEqual([null, 'cursor-1']);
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

test('deviation tracking applies status and overdue filters', async ({ page }) => {
  await uiLogin(page, 'executor');
  const deviation: Deviation = {
    id: 'deviation-1',
    protocol_id: 'protocol-1',
    step_key: 'temperature',
    description: 'Overdue temperature investigation',
    impact: { result: true },
    justification: 'Controlled assessment',
    status: 'open',
    version: 1,
    external_reference: null,
    created_by: 'user-1',
    approved_by: null,
    approved_at: null,
    rejection_reason: null,
    due_at: '2020-01-01T00:00:00Z',
    is_overdue: true,
    created_at: '2020-01-01T00:00:00Z',
    updated_at: '2020-01-01T00:00:00Z',
  };
  let requestedUrl = '';
  await page.route('**/api/deviations?*', async (route) => {
    requestedUrl = route.request().url();
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([deviation]) });
  });
  await page.getByRole('button', { name: 'Operations', exact: true }).click();
  const panel = page.locator('.panel').filter({ hasText: 'Deviation tracking' });
  await expect(panel.getByText('Overdue temperature investigation', { exact: true })).toBeVisible();
  await panel.locator('select').selectOption('open');
  await panel.locator('input[type="checkbox"]').check();
  await panel.getByRole('button', { name: 'Apply', exact: true }).click();
  await expect.poll(() => requestedUrl ? new URL(requestedUrl).searchParams.get('status') : null).toBe('open');
  await expect.poll(() => requestedUrl ? new URL(requestedUrl).searchParams.get('overdue') : null).toBe('true');
});

test('dashboard filters are applied as timezone-aware ISO periods', async ({ page }) => {
  await uiLogin(page, 'admin');
  let dashboardUrl = '';
  await page.route('**/api/dashboard?*', async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response });
    dashboardUrl = route.request().url();
  });
  await page.getByRole('button', { name: 'Operations', exact: true }).click();
  const panel = page.locator('.panel').filter({ hasText: 'H-MAX dashboard' });
  await panel.getByLabel('Domain', { exact: true }).fill('equipment');
  await panel.getByLabel('Start (local timezone)', { exact: true }).fill('2026-01-01T00:00');
  await panel.getByLabel('End (local timezone)', { exact: true }).fill('2026-12-31T00:00');
  await panel.getByRole('button', { name: 'Apply', exact: true }).click();
  await expect.poll(() => dashboardUrl ? new URL(dashboardUrl).searchParams.get('domain') : null).toBe('equipment');
  await expect.poll(() => dashboardUrl ? new URL(dashboardUrl).searchParams.get('start_at') : null).toMatch(/^2026-01-01T.*Z$/);
  await expect.poll(() => dashboardUrl ? new URL(dashboardUrl).searchParams.get('end_at') : null).toMatch(/^2026-12-31T.*Z$/);
});

test('asset alert thresholds are validated, versioned and persisted', async ({ page, request }) => {
  await uiLogin(page, 'admin');
  await page.getByRole('button', { name: 'Operations', exact: true }).click();
  const dashboard = page.locator('.panel').filter({ hasText: 'H-MAX dashboard' });
  await dashboard.getByRole('combobox', { name: 'Site', exact: true }).selectOption({ index: 1 });
  await dashboard.getByRole('button', { name: 'Apply', exact: true }).click();
  const panel = page.locator('.panel').filter({ hasText: 'Asset alert policy' });
  const card = panel.locator('article').filter({ hasText: 'E2E-EQ-001' });
  const input = card.getByLabel('Alert thresholds for E2E-EQ-001', { exact: true });
  await expect(input).toBeVisible();
  await input.fill('30, 30');
  await card.getByRole('button', { name: 'Save thresholds', exact: true }).click();
  await expect(page.locator('.error.banner')).toContainText('unique integer thresholds');
  await input.fill('120, 60, 30');
  await card.getByRole('button', { name: 'Save thresholds', exact: true }).click();
  await expect(page.locator('.success.banner')).toContainText('Thresholds saved for E2E-EQ-001.');
  await expect(input).toHaveValue('120, 60, 30');

  const token = await apiToken(request, 'admin');
  const sitesResponse = await request.get(`${API_URL}/api/sites`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const sites = await sitesResponse.json() as Array<{ id: string; code: string }>;
  const assetsResponse = await request.get(`${API_URL}/api/assets?site_id=${sites[0].id}&limit=500`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const assets = await assetsResponse.json() as Asset[];
  expect(assets.find((asset) => asset.code === 'E2E-EQ-001')?.alert_thresholds).toEqual([120, 60, 30]);
});

test('audit panel loads cursor pages, filters critical events and exports CSV', async ({ page }) => {
  await uiLogin(page, 'admin');
  const cursors: Array<string | null> = [];
  const pageUrls: string[] = [];
  const event = (id: number, action: string) => ({
    id,
    event_id: `event-${id}`,
    occurred_at: '2026-01-01T00:00:00Z',
    user_id: 'user-1',
    site_id: 'site-1',
    domain: 'equipment',
    entity_type: 'protocol',
    entity_id: `protocol-${id}`,
    action,
    old_value: null,
    new_value: null,
    reason: null,
    device_id: null,
    request_id: 'request-1',
    details: { domain: 'equipment' },
    previous_hash: '0'.repeat(64),
    hash: id.toString().padStart(64, '0'),
  });
  await page.route('**/api/audit/page?*', async (route) => {
    const url = new URL(route.request().url());
    const after = url.searchParams.get('after');
    cursors.push(after);
    pageUrls.push(route.request().url());
    const first = after === null;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        events: [event(first ? 2 : 1, first ? 'protocol.status_changed' : 'signature.created')],
        has_more: first,
        next_after: first ? '2' : null,
      }),
    });
  });
  let exportUrl = '';
  await page.route('**/api/audit/export?*', async (route) => {
    exportUrl = route.request().url();
    await route.fulfill({ status: 200, contentType: 'text/csv', body: 'id\n1\n' });
  });
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  await page.getByRole('button', { name: 'Audit trail', exact: true }).click();
  await expect(page.locator('.panel table tbody tr')).toHaveCount(1);
  await page.getByRole('button', { name: 'Load 100 more events', exact: true }).click();
  await expect(page.locator('.panel table tbody tr')).toHaveCount(2);
  expect(cursors).toEqual([null, '2']);

  await page.getByLabel('Critical events only', { exact: true }).check();
  await page.getByRole('button', { name: 'Apply', exact: true }).click();
  await expect.poll(() => pageUrls.at(-1) ? new URL(pageUrls.at(-1)!).searchParams.get('critical') : null).toBe('true');
  const downloadPromise = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Export critical events', exact: true }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe('qserve-audit-critical.csv');
  expect(new URL(exportUrl).searchParams.get('critical')).toBe('true');
});

test('report conclusion proposal survives online status refresh', async ({ page }) => {
  await uiLogin(page, 'admin');
  await page.locator('.protocol-card').filter({ has: page.getByRole('heading', { name: 'E2E-IQOQ-001', exact: true }) }).getByRole('button', { name: 'Download', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'E2E-IQOQ-001', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Start execution', exact: true }).click();
  await expect(page.locator('.section-heading .badge')).toHaveText('in_progress');
  await page.getByRole('button', { name: 'Submit for review', exact: true }).click();
  await expect(page.locator('.section-heading .badge')).toHaveText('results_review');
  await page.route('**/api/protocols/*/status', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
  });
  const proposal: ConclusionProposal = {
    code: 'non_conformant_with_approved_deviation',
    label: 'Non-conformant with approved deviation',
    incomplete_steps: [],
    non_conformant_steps: ['visual'],
    open_deviation_ids: [],
  };
  await page.route('**/api/reports/protocols/*/conclusion?*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(proposal) });
  });
  await page.getByRole('button', { name: 'report_draft', exact: true }).click();
  await expect(page.locator('.section-heading .badge')).toHaveText('report_draft');
  await expect(page.getByText(/System-proposed conclusion:/)).toContainText(proposal.label);
  await expect(page.getByRole('textbox', { name: 'Author-validated conclusion', exact: true })).toHaveValue(proposal.label);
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
