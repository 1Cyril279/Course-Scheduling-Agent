import { useEffect } from 'react'
import { api, type ScheduleJob } from '../api/client'

const terminal = new Set(['completed', 'failed', 'cancelled'])
const events = ['job.created', 'job.stage_changed', 'job.progress', 'job.feasible_found', 'job.completed', 'job.failed', 'job.cancelled']

export function useScheduleProgress(
  jobId: string | undefined, running: boolean, scope: string | undefined,
  onJob: (job: ScheduleJob) => void, onEvent: (event: Record<string, unknown>) => void,
  onError: (message: string) => void,
) {
  useEffect(() => {
    if (!jobId || !running) return
    let source: EventSource | undefined
    let retry: ReturnType<typeof setTimeout> | undefined
    let watchdog: ReturnType<typeof setTimeout> | undefined
    let poll: ReturnType<typeof setInterval> | undefined
    let cursor: string | undefined
    let attempts = 0
    let inFlight = false
    let stopped = false
    const controller = new AbortController()

    function stop() {
      stopped = true
      source?.close()
      clearTimeout(retry)
      clearTimeout(watchdog)
      clearInterval(poll)
      controller.abort()
    }

    async function refresh() {
      if (stopped || inFlight) return
      inFlight = true
      try {
        const latest = await api.job(jobId!, controller.signal)
        if (stopped) return
        onJob(latest)
        onError('')
        if (terminal.has(latest.status)) stop()
      } catch (error) {
        if (!stopped) onError(`任务状态刷新失败：${error instanceof Error ? error.message : '连接失败'}`)
      } finally {
        inFlight = false
      }
    }

    function startPolling() {
      if (stopped || poll) return
      void refresh()
      poll = setInterval(() => void refresh(), 3000)
    }

    function resetWatchdog() {
      clearTimeout(watchdog)
      watchdog = setTimeout(startPolling, 15_000)
    }

    function connect() {
      if (stopped) return
      const query = cursor ? `?last_sequence=${encodeURIComponent(cursor)}` : ''
      source = new EventSource(`/api/v1/schedule-jobs/${jobId}/events${query}`, { withCredentials: true })
      function update(event: Event) {
        const message = event as MessageEvent<string>
        try {
          onEvent(JSON.parse(message.data) as Record<string, unknown>)
          if (message.lastEventId) cursor = message.lastEventId
          attempts = 0
          clearInterval(poll)
          poll = undefined
          resetWatchdog()
        } catch {
          startPolling()
        }
        void refresh()
      }
      events.forEach((name) => source!.addEventListener(name, update))
      source.onerror = () => {
        source?.close()
        if (stopped) return
        attempts += 1
        if (attempts > 5) startPolling()
        else retry = setTimeout(connect, Math.min(1000 * 2 ** (attempts - 1), 8000))
      }
    }

    const online = () => { void refresh() }
    window.addEventListener('online', online)
    resetWatchdog()
    connect()
    return () => { stop(); window.removeEventListener('online', online) }
  }, [jobId, running, scope, onJob, onEvent, onError])
}
