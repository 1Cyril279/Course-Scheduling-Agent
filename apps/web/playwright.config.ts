import { defineConfig, devices } from '@playwright/test'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const webRoot = fileURLToPath(new URL('.', import.meta.url))
const repoRoot = fileURLToPath(new URL('../..', import.meta.url))

const engine = process.env.SCHEDULER_E2E_ENGINE ?? 'chromium'
const runId = process.env.SCHEDULER_E2E_RUN ?? 'manual'
const offset = ({ chromium: 0, firefox: 1, webkit: 2 } as Record<string, number>)[engine] ?? 0
const API_PORT = Number(process.env.E2E_API_PORT ?? 8123 + offset)
const WEB_PORT = Number(process.env.E2E_WEB_PORT ?? 5199 + offset)

// Every run gets its own database, storage directory and ports, so a test run
// can never touch the development database.
const runRoot = mkdtempSync(join(tmpdir(), 'scheduler-e2e-'))

function inheritedEnv(extra: Record<string, string>): Record<string, string> {
  const base: Record<string, string> = {}
  for (const [key, value] of Object.entries(process.env)) {
    if (typeof value === 'string') base[key] = value
  }
  // The dev database must not leak into the run through the ambient environment.
  delete base.DATABASE_URL
  delete base.LOCAL_DATABASE_URL
  delete base.LOCAL_STORAGE_ROOT
  return { ...base, ...extra }
}

export default defineConfig({
  testDir: './e2e',
  outputDir: join(repoRoot, 'output/test-results', engine, runId),
  timeout: 120_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  reporter: [
    ['list'],
    ['html', { open: 'never', outputFolder: join(repoRoot, 'output/playwright-report', engine, runId) }],
  ],
  use: {
    baseURL: `http://127.0.0.1:${WEB_PORT}`,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
    { name: 'firefox', testMatch: '**/core-cross-browser.spec.ts', use: { ...devices['Desktop Firefox'] } },
    { name: 'webkit', testMatch: '**/core-cross-browser.spec.ts', use: { ...devices['Desktop Safari'] } },
  ].filter((project) => project.name === engine),
  webServer: [
    {
      command: `.venv/bin/uvicorn apps.api.main:app --host 127.0.0.1 --port ${API_PORT}`,
      cwd: repoRoot,
      url: `http://127.0.0.1:${API_PORT}/api/health`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: inheritedEnv({
        APP_ENV: 'test',
        DATABASE_URL: `sqlite:///${join(runRoot, 'e2e.db')}`,
        LOCAL_STORAGE_ROOT: join(runRoot, 'storage'),
        OBJECT_STORAGE_DRIVER: 'local',
        USE_CELERY: 'false',
        SEED_DEMO: 'true',
        COOKIE_SECURE: 'false',
      }),
    },
    {
      // Vite 8 binds `localhost`, which resolves to IPv6 only; pin it to IPv4 so
      // the readiness probe and baseURL below reach the same socket.
      command: `npm run dev -- --host 127.0.0.1 --port ${WEB_PORT} --strictPort`,
      cwd: webRoot,
      url: `http://127.0.0.1:${WEB_PORT}`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: inheritedEnv({ LOCAL_API_URL: `http://127.0.0.1:${API_PORT}` }),
    },
  ],
})
