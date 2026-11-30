// @vitest-environment jsdom

import { afterEach, describe, expect, it, vi } from 'vitest'

import { api, ApiProblem } from './client'

describe('ApiProblem', () => {
  it('preserves the structured problem details contract', () => {
    const error = new ApiProblem(
      {
        detail: '课表版本已变化',
        code: 'schedule.revision_conflict',
        trace_id: 'trace-1',
        field_errors: { expected_revision: ['版本过期'] },
        related_entities: [{ type: 'schedule_version', id: 'version-1' }],
      },
      409,
    )

    expect(error.message).toBe('课表版本已变化')
    expect(error.status).toBe(409)
    expect(error.code).toBe('schedule.revision_conflict')
    expect(error.traceId).toBe('trace-1')
    expect(error.fieldErrors.expected_revision).toEqual(['版本过期'])
  })

  it('broadcasts session expiry when a poll receives 401', async () => {
    const expired = vi.fn()
    window.addEventListener('scheduler:unauthorized', expired)
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail: '登录状态已失效',
          code: 'auth.expired',
        }),
        {
          status: 401,
          headers: { 'Content-Type': 'application/problem+json' },
        },
      ),
    )

    await expect(api.exportJob('export-1')).rejects.toMatchObject({
      status: 401,
      code: 'auth.expired',
    })
    expect(expired).toHaveBeenCalledOnce()

    window.removeEventListener('scheduler:unauthorized', expired)
    vi.restoreAllMocks()
  })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('applies the read deadline while consuming the response body', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', vi.fn(async (_path: string, options: RequestInit) => ({
    ok: true,
    status: 200,
    json: () => new Promise((_, reject) => {
      options.signal!.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
    }),
  })))
  const read = api.job('job-1')
  const result = expect(read).rejects.toMatchObject({ kind: 'timeout' })
  await vi.advanceTimersByTimeAsync(15_000)
  await result
})

it('cancels an obsolete move preview without reporting a timeout', async () => {
  vi.stubGlobal('fetch', vi.fn((_path: string, options: RequestInit) =>
    new Promise((_, reject) => {
      options.signal!.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
    })))
  const controller = new AbortController()
  const read = api.previewMove('version-1', { entry_id: 'entry-1' }, controller.signal)
  controller.abort()
  await expect(read).rejects.toMatchObject({ kind: 'cancelled' })
})
