// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import RetryJobButton from './RetryJobButton'

let root: Root
let container: HTMLDivElement
const refreshed = vi.fn()
async function render() {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
  await act(async () => root.render(<RetryJobButton kind="exports" id="export-1" revision={3} onRetried={refreshed} />))
}
afterEach(async () => {
  if (root) await act(async () => root.unmount())
  container?.remove()
  vi.restoreAllMocks()
  refreshed.mockReset()
})
it('blocks double submission and refreshes after success', async () => {
  let finish!: () => void
  const retry = vi.spyOn(api, 'retryJob').mockImplementation(() => new Promise<void>(resolve => { finish = resolve }))
  await render()
  const button = container.querySelector('button')!
  await act(async () => { button.click(); button.click() })
  expect(retry).toHaveBeenCalledTimes(1)
  expect(button.disabled).toBe(true)
  await act(async () => finish())
  expect(refreshed).toHaveBeenCalledTimes(1)
  expect(button.disabled).toBe(false)
})
it('keeps the idempotency key across uncertain failures and refreshes stale state', async () => {
  const retry = vi.spyOn(api, 'retryJob').mockRejectedValue(new Error('任务状态已变化，请刷新'))
  await render()
  await act(async () => container.querySelector('button')!.click())
  expect(container.querySelector('[role="alert"]')?.textContent).toContain('任务状态已变化')
  expect(refreshed).toHaveBeenCalledTimes(1)
  await act(async () => container.querySelector('button')!.click())
  expect(retry.mock.calls[0][3]).toBe(retry.mock.calls[1][3])
})
