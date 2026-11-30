// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'
import PageBoundary from './PageBoundary'

it('offers a visible reload action when a page chunk fails', async () => {
  const log = vi.spyOn(console, 'error').mockImplementation(() => {})
  const element = document.createElement('div')
  document.body.appendChild(element)
  const root = createRoot(element)
  function BrokenPage(): never { throw new Error('Failed to fetch dynamically imported module') }
  try {
    await act(async () => root.render(<PageBoundary><BrokenPage /></PageBoundary>))
    expect(element.querySelector('[role="alert"]')?.textContent).toContain('页面加载失败')
    expect(element.querySelector('button')?.textContent).toBe('重新加载页面')
  } finally {
    await act(async () => root.unmount())
    element.remove()
    log.mockRestore()
  }
})
