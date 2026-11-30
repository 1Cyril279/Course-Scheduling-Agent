import { useRef } from 'react'
import { ApiProblem, TransportError } from './client'

export function useWriteIntent() {
  const pending = useRef<{ payload: string; key: string } | null>(null)
  return async function submit<T>(payload: unknown, write: (key: string) => Promise<T>): Promise<T> {
    const serialized = JSON.stringify(payload)
    if (pending.current?.payload !== serialized) {
      pending.current = { payload: serialized, key: crypto.randomUUID() }
    }
    const intent = pending.current
    try {
      const result = await write(intent.key)
      if (pending.current === intent) pending.current = null
      return result
    } catch (error) {
      const uncertain = error instanceof TransportError
        || (error instanceof ApiProblem
          && (error.status >= 500 || error.code === 'idempotency.operation_in_progress'))
      if (!uncertain && pending.current === intent) pending.current = null
      throw error
    }
  }
}
