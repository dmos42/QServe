import { expect, test } from '@playwright/test';
import { uiLogin } from './helpers';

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
