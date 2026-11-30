import { useRef, useState, type PointerEvent } from 'react'
import { useAuth } from '../auth/AuthContext'
import { ApiProblem } from '../api/client'
import styles from './LoginPage.module.css'

export default function LoginPage() {
  const { login } = useAuth()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [schoolId, setSchoolId] = useState('')
  const [schoolRequired, setSchoolRequired] = useState(false)
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const submittingRef = useRef(false)

  const moveLight = (event: PointerEvent<HTMLElement>) => {
    if (event.pointerType !== 'mouse' || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return

    const page = event.currentTarget
    const bounds = page.getBoundingClientRect()
    const x = (event.clientX - bounds.left) / bounds.width
    const y = (event.clientY - bounds.top) / bounds.height
    page.style.setProperty('--glow-x', `${x * 100}%`)
    page.style.setProperty('--glow-y', `${y * 100}%`)
    page.style.setProperty('--card-shift-x', `${(x - 0.5) * 10}px`)
    page.style.setProperty('--card-shift-y', `${(y - 0.5) * 10}px`)
    page.style.setProperty('--card-rotate-x', `${(0.5 - y) * 1.6}deg`)
    page.style.setProperty('--card-rotate-y', `${(x - 0.5) * 1.6}deg`)
  }

  const resetLight = (event: PointerEvent<HTMLElement>) => {
    const page = event.currentTarget
    page.style.setProperty('--glow-x', '50%')
    page.style.setProperty('--glow-y', '45%')
    page.style.setProperty('--card-shift-x', '0px')
    page.style.setProperty('--card-shift-y', '0px')
    page.style.setProperty('--card-rotate-x', '0deg')
    page.style.setProperty('--card-rotate-y', '0deg')
  }

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (submittingRef.current) return
    submittingRef.current = true
    setSubmitting(true)
    setError('')
    try {
      if (schoolRequired) await login(username, password, schoolId.trim())
      else await login(username, password)
    } catch (reason) {
      if (reason instanceof ApiProblem && reason.code === 'auth.school_required') setSchoolRequired(true)
      setError(reason instanceof ApiProblem ? reason.message : '登录失败，请稍后重试。')
    } finally {
      submittingRef.current = false
      setSubmitting(false)
    }
  }

  return (
    <main className={styles.page} onPointerMove={moveLight} onPointerLeave={resetLight}>
      <div className={styles.content}>
        <h1 className={styles.brand}>Course-Scheduling-Agent</h1>
        <form className={styles.card} onSubmit={submit} aria-busy={submitting}>
          <label>
            <span>账号</span>
            <input value={username} onChange={(event) => { setUsername(event.target.value); setSchoolRequired(false); setSchoolId('') }} autoComplete="username" maxLength={80} required />
          </label>
          <label>
            <span>密码</span>
            <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" maxLength={256} required />
          </label>
          {schoolRequired && <label><span>学校标识</span><input value={schoolId} onChange={event => setSchoolId(event.target.value)} placeholder="请输入管理员提供的学校 UUID" maxLength={36} required /></label>}
          {error && <div className={styles.error} role="alert">{error}</div>}
          <button type="submit" disabled={submitting}>{submitting ? '登录中…' : '登录'}</button>
        </form>
      </div>
    </main>
  )
}
