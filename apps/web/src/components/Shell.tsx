import {
  LogOut,
} from 'lucide-react'
import { Link, NavLink, useLocation } from 'react-router-dom'
import { useState } from 'react'
import { useAuth } from '../auth/AuthContext'
import { TermProvider, useTerm } from '../term/TermContext'
import GlobalSearch from './GlobalSearch'
import QueryError from './QueryError'
import { visibleNavigation } from './navigation'
import styles from './Shell.module.css'
import TermSetup, { canCreateTerm, TermCreateDialog } from '../term/TermSetup'

function ShellContent({ children }: { children: React.ReactNode }) {
  const { user, logout } = useAuth()
  const [logoutError, setLogoutError] = useState('')
  const [loggingOut, setLoggingOut] = useState(false)
  const [creatingTerm, setCreatingTerm] = useState(false)
  const location = useLocation()
  const independentPage = location.pathname === '/accounts' || location.pathname === '/account/security'
  const { terms, activeTerm, setActiveTermId, loading, error, retry } = useTerm()
  return (
    <div className={styles.shell}>
      <div className={styles.ambientOne} />
      <div className={styles.ambientTwo} />
      <header className={styles.systemBar}>
        <div className={styles.school}>
          <span
            className={styles.brand}
            style={{ width: 'auto', padding: '0 9px', fontSize: 10, letterSpacing: '-0.03em', whiteSpace: 'nowrap' }}
          >Course-Scheduling-Agent</span>
          <div>
            <strong>{user?.school_name}</strong>
            <span>教务排课中心</span>
          </div>
        </div>
        <GlobalSearch />
        <div className={styles.user}>
          <div>
            <Link to="/account/security" aria-label="个人安全">{user?.display_name}</Link>
            <span>{user?.role_name || user?.role}</span>
          </div>
          <button disabled={loggingOut} onClick={() => {
            setLoggingOut(true)
            setLogoutError('')
            void logout().catch((reason: unknown) => setLogoutError(reason instanceof Error ? reason.message : '退出失败，请重试。')).finally(() => setLoggingOut(false))
          }} aria-label="退出登录">
            <LogOut size={16} />
          </button>
        </div>
      </header>

      <nav className={styles.dock} aria-label="主要功能">
        {visibleNavigation(user?.permissions).map(({ to, label }) => (
          <NavLink
            key={to}
            to={to}
            end={to === '/'}
            className={({ isActive }) => (isActive ? styles.active : undefined)}
          >
            <span>{label}</span>
          </NavLink>
          ))}
        <div className={styles.divider} />
        <select
          value={activeTerm?.id ?? ''}
          onChange={(event) => setActiveTermId(event.target.value)}
          aria-label="当前学期"
        >
          {terms.map((term) => (
            <option value={term.id} key={term.id}>
              {term.academic_year} · {term.semester}
            </option>
          ))}
        </select>
        {canCreateTerm(user) && <button className={styles.newTerm} onClick={() => setCreatingTerm(true)}>新建学期</button>}
      </nav>
      <main className={styles.content}>
        {logoutError && <QueryError error={new Error(logoutError)} title="退出登录失败" />}
        {independentPage ? children : loading ? <div className="page skeleton" /> : error ? <QueryError error={error} title="学期数据加载失败" onRetry={retry} /> : !terms.length ? <TermSetup /> : children}
      </main>
      {creatingTerm && <TermCreateDialog onClose={() => setCreatingTerm(false)} />}
    </div>
  )
}

export default function Shell({ children }: { children: React.ReactNode }) {
  return (
    <TermProvider>
      <ShellContent>{children}</ShellContent>
    </TermProvider>
  )
}
