import { expect, test, type Locator } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { login } from './helpers'
import { api } from './synthetic'

async function pressSelect(select: Locator, value: string) {
  const options = await select.locator('option').evaluateAll((nodes) =>
    nodes.map((node) => (node as HTMLOptionElement).value))
  const current = options.indexOf(await select.inputValue())
  const destination = options.indexOf(value)
  expect(destination).toBeGreaterThanOrEqual(0)
  const direction = destination > current ? 'ArrowDown' : 'ArrowUp'
  for (let i = 0; i < Math.abs(destination - current); i++) await select.press(direction)
  await expect(select).toHaveValue(value)
}

test('core schedule workflow with keyboard, idempotent recovery and export', async ({ page, browserName }) => {
  await login(page)
  const client = api(page)
  const term = await client.send<{ id: string }>('post', '/api/v1/terms', {
    academic_year: '浏览器验收', semester: '隔离课表',
    starts_on: '2026-09-01', ends_on: '2027-01-31', active: false,
  })
  const config = await client.send<{ id: string; revision: number }>(
    'post', `/api/v1/terms/${term.id}/schedule-configs`, { name: '浏览器测试作息' },
  )
  await client.send('post', `/api/v1/schedule-configs/${config.id}/publish`, {
    expected_revision: config.revision,
  })
  const group = await client.send<{ id: string }>('post', '/api/v1/admin-classes', {
    term_id: term.id, name: '浏览器测试班', grade: '高一', student_count: 30,
  })
  const subject = (await client.get<{ id: string; code: string }[]>('/api/v1/subjects'))
    .find((row) => row.code === 'MATH')!
  const teacher = await client.send<{ id: string }>('post', '/api/v1/teachers', {
    employee_no: `E2E-${crypto.randomUUID().slice(0, 8)}`, name: '浏览器测试教师',
    subject_code: subject.code, weekly_capacity: 10, grade_ids: ['高一'],
  })
  const room = await client.send<{ id: string }>('post', '/api/v1/rooms', {
    name: `浏览器教室-${crypto.randomUUID().slice(0, 8)}`,
    room_type: '普通教室', capacity: 60,
  })
  await client.send('post', '/api/v1/course-requirements', {
    term_id: term.id, subject_id: subject.id, target_type: 'admin_class', target_id: group.id,
    teacher_id: teacher.id, room_id: room.id, weekly_lessons: 1, duration: 1,
  })
  await page.evaluate((termId) => localStorage.setItem('scheduler.activeTermId', termId), term.id)
  await page.goto('/schedule')
  if (browserName === 'chromium') {
    await page.route('**/schedule-jobs/*/events*', (route) => route.abort())
  }
  await page.getByRole('button', { name: '开始排课' }).click()
  const openWorkbench = page.getByRole('link', { name: '打开课表工作台' })
  await expect(openWorkbench).toBeVisible({ timeout: 35_000 })
  const versionId = (await openWorkbench.getAttribute('href'))!.split('/').at(-1)!
  const versionPath = `/api/v1/schedule-versions/${versionId}`
  type Entry = { id: string; target_id: string; day: number; period_id: string; locked: boolean }
  type Version = { entries: Entry[]; revision: number; state: string; strategy_review: { status?: string; validation_digest?: string } }
  const initial = await client.get<Version>(versionPath)
  const entry = initial.entries.find((row) => !row.locked)!
  expect(entry).toBeTruthy()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(`/workbench/${versionId}?view=admin_class&object=${entry.target_id}`)
  const card = page.locator(`button[data-entry-id="${entry.id}"]`).first()
  const quickMove = page.getByRole('button', { name: '调课', exact: true })
  await expect(quickMove).toHaveCount(0)
  await card.click()
  await expect(quickMove).toBeVisible()
  await expect(card.locator('..').getByRole('button', { name: '调课', exact: true })).toBeVisible()
  await quickMove.press('Enter')
  const dialog = page.getByRole('dialog', { name: /调课 ·/ })
  await expect(dialog).toBeVisible()
  await dialog.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(quickMove).toBeFocused()
  await quickMove.press('Enter')
  const day = dialog.getByLabel('移动到星期')
  const period = dialog.getByLabel('移动到节次')
  await expect(day).toBeVisible()
  const originalDay = await day.inputValue()
  let destination: string | undefined
  const options = await period.locator('option').evaluateAll((nodes) =>
    nodes.map((node) => (node as HTMLOptionElement).value))
  for (const candidate of options) {
    if (candidate === entry.period_id) continue
    const preview = await client.send<{ level: string; occupants: unknown[] }>(
      'post', `${versionPath}/move-preview`,
      { entry_id: entry.id, day: entry.day, period_id: candidate, expected_revision: initial.revision },
    )
    if (preview.level === 'ok' && !preview.occupants.length) {
      destination = candidate
      break
    }
  }
  expect(destination, '测试课表同日应有合法空时段').toBeTruthy()
  await pressSelect(period, destination!)
  await expect(day).toHaveValue(originalDay)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(391)
  await dialog.getByRole('button', { name: '预检并移动' }).press('Enter')
  await expect(dialog).toBeHidden()

  const commandPath = `**${versionPath}/commands`
  const keys: string[] = []
  if (browserName === 'chromium') {
    await page.route(commandPath, async (route) => {
      keys.push(route.request().postDataJSON().idempotency_key as string)
      if (keys.length === 1) {
        const response = await route.fetch()
        expect(response.ok()).toBeTruthy()
        await route.abort()
      } else await route.continue()
    })
  }
  await page.getByRole('button', { name: '确认移动', exact: true }).press('Enter')
  if (browserName === 'chromium') {
    await page.getByRole('button', { name: '重试上次调课' }).press('Enter')
    expect(keys).toHaveLength(2)
    expect(keys[0]).toBe(keys[1])
    await page.unroute(commandPath)
  }
  const undo = page.getByRole('button', { name: '撤销', exact: true })
  await expect(undo).toBeEnabled()
  const changed = await client.get<Version>(versionPath)
  expect(changed.revision).toBe(initial.revision + 1)
  expect(changed.entries.find((row) => row.id === entry.id)?.period_id).toBe(destination)
  const undoResult = page.waitForResponse((response) =>
    response.request().method() === 'POST' && response.url().endsWith(`${versionPath}/commands`),
  )
  await undo.press('Enter')
  expect((await undoResult).ok()).toBeTruthy()
  await expect(undo).toBeDisabled()
  const restored = await client.get<Version>(versionPath)
  expect(restored.entries.find((row) => row.id === entry.id)?.period_id).toBe(entry.period_id)
  const lockResult = page.waitForResponse((response) =>
    response.request().method() === 'POST' && response.url().endsWith(`${versionPath}/commands`),
  )
  await page.getByRole('button', { name: /未锁定 允许拖动/ }).click()
  expect((await lockResult).ok()).toBeTruthy()
  await expect(card).toBeDisabled()
  await expect(quickMove).toHaveCount(0)
  if (restored.strategy_review.status === 'pending') {
    await page.getByRole('button', { name: '接受当前软约束取舍' }).press('Enter')
    await expect(page.getByText(/已接受当前 .* 项软约束取舍/)).toBeVisible()
  }
  await page.goto('/versions')
  await page.locator(`button[data-version-id="${versionId}"]`).click()
  await page.getByRole('button', { name: '检查并发布' }).click()
  await expect(page.locator(`button[data-version-id="${versionId}"]`)).toContainText('published')
  await page.getByRole('button', { name: 'Excel', exact: true }).click()
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('button', { name: /下载 .*xlsx/ }).click(),
  ])
  expect((await readFile(await download.path())).subarray(0, 2).toString()).toBe('PK')
})
