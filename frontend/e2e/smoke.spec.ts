import { expect, test } from '@playwright/test';
import { uiLogin, API_URL, PASSWORD, apiToken } from './helpers';
import type { Protocol } from '../src/types';

test('operations, workflows, audit and MFA screens load online', async ({ page }) => {
  await uiLogin(page, 'admin');
  await page.getByRole('button', { name: 'Operations', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Regulated operations', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'H-MAX dashboard', exact: true })).toBeVisible();
  await expect(page.locator('.panel').filter({ hasText: 'H-MAX dashboard' }).getByText('assets', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Workflows', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Workflows and tasks', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Definitions', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'MFA / TOTP', exact: true })).toBeVisible();
  await expect(page.getByText('Not enabled', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Verify audit chain', exact: true }).click();
  await expect(page.getByText(/Audit chain is valid: true/)).toBeVisible();
});

test('protocol list loads the next bounded page', async ({ browser, request }) => {
  const context = await browser.newContext({
    baseURL: 'http://127.0.0.1:4173',
    serviceWorkers: 'block',
  });
  const page = await context.newPage();
  try {
    await uiLogin(page, 'admin');
    const token = await apiToken(request, 'admin');
    const response = await request.get(`${API_URL}/api/protocols?limit=500`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(response.status()).toBe(200);
    const source = await response.json() as Protocol[];
    expect(source.length).toBeGreaterThan(0);
    const firstPage = Array.from({ length: 100 }, (_, index) => ({
      ...source[index % source.length],
      id: `first-page-${index}`,
      code: `FIRST-PAGE-${String(index).padStart(3, '0')}`,
    }));
    const secondPage = [{ ...source[0], id: 'second-page-0', code: 'SECOND-PAGE-000' }];
    await page.route('**/api/protocols?*', async (route) => {
      const url = new URL(route.request().url());
      const offset = Number(url.searchParams.get('offset'));
      expect(url.searchParams.get('limit')).toBe('100');
      const body = offset === 0 ? firstPage : offset === 100 ? secondPage : [];
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      });
    });

    await page.locator('.section-heading').getByRole('button', { name: 'Refresh', exact: true }).click();
    await expect(page.locator('.protocol-card')).toHaveCount(100);
    await page.getByRole('button', { name: 'Load 100 more', exact: true }).click();
    await expect(page.locator('.protocol-card')).toHaveCount(101);
    await expect(page.getByText('SECOND-PAGE-000', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Load 100 more', exact: true })).toHaveCount(0);
  } finally {
    await context.close();
  }
});

test('shared browser removes the previous user workspace on logout', async ({ browser }) => {
  const context = await browser.newContext({
    baseURL: 'http://127.0.0.1:4173',
    serviceWorkers: 'block',
  });
  const page = await context.newPage();
  try {
    await uiLogin(page, 'admin');
    await page.getByRole('button', { name: 'Create a protocol', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Create a protocol', exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Administration', exact: true }).click();
    await page.getByRole('button', { name: 'Audit trail', exact: true }).click();
    await expect(page.locator('.panel table tbody tr').first()).toBeVisible();
    await page.getByRole('button', { name: 'Sign out', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Secure sign in', exact: true })).toBeVisible();

    await page.getByLabel('Internal server URL', { exact: true }).fill(API_URL);
    await page.getByLabel('Username', { exact: true }).fill('executor');
    await page.getByLabel('Password', { exact: true }).fill(PASSWORD);
    await page.getByRole('button', { name: 'Online sign in', exact: true }).click();
    await expect(page.getByText('E2E-IQOQ-001', { exact: true })).toBeVisible();

    await expect.soft(page.getByRole('heading', { name: 'Create a protocol', exact: true })).toHaveCount(0);
    await page.getByRole('button', { name: 'Administration', exact: true }).click();
    await expect.soft(page.locator('.panel table tbody tr')).toHaveCount(0);
  } finally {
    await context.close();
  }
});
