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

test('mobile targets, accessible names, reflow and focused content remain usable at 320px', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await uiLogin(page, 'executor');
  for (const tab of ['Operations', 'Workflows', 'Administration']) {
    await page.getByRole('button', { name: tab, exact: true }).click();
    await page.waitForTimeout(150);
    const result = await page.evaluate(() => {
      const elements = Array.from(document.querySelectorAll<HTMLElement>('main button, main input, main select, main textarea, main summary, main [tabindex]:not([tabindex="-1"])'));
      const violations = elements.flatMap((element) => {
        const rect = element.getBoundingClientRect();
        const style = getComputedStyle(element);
        if (style.display === 'none' || style.visibility === 'hidden' || rect.width === 0 || rect.height === 0) return [];
        const label = element.getAttribute('aria-label') || element.closest('label')?.textContent?.trim() || element.textContent?.trim();
        const issues: string[] = [];
        if (!label) issues.push(`${element.tagName}: name`);
        if (rect.width < 24 || rect.height < 24) issues.push(`${element.tagName}: ${rect.width}x${rect.height}`);
        return issues;
      });
      return { violations, width: window.innerWidth, scrollWidth: document.documentElement.scrollWidth };
    });
    expect(result.violations, tab).toEqual([]);
    expect(result.scrollWidth).toBeLessThanOrEqual(result.width + 1);
  }
  const focused = page.locator('main button').last();
  await focused.focus();
  const button = await focused.boundingBox();
  const navigation = await page.locator('.tabs').boundingBox();
  expect(button).not.toBeNull();
  expect(navigation).not.toBeNull();
  expect(button!.y + button!.height).toBeLessThanOrEqual(navigation!.y + 1);
});
