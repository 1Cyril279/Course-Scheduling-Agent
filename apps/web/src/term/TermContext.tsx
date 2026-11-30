import { createContext, useContext, useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type Term } from '../api/client'

type TermState = {
  terms: Term[]
  activeTerm: Term | null
  setActiveTermId: (id: string) => void
  loading: boolean
  error: unknown
  retry: () => void
}

const Context = createContext<TermState | null>(null)

export function TermProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient()
  const termsQuery = useQuery({ queryKey: ['terms'], queryFn: api.terms })
  const [activeTermId, setActiveTermIdState] = useState(
    () => localStorage.getItem('scheduler.activeTermId') ?? '',
  )
  const terms = termsQuery.data ?? []
  const activeTerm =
    terms.find((term) => term.id === activeTermId) ??
    terms.find((term) => term.active) ??
    terms[0] ??
    null

  useEffect(() => {
    if (activeTerm && activeTerm.id !== activeTermId) {
      setActiveTermIdState(activeTerm.id)
      localStorage.setItem('scheduler.activeTermId', activeTerm.id)
    }
  }, [activeTerm, activeTermId])

  const value = useMemo(
    () => ({
      terms,
      activeTerm,
      loading: termsQuery.isLoading,
      error: termsQuery.error,
      retry: () => { void termsQuery.refetch() },
      setActiveTermId: (id: string) => {
        void queryClient.cancelQueries()
        queryClient.removeQueries({
          predicate: (query) =>
            ['version', 'versions', 'conflicts', 'readiness'].includes(
              String(query.queryKey[0]),
            ),
        })
        setActiveTermIdState(id)
        localStorage.setItem('scheduler.activeTermId', id)
      },
    }),
    [terms, activeTerm, termsQuery.isLoading, termsQuery.error, termsQuery.refetch, queryClient],
  )
  return <Context.Provider value={value}>{children}</Context.Provider>
}

export function useTerm() {
  const context = useContext(Context)
  if (!context) throw new Error('useTerm must be used within TermProvider')
  return context
}
