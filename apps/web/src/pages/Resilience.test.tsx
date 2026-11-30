// @vitest-environment jsdom

import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import CourseSettingsPanel from './CourseSettingsPanel'
import ScheduleConfigPanel from './ScheduleConfigPanel'
import DataPage from './DataPage'

const auth = vi.hoisted(() => ({ permissions: ['*'] }))
vi.mock('../auth/AuthContext', () => ({ useAuth: () => ({ user: { role: 'system_admin', permissions: auth.permissions } }) }))
vi.mock('../term/TermContext', () => ({ useTerm: () => ({ activeTerm: { id: 'term-1' } }) }))

let mountedRoot: Root | null = null
let mountedContainer: HTMLDivElement | null = null

async function render(ui: ReactNode) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  mountedContainer = document.createElement('div')
  document.body.appendChild(mountedContainer)
  mountedRoot = createRoot(mountedContainer)
  await act(async () => {
    mountedRoot?.render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>)
  })
  await act(async () => {
    await new Promise((resolve) => window.setTimeout(resolve, 0))
  })
  return mountedContainer
}

afterEach(async () => {
  if (mountedRoot) {
    await act(async () => mountedRoot?.unmount())
  }
  mountedContainer?.remove()
  mountedRoot = null
  mountedContainer = null
  auth.permissions = ['*']
  vi.restoreAllMocks()
})

describe('new scheduling pages remain usable when data is missing or fails', () => {
  it('shows an actionable empty state when a term has no schedule config', async () => {
    vi.spyOn(api, 'scheduleConfigs').mockResolvedValue([])

    const container = await render(<ScheduleConfigPanel termId="term-1" />)

    expect(container.textContent).toContain('当前学期还没有作息方案')
    expect(container.textContent).toContain('创建作息草稿')
    expect(container.querySelector('.skeleton')).toBeNull()
  })

  it('shows the schedule-config request error instead of a permanent skeleton', async () => {
    vi.spyOn(api, 'scheduleConfigs').mockRejectedValue(new Error('数据库尚未升级'))

    const container = await render(<ScheduleConfigPanel termId="term-1" />)

    expect(container.querySelector('[role="alert"]')?.textContent).toContain('数据库尚未升级')
    expect(container.querySelector('.skeleton')).toBeNull()
  })

  it('does not request course requirements while viewing subject settings', async () => {
    vi.spyOn(api, 'priorityScheme').mockResolvedValue({
      id: 'scheme-1',
      revision: 1,
      tiers: [
        { code: 'A', name: 'A类课程', rank: 1, weight: 8 },
        { code: 'D', name: 'D类课程', rank: 2, weight: 1 },
      ],
    })
    vi.spyOn(api, 'scheduleConfigs').mockResolvedValue([])
    const list = vi.spyOn(api, 'list').mockResolvedValue([])

    const container = await render(<CourseSettingsPanel termId="term-1" mode="subjects" />)

    expect(list.mock.calls.map(([entity]) => entity)).toEqual(['subjects'])
    expect(container.textContent).toContain('还没有课程')
    expect(container.textContent).toContain('尚未发布作息方案')
  })
})


describe('actual data permissions', () => {
  it('allows read-only data navigation without requesting student PII or exposing writes', async () => {
    auth.permissions = ['data.view']
    vi.spyOn(api, 'scheduleConfigs').mockResolvedValue([])
    const list = vi.spyOn(api, 'list').mockResolvedValue([
      { id: 'class-1', name: '高一1班', grade: '高一', revision: 1 },
    ])
    const container = await render(<MemoryRouter><DataPage /></MemoryRouter>)
    expect(container.textContent).not.toContain('创建作息草稿')
    expect(Array.from(container.querySelectorAll('button')).map(button => button.textContent)).not.toContain('学生')
    await act(async () => {
      Array.from(container.querySelectorAll('button')).find(button => button.textContent === '行政班')?.click()
    })
    await act(async () => { await new Promise(resolve => window.setTimeout(resolve, 0)) })
    expect(container.textContent).toContain('高一1班')
    expect(container.textContent).not.toContain('新增行政班')
    expect(container.textContent).not.toContain('编辑')
    expect(container.textContent).not.toContain('删除')
    expect(list.mock.calls.map(([entity]) => entity)).toEqual(['admin-classes'])
  })

  it('exposes the student tab only with the dedicated sensitive-data permission', async () => {
    auth.permissions = ['data.view', 'student.pii.view']
    vi.spyOn(api, 'scheduleConfigs').mockResolvedValue([])
    const list = vi.spyOn(api, 'list').mockResolvedValue([])
    const container = await render(<MemoryRouter><DataPage /></MemoryRouter>)
    await act(async () => {
      Array.from(container.querySelectorAll('button')).find(button => button.textContent === '学生')?.click()
    })
    await act(async () => { await new Promise(resolve => window.setTimeout(resolve, 0)) })
    expect(list.mock.calls.map(([entity]) => entity)).toEqual(['students'])
    expect(container.textContent).not.toContain('新增学生')
  })
})
