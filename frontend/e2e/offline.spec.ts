import { createHash } from 'node:crypto';
import { expect, test } from '@playwright/test';
import { API_URL, apiProtocolId, apiToken, uiLogin } from './helpers';

interface ResultItem {
  id: string;
  step_key: string;
  version: number;
  value: { data: number };
}

interface AttachmentItem {
  id: string;
  original_name: string;
  sha256: string;
}

test('offline execution, conflict resolution and attachment resume', async ({ page, context, request, browser }, testInfo) => {
  const protocolCode = `E2E-IQOQ-001-${testInfo.project.name}`;
  const protocolId = await apiProtocolId(request, protocolCode);
  await uiLogin(page, 'executor', 'online', protocolCode);
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => undefined));
  await page.locator('.protocol-card').filter({ hasText: protocolCode }).getByRole('button', { name: 'Download', exact: true }).click();
  await expect(page.getByRole('heading', { name: protocolCode, exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Start execution', exact: true }).click();
  let temperatureCard = page.locator('.step-card').filter({ hasText: 'Temperature' });
  await temperatureCard.getByLabel('Temperature', { exact: true }).fill('20');
  await temperatureCard.getByRole('button', { name: 'Save result', exact: true }).click();
  await expect(page.getByText('Result saved locally.', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: /Synchronization/ }).click();
  await page.getByRole('button', { name: 'Synchronize', exact: true }).click();
  await expect(page.locator('.receipt').filter({ hasText: 'accepted' })).toBeVisible();

  const token = await apiToken(request);
  const serverCorrection = await request.post(`${API_URL}/api/protocols/${protocolId}/results`, {
    headers: { Authorization: `Bearer ${token}` },
    data: {
      step_key: 'temperature',
      value: 22,
      base_version: 1,
      correction_reason: 'Server correction',
      device_id: 'e2e-api-executor-0001',
    },
  });
  expect(serverCorrection.status()).toBe(201);

  await context.setOffline(true);
  await page.reload();
  await uiLogin(page, 'executor', 'offline', protocolCode);
  await expect(page.locator('.badge.warning').filter({ hasText: 'Offline' })).toBeVisible();
  await page.getByRole('button', { name: 'Open', exact: true }).click();
  temperatureCard = page.locator('.step-card').filter({ hasText: 'Temperature' });
  await temperatureCard.getByLabel('Temperature', { exact: true }).fill('21');
  await temperatureCard.getByLabel('Correction reason (required)', { exact: true }).fill('Device correction');
  await temperatureCard.getByRole('button', { name: 'Save result', exact: true }).click();
  await expect(page.getByText('Result saved locally.', { exact: true })).toBeVisible();

  await context.setOffline(false);
  await page.getByRole('button', { name: 'Protocols', exact: true }).click();
  await page.locator('.section-heading').getByRole('button', { name: 'Refresh', exact: true }).click();
  await expect(page.locator('.badge.ok').filter({ hasText: 'Online' })).toBeVisible();
  await page.getByRole('button', { name: /Synchronization/ }).click();
  await page.getByRole('button', { name: 'Synchronize', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Conflicts to resolve', exact: true })).toBeVisible();
  const conflict = page.locator('.conflict').filter({ hasText: 'result' });
  await conflict.getByLabel('Current server version', { exact: true }).fill('2');
  await conflict.getByLabel('Reason', { exact: true }).fill('Resolved device correction');
  await conflict.getByRole('button', { name: 'Rebase and keep', exact: true }).click();
  await page.getByRole('button', { name: 'Synchronize', exact: true }).click();
  await expect(page.locator('.receipt').filter({ hasText: 'accepted' })).toHaveCount(2);

  const resultsResponse = await request.get(`${API_URL}/api/protocols/${protocolId}/results`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(resultsResponse.status()).toBe(200);
  const results = await resultsResponse.json() as ResultItem[];
  const latest = results.filter((item) => item.step_key === 'temperature').sort((a, b) => b.version - a.version)[0];
  expect(latest.version).toBe(3);
  expect(latest.value.data).toBe(21);

  const attachmentContext = await browser.newContext({ baseURL: 'http://127.0.0.1:4173', serviceWorkers: 'block' });
  const attachmentPage = await attachmentContext.newPage();
  await uiLogin(attachmentPage, 'executor', 'online', protocolCode);
  await attachmentPage.locator('.protocol-card').filter({ hasText: protocolCode }).getByRole('button', { name: 'Download', exact: true }).click();
  await expect(attachmentPage.getByRole('heading', { name: protocolCode, exact: true })).toBeVisible();
  const evidenceCard = attachmentPage.locator('.step-card').filter({ hasText: 'Attached evidence' });
  const evidence = Buffer.from('E2E raw evidence\n');
  await evidenceCard.locator('input[type=file]').setInputFiles({ name: 'evidence.txt', mimeType: 'text/plain', buffer: evidence });
  await evidenceCard.getByRole('button', { name: 'Save result', exact: true }).click();
  await expect(attachmentPage.getByText('Result saved locally.', { exact: true })).toBeVisible();
  let interruptAttachment = true;
  await attachmentPage.route('**/api/attachments', async (route) => {
    if (interruptAttachment && route.request().method() === 'POST') {
      await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Simulated attachment interruption' }) });
    } else await route.continue();
  });
  await attachmentPage.getByRole('button', { name: /Synchronization/ }).click();
  await attachmentPage.getByRole('button', { name: 'Synchronize', exact: true }).click();
  await expect(attachmentPage.locator('.error.banner')).toContainText('Simulated attachment interruption');
  interruptAttachment = false;
  await attachmentPage.getByRole('button', { name: 'Synchronize', exact: true }).click();
  await expect(attachmentPage.locator('.success.banner').filter({ hasText: 'Saved' })).toBeVisible();
  await attachmentPage.unroute('**/api/attachments');
  await attachmentContext.close();

  const attachmentsResponse = await request.get(`${API_URL}/api/attachments?protocol_id=${protocolId}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(attachmentsResponse.status()).toBe(200);
  const attachments = await attachmentsResponse.json() as AttachmentItem[];
  const attachment = attachments.find((item) => item.original_name === 'evidence.txt');
  expect(attachment).toBeDefined();
  expect(attachment!.sha256).toBe(createHash('sha256').update(evidence).digest('hex'));
  const contentResponse = await request.get(`${API_URL}/api/attachments/${attachment!.id}/content`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(contentResponse.status()).toBe(200);
  expect(await contentResponse.body()).toEqual(evidence);
});
