import { expect, test } from '@playwright/test';
import { uiLogin } from './helpers';

test('mobile viewport keeps online operations usable without page overflow', async ({ page }) => {
  await uiLogin(page, 'executor');
  await page.getByRole('button', { name: 'Operations', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Regulated operations', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'H-MAX dashboard', exact: true })).toBeVisible();
  const dimensions = await page.evaluate(() => ({ width: window.innerWidth, height: window.innerHeight, scrollWidth: document.documentElement.scrollWidth }));
  expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.width + 1);
  const navigation = await page.locator('.tabs').boundingBox();
  expect(navigation).not.toBeNull();
  expect(navigation!.y + navigation!.height).toBeLessThanOrEqual(dimensions.height + 1);
});
