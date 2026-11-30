// @vitest-environment jsdom

import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiProblem } from '../api/client'
import LoginPage from './LoginPage'

const login = vi.hoisted(() => vi.fn())
vi.mock('../auth/AuthContext', () => ({ useAuth: () => ({ login }) }))

let root: Root | null = null
let container: HTMLDivElement | null = null

async function renderLogin() {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
  await act(async () => root?.render(<LoginPage />))
  return container
}

function fill(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(input, value)
  input.dispatchEvent(new Event('input', { bubbles: true }))
}

afterEach(async () => {
  if (root) await act(async () => root?.unmount())
  container?.remove()
  root = null
  container = null
  login.mockReset()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('LoginPage', () => {
  it('submits credentials once while a login is in progress', async () => {
    let finishLogin: (() => void) | undefined
    login.mockReturnValue(new Promise<void>((resolve) => { finishLogin = resolve }))
    const page = await renderLogin()
    const [username, password] = Array.from(page.querySelectorAll('input'))
    await act(async () => {
      fill(username, 'admin')
      fill(password, 'admin123')
    })

    const form = page.querySelector('form')!
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    })

    expect(login).toHaveBeenCalledOnce()
    expect(login).toHaveBeenCalledWith('admin', 'admin123')
    expect(form.getAttribute('aria-busy')).toBe('true')
    expect(page.querySelector('button')?.disabled).toBe(true)

    await act(async () => finishLogin?.())
    expect(form.getAttribute('aria-busy')).toBe('false')
    expect(page.querySelector('button')?.disabled).toBe(false)
  })

  it('shows the API error and allows another attempt', async () => {
    login.mockRejectedValue(new ApiProblem({ code: 'auth.invalid', detail: '用户名或密码错误' }, 401))
    const page = await renderLogin()
    const form = page.querySelector('form')!

    await act(async () => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))

    expect(page.querySelector('[role="alert"]')?.textContent).toBe('用户名或密码错误')
    expect(page.querySelector('button')?.disabled).toBe(false)
  })

  it('limits the pointer effect to a mouse without reduced motion', async () => {
    vi.stubGlobal('matchMedia', vi.fn().mockReturnValue({ matches: true }))
    const page = (await renderLogin()).querySelector('main')!
    const move = (pointerType: string) => {
      const event = new MouseEvent('pointermove', { bubbles: true, clientX: 80, clientY: 40 })
      Object.defineProperty(event, 'pointerType', { value: pointerType })
      page.dispatchEvent(event)
    }

    move('mouse')
    expect(page.style.getPropertyValue('--glow-x')).toBe('')

    vi.stubGlobal('matchMedia', vi.fn().mockReturnValue({ matches: false }))
    move('touch')
    expect(page.style.getPropertyValue('--glow-x')).toBe('')

    vi.spyOn(page, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 100, height: 100 } as DOMRect)
    move('mouse')
    expect(page.style.getPropertyValue('--glow-x')).toBe('80%')
    expect(parseFloat(page.style.getPropertyValue('--card-shift-x'))).toBeCloseTo(3)
  })

  it('requests a school identifier only when credentials match multiple schools', async () => {
    login.mockRejectedValueOnce(new ApiProblem({ code: 'auth.school_required', detail: '请选择学校后登录' }, 409)).mockResolvedValueOnce(undefined)
    const page = await renderLogin()
    const [username, password] = Array.from(page.querySelectorAll('input'))
    await act(async () => { fill(username, 'same-name'); fill(password, 'same-password') })
    const form = page.querySelector('form')!
    await act(async () => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
    const school = page.querySelector('input[placeholder*="UUID"]') as HTMLInputElement
    expect(school.required).toBe(true)
    await act(async () => fill(school, 'school-id'))
    await act(async () => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
    expect(login).toHaveBeenLastCalledWith('same-name', 'same-password', 'school-id')
  })
})
