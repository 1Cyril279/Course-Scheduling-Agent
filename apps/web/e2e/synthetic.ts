import { expect } from '@playwright/test'
import type { APIRequestContext, Page } from '@playwright/test'

/**
 * Synthetic TEST CONFIGURATION.
 *
 * Teacher and student records are imported unchanged from school_data. This
 * helper adds a small course and room configuration inside the isolated test
 * database to exercise the workbench. The resulting timetable is synthetic
 * and must never be presented as a real school plan.
 */

export type TermInfo = { id: string; teaching_days: number[] }

async function csrfToken(page: Page): Promise<string> {
  const cookies = await page.context().cookies()
  const cookie = cookies.find((item) => item.name === 'scheduler_csrf')
  if (!cookie) throw new Error('缺少 CSRF cookie，无法调用写接口')
  return decodeURIComponent(cookie.value)
}

export function api(page: Page) {
  const context: APIRequestContext = page.context().request
  return {
    async get<T>(path: string): Promise<T> {
      const response = await context.get(path)
      expect(response.ok(), `GET ${path} -> ${response.status()}`).toBeTruthy()
      return (await response.json()) as T
    },
    async send<T>(
      method: 'post' | 'patch' | 'delete',
      path: string,
      data?: unknown,
      options: { confirmPending?: boolean } = {},
    ): Promise<T> {
      const headers: Record<string, string> = { 'X-CSRF-Token': await csrfToken(page) }
      headers['Idempotency-Key'] = crypto.randomUUID()
      if (options.confirmPending) headers['X-Confirm-Pending'] = 'true'
      const response = await context[method](path, { headers, data })
      expect(response.ok(), `${method.toUpperCase()} ${path} -> ${response.status()} ${await response.text()}`).toBeTruthy()
      return (await response.json()) as T
    },
    async upload(path: string, file: { name: string; mimeType: string; buffer: Buffer }, fields: Record<string, string>) {
      const response = await context.post(path, {
        headers: { 'X-CSRF-Token': await csrfToken(page) },
        multipart: { ...fields, file },
      })
      expect(response.ok(), `POST ${path} -> ${response.status()} ${await response.text()}`).toBeTruthy()
      return (await response.json()) as { batch_id: string; status: string; summary: Record<string, unknown> }
    },
  }
}

export async function importRoster(
  page: Page,
  termId: string,
  importType: string,
  file: { name: string; buffer: Buffer },
): Promise<void> {
  const client = api(page)
  const batch = await client.upload(
    '/api/v1/imports',
    { name: file.name, mimeType: 'text/csv', buffer: file.buffer },
    { term_id: termId, import_type: importType, mode: 'upsert' },
  )
  if (batch.status !== 'validated') {
    const issues = await client.get<unknown>(`/api/v1/imports/${batch.batch_id}/issues`)
    expect(batch.status, `${file.name} 未通过校验：${JSON.stringify({ summary: batch.summary, issues })}`).toBe('validated')
  }
  await client.send('post', `/api/v1/imports/${batch.batch_id}/commit`, undefined, {
    confirmPending: true,
  })
}

const PLAN_SUBJECTS = ['CHN', 'MATH'] as const
const WEEKLY_LESSONS = 3

/**
 * Build course requirements, rooms and a schedule version, then wait for the
 * solve to finish. Returns the produced version id.
 */
export async function buildSyntheticSchedule(page: Page, termId: string): Promise<string> {
  const client = api(page)
  // Playwright restarts the worker (and re-runs beforeAll) after a failure, so
  // this must not build a second configuration on top of the first.
  const existing = await client.get<{ id: string }[]>(
    `/api/v1/schedule-versions?term_id=${termId}`,
  )
  if (existing.length > 0) return existing[0].id

  const subjects = await client.get<{ id: string; code: string }[]>('/api/v1/subjects')
  const subjectByCode = new Map(subjects.map((item) => [item.code, item.id]))
  const teachers = await client.get<{ id: string; subject_code: string }[]>('/api/v1/teachers')
  const classes = await client.get<{ id: string; grade: string }[]>(
    `/api/v1/admin-classes?term_id=${termId}`,
  )
  expect(classes.length, '行政班应已由学生名单导入建立').toBeGreaterThan(0)

  // One shared pool of rooms, assigned round-robin, so the room view has content.
  const existingRooms = await client.get<{ id: string; name: string }[]>('/api/v1/rooms')
  const roomIdByName = new Map(existingRooms.map((item) => [item.name, item.id]))
  const rooms: string[] = []
  for (const [index, name] of ['测试教室A', '测试教室B', '测试教室C'].entries()) {
    const known = roomIdByName.get(name)
    if (known) {
      rooms.push(known)
      continue
    }
    const room = await client.send<{ id: string }>('post', '/api/v1/rooms', {
      name,
      room_type: '普通教室',
      capacity: 60 - index,
      allows_walking: true,
    })
    rooms.push(room.id)
  }

  const bySubject = new Map<string, string[]>()
  for (const teacher of teachers) {
    if (!bySubject.has(teacher.subject_code)) bySubject.set(teacher.subject_code, [])
    bySubject.get(teacher.subject_code)!.push(teacher.id)
  }

  let roomCursor = 0
  for (const code of PLAN_SUBJECTS) {
    const subjectId = subjectByCode.get(code)
    const pool = bySubject.get(code) ?? []
    expect(subjectId, `缺少科目 ${code}`).toBeTruthy()
    expect(pool.length, `科目 ${code} 没有教师`).toBeGreaterThan(0)
    for (const [index, adminClass] of classes.entries()) {
      await client.send('post', '/api/v1/course-requirements', {
        term_id: termId,
        subject_id: subjectId,
        target_type: 'admin_class',
        target_id: adminClass.id,
        teacher_id: pool[index % pool.length],
        room_id: rooms[roomCursor++ % rooms.length],
        weekly_lessons: WEEKLY_LESSONS,
        duration: 1,
      })
    }
  }

  const plan = await client.send<{ id: string }>('post', '/api/v1/schedule-plans', {
    term_id: termId,
    name: '测试配置排课',
    scope: { type: 'grade', grades: ['高一'] },
  })
  const job = await client.send<{ id: string }>('post', `/api/v1/schedule-jobs?plan_id=${plan.id}`)

  for (let attempt = 0; attempt < 120; attempt += 1) {
    const current = await client.get<{ status: string; stage: string; result_version_id: string | null; error: unknown }>(
      `/api/v1/schedule-jobs/${job.id}`,
    )
    if (current.status === 'completed') {
      expect(current.result_version_id, '排课完成但没有生成版本').toBeTruthy()
      return current.result_version_id!
    }
    if (['failed', 'cancelled'].includes(current.status)) {
      throw new Error(`测试配置排课未成功：${current.status} ${JSON.stringify(current.error)}`)
    }
    await page.waitForTimeout(500)
  }
  throw new Error('测试配置排课超时')
}
