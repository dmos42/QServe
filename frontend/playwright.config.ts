import { defineConfig, devices } from '@playwright/test';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('.', import.meta.url));

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  reporter: [['list']],
  use: {
    baseURL: 'http://127.0.0.1:4173',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    serviceWorkers: 'allow',
  },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] }, testIgnore: 'mobile.spec.ts' },
    { name: 'firefox', use: { ...devices['Desktop Firefox'] }, testIgnore: 'mobile.spec.ts' },
    { name: 'webkit', use: { ...devices['Desktop Safari'] }, testIgnore: 'mobile.spec.ts' },
    { name: 'mobile-chromium', use: { ...devices['Pixel 7'] }, testMatch: 'mobile.spec.ts' },
  ],
  webServer: [
    {
      command: 'bash e2e/start-backend.sh',
      cwd: root,
      url: 'http://127.0.0.1:8000/health/ready',
      reuseExistingServer: false,
      timeout: 120_000,
      env: { PYTHON_BIN: process.env.PYTHON_BIN ?? 'python' },
    },
    {
      command: './node_modules/.bin/vite preview --bypass-lock',
      cwd: root,
      url: 'http://127.0.0.1:4173',
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
});
