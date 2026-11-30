import { expect, test } from '@playwright/test'
import { activeTermId, login } from './helpers'

test('a failed recovered scheduling job can return to configuration', async ({ page }) => {
  await login(page)

  const baseJob = {
    id: 'recovered-job',
    plan_id: 'recovered-plan',
    snapshot_id: 'recovered-snapshot',
    status: 'running',
    stage: '求解中',
    progress: 30,
    feasible: false,
    score: 0,
    cancel_requested: false,
    result_version_id: null,
    error: null,
    created_at: '2026-09-23T00:00:00Z',
    updated_at: '2026-09-23T00:00:00Z',
  }
  await page.route((url) => url.pathname === '/api/v1/schedule-jobs' && url.searchParams.get('active_only') === 'true', async (route) => {
    // Keep returning a stale running snapshot even after invalidation. The
    // dismissed job must not be selected again when the user clicks retry.
    await route.fulfill({ json: [baseJob] })
  })
  await page.route('**/api/v1/schedule-jobs/recovered-job', async (route) => {
    await route.fulfill({ json: { ...baseJob, status: 'failed', stage: '执行失败', error: { detail: '测试失败' } } })
  })
  await page.route('**/api/v1/schedule-jobs/recovered-job/events', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: 'event: job.failed\ndata: {"stage":"执行失败"}\n\n',
    })
  })

  await page.goto('/schedule')
  await expect(page.getByText('任务执行失败：测试失败')).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: '重新配置并重试' }).click()
  await expect(page.getByRole('heading', { name: /自动排课/ })).toBeVisible()
  await expect(page.getByRole('button', { name: '重新配置并重试' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '开始排课' })).toBeVisible()
  await page.waitForTimeout(500)
  await expect(page.getByRole('button', { name: '重新配置并重试' })).toHaveCount(0)
})

test('a failed rule toggle displays the error and keeps the original state', async ({ page }) => {
  await login(page)
  const termId = await activeTermId(page)
  const rule = {
    id: 'mock-rule',
    term_id: termId,
    rule_type: 'morning_preference',
    schema_version: 1,
    scope: { type: 'all' },
    hardness: 'soft',
    weight_level: 3,
    parameters: {},
    effective_from: null,
    effective_to: null,
    enabled: true,
    revision: 1,
  }
  await page.route((url) => url.pathname === '/api/v1/rules' && url.searchParams.get('term_id') === termId, async (route) => {
    await route.fulfill({ json: [rule] })
  })
  await page.route((url) => url.pathname === `/api/v1/rules/${rule.id}`, async (route) => {
    if (route.request().method() === 'PATCH') {
      await route.fulfill({ status: 500, json: { title: '模拟保存失败', detail: '请稍后重试' } })
    } else {
      await route.continue()
    }
  })

  await page.goto('/rules')
  await page.getByRole('button', { name: '停用' }).click()
  await expect(page.getByRole('alert')).toContainText('规则状态修改失败')
  await expect(page.getByRole('alert')).toContainText('请稍后重试')
  await expect(page.getByRole('button', { name: '停用' })).toBeVisible()
})
