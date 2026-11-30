import { expect, test } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { EVIDENCE_DIR, activeTermId, fixturePath, login } from './helpers'

const provider = {
  id: 'provider-ai-dialogue-e2e',
  name: '测试 AI 接入',
  model: 'test-model',
  enabled: true,
  is_default: true,
}

function intakeSession(
  status: string,
  revision: number,
  questions: Array<Record<string, unknown>>,
  messages: Array<Record<string, unknown>>,
  compiledPlan: Record<string, unknown> = {},
) {
  return {
    id: 'session-ai-dialogue-e2e',
    term_id: 'term-ai-dialogue-e2e',
    provider_profile_id: provider.id,
    provider_snapshot: {},
    status,
    stage: status,
    progress: status === 'ready_for_confirmation' || status === 'completed' ? 100 : 50,
    consent_required: false,
    semantic_draft: {},
    compiled_plan: compiledPlan,
    findings: [],
    current_question: questions[0] ?? null,
    questions,
    schedule_plan_id: null,
    schedule_job_id: status === 'completed' ? 'job-ai-dialogue-e2e' : null,
    result_version_id: status === 'completed' ? 'draft-ai-dialogue-e2e' : null,
    error: null,
    input_tokens: 0,
    output_tokens: 0,
    revision,
    created_at: '2026-09-23T00:00:00Z',
    updated_at: '2026-09-23T00:00:00Z',
    messages,
  }
}

function chatMessage(id: string, role: 'user' | 'assistant', content: string) {
  return {
    id,
    role,
    kind: 'text',
    content,
    contains_sensitive: false,
    metadata_json: {},
    created_at: '2026-09-23T00:00:00Z',
  }
}

test('登录页仅显示品牌、账号、密码和登录', async ({ page }) => {
  await page.goto('/')

  await expect(page.getByText('Course-Scheduling-Agent', { exact: true })).toBeVisible()
  const main = page.locator('main')
  await expect(main.getByLabel('账号')).toBeVisible()
  await expect(main.getByLabel('密码')).toBeVisible()
  await expect(main.locator('input')).toHaveCount(2)
  await expect(main.getByRole('button')).toHaveText('登录')
  await expect(main).not.toContainText('默认账号')
  await expect(main).not.toContainText('开发环境')
})

test('桌面与窄屏均可从导航进入独立 AI 对话排课页', async ({ page }) => {
  await page.route('**/api/v1/ai/providers', (route) => route.fulfill({ json: [] }))
  await page.setViewportSize({ width: 1440, height: 960 })
  await login(page)

  await page.getByRole('link', { name: 'AI 对话排课' }).click()
  await expect(page.getByRole('heading', { name: 'AI 对话排课', exact: true })).toBeVisible()
  await expect(page.getByLabel('排课资料')).toBeVisible()
  await expect(page).toHaveURL(/\/ai-schedule$/)

  await page.getByRole('link', { name: '数据导入' }).click()
  await expect(page.getByRole('heading', { name: '数据导入', exact: true })).toBeVisible()
  await expect(page.locator('main')).not.toContainText('AI 对话排课')
  await expect(page.locator('main').getByRole('tab')).toHaveCount(0)

  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('link', { name: 'AI 对话排课' }).click()
  await expect(page.getByRole('heading', { name: 'AI 对话排课', exact: true })).toBeVisible()
  await expect(page.getByLabel('排课资料')).toBeVisible()
  await expect(page).toHaveURL(/\/ai-schedule$/)
})

test('AI 接入配置支持选择协议并手填无目录模型', async ({ page }) => {
  const preset = {
    kind: 'custom',
    protocol: 'openai_chat',
    name: '自定义',
    base_url: 'https://generativelanguage.googleapis.com',
    models_url: '',
    website_url: '',
    default_headers: {},
  }
  const savedProfile: { value?: Record<string, unknown> } = {}
  const savedPayload: { value?: Record<string, unknown> } = {}

  await page.route('**/api/v1/ai/provider-presets', (route) => route.fulfill({ json: [preset] }))
  await page.route('**/api/v1/ai/providers', async (route) => {
    if (route.request().method() === 'POST') {
      savedPayload.value = route.request().postDataJSON() as Record<string, unknown>
      savedProfile.value = {
        ...savedPayload.value,
        id: 'provider-gemini-manual-e2e',
        api_key_hint: '****',
        revision: 1,
      }
      await route.fulfill({ json: savedProfile.value })
      return
    }
    await route.fulfill({ json: savedProfile.value ? [savedProfile.value] : [] })
  })
  await login(page)

  await page.getByRole('link', { name: 'AI 接入配置' }).click()
  await expect(page.getByRole('heading', { name: 'AI 接入配置', level: 1 })).toBeVisible()
  await page.getByLabel('供应商预设').selectOption('custom')
  await page.getByLabel('显示名称').fill('手填 Gemini')
  await page.getByRole('textbox', { name: '模型', exact: true }).fill('gemini-test-model')
  await page.getByText('协议与高级设置').click()
  await page.getByLabel('接口协议').selectOption('gemini_generate_content')
  await expect(page.getByText('未提供模型目录，请手填模型。')).toBeVisible()

  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect.poll(() => savedPayload.value?.protocol).toBe('gemini_generate_content')
  expect(savedPayload.value?.model).toBe('gemini-test-model')
  expect(savedPayload.value?.models_url).toBe('')
  const savedCard = page.locator('article').filter({ hasText: '手填 Gemini' })
  await expect(savedCard).toContainText('Gemini Generate Content')
  await expect(savedCard.getByRole('button', { name: '模型发现' })).toBeDisabled()
})

test('使用教师 CSV fixture 多轮补充资料并确认生成草稿', async ({ page }) => {
  const scopeQuestion = {
    id: 'question-scope-date',
    code: 'scope_and_effective_date',
    question: '本次排课范围和生效日期是什么？',
    reason: '范围待补充',
  }
  const capacityQuestion = {
    id: 'question-teacher-capacity',
    code: 'teacher_weekly_capacity',
    question: '教师每周可排课节数是多少？',
    reason: '教师容量待补充',
  }
  const sharedPlan = {
    summary: { blocking: 0 },
    classes: [{ name: '高一1班', operation: 'reuse' }],
    teachers: [{ name: '张老师', subject_code: 'MATH', operation: 'reuse' }],
    courses: [{ class_name: '高一1班', subject_name: '数学', weekly_lessons: 4, teacher_name: '张老师' }],
    course_priority_scheme: {
      tiers: [{ code: 'A', name: '重点课程', rank: 1, weight: 8 }],
    },
  }
  await page.setViewportSize({ width: 1920, height: 1080 })
  let currentSession: ReturnType<typeof intakeSession> = {
    ...intakeSession('awaiting_answer', 1, [scopeQuestion],
      [chatMessage('assistant-initial', 'assistant', scopeQuestion.question)],
      { courses: [{ class_name: '高二1班', subject_name: '数学', weekly_lessons: 5 }] }),
    semantic_draft: { _source_locations: [{ source_ref: '教学计划 第 2 行', raw_text: '高二数学每周五节' }] },
  }
  let messageNumber = 0
  let uploadedFixture = false
  const submittedAnswers: Array<Record<string, unknown>> = []
  let sharedConfirmation: unknown

  await page.route('**/api/v1/ai/providers', (route) => route.fulfill({ json: [provider] }))
  await page.route('**/api/v1/ai/intake-sessions**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.pathname === '/api/v1/ai/intake-sessions' && request.method() === 'POST') {
      const body = request.postData() ?? ''
      uploadedFixture = body.includes('teachers.csv') && body.includes('教师排课资料')
      await route.fulfill({ json: currentSession })
      return
    }
    if (url.pathname.endsWith('/messages') && request.method() === 'POST') {
      const answer = request.postDataJSON() as Record<string, unknown>
      submittedAnswers.push(answer)
      messageNumber += 1
      if (messageNumber === 1) {
        currentSession = intakeSession(
          'awaiting_answer',
          2,
          [capacityQuestion],
          [
            chatMessage('user-scope', 'user', String(answer.content)),
            chatMessage('assistant-capacity', 'assistant', capacityQuestion.question),
          ],
          { summary: { blocking: 1 } },
        )
      } else {
        currentSession = intakeSession(
          'ready_for_confirmation',
          3,
          [],
          [
            chatMessage('user-capacity', 'user', String(answer.content)),
            chatMessage('assistant-ready', 'assistant', '排课前检查已通过，请核对摘要。'),
          ],
          sharedPlan,
        )
      }
      await route.fulfill({ json: currentSession })
      return
    }
    if (url.pathname.endsWith('/confirm') && request.method() === 'POST') {
      const body = request.postDataJSON() as Record<string, unknown>
      sharedConfirmation = body.confirm_shared_priority
      currentSession = intakeSession(
        'completed',
        4,
        [],
        [chatMessage('assistant-completed', 'assistant', '草稿课表已生成。')],
        sharedPlan,
      )
      await route.fulfill({ json: currentSession })
      return
    }
    if (request.method() === 'GET') {
      await route.fulfill({ json: currentSession })
      return
    }
    await route.continue()
  })

  await login(page)
  await page.getByRole('link', { name: 'AI 对话排课' }).click()
  await page.getByLabel('AI 接入配置').selectOption(provider.id)
  await page.getByLabel('排课资料').fill('教师排课资料')
  await page.getByLabel('添加文件').setInputFiles(fixturePath('teachers.csv'))
  await page.getByRole('button', { name: '开始对话' }).click()

  await expect(page.getByText(scopeQuestion.question, { exact: true }).first()).toBeVisible()
  await expect(page.getByText('教学计划 第 2 行', { exact: true })).toBeVisible()
  await expect(page.getByText('高二数学每周五节', { exact: true })).toBeVisible()
  await expect(page.getByText('修订 r1', { exact: true })).toBeVisible()
  mkdirSync(EVIDENCE_DIR, { recursive: true })
  await page.screenshot({ path: join(EVIDENCE_DIR, 'national-ai-source-fixture.png') })
  const composer = page.getByPlaceholder('输入回答或继续补充排课资料')
  await composer.fill('本学期全部，生效日期为 2026-09-01。')
  await page.getByRole('button', { name: '发送' }).click()
  await expect(page.getByText(capacityQuestion.question, { exact: true }).first()).toBeVisible()
  await composer.fill('每位教师每周可排 20 节课。')
  await page.getByRole('button', { name: '发送' }).click()

  await expect(page.getByText('排课前检查已通过').first()).toBeVisible()
  await expect(page.getByRole('heading', { name: '全校课程重要性方案' })).toBeVisible()
  await expect(page.getByText('影响：更新学校共享方案，后续排课将使用新的课程等级。')).toBeVisible()
  const confirmButton = page.getByRole('button', { name: '确认并生成草稿' })
  await expect(confirmButton).toBeDisabled()
  await page.getByRole('checkbox', { name: /单独确认共享设置/ }).check()
  await expect(confirmButton).toBeEnabled()
  await confirmButton.click()

  await expect(page.getByText('草稿课表已生成').first()).toBeVisible()
  await expect(page.getByRole('link', { name: '打开课表工作台' })).toHaveAttribute('href', '/workbench/draft-ai-dialogue-e2e')
  expect(uploadedFixture).toBe(true)
  expect(submittedAnswers).toHaveLength(2)
  expect(submittedAnswers[0]).toMatchObject({
    expected_revision: 1,
    question_ids: ['question-scope-date'],
    content: '本学期全部，生效日期为 2026-09-01。',
  })
  expect(submittedAnswers[1]).toMatchObject({
    expected_revision: 2,
    question_ids: ['question-teacher-capacity'],
    content: '每位教师每周可排 20 节课。',
  })
  expect(sharedConfirmation).toBe(true)
})

test('AI 问题选项可直接回答，已有版本重排确认提交基础版本修订和保留模式', async ({ page }, testInfo) => {
  await login(page)
  const termId = await activeTermId(page)
  const sessionId = 'session-ai-replan-e2e'
  const question = {
    id: 'question-preservation-mode',
    code: 'preservation_mode',
    kind: 'choice',
    source: 'replan_policy',
    question: '这次重排要保留哪些人工安排？',
    reason: '重排策略待确认',
    options: [
      { value: 'manual_and_locked', label: '保留人工与锁定课程' },
      { value: 'locked_only', label: '只保留锁定课程' },
      { value: 'none', label: '不保留范围内安排' },
    ],
  }
  const replanAction = {
    action: 'replan',
    version_id: 'base-ai-replan-e2e',
    version_revision: 7,
    summary: '根据新偏好重排当前课表',
    payload: {},
    preservation_required: true,
  }
  const plan = { pending_action: replanAction }
  let current = intakeSession('awaiting_answer', 1, [question], [chatMessage('replan-question', 'assistant', question.question)], plan)
  let messagePayload: Record<string, unknown> | undefined
  let confirmPayload: Record<string, unknown> | undefined
  let diffRequest: { pathname: string; search: string } | undefined
  const availableVersions = [
    { id: 'base-ai-replan-e2e', name: '基础课表 A', revision: 7, state: 'editing', strategy_review: { status: 'clear' } },
    { id: 'base-ai-replan-alt-e2e', name: '基础课表 B', revision: 3, state: 'draft', strategy_review: { status: 'clear' } },
  ]

  await page.route('**/api/v1/ai/providers', (route) => route.fulfill({ json: [provider] }))
  await page.route('**/api/v1/schedule-versions?term_id=*', (route) => route.fulfill({ json: availableVersions }))
  const entry = (periodId: string, roomId: string, roomName: string) => ({
    id: `entry-${periodId}`,
    requirement_id: 'requirement-math-class-1',
    occurrence: 0,
    day: 0,
    period_id: periodId,
    teacher_id: 'teacher-math',
    target_type: 'admin_class',
    target_id: 'class-1',
    room_id: roomId,
    walking_group_id: null,
    duration: 1,
    locked: false,
    revision: 1,
    manual_fields: [],
    teacher_name: '张老师',
    room_name: roomName,
    target_name: '高一（1）班',
    subject_name: '数学',
  })
  const baseVersion = { ...availableVersions[1], entries: [entry('period-old', 'room-old', '101教室')] }
  const resultVersion = { id: 'draft-ai-dialogue-e2e', name: 'AI 重排草稿', revision: 1, entries: [entry('period-new', 'room-new', '201教室')] }
  await page.route('**/api/v1/schedule-versions/base-ai-replan-alt-e2e/diff?other_version_id=draft-ai-dialogue-e2e', async (route) => {
    const url = new URL(route.request().url())
    diffRequest = { pathname: url.pathname, search: url.search }
    await route.fulfill({ json: { count: 1, changes: [{
      requirement_id: 'requirement-math-class-1',
      occurrence: 0,
      before: { day: 0, period_id: 'period-old', teacher_id: 'teacher-math', room_id: 'room-old' },
      after: { day: 0, period_id: 'period-new', teacher_id: 'teacher-math', room_id: 'room-new' },
    }] } })
  })
  await page.route('**/api/v1/schedule-versions/base-ai-replan-alt-e2e', (route) => route.fulfill({ json: baseVersion }))
  await page.route('**/api/v1/schedule-versions/draft-ai-dialogue-e2e', (route) => route.fulfill({ json: resultVersion }))
  await page.route(`**/api/v1/terms/${termId}/periods`, (route) => route.fulfill({ json: [
    { id: 'period-old', name: '第1节', day: 0 },
    { id: 'period-new', name: '第2节', day: 0 },
  ] }))
  await page.route('**/api/v1/ai/intake-sessions/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.pathname.endsWith('/messages') && request.method() === 'POST') {
      messagePayload = request.postDataJSON() as Record<string, unknown>
      current = intakeSession('ready_for_action', 2, [], [
        chatMessage('user-replan-choice', 'user', String(messagePayload.content)),
        chatMessage('assistant-replan-ready', 'assistant', '请核对重排基线和保留方式。'),
      ], plan)
      await route.fulfill({ json: current })
      return
    }
    if (url.pathname.endsWith('/confirm') && request.method() === 'POST') {
      confirmPayload = request.postDataJSON() as Record<string, unknown>
      current = intakeSession('completed', 3, [], [chatMessage('assistant-replan-complete', 'assistant', '重排任务已提交。')], plan)
      await route.fulfill({ json: current })
      return
    }
    await route.fulfill({ json: current })
  })

  await page.evaluate(({ term, id }) => window.localStorage.setItem(`intake:${term}`, id), { term: termId, id: sessionId })
  await page.goto('/ai-schedule')
  await expect(page.getByText(question.question, { exact: true }).first()).toBeVisible()
  await page.getByRole('button', { name: '只保留锁定课程' }).click()
  await expect(page.getByText('待确认操作')).toBeVisible()
  expect(messagePayload).toMatchObject({
    expected_revision: 1,
    question_ids: [question.id],
    content: 'locked_only',
  })

  await page.getByLabel('基础课表版本').selectOption('base-ai-replan-alt-e2e')
  await page.getByLabel('保留方式').selectOption('none')
  await page.getByRole('button', { name: '确认并重排' }).click()
  await expect(page.getByText('重排草稿已生成').first()).toBeVisible()
  await expect(page.getByText('变更 1 项')).toBeVisible()
  await expect(page.getByText('数学 · 高一（1）班 · 第 1 次')).toBeVisible()
  await expect(page.getByText('周一 · 第1节 · 张老师 · 101教室')).toBeVisible()
  await expect(page.getByText('周一 · 第2节 · 张老师 · 201教室')).toBeVisible()
  const autoScrollBeforeCapture = await page.evaluate(() => window.scrollY)
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }))
  const dockBox = await page.getByRole('navigation', { name: '主要功能' }).boundingBox()
  const titleBox = await page.getByRole('heading', { name: 'AI 对话排课', exact: true }).boundingBox()
  const dataHeadingBox = await page.getByRole('heading', { name: '排课资料与回答' }).boundingBox()
  const progressHeadingBox = await page.getByRole('heading', { name: '排课进度' }).boundingBox()
  console.info('AI replan screenshot layout', { autoScrollBeforeCapture, dockBox, titleBox, dataHeadingBox, progressHeadingBox })
  expect(dockBox).toBeTruthy()
  expect(titleBox).toBeTruthy()
  expect(dataHeadingBox).toBeTruthy()
  expect(progressHeadingBox).toBeTruthy()
  const dockBottom = dockBox!.y + dockBox!.height
  expect(titleBox!.y).toBeGreaterThan(dockBottom)
  expect(dataHeadingBox!.y).toBeGreaterThan(dockBottom)
  expect(progressHeadingBox!.y).toBeGreaterThan(dockBottom)
  testInfo.annotations.push({ type: 'auto-scroll-before-screenshot', description: `${autoScrollBeforeCapture}px` })
  await page.screenshot({ path: testInfo.outputPath('ai-replan-version-diff.png'), fullPage: true })
  expect(confirmPayload).toMatchObject({
    expected_revision: 2,
    confirm_shared_priority: false,
    base_version_id: 'base-ai-replan-alt-e2e',
    base_revision: 3,
    preservation_mode: 'none',
  })
  expect(diffRequest).toEqual({
    pathname: '/api/v1/schedule-versions/base-ai-replan-alt-e2e/diff',
    search: '?other_version_id=draft-ai-dialogue-e2e',
  })
})

test('软约束策略未接受时发布按钮禁用，接受后可用', async ({ page }) => {
  await login(page)
  const termId = await activeTermId(page)
  let reviewStatus = 'pending'
  const review = {
    status: reviewStatus,
    validation_digest: 'b'.repeat(64),
    version_revision: 4,
    groups: [{ code: 'rule.morning_preference', title: '课程未优先安排在上午', detail: '1 节课程位于下午。', count: 1, related_entities: [], penalty: 1 }],
  }
  const version = {
    id: 'version-soft-publish-e2e',
    term_id: termId,
    parent_version_id: null,
    name: '软约束待复核草稿',
    state: 'draft',
    effective_from: '2026-09-01',
    effective_to: '2027-01-31',
    quality_score: 90,
    incomplete_reasons: [],
    validation_version: 2,
    validation_report: { soft_violations: 1 },
    strategy_review: review,
    revision: 4,
    entries: [],
    activities: [],
  }
  await page.route('**/api/v1/schedule-versions?term_id=*', (route) => {
    review.status = reviewStatus
    return route.fulfill({ json: [version] })
  })
  await page.goto('/versions')
  const publish = page.getByRole('button', { name: '检查并发布' })
  await expect(publish).toBeDisabled()
  await expect(page.getByText('请先到工作台接受当前策略，或转人工处理后调整偏好再重排。')).toBeVisible()
  reviewStatus = 'accepted'
  await page.reload()
  await expect(page.getByRole('button', { name: '检查并发布' })).toBeEnabled()
})
