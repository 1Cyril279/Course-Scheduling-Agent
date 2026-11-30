import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { useTerm } from './TermContext'
import { useAuth } from '../auth/AuthContext'
import page from '../pages/Page.module.css'

export function canCreateTerm(user: ReturnType<typeof useAuth>['user']) {
  return Boolean(user && user.role !== 'grade_scheduler' && (
    user.permissions.includes('*') || user.permissions.includes('data.manage')
  ))
}

export function TermCreateForm({ onCreated }: { onCreated?: () => void }) {
  const queryClient = useQueryClient()
  const { setActiveTermId } = useTerm()
  const [year, setYear] = useState('')
  const [semester, setSemester] = useState('第一学期')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [days, setDays] = useState([0, 1, 2, 3, 4])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const pending = useRef(false)
  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    if (pending.current) return
    setError('')
    if (!year.trim() || !semester.trim() || !days.length || end < start) {
      setError('请填写学年、学期和有效日期，并至少选择一个教学日。')
      return
    }
    pending.current = true
    setBusy(true)
    try {
      const term = await api.createTerm({
        academic_year: year.trim(), semester: semester.trim(),
        starts_on: start, ends_on: end, teaching_days: days, active: true,
      })
      setActiveTermId(term.id)
      await queryClient.invalidateQueries({ queryKey: ['terms'] })
      onCreated?.()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '创建学期失败，请重试。')
    } finally {
      pending.current = false
      setBusy(false)
    }
  }
  return <form className={page.form} onSubmit={event => void submit(event)} aria-busy={busy}>
    <label>学年<input required maxLength={32} placeholder="例如 2026—2027" value={year} onChange={event => setYear(event.target.value)} /></label>
    <label>学期<input required maxLength={24} value={semester} onChange={event => setSemester(event.target.value)} /></label>
    <div className={page.formGrid}>
      <label>开始日期<input required type="date" value={start} onChange={event => setStart(event.target.value)} /></label>
      <label>结束日期<input required type="date" min={start || undefined} value={end} onChange={event => setEnd(event.target.value)} /></label>
    </div>
    <fieldset className={page.teachingDays} disabled={busy}>
      <legend>教学日</legend>
      {['周一', '周二', '周三', '周四', '周五', '周六', '周日'].map((label, day) =>
        <label key={day}><input type="checkbox" checked={days.includes(day)} onChange={event => setDays(current => event.target.checked ? [...current, day].sort() : current.filter(value => value !== day))} />{label}</label>,
      )}
    </fieldset>
    <p className={page.notice}>新学期将设为当前学期。创建后，请在排课数据中配置作息、课程和师生资料。</p>
    {error && <div role="alert" className="error-banner">{error}</div>}
    <button className="button button-primary" disabled={busy}>{busy ? '创建中…' : '创建学期'}</button>
  </form>
}

export function TermCreateDialog({ onClose }: { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])
  return <dialog ref={dialog} className={`${page.modal} ${page.termDialog}`} aria-labelledby="new-term-title" onCancel={onClose}>
    <header className={page.modalHeader}><h2 id="new-term-title">新建学期</h2><button aria-label="关闭" onClick={onClose}>×</button></header>
    <TermCreateForm onCreated={onClose} />
  </dialog>
}

export default function TermSetup() {
  const { user } = useAuth()
  return <section className={`page ${page.panel}`}>
    <h1>尚未创建学期</h1>
    {canCreateTerm(user) ? <><p>先创建学校的第一个学期，即可开始配置排课资料。</p><TermCreateForm /></> : <p>请联系学校管理员创建学期后再使用排课功能。</p>}
  </section>
}
