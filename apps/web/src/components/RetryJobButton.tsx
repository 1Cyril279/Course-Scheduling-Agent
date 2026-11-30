import { useRef, useState } from 'react'
import { api } from '../api/client'

export default function RetryJobButton({ kind, id, revision, onRetried }: {
  kind: 'schedule-jobs' | 'ai/jobs' | 'exports'
  id: string
  revision: number
  onRetried: () => void | Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef(false)
  const key = useRef({ resource: '', value: '' })
  const retry = async () => {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    const resource = `${kind}:${id}:${revision}`
    if (key.current.resource !== resource) key.current = { resource, value: crypto.randomUUID() }
    try {
      await api.retryJob(kind, id, revision, key.current.value)
      await onRetried()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '重试失败，请刷新后再试')
      try { await onRetried() } catch { /* Keep the original retry error visible. */ }
    } finally {
      pending.current = false
      setBusy(false)
    }
  }
  return <span>
    <button className="button button-secondary" disabled={busy} onClick={() => void retry()}>
      {busy ? '正在提交…' : '重试处理'}
    </button>
    {error && <span role="alert">{error}</span>}
  </span>
}
