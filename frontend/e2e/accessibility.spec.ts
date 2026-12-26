import { expect, test, type Page } from '@playwright/test';
import { uiLogin } from './helpers';
import type { WorkflowDefinition } from '../src/types';

test.use({ serviceWorkers: 'block' });

const workflow: WorkflowDefinition = {
  id: '11111111-1111-4111-8111-111111111111',
  code: 'ACCESSIBLE-WF',
  version: 1,
  domain: 'equipment',
  site_id: null,
  status: 'effective',
  definition: { transitions: { draft: ['in_review'] }, tasks: [] },
  content_hash: 'a'.repeat(64),
  created_by: '22222222-2222-4222-8222-222222222222',
  effective_at: '2026-01-01T00:00:00Z',
  retired_at: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

async function openWorkflows(page: Page): Promise<void> {
  await uiLogin(page, 'admin');
  await page.route('**/api/workflows?*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([workflow]) });
  });
  await page.route('**/api/tasks?*', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
  });
  await page.getByRole('button', { name: 'Workflows', exact: true }).click();
  await expect(page.locator('summary')).toBeVisible();
}

function channel(value: number): number {
  const normalized = value / 255;
  return normalized <= 0.04045 ? normalized / 12.92 : ((normalized + 0.055) / 1.055) ** 2.4;
}

function luminance(color: string): number {
  const values = color.match(/[\d.]+/g)?.slice(0, 3).map(Number) ?? [0, 0, 0];
  return channel(values[0]) * 0.2126 + channel(values[1]) * 0.7152 + channel(values[2]) * 0.0722;
}

function contrast(first: string, second: string): number {
  const a = luminance(first);
  const b = luminance(second);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

test('interactive controls have accessible names and 24px minimum targets', async ({ page }) => {
  await openWorkflows(page);
  for (const tab of ['Operations', 'Workflows', 'Administration']) {
    await page.getByRole('button', { name: tab, exact: true }).click();
    await page.waitForTimeout(150);
    const violations = await page.evaluate(() => {
      const elements = Array.from(document.querySelectorAll<HTMLElement>('button, input, select, textarea, summary, a[href], [tabindex]:not([tabindex="-1"])'));
      return elements.flatMap((element) => {
        const style = getComputedStyle(element);
        const rect = element.getBoundingClientRect();
        if (style.display === 'none' || style.visibility === 'hidden' || rect.width === 0 || rect.height === 0) return [];
        const label = element.getAttribute('aria-label') || element.closest('label')?.textContent?.trim() || element.textContent?.trim() || element.getAttribute('title');
        const issues: string[] = [];
        if (!label) issues.push(`${element.tagName}: accessible name`);
        if (rect.width < 24 || rect.height < 24) issues.push(`${element.tagName}.${element.className}: ${rect.width}x${rect.height}`);
        return issues;
      });
    });
    expect(violations, tab).toEqual([]);
  }
});

test('keyboard focus is visible and not obscured by the sticky header', async ({ page }) => {
  await openWorkflows(page);
  await page.evaluate(() => (document.activeElement instanceof HTMLElement ? document.activeElement.blur() : undefined));
  let found = false;
  for (let index = 0; index < 50; index += 1) {
    await page.keyboard.press('Tab');
    found = await page.evaluate(() => document.activeElement?.tagName === 'SUMMARY');
    if (found) break;
  }
  expect(found).toBe(true);
  const outline = await page.locator('summary').evaluate((element) => {
    const style = getComputedStyle(element);
    return { width: Number.parseFloat(style.outlineWidth), style: style.outlineStyle };
  });
  expect(outline.style).not.toBe('none');
  expect(outline.width).toBeGreaterThanOrEqual(3);
  const summary = await page.locator('summary').boundingBox();
  const header = await page.locator('.topbar').boundingBox();
  expect(summary).not.toBeNull();
  expect(header).not.toBeNull();
  expect(summary!.y).toBeGreaterThanOrEqual(header!.y + header!.height - 1);
});

test('placeholder and solid control colors meet text contrast minimums', async ({ page }) => {
  await page.goto('/');
  await page.locator('select').first().selectOption('en');
  const placeholder = await page.getByLabel('Internal server URL', { exact: true }).evaluate((element) => ({
    color: getComputedStyle(element, '::placeholder').color,
    background: getComputedStyle(element).backgroundColor,
  }));
  expect(contrast(placeholder.color, placeholder.background)).toBeGreaterThanOrEqual(4.5);

  await uiLogin(page, 'admin');
  const colors = await page.evaluate(() => {
    const read = (selector: string) => {
      const style = getComputedStyle(document.querySelector(selector)!);
      return { color: style.color, background: style.backgroundColor };
    };
    return [read('button:not(.secondary)'), read('button.secondary'), read('.badge.ok')];
  });
  for (const pair of colors) expect(contrast(pair.color, pair.background)).toBeGreaterThanOrEqual(4.5);
});
