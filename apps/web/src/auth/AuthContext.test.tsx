// @vitest-environment jsdom

import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api, ApiProblem, type Me } from '../api/client'
import { AuthProvider, useAuth } from './AuthContext'

const admin: Me = {
  id: 'admin-1', school_id: 'school-1', school_name: '测试学校', username: 'admin',
  display_name: '管理员', role: 'school_admin', grade_scope: [], permissions: ['data.manage'],
  csrf_token: 'csrf-admin', role_name: '教务管理员', must_change_password: false,
}

function Controls() {
  const { user, login, logout, changePassword } = useAuth()
  return <>
    <span data-testid="user">{user?.username ?? 'anonymous'}</span>
    <span data-testid="forced">{String(user?.must_change_password)}</span>
    <button onClick={() => void login('admin', 'password')}>login</button>
    <button onClick={() => void logout()}>logout</button>
    <button data-testid="password" onClick={() => void changePassword('temporary', 'new-password-2026')}>password</button>
  </>
}

let root: Root | null = null
let container: HTMLDivElement | null = null

afterEach(async () => {
  if (root) await act(async () => root?.unmount())
  container?.remove()
  root = null
  container = null
  vi.restoreAllMocks()
})

describe('AuthProvider account isolation', () => {
  it('clears cached account data when a new user logs in', async () => {
    vi.spyOn(api, 'me').mockRejectedValue(new ApiProblem({ code: 'auth.expired', detail: '登录状态已失效' }, 401))
    vi.spyOn(api, 'login').mockResolvedValue(admin)
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    queryClient.setQueryData(['teachers'], [{ id: 'private-teacher' }])
    container = document.createElement('div')
    document.body.appendChild(container)
    root = createRoot(container)

    await act(async () => {
      root?.render(<QueryClientProvider client={queryClient}><AuthProvider><Controls /></AuthProvider></QueryClientProvider>)
    })
    await act(async () => { container?.querySelector('button')?.click() })

    expect(queryClient.getQueryData(['teachers'])).toBeUndefined()
    expect(container.querySelector('[data-testid="user"]')?.textContent).toBe('admin')
  })

  it('clears cached account data when the session expires', async () => {
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    queryClient.setQueryData(['version', 'private-version'], { id: 'private-version' })
    container = document.createElement('div')
    document.body.appendChild(container)
    root = createRoot(container)

    await act(async () => {
      root?.render(<QueryClientProvider client={queryClient}><AuthProvider><Controls /></AuthProvider></QueryClientProvider>)
    })
    await act(async () => window.dispatchEvent(new Event('scheduler:unauthorized')))

    expect(queryClient.getQueryData(['version', 'private-version'])).toBeUndefined()
    expect(container.querySelector('[data-testid="user"]')?.textContent).toBe('anonymous')
  })
  it('clears private caches and refreshes first-login state after password rotation', async () => {
    vi.spyOn(api, 'me').mockResolvedValue({ ...admin, must_change_password: true })
    vi.spyOn(api, 'changePassword').mockResolvedValue({ ...admin, csrf_token: 'rotated-csrf' })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    container = document.createElement('div')
    document.body.appendChild(container)
    root = createRoot(container)
    await act(async () => {
      root?.render(<QueryClientProvider client={queryClient}><AuthProvider><Controls /></AuthProvider></QueryClientProvider>)
    })
    queryClient.setQueryData(['version', 'old-context'], { private: true })
    expect(container.querySelector('[data-testid="forced"]')?.textContent).toBe('true')
    await act(async () => { (container?.querySelector('[data-testid="password"]') as HTMLButtonElement)?.click() })
    expect(api.changePassword).toHaveBeenCalledWith('temporary', 'new-password-2026')
    expect(queryClient.getQueryData(['version', 'old-context'])).toBeUndefined()
    expect(container.querySelector('[data-testid="forced"]')?.textContent).toBe('false')
  })

})
