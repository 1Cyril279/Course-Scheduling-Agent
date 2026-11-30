import { expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

// Use the bundled synthetic full-school rosters; override for other checkouts.
export const DATA_DIR =
  process.env.E2E_DATA_DIR ?? fileURLToPath(new URL('../../../examples/school_data', import.meta.url))
export const EVIDENCE_DIR = fileURLToPath(new URL(
  `../../../output/test-results/${process.env.SCHEDULER_E2E_ENGINE ?? 'chromium'}/${process.env.SCHEDULER_E2E_RUN ?? 'manual'}/evidence`,
  import.meta.url,
))

/** SHA-256 of each source file, pinned so a changed input fails loudly. */
export const FIXTURES = {
  'teachers.csv': {
    sha256: '1d792aa2d1ba4e77af69568cfed9837f00efdc3cc0a2dbc4c4ee60578fc94dd3',
    rows: 112,
  },
  'students.csv': {
    sha256: '6c06d4bb770caf0e8e8c13ec98d92984b8404c4c5710cf6e80c041291e0f71fc',
    rows: 1761,
  },
} as const

export type FixtureName = keyof typeof FIXTURES

export function fixturePath(name: FixtureName): string {
  return join(DATA_DIR, name)
}

export function fixtureBuffer(name: FixtureName): Buffer {
  return readFileSync(fixturePath(name))
}

export async function login(page: Page): Promise<void> {
  await page.goto('/')
  await page.getByLabel('账号').fill('admin')
  await page.getByLabel('密码').fill('admin123')
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByRole('link', { name: '数据导入' })).toBeVisible({ timeout: 20_000 })
}

export async function activeTermId(page: Page): Promise<string> {
  const response = await page.context().request.get('/api/v1/terms')
  const terms = (await response.json()) as { id: string }[]
  expect(terms.length, '需要至少一个学期').toBeGreaterThan(0)
  return terms[0].id
}
