import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Check, KeyRound, LogOut } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import styles from './AccountsPage.module.css'

export default function AccountSecurityPage({
  forced = false,
}: {
  forced?: boolean
}) {
  const { user, changePassword, logout } = useAuth()
  const [current, setCurrent] = useState('')
  const [password, setPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (busyRef.current) return
    setSaved(false)
    setError('')
    if (password !== confirmation) {
      setError('两次新密码输入不一致')
      return
    }
    if (password === current) {
      setError('新密码不能与当前密码相同')
      return
    }
    busyRef.current = true
    setBusy(true)
    try {
      await changePassword(current, password)
      setCurrent('')
      setPassword('')
      setConfirmation('')
      setSaved(true)
    } catch (reason) {
      setError(
        reason instanceof Error ? reason.message : '修改密码失败，请重试',
      )
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }
  const content = (
    <section className={`panel ${styles.security}`}>
      <KeyRound size={28} />
      <h1>{forced ? '首次登录，请修改临时密码' : '个人安全'}</h1>
      <p>
        {user?.display_name} · {user?.username} · {user?.role_name}
      </p>
      <p>
        {forced
          ? '设置自己的密码后，即可进入系统。'
          : '修改密码后，其他设备上的旧会话将失效。'}
      </p>
      {error && (
        <div className="error-banner" role="alert">
          {error}
        </div>
      )}
      {saved && (
        <div className={styles.success} role="status">
          <Check size={16} />
          密码已更新
        </div>
      )}
      <form className={styles.form} onSubmit={(event) => void submit(event)}>
        <label>
          {forced ? '临时密码' : '当前密码'}
          <input
            type="password"
            required
            maxLength={256}
            autoComplete="current-password"
            value={current}
            onChange={(event) => setCurrent(event.target.value)}
          />
        </label>
        <label>
          新密码
          <input
            type="password"
            required
            minLength={12}
            maxLength={256}
            autoComplete="new-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
          <small>12–256 个字符，请避免使用他人知道的密码。</small>
        </label>
        <label>
          确认新密码
          <input
            type="password"
            required
            minLength={12}
            maxLength={256}
            autoComplete="new-password"
            value={confirmation}
            onChange={(event) => setConfirmation(event.target.value)}
          />
        </label>
        <button className="button button-primary" disabled={busy}>
          {busy ? '保存中…' : '修改密码'}
        </button>
      </form>
      <div className={styles.securityFooter}>
        {!forced && <Link to="/">返回总览</Link>}
        <button
          className="button button-secondary"
          disabled={busy}
          onClick={() => {
            void logout().catch((reason: unknown) =>
              setError(
                reason instanceof Error ? reason.message : '退出失败，请重试',
              ),
            )
          }}
        >
          <LogOut size={14} />
          退出登录
        </button>
      </div>
    </section>
  )
  return forced ? (
    <main className={styles.securityShell}>{content}</main>
  ) : (
    <div className="page">{content}</div>
  )
}
