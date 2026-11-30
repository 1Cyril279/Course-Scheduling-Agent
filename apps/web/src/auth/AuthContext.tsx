import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api, ApiProblem, type Me } from '../api/client'

type AuthState = {
  user: Me | null
  loading: boolean
  login: (username: string, password: string, schoolId?: string) => Promise<void>
  logout: () => Promise<void>
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>
}

const Context = createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient()
  const [user, setUser] = useState<Me | null>(null)
  const [loading, setLoading] = useState(true)

  const clearAccountCache = useCallback(async () => {
    await queryClient.cancelQueries()
    queryClient.clear()
  }, [queryClient])

  useEffect(() => {
    api
      .me()
      .then(setUser)
      .catch((error: unknown) => {
        if (!(error instanceof ApiProblem) || error.status !== 401) console.error(error)
      })
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => {
    const expireSession = () => {
      void clearAccountCache()
      setUser(null)
    }
    window.addEventListener('scheduler:unauthorized', expireSession)
    return () => window.removeEventListener('scheduler:unauthorized', expireSession)
  }, [clearAccountCache])

  const value = useMemo<AuthState>(
    () => ({
      user,
      loading,
      login: async (username, password, schoolId) => {
        const nextUser = await api.login(username, password, schoolId)
        await clearAccountCache()
        setUser(nextUser)
      },
      changePassword: async (currentPassword, newPassword) => {
        const nextUser = await api.changePassword(currentPassword, newPassword)
        await clearAccountCache()
        setUser(nextUser)
      },
      logout: async () => {
        await api.logout()
        await clearAccountCache()
        setUser(null)
      },
    }),
    [user, loading, clearAccountCache],
  )
  return <Context.Provider value={value}>{children}</Context.Provider>
}

export function useAuth() {
  const context = useContext(Context)
  if (!context) throw new Error('useAuth must be used within AuthProvider')
  return context
}
