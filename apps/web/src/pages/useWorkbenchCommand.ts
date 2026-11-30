import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api, ApiProblem, TransportError, type ScheduleVersion } from '../api/client'
import { useWriteIntent } from '../api/intent'

type Command = { versionId: string; payload: Record<string, unknown> }

export function useWorkbenchCommand(
  termId: string | undefined,
  onSuccess: (commandId: string, input: Command) => void,
  onError: (message: string) => void,
) {
  const queryClient = useQueryClient()
  const submit = useWriteIntent()
  const [uncertain, setUncertain] = useState<Command | null>(null)
  const mutation = useMutation({
    mutationFn: (input: Command) => submit(input, (key) => api.command(input.versionId, {
      ...input.payload, idempotency_key: key,
    })),
    onSuccess: (result, input) => {
      setUncertain(null)
      queryClient.setQueryData<ScheduleVersion>(['version', input.versionId], (current) => current
        ? { ...current, revision: result.revision, entries: result.entries } : current)
      if (input.payload.command_type === 'Undo') {
        window.sessionStorage.removeItem(`workbench-undo:${input.versionId}`)
      } else {
        window.sessionStorage.setItem(`workbench-undo:${input.versionId}`, result.command_id)
      }
      void queryClient.invalidateQueries({ queryKey: ['version', input.versionId] })
      void queryClient.invalidateQueries({ queryKey: ['conflicts', input.versionId] })
      void queryClient.invalidateQueries({ queryKey: ['prechecks', termId] })
      onSuccess(result.command_id, input)
    },
    onError: (reason, input) => {
      const uncertain = reason instanceof TransportError || (reason instanceof ApiProblem
        && (reason.status >= 500 || reason.code === 'idempotency.operation_in_progress'))
      setUncertain(uncertain ? input : null)
      if (reason instanceof ApiProblem && reason.status === 409 && !uncertain) {
        void queryClient.invalidateQueries({ queryKey: ['version', input.versionId] })
        void queryClient.invalidateQueries({ queryKey: ['conflicts', input.versionId] })
        onError(`${reason.message}（正在刷新课表，请重新预览）`)
      } else onError(reason.message || '课表修改失败')
    },
  })
  return { ...mutation, uncertain }
}
