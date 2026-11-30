import { expect, test } from '@playwright/test'
import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { EVIDENCE_DIR, FIXTURES, fixturePath, login, type FixtureName } from './helpers'

/**
 * Full import loop through the real UI against an isolated database.
 *
 * The source files are the school's original rosters. Their SHA-256 values are
 * pinned so a changed input fails loudly instead of silently re-baselining.
 */

test.beforeAll(() => {
  mkdirSync(EVIDENCE_DIR, { recursive: true })
  for (const [name, spec] of Object.entries(FIXTURES)) {
    const content = readFileSync(fixturePath(name as FixtureName))
    const actual = createHash('sha256').update(content).digest('hex')
    expect(actual, `SHA-256 mismatch for ${name}`).toBe(spec.sha256)
  }
})

async function importFile(
  page: import('@playwright/test').Page,
  typeLabel: string,
  name: FixtureName,
) {
  await page.goto('/imports')
  await page.getByLabel('导入类型').selectOption({ label: typeLabel })
  await page.locator('input[type="file"]').setInputFiles(fixturePath(name))
  await page.getByRole('button', { name: '上传并检查' }).click()
  await expect(page.getByTestId('import-filename')).toHaveText(name)
}

test('imports the authoritative school student and teacher rosters end to end', async ({ page }) => {
  await login(page)

  // Console capture starts after sign-in: the anonymous `GET /me` that runs
  // before login is expected to answer 401 and is not a page defect.
  const consoleErrors: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text())
  })

  await page.getByRole('link', { name: '数据导入' }).click()

  // --- teachers ---
  await importFile(page, '教师信息', 'teachers.csv')
  await expect(page.getByTestId('import-rows')).toHaveText('112')
  await expect(page.getByTestId('import-errors')).toHaveText('0')
  // Teachers arrive before their class references and one unconfigured subject.
  // These pending references are resolved by the full seven-table import.
  await expect(page.getByTestId('import-pending')).not.toHaveText('0')
  await expect(page.getByText('教师周容量待补充')).not.toBeVisible()
  await expect(page.getByText(/科目尚未配置/)).toBeVisible()

  await expect(page.getByTestId('import-status')).toContainText('validated')
  const pendingConfirmation = page.getByRole('checkbox')
  if (await pendingConfirmation.count()) await pendingConfirmation.check()
  await page.getByTestId('import-actions').getByRole('button').click()
  // School teacher numbers T0001–T0112 are distinct from the demo T001–T004.
  await expect(page.getByTestId('import-committed')).toContainText('新增 112 条')
  await expect(page.getByTestId('import-committed')).toContainText('更新 0 条')
  await page.screenshot({ path: join(EVIDENCE_DIR, 'import-teachers-committed.png'), fullPage: true })

  // --- students ---
  await page.reload()
  await importFile(page, '学生与选科', 'students.csv')
  await expect(page.getByTestId('import-rows')).toHaveText('1761')
  await expect(page.getByTestId('import-errors')).toHaveText('0')
  await expect(page.getByTestId('import-status')).toContainText('validated')
  const studentPendingConfirmation = page.getByRole('checkbox')
  if (await studentPendingConfirmation.count()) await studentPendingConfirmation.check()
  await page.getByTestId('import-actions').getByRole('button').click()
  await expect(page.getByTestId('import-committed')).toContainText('新增 1761 条')
  await page.screenshot({ path: join(EVIDENCE_DIR, 'import-students-committed.png'), fullPage: true })

  // --- results are visible in the data page ---
  await page.getByRole('link', { name: '排课数据' }).click()
  await expect(page.getByText('高一1班').first()).toBeVisible({ timeout: 20_000 })

  expect(consoleErrors, `console errors: ${consoleErrors.join(' | ')}`).toEqual([])
})

test('re-importing the same roster updates instead of duplicating', async ({ page }) => {
  await login(page)
  await importFile(page, '教师信息', 'teachers.csv')
  const pendingConfirmation = page.getByRole('checkbox')
  if (await pendingConfirmation.count()) await pendingConfirmation.check()
  await page.getByTestId('import-actions').getByRole('button').click()
  // Same file, same identities: nothing new is created, every row updates.
  await expect(page.getByTestId('import-committed')).toContainText('新增 0 条')
  await expect(page.getByTestId('import-committed')).toContainText('更新 112 条')
})

test('changing encoding invalidates an in-flight check without leaving upload disabled', async ({ page }) => {
  await login(page)
  await page.goto('/imports')
  await page.route('**/api/v1/imports', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 500))
    await route.continue().catch(() => undefined)
  })
  await page.locator('input[type="file"]').setInputFiles(fixturePath('teachers.csv'))
  await page.getByRole('button', { name: '上传并检查' }).click()
  await page.getByLabel('文件编码').selectOption('gb18030')
  await expect(page.getByRole('button', { name: '上传并检查' })).toBeEnabled()
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('rejects a file type that is neither Excel nor CSV', async ({ page }) => {
  await login(page)
  await page.goto('/imports')
  await page.getByLabel('导入类型').selectOption({ label: '教师信息' })
  await page.locator('input[type="file"]').setInputFiles({
    name: 'teachers.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('not a spreadsheet'),
  })
  await page.getByRole('button', { name: '上传并检查' }).click()
  await expect(page.locator('.error-banner')).toContainText('可上传 .xlsx 或 .csv')
})
