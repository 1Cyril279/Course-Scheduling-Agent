import { expect, test, type Locator } from '@playwright/test'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { EVIDENCE_DIR, activeTermId, fixtureBuffer, login } from './helpers'
import { api as syntheticApi, buildSyntheticSchedule, importRoster } from './synthetic'

/**
 * Workbench behaviour against a schedule built from a SYNTHETIC test
 * configuration (see e2e/synthetic.ts). Teacher and student records are imported
 * unchanged from school_data; the test supplies its own courses and rooms.
 * This timetable is not evidence about the full-school baseline.
 */
test.describe('workbench', () => {
  let versionId: string

  test.beforeAll(async ({ browser }) => {
    const page = await browser.newPage()
    await login(page)
    const termId = await activeTermId(page)
    await importRoster(page, termId, 'teachers', {
      name: 'teachers.csv',
      buffer: fixtureBuffer('teachers.csv'),
    })
    await importRoster(page, termId, 'students', {
      name: 'students.csv',
      buffer: fixtureBuffer('students.csv'),
    })
    versionId = await buildSyntheticSchedule(page, termId)
    await page.close()
  })


  async function scheduledClasses(page: import('@playwright/test').Page) {
    const client = syntheticApi(page)
    const version = await client.get<{ term_id: string; entries: Array<{ target_type: string; target_id: string }> }>(`/api/v1/schedule-versions/${versionId}`)
    const classes = await client.get<Array<{ id: string; name: string }>>(`/api/v1/admin-classes?term_id=${version.term_id}`)
    const scheduledIds = new Set(version.entries.filter((entry) => entry.target_type === 'admin_class').map((entry) => entry.target_id))
    const result = classes.filter((item) => scheduledIds.has(item.id))
    expect(result.length, 'synthetic schedule needs classes with real entries').toBeGreaterThan(0)
    return result
  }

  test('switches object views, selects objects and filters', async ({ page }) => {
    await login(page)
    await page.goto(`/workbench/${versionId}`)

    // Combined view groups by object instead of cramming the school into cells.
    await expect(page.getByRole('heading', { name: '综合视图' })).toBeVisible({ timeout: 20_000 })
    await expect(page.getByText(/共 \d+ 个对象/)).toBeVisible()
    // Object headers alone are insufficient: the grouped grid must contain a
    // real course card as well.
    const scheduled = await scheduledClasses(page)
    await page.getByLabel('搜索对象').fill(scheduled[0].name)
    await expect(page.locator('button[data-entry-id]').first()).toBeVisible({ timeout: 20_000 })
    await page.getByLabel('搜索对象').fill('')

    // Switch to the teacher view and pick an object; the heading follows.
    await page.getByRole('button', { name: '综合视图' }).click()
    await page.getByRole('option', { name: '教师', exact: true }).click()
    const objects = page.getByTestId('workbench-object')
    await expect(objects.first()).toBeVisible()
    await objects.first().click()
    await expect(objects.first()).toHaveAttribute('aria-pressed', 'true')
    const heading = await page.getByRole('heading', { level: 1 }).textContent()
    expect(heading?.trim().length ?? 0).toBeGreaterThan(0)

    // Search narrows the object list.
    const before = await objects.count()
    await page.getByLabel('搜索对象').fill('不存在的对象名称')
    await expect(page.getByText('没有匹配的对象。')).toBeVisible()
    await page.getByLabel('搜索对象').fill('')
    await expect(objects).toHaveCount(before)

    // 只看问题 is a real toggle.
    const problems = page.getByRole('button', { name: '只看问题' })
    await problems.click()
    await expect(problems).toHaveAttribute('aria-pressed', 'true')
    await problems.click()
    await expect(problems).toHaveAttribute('aria-pressed', 'false')

    await page.screenshot({ path: join(EVIDENCE_DIR, 'workbench-objects.png'), fullPage: true })
  })

  test('admin class view filters the grid to the selected class', async ({ page }) => {
    await login(page)
    await page.goto(`/workbench/${versionId}`)
    await page.getByRole('button', { name: '综合视图' }).click()
    await page.getByRole('option', { name: '行政班' }).click()

    const scheduled = await scheduledClasses(page)
    await page.getByLabel('搜索对象').fill(scheduled[0].name)
    const objects = page.getByTestId('workbench-object')
    await expect(objects.first()).toBeVisible({ timeout: 20_000 })
    const firstHeading = await page.getByRole('heading', { level: 1 }).textContent()
    if (scheduled.length > 1) {
      await page.getByLabel('搜索对象').fill(scheduled[1].name)
      await objects.first().click()
      await expect(page.getByRole('heading', { level: 1 })).not.toHaveText(firstHeading ?? '')
    }
    // The selected class shows its own courses, not the whole school.
    await expect(page.locator('button[class*="course"]').first()).toBeVisible()
  })

  test('shows soft issues in amber and submits an explicit strategy decision', async ({ page }) => {
    await login(page)
    const client = syntheticApi(page)
    const version = await client.get<{
      revision: number
      entries: Array<{ id: string; target_id: string; target_type: string }>
    }>(`/api/v1/schedule-versions/${versionId}`)
    const entry = version.entries[0]
    expect(entry).toBeTruthy()
    const digest = 'a'.repeat(64)
    let reviewStatus = 'pending'
    let decisionPayload: Record<string, unknown> | undefined
    const reviewGroups = [{
      code: 'rule.slot_preference',
      title: '课程时间偏好未满足',
      detail: '数学课有 1 次未安排在偏好时段。',
      count: 1,
      related_entities: [{ type: 'schedule_entry', id: entry.id }],
      penalty: 2,
    }]
    await page.route(`**/api/v1/schedule-versions/${versionId}/conflicts`, (route) => route.fulfill({ json: {
      valid: true,
      hard_conflicts: 0,
      soft_violations: 1,
      issues: [{ level: 'warning', code: reviewGroups[0].code, title: reviewGroups[0].title, detail: reviewGroups[0].detail, related_entities: reviewGroups[0].related_entities, remediation: [] }],
      entry_count: version.entries.length,
      strategy_review: { status: reviewStatus, validation_digest: digest, version_revision: version.revision, groups: reviewGroups },
    } }))
    await page.route(`**/api/v1/schedule-versions/${versionId}/strategy-decisions`, async (route) => {
      decisionPayload = route.request().postDataJSON() as Record<string, unknown>
      reviewStatus = String(decisionPayload.decision === 'accept' ? 'accepted' : 'manual')
      await route.fulfill({ json: {
        version_id: versionId,
        revision: version.revision,
        strategy_review: { status: reviewStatus, validation_digest: digest, version_revision: version.revision, groups: reviewGroups },
      } })
    })
    await page.goto(`/workbench/${versionId}?view=${entry.target_type}&object=${entry.target_id}`)
    const softCard = page.locator(`button[data-entry-id="${entry.id}"]`).first()
    await expect(softCard).toHaveAttribute('data-conflict-level', 'soft', { timeout: 20_000 })
    await expect(softCard).toHaveCSS('background-color', 'rgb(255, 247, 228)')
    await expect(page.getByText('数学课有 1 次未安排在偏好时段。').first()).toBeVisible()
    await expect(page.getByRole('button', { name: '转人工处理' })).toBeVisible()
    await expect(page.getByRole('link', { name: '修改偏好后用 AI 重排' })).toBeVisible()
    await page.getByRole('button', { name: '接受当前软约束取舍' }).click()
    await expect(page.getByText('已接受当前 1 项软约束取舍')).toBeVisible({ timeout: 20_000 })
    expect(decisionPayload).toMatchObject({
      expected_revision: version.revision,
      validation_digest: digest,
      decision: 'accept',
    })
    await expect(softCard).toHaveAttribute('data-conflict-level', 'soft')
  })

  test('keeps core workbench controls reachable at three desktop viewport sizes', async ({ page }) => {
    await login(page)
    for (const [width, height] of [[1440, 900], [1280, 800], [1024, 768]] as const) {
      await page.setViewportSize({ width, height })
      await page.goto(`/workbench/${versionId}?view=admin_class`)
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible({ timeout: 20_000 })
      await expect(page.getByRole('button', { name: '局部重排' })).toBeInViewport()
      await expect(page.getByLabel('搜索对象')).toBeInViewport()
      await expect(page.getByRole('button', { name: '下一页' })).toBeInViewport()
      const card = page.locator('button[data-entry-id]').first()
      await expect(card).toBeVisible()
      await card.scrollIntoViewIfNeeded()
      await expect(card).toBeInViewport()
      mkdirSync(EVIDENCE_DIR, { recursive: true })
      await page.screenshot({ path: join(EVIDENCE_DIR, `workbench-${width}x${height}.png`) })
    }
  })

  test('persists real soft strategy decisions and allows accepting the remainder after manual handling', async ({ page }) => {
    await login(page)
    const client = syntheticApi(page)
    const termId = await activeTermId(page)
    const initial = await client.get<{
      revision: number; name: string; effective_from: string; effective_to: string
      entries: Array<{ id: string; requirement_id: string; target_id: string; target_type: string }>
    }>(`/api/v1/schedule-versions/${versionId}`)
    const entry = initial.entries[0]
    const rule = await client.send<{ id: string; revision: number }>('post', '/api/v1/rules', {
      term_id: termId, rule_type: 'slot_preference', hardness: 'soft', weight_level: 3,
      scope: { type: 'requirement', requirement_ids: [entry.requirement_id] },
      parameters: { slots: ['0:1'] }, enabled: true,
    })
    try {
      const report = await client.send<{ hard_conflicts: number; soft_violations: number; strategy_review: { status: string } }>(
        'post', `/api/v1/schedule-versions/${versionId}/validate`, {},
      )
      expect(report.hard_conflicts).toBe(0)
      expect(report.soft_violations).toBeGreaterThan(0)
      expect(report.strategy_review.status).toBe('pending')
      const csrf = decodeURIComponent((await page.context().cookies()).find((item) => item.name === 'scheduler_csrf')!.value)
      const refusePublication = async () => {
        const version = await client.get<typeof initial>(`/api/v1/schedule-versions/${versionId}`)
        const response = await page.context().request.post(`/api/v1/schedule-versions/${versionId}/publish`, {
          headers: { 'X-CSRF-Token': csrf, 'Idempotency-Key': crypto.randomUUID() },
          data: { name: version.name, effective_from: version.effective_from, effective_to: version.effective_to, expected_revision: version.revision, notes: '' },
        })
        expect(response.status()).toBe(409)
        expect(await response.json()).toMatchObject({ code: 'schedule.strategy_required' })
      }
      await refusePublication()
      await page.goto(`/workbench/${versionId}?view=${entry.target_type}&object=${entry.target_id}`)
      await page.getByRole('button', { name: '转人工处理', exact: true }).click()
      await expect(page.getByText('已转人工处理，完成前不可发布', { exact: true })).toBeVisible()
      await page.reload()
      await expect(page.getByText('已转人工处理，完成前不可发布', { exact: true })).toBeVisible()
      await refusePublication()
      await page.getByRole('button', { name: '接受当前软约束取舍', exact: true }).click()
      await expect(page.getByText(/已接受当前 \d+ 项软约束取舍/)).toBeVisible()
      await page.reload()
      await expect(page.getByText(/已接受当前 \d+ 项软约束取舍/)).toBeVisible()
      await expect(page.locator('button[data-conflict-level="soft"]').first()).toBeVisible()
      await page.goto('/versions')
      await page.locator(`button[data-version-id="${versionId}"]`).click()
      await expect(page.getByRole('button', { name: '检查并发布', exact: true })).toBeEnabled()
      mkdirSync(EVIDENCE_DIR, { recursive: true })
      await page.screenshot({ path: join(EVIDENCE_DIR, 'soft-strategy-accepted.png') })
    } finally {
      await client.send('patch', `/api/v1/rules/${rule.id}`, { expected_revision: rule.revision, changes: { enabled: false } })
      await client.send('post', `/api/v1/schedule-versions/${versionId}/validate`, {})
    }
  })

  test('local replan preview reports impact and refuses to fake a score', async ({ page }) => {
    await login(page)
    await page.goto(`/workbench/${versionId}`)
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible({ timeout: 20_000 })

    await page.getByRole('button', { name: '局部重排' }).click()
    await expect(page.getByRole('heading', { name: '选择重排范围' })).toBeVisible()
    await page.getByLabel('范围类型').selectOption({ label: '按班级' })
    const options = page.getByLabel('重排对象').locator('option')
    await expect(options.nth(1)).toBeAttached()
    const scheduled = await scheduledClasses(page)
    await page.getByLabel('重排对象').selectOption(scheduled[0].id)
    await page.getByLabel('保留模式').selectOption('manual_and_locked')
    await page.getByRole('button', { name: '预览影响' }).click()

    await expect(page.getByText(/将重排/)).toBeVisible({ timeout: 20_000 })
    // Uncomputed values must be labelled, never shown as a real zero.
    await expect(page.getByText('软约束影响：尚未计算')).toBeVisible()
    await page.screenshot({ path: join(EVIDENCE_DIR, 'workbench-replan-preview.png'), fullPage: true })
  })

  test('readiness problems are surfaced in the tray', async ({ page }) => {
    await login(page)
    await page.goto(`/workbench/${versionId}`)
    // A real readiness score, not an unresolved placeholder.
    await expect(page.getByText(/准备度 \d+%/)).toBeVisible({ timeout: 20_000 })
    await expect(page.getByRole('button', { name: /硬冲突 \d+.*收起问题/ })).toBeVisible()
  })

  test('global search locates an object in the workbench', async ({ page }) => {
    await login(page)
    await page.goto('/')

    // Wait for the authenticated shell to register its keyboard shortcut.
    await expect(page.getByRole('button', { name: '全局搜索', exact: true })).toBeVisible()
    await page.keyboard.press('Meta+k')
    await expect(page.getByRole('dialog', { name: '全局搜索结果' })).toBeVisible()

    const teacherName = await page.evaluate(async () => {
      const response = await fetch('/api/v1/teachers', { credentials: 'include' })
      const teachers = (await response.json()) as { name: string }[]
      return teachers[0].name
    })
    await page.getByLabel('全局搜索输入').fill(teacherName)
    await page.getByRole('dialog').getByRole('button', { name: new RegExp(teacherName) }).first().click()

    // A teacher result opens the workbench already switched to that teacher.
    await expect(page).toHaveURL(/view=teacher/)
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(teacherName, { timeout: 20_000 })
  })

  test('runs drag preflight before rejecting an illegal target and accepting a legal move', async ({ page }) => {
    await page.setViewportSize({ width: 2200, height: 1800 })
    await login(page)
    const client = syntheticApi(page)
    const version = await client.get<{
      revision: number
      entries: Array<{
        id: string
        target_type: string
        target_id: string
        day: number
        period_id: string
        duration: number
        locked: boolean
      }>
    }>(`/api/v1/schedule-versions/${versionId}`)

    type Preview = { level: 'ok' | 'soft' | 'hard'; requires_swap_choice: boolean; occupants: Array<{ entry_id: string }> }

    // Build candidate pairs from the actual solver result, then ask the same
    // preview endpoint used by the browser. A same-class occupant is usually a
    // hard conflict, but it may be a legal exchange in a particular synthetic
    // timetable; the test must not bake that solver detail in.
    const sameClass = new Map<string, typeof version.entries>()
    for (const item of version.entries) {
      if (item.target_type !== 'admin_class' || item.duration !== 1) continue
      sameClass.set(item.target_id, [...(sameClass.get(item.target_id) ?? []), item])
    }

    const config = await client.get<{
      id: string
      definition: { assignments: Array<{ day: number; profile_key: string; enabled: boolean }> }
    }>(`/api/v1/schedule-versions/${versionId}/schedule-config`)
    const periods = await client.get<Array<{ id: string; profile_key: string }>>(
      `/api/v1/schedule-configs/${config.id}/periods`,
    )
    const periodByProfile = new Map<string, typeof periods>()
    for (const period of periods) periodByProfile.set(period.profile_key, [...(periodByProfile.get(period.profile_key) ?? []), period])
    const visibleDays = config.definition.assignments.filter((item) => item.enabled).map((item) => item.day)

    const periodIndexFor = (entry: (typeof version.entries)[number]) => {
      const assignment = config.definition.assignments.find((item) => item.enabled && item.day === entry.day)
      return (assignment ? periodByProfile.get(assignment.profile_key) : undefined)?.findIndex((period) => period.id === entry.period_id) ?? 0
    }
    const pairCandidates: Array<{ source: (typeof version.entries)[number]; target: (typeof version.entries)[number] }> = []
    for (const items of sameClass.values()) {
      for (const sourceCandidate of items) {
        for (const targetCandidate of items) {
          if (sourceCandidate.id !== targetCandidate.id && !sourceCandidate.locked) pairCandidates.push({ source: sourceCandidate, target: targetCandidate })
        }
      }
    }
    // Try entries close together in the rendered grid first. This keeps the
    // real pointer drag in one viewport while still deriving the conflict from
    // the backend rather than assuming every occupied class slot is hard.
    pairCandidates.sort((left, right) => {
      const score = (pair: typeof left) => Math.abs(pair.source.day - pair.target.day) + Math.abs(periodIndexFor(pair.source) - periodIndexFor(pair.target))
      return score(left) - score(right)
    })
    let illegalPair: { source: (typeof version.entries)[number]; target: (typeof version.entries)[number]; preview: Preview } | null = null
    for (const pairCandidate of pairCandidates) {
      const preview = await client.send<Preview>('post', `/api/v1/schedule-versions/${versionId}/move-preview`, {
        entry_id: pairCandidate.source.id,
        day: pairCandidate.target.day,
        period_id: pairCandidate.target.period_id,
        expected_revision: version.revision,
      })
      if (preview.level === 'hard' && !preview.requires_swap_choice) {
        illegalPair = { ...pairCandidate, preview }
        break
      }
    }
    test.skip(!illegalPair, '合成课表没有后端确认的硬冲突目标，无法构造稳定的非法拖放断言')
    const source = illegalPair!.source
    const illegalTarget = illegalPair!.target

    const legalCandidates: Array<{ day: number; periodId: string; dayIndex: number; periodIndex: number }> = []
    for (const assignment of config.definition.assignments.filter((item) => item.enabled)) {
      const periodsForDay = periodByProfile.get(assignment.profile_key) ?? []
      for (const [periodIndex, period] of periodsForDay.entries()) {
        if (assignment.day === source.day && period.id === source.period_id) continue
        legalCandidates.push({ day: assignment.day, periodId: period.id, dayIndex: visibleDays.indexOf(assignment.day), periodIndex })
      }
    }
    legalCandidates.sort((left, right) => {
      const score = (candidate: typeof left) => Math.abs(candidate.day - source.day) + Math.abs(candidate.periodIndex - periodIndexFor(source))
      return score(left) - score(right)
    })
    const confirmedLegalCandidates: typeof legalCandidates = []
    for (const candidate of legalCandidates) {
      const result = await client.send<Preview>('post', `/api/v1/schedule-versions/${versionId}/move-preview`, {
        entry_id: source.id,
        day: candidate.day,
        period_id: candidate.periodId,
        expected_revision: version.revision,
      })
      if (result.level === 'ok' && !result.requires_swap_choice) {
        confirmedLegalCandidates.push(candidate)
      }
      if (confirmedLegalCandidates.length >= 12) break
    }
    test.skip(!confirmedLegalCandidates.length, '合成课表没有可重复的无冲突目标时段，避免把求解器布局假设写进浏览器测试')

    await page.goto(`/workbench/${versionId}?view=admin_class&object=${source.target_id}`)
    const sourceCard = page.locator(`button[data-entry-id="${source.id}"]`).first()
    const illegalCard = page.locator(`button[data-entry-id="${illegalTarget.id}"]`).first()
    await expect(sourceCard).toBeVisible({ timeout: 20_000 })
    await expect(illegalCard).toBeVisible({ timeout: 20_000 })
    await sourceCard.scrollIntoViewIfNeeded()

    let commandRequests = 0
    page.on('request', (request) => {
      if (request.method() === 'POST' && request.url().includes('/commands')) commandRequests += 1
    })

    const dragToCellAndAwaitPreview = async (card: Locator, cell: Locator, day: number, periodId: string) => {
      const sourceBox = await card.boundingBox()
      const targetBox = await cell.boundingBox()
      if (!sourceBox || !targetBox) throw new Error('拖拽源或目标单元格不可见')
      const previewResponse = page.waitForResponse((candidate) => {
        if (candidate.request().method() !== 'POST' || !candidate.url().includes('/move-preview')) return false
        const body = candidate.request().postDataJSON() as { entry_id?: string; day?: number; period_id?: string }
        return body.entry_id === source.id && body.day === day && body.period_id === periodId
      }, { timeout: 12_000 })
      await page.mouse.move(sourceBox.x + sourceBox.width / 2, sourceBox.y + sourceBox.height / 2)
      await page.mouse.down()
      // dnd-kit activates its pointer sensor after movement. Keep the pointer
      // down over the final cell while the async preview is in flight; this
      // exercises the real preflight-to-drop ordering instead of a synthetic
      // event or a race-prone dragTo release.
      await page.mouse.move(sourceBox.x + sourceBox.width / 2 + 24, sourceBox.y + sourceBox.height / 2 + 4, { steps: 5 })
      await page.mouse.move(targetBox.x + targetBox.width / 2, targetBox.y + targetBox.height / 2, { steps: 12 })
      const response = await previewResponse
      await page.waitForTimeout(100)
      await page.mouse.up()
      return response
    }

    const illegalCell = page.locator(`[data-day="${illegalTarget.day}"][data-period-id="${illegalTarget.period_id}"]`).first()
    const illegalResponse = await dragToCellAndAwaitPreview(sourceCard, illegalCell, illegalTarget.day, illegalTarget.period_id)
    expect(illegalResponse.ok()).toBeTruthy()
    expect((await illegalResponse.json() as Preview).level).toBe('hard')
    const keepConflict = page.getByRole('button', { name: '保留为冲突草稿' })
    await expect(keepConflict).toBeVisible({ timeout: 20_000 })
    await page.getByRole('button', { name: '取消' }).last().click()
    expect(commandRequests).toBe(0)
    const unchanged = await client.get<{ entries: Array<{ id: string; day: number; period_id: string }> }>(
      `/api/v1/schedule-versions/${versionId}`,
    )
    expect(unchanged.entries.find((entry) => entry.id === source.id)).toMatchObject({ day: source.day, period_id: source.period_id })

    // The operator can explicitly save the same hard move as an editable
    // conflict draft. The exception is carried in the command request and the
    // resulting issue remains visible after a full reload.
    await sourceCard.scrollIntoViewIfNeeded()
    const repeatedHardResponse = await dragToCellAndAwaitPreview(sourceCard, illegalCell, illegalTarget.day, illegalTarget.period_id)
    expect((await repeatedHardResponse.json() as Preview).level).toBe('hard')
    await expect(keepConflict).toBeVisible({ timeout: 20_000 })
    const keepRequest = page.waitForRequest((request) => request.method() === 'POST' && request.url().includes('/commands'))
    await keepConflict.click()
    const savedCommand = await keepRequest
    expect(savedCommand.postDataJSON()).toMatchObject({
      command_type: 'MoveSession',
      allow_conflicting_draft: true,
    })
    await expect(page.getByRole('status').filter({ hasText: '课表修改已保存' })).toBeVisible({ timeout: 20_000 })
    const saved = await client.get<{ name: string; revision: number; effective_from: string | null; effective_to: string | null; entries: Array<{ id: string; day: number; period_id: string }> }>(
      `/api/v1/schedule-versions/${versionId}`,
    )
    expect(saved.entries.find((entry) => entry.id === source.id)).toMatchObject({ day: illegalTarget.day, period_id: illegalTarget.period_id })
    await page.reload()
    const savedCard = page.locator(`button[data-entry-id="${source.id}"]`).first()
    await expect(savedCard).toHaveAttribute('data-conflict-level', 'hard', { timeout: 20_000 })
    mkdirSync(EVIDENCE_DIR, { recursive: true })
    await page.screenshot({ path: join(EVIDENCE_DIR, 'workbench-hard-conflict-draft.png'), fullPage: true })
    const persistedConflicts = await client.get<{ hard_conflicts: number }>(`/api/v1/schedule-versions/${versionId}/conflicts`)
    expect(persistedConflicts.hard_conflicts).toBeGreaterThan(0)
    const cookies = await page.context().cookies()
    const csrf = cookies.find((item) => item.name === 'scheduler_csrf')
    expect(csrf).toBeTruthy()
    const publishAttempt = await page.context().request.post(`/api/v1/schedule-versions/${versionId}/publish`, {
      headers: {
        'X-CSRF-Token': decodeURIComponent(csrf!.value),
        'Idempotency-Key': crypto.randomUUID(),
      },
      data: {
        name: saved.name,
        effective_from: saved.effective_from,
        effective_to: saved.effective_to,
        expected_revision: saved.revision,
        notes: '',
      },
    })
    expect(publishAttempt.status()).toBe(409)
    expect(await publishAttempt.json()).toMatchObject({ code: 'schedule.validation_failed' })
    const restoredUndoButton = page.getByRole('button', { name: '撤销' })
    await expect(restoredUndoButton).toBeEnabled({ timeout: 20_000 })
    const restoredUndoResponse = page.waitForResponse((response) => response.request().method() === 'POST' && response.url().includes('/commands'))
    await restoredUndoButton.click()
    expect((await restoredUndoResponse).ok()).toBeTruthy()
    await expect(restoredUndoButton).toBeDisabled()
    const restoredHardDraft = await client.get<{ entries: Array<{ id: string; day: number; period_id: string }> }>(
      `/api/v1/schedule-versions/${versionId}`,
    )
    expect(restoredHardDraft.entries.find((entry) => entry.id === source.id)).toMatchObject({ day: source.day, period_id: source.period_id })

    // Locate the exact semantic drop cell; CSS module class names are not a
    // stable contract for browser automation.
    await sourceCard.scrollIntoViewIfNeeded()
    const sourceBox = await sourceCard.boundingBox()
    const viewportHeight = await page.evaluate(() => window.innerHeight)
    const viewportWidth = await page.evaluate(() => window.innerWidth)
    let legalTarget: (typeof confirmedLegalCandidates)[number] | undefined
    let targetCell: Locator | undefined
    // Prefer a legal destination whose cell is in the same viewport as the
    // source. This keeps the pointer-held drag deterministic even when the
    // generated timetable has more rows than fit on screen.
    for (const candidate of confirmedLegalCandidates) {
      const candidateCell = page.locator(`[data-day="${candidate.day}"][data-period-id="${candidate.periodId}"]`).first()
      const box = await candidateCell.boundingBox()
      const sourceVisible = sourceBox && sourceBox.y >= 0 && sourceBox.y + sourceBox.height <= viewportHeight && sourceBox.x >= 0 && sourceBox.x + sourceBox.width <= viewportWidth
      const targetVisible = box && box.y >= 0 && box.y + box.height <= viewportHeight && box.x >= 0 && box.x + box.width <= viewportWidth
      if (sourceVisible && targetVisible) {
        legalTarget = candidate
        targetCell = candidateCell
        break
      }
    }
    if (!legalTarget || !targetCell) {
      test.skip(true, '合成课表的可放置目标不在源课程同一可见视口内，避免用不可见坐标制造脆弱拖拽断言')
      return
    }
    await expect(targetCell).toBeVisible()

    const commandResponse = page.waitForResponse((response) =>
      response.request().method() === 'POST' && response.url().includes('/commands'),
    )
    const legalResponse = await dragToCellAndAwaitPreview(sourceCard, targetCell, legalTarget.day, legalTarget.periodId)
    expect(legalResponse.ok()).toBeTruthy()
    const legalPreview = await legalResponse.json() as Preview
    expect(legalPreview.level).toBe('ok')
    if (legalPreview.occupants.length) {
      await page.getByRole('button', { name: '直接移动到此时段' }).click()
    }
    expect((await commandResponse).ok()).toBeTruthy()
    await expect(page.getByRole('status').filter({ hasText: '课表修改已保存' })).toBeVisible({ timeout: 20_000 })
    const undoButton = page.getByRole('button', { name: '撤销' })
    await expect(undoButton).toBeEnabled()
    const undoResponse = page.waitForResponse((response) =>
      response.request().method() === 'POST' && response.url().includes('/commands'),
    )
    await undoButton.click()
    expect((await undoResponse).ok()).toBeTruthy()
    await expect(undoButton).toBeDisabled()
    const restored = await client.get<{ entries: Array<{ id: string; day: number; period_id: string }> }>(
      `/api/v1/schedule-versions/${versionId}`,
    )
    const restoredSource = restored.entries.find((entry) => entry.id === source.id)
    expect([restoredSource?.day, restoredSource?.period_id]).toEqual([source.day, source.period_id])
  })

  test('replans after a room closure and displays the verified child difference', async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 })
    await login(page)
    const client = syntheticApi(page)
    type Entry = { requirement_id: string; occurrence: number; day: number; period_id: string; teacher_id: string; room_id: string | null; locked: boolean }
    type Version = { id: string; term_id: string; parent_version_id: string | null; revision: number; entries: Entry[] }
    const path = `/api/v1/schedule-versions/${versionId}`
    const base = await client.get<Version>(path)
    const entry = base.entries.find((item) => item.room_id && !item.locked)!
    expect(entry).toBeTruthy()
    const rooms = await client.get<{ id: string; name: string; revision: number; unavailable_slots: string[] }[]>('/api/v1/rooms')
    const room = rooms.find((item) => item.id === entry.room_id)!
    const periods = await client.get<{ id: string; sequence: number }[]>(`/api/v1/terms/${base.term_id}/periods`)
    const slot = `${entry.day}:${periods.find((item) => item.id === entry.period_id)!.sequence}`
    const byCourse = (items: Entry[]) => Object.fromEntries(items.map((item) => [`${item.requirement_id}:${item.occurrence}`, item]))
    const position = (item: Entry) => [item.day, item.period_id, item.teacher_id, item.room_id]
    mkdirSync(EVIDENCE_DIR, { recursive: true })
    await page.goto(`/workbench/${versionId}`)
    await expect(page.getByRole('button', { name: '局部重排' })).toBeVisible()
    await page.screenshot({ path: join(EVIDENCE_DIR, 'national-room-original.png') })
    const roomPath = `/api/v1/rooms/${room.id}`
    const closed = await client.send<{ revision: number }>('patch', roomPath, { expected_revision: room.revision, changes: { unavailable_slots: [...room.unavailable_slots, slot] } })
    try {
      await page.getByRole('button', { name: '局部重排' }).click()
      await page.getByLabel('范围类型').selectOption('room')
      await page.getByLabel('重排对象').selectOption(room.id)
      await page.getByLabel('保留模式').selectOption('locked_only')
      await page.getByRole('button', { name: '预览影响' }).click()
      await expect(page.getByText(/将重排/)).toBeVisible({ timeout: 20_000 })
      await expect(page.getByText('软约束影响：尚未计算')).toBeVisible()
      expect(byCourse((await client.get<Version>(path)).entries)).toEqual(byCourse(base.entries))
      await page.screenshot({ path: join(EVIDENCE_DIR, 'national-room-preview.png') })
      await page.getByRole('button', { name: '开始重排' }).click()
      await expect(page.getByText('与基础版本比较')).toBeVisible({ timeout: 60_000 })
      const childId = new URL(page.url()).pathname.split('/').pop()
      const child = await client.get<Version>(`/api/v1/schedule-versions/${childId}`)
      expect(child.parent_version_id).toBe(versionId)
      const next = byCourse(child.entries)
      expect(Object.keys(next).sort()).toEqual(Object.keys(byCourse(base.entries)).sort())
      expect(position(next[`${entry.requirement_id}:${entry.occurrence}`])).not.toEqual(position(entry))
      const changed = base.entries.filter((item) => JSON.stringify(position(item)) !== JSON.stringify(position(next[`${item.requirement_id}:${item.occurrence}`])))
      expect(changed.length).toBeGreaterThan(0)
      expect(changed.every((item) => item.room_id === room.id && !item.locked)).toBeTruthy()
      expect(byCourse((await client.get<Version>(path)).entries)).toEqual(byCourse(base.entries))
      const diff = await client.get<{ actual_count: number; count: number }>(`${path}/diff?other_version_id=${childId}`)
      expect(diff.count).toBe(changed.length)
      expect(diff.actual_count).toBeGreaterThan(0)
      expect(diff.actual_count).toBeLessThanOrEqual(changed.length)
      const summary = page.locator('summary').filter({ hasText: '与基础版本比较' })
      await expect(summary).toContainText(`实际变动 ${diff.actual_count} 课次`)
      const comparison = summary.locator('..')
      if (!(await comparison.getAttribute('open'))) await summary.click()
      await expect(comparison).toContainText('原安排')
      await expect(comparison).toContainText('新安排')
      await expect(comparison.getByText(`按课次编号比较 · ${changed.length} 项`)).toBeVisible()
      await page.screenshot({ path: join(EVIDENCE_DIR, 'national-room-difference.png') })
      writeFileSync(join(EVIDENCE_DIR, 'national-room-result.json'), JSON.stringify({
        room: room.name, total_courses: base.entries.length, actual_changes: diff.actual_count, occurrence_changes: changed.length,
        outside_changed: 0, locked_changed: 0, original_unchanged: true, child_complete: true,
      }, null, 2) + '\n')
    } finally {
      await client.send('patch', roomPath, { expected_revision: closed.revision, changes: { unavailable_slots: room.unavailable_slots } })
    }
  })

  test('runs a local replan with an explicit preservation mode and keeps courses outside its class fixed', async ({ page }) => {
    await login(page)
    const client = syntheticApi(page)
    const base = await client.get<{
      id: string
      revision: number
      entries: Array<{ requirement_id: string; occurrence: number; target_id: string; day: number; period_id: string; teacher_id: string; room_id: string | null }>
    }>(`/api/v1/schedule-versions/${versionId}`)
    const classId = base.entries.find((entry) => entry.target_id)?.target_id
    expect(classId).toBeTruthy()

    let newVersionId = ''
    for (const mode of ['manual_and_locked', 'locked_only', 'none'] as const) {
      await page.goto(`/workbench/${versionId}`)
      await page.getByRole('button', { name: '局部重排' }).click()
      await page.getByLabel('范围类型').selectOption('class')
      await page.getByLabel('重排对象').selectOption(classId!)
      await page.getByLabel('保留模式').selectOption(mode)
      const previewRequest = page.waitForRequest((request) => request.method() === 'POST' && request.url().includes('/local-replan-preview'))
      await page.getByRole('button', { name: '预览影响' }).click()
      await expect(page.getByText(/将重排/)).toBeVisible({ timeout: 20_000 })
      expect((await previewRequest).postDataJSON()).toMatchObject({ expected_revision: base.revision, preservation_mode: mode })
      const replanRequest = page.waitForRequest((request) => request.method() === 'POST' && request.url().includes('/local-replan'))
      await page.getByRole('button', { name: '开始重排' }).click()
      expect((await replanRequest).postDataJSON()).toMatchObject({
        scope: 'class', object_id: classId, expected_revision: base.revision, preservation_mode: mode,
      })
      await expect(page.getByRole('status').filter({ hasText: '已生成新的草稿' })).toBeVisible({ timeout: 60_000 })
      await expect(page).not.toHaveURL(new RegExp(`/workbench/${versionId}(?:\\?|$)`), { timeout: 60_000 })

      newVersionId = new URL(page.url()).pathname.split('/').pop()!
      const after = await client.get<{
        parent_version_id: string | null
        entries: typeof base.entries
      }>(`/api/v1/schedule-versions/${newVersionId}`)
      expect(after.parent_version_id).toBe(versionId)
      const outside = new Map(base.entries.filter((entry) => entry.target_id !== classId)
        .map((entry) => [`${entry.requirement_id}:${entry.occurrence}`, entry]))
      expect(outside.size).toBeGreaterThan(0)
      for (const entry of after.entries.filter((item) => item.target_id !== classId)) {
        const original = outside.get(`${entry.requirement_id}:${entry.occurrence}`)
        expect(original).toBeTruthy()
        expect([entry.day, entry.period_id, entry.teacher_id, entry.room_id])
          .toEqual([original!.day, original!.period_id, original!.teacher_id, original!.room_id])
        outside.delete(`${entry.requirement_id}:${entry.occurrence}`)
      }
      expect(outside.size).toBe(0)
    }

    // An export must stay attached to its selected version even after the
    // user opens another version or returns to the first one.
    await page.goto('/versions')
    await page.locator(`button[data-version-id="${versionId}"]`).click()
    await page.getByRole('button', { name: 'Excel' }).click()
    await expect(page.getByText('导出任务：completed')).toBeVisible({ timeout: 30_000 })
    const downloadPromise = page.waitForEvent('download')
    await page.getByRole('button', { name: /下载 .*xlsx/ }).click()
    const exported = readFileSync(await (await downloadPromise).path())
    expect(exported.length).toBeGreaterThan(1000)
    expect(exported.subarray(0, 2).toString()).toBe('PK')
    await page.locator(`button[data-version-id="${newVersionId}"]`).click()
    await expect(page.getByRole('button', { name: /下载 .*xlsx/ })).toHaveCount(0)
    await page.locator(`button[data-version-id="${versionId}"]`).click()
    await expect(page.getByRole('button', { name: /下载 .*xlsx/ })).toBeVisible({ timeout: 20_000 })
    await page.getByRole('button', { name: '检查并发布' }).click()
    await expect(page.locator(`button[data-version-id="${versionId}"]`)).toContainText('published', { timeout: 30_000 })
    const published = await client.get<{ state: string }>(`/api/v1/schedule-versions/${versionId}`)
    expect(published.state).toBe('published')
    await page.getByRole('button', { name: 'PDF' }).click()
    await expect(page.getByRole('button', { name: /下载 .*pdf/ })).toBeVisible({ timeout: 30_000 })
    const pdfDownloadPromise = page.waitForEvent('download')
    await page.getByRole('button', { name: /下载 .*pdf/ }).click()
    const pdf = readFileSync(await (await pdfDownloadPromise).path())
    expect(pdf.length).toBeGreaterThan(1000)
    expect(pdf.subarray(0, 4).toString()).toBe('%PDF')
  })
})
