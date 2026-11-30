// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import TermSetup from './TermSetup'

const state = vi.hoisted(() => ({ role: 'system_admin', permissions: ['*'], select: vi.fn() }))
vi.mock('../auth/AuthContext', () => ({ useAuth: () => ({ user: { role: state.role, permissions: state.permissions } }) }))
vi.mock('./TermContext', () => ({ useTerm: () => ({ setActiveTermId: state.select }) }))
let root: Root | null = null
let container: HTMLDivElement | null = null
async function render() {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
  await act(async () => root?.render(<QueryClientProvider client={new QueryClient()}><TermSetup /></QueryClientProvider>))
  return container
}
afterEach(async () => {
  if (root) await act(async () => root?.unmount())
  container?.remove()
  root = null
  state.role = 'system_admin'
  state.permissions = ['*']
  state.select.mockReset()
  vi.restoreAllMocks()
})
it('gives an empty-school administrator a working creation path and recovers from failure', async () => {
  vi.spyOn(api, 'createTerm').mockRejectedValueOnce(new Error('同名学期已存在')).mockResolvedValueOnce({
    id: 'new-term', academic_year: '2026—2027', semester: '第一学期', starts_on: '2026-09-01',
    ends_on: '2027-01-31', teaching_days: [0, 1, 2, 3, 4], active: true, revision: 1,
  })
  const page = await render()
  const fill = (input: HTMLInputElement, value: string) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  }
  const inputs = page.querySelectorAll<HTMLInputElement>('input:not([type="checkbox"])')
  await act(async () => { fill(inputs[0], '2026—2027'); fill(inputs[2], '2026-09-01'); fill(inputs[3], '2027-01-31') })
  const form = page.querySelector('form')!
  await act(async () => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
  expect(page.querySelector('[role="alert"]')?.textContent).toBe('同名学期已存在')
  expect(state.select).not.toHaveBeenCalled()
  await act(async () => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
  expect(state.select).toHaveBeenCalledWith('new-term')
})
it('shows instructions instead of unauthorized creation controls for a grade scheduler', async () => {
  state.role = 'grade_scheduler'
  state.permissions = ['data.manage']
  const page = await render()
  expect(page.textContent).toContain('请联系学校管理员')
  expect(page.querySelector('form')).toBeNull()
})
