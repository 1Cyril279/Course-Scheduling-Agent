import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Search } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { api, type AdminClass, type Room, type Teacher, type TeachingClass } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useTerm } from '../term/TermContext'
import { canAccess, visibleNavigation } from './navigation'
import styles from './Shell.module.css'

type Result = { id: string; label: string; group: string; to: string }

/**
 * Permission-aware global search. It only offers destinations the account can
 * actually open, and it locates objects by navigating the workbench to them.
 */
export default function GlobalSearch() {
  const navigate = useNavigate()
  const { user } = useAuth()
  const { activeTerm } = useTerm()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  const can = (permission: string) => canAccess([permission], user?.permissions)
  // Object catalog endpoints intentionally reject teacher accounts. Teachers
  // can still open their own workbench from the navigation results below.
  const canSearchObjects = can('schedule.view.all') && can('data.view')
  const canSearchOwn = can('schedule.view.own')
  const canReadData = can('data.view')

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setOpen((value) => !value)
      }
      if (event.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  useEffect(() => {
    if (open) window.setTimeout(() => inputRef.current?.focus(), 0)
    else setQuery('')
  }, [open])

  const teachers = useQuery({ queryKey: ['teachers'], queryFn: () => api.list<Teacher>('teachers'), enabled: open && canSearchObjects })
  const adminClasses = useQuery({ queryKey: ['admin-classes', activeTerm?.id], queryFn: () => api.list<AdminClass>('admin-classes', activeTerm?.id), enabled: open && canSearchObjects && Boolean(activeTerm) })
  const teachingClasses = useQuery({ queryKey: ['teaching-classes', activeTerm?.id], queryFn: () => api.list<TeachingClass>('teaching-classes', activeTerm?.id), enabled: open && canSearchObjects && Boolean(activeTerm) })
  const rooms = useQuery({ queryKey: ['rooms'], queryFn: () => api.list<Room>('rooms'), enabled: open && canSearchObjects })
  const walkingGroups = useQuery({ queryKey: ['walking-groups', activeTerm?.id], queryFn: () => api.walkingGroups(activeTerm!.id), enabled: open && canSearchObjects && Boolean(activeTerm) })
  const versions = useQuery({ queryKey: ['versions', activeTerm?.id], queryFn: () => api.versions(activeTerm!.id), enabled: open && canSearchObjects && Boolean(activeTerm) })

  const results = useMemo<Result[]>(() => {
    const needle = query.trim().toLowerCase()
    const workbench = (view: string, id: string) => `/workbench?view=${view}&object=${encodeURIComponent(id)}`
    const all: Result[] = visibleNavigation(user?.permissions).map((item) => ({
      id: `nav:${item.to}`,
      label: item.label,
      group: '功能',
      to: item.to,
    }))
    if (canSearchObjects) {
      for (const item of teachers.data ?? []) all.push({ id: item.id, label: item.name, group: '教师', to: workbench('teacher', item.id) })
      for (const item of adminClasses.data ?? []) all.push({ id: item.id, label: item.name, group: '行政班', to: workbench('admin_class', item.id) })
      for (const item of teachingClasses.data ?? []) all.push({ id: item.id, label: item.name, group: '教学班', to: workbench('teaching_class', item.id) })
      for (const item of rooms.data ?? []) all.push({ id: item.id, label: item.name, group: '教室', to: workbench('room', item.id) })
      for (const item of walkingGroups.data ?? []) all.push({ id: item.id, label: item.name || item.code, group: '走班组', to: workbench('walking_group', item.id) })
      for (const item of versions.data ?? []) all.push({ id: item.id, label: item.name, group: '课表版本', to: `/workbench/${item.id}` })
    }
    if (!canSearchObjects && canSearchOwn && user?.teacher_id) {
      all.push({ id: user.teacher_id, label: user.display_name, group: '我的课表', to: workbench('teacher', user.teacher_id) })
    }
    if (can('data.view')) all.push({ id: 'data', label: can('student.pii.view') ? '排课数据（学生、教师、教室）' : '排课数据（教师、班级、教室）', group: '功能', to: '/data' })
    if (!needle) return all.filter((item) => item.group === '功能').slice(0, 6)
    return all.filter((item) => item.label.toLowerCase().includes(needle)).slice(0, 30)
  }, [query, teachers.data, adminClasses.data, teachingClasses.data, rooms.data, walkingGroups.data, versions.data, canSearchObjects, canSearchOwn, canReadData, user?.teacher_id, user?.display_name, user?.permissions])

  const go = (result: Result) => {
    setOpen(false)
    navigate(result.to)
  }

  return <>
    <button type="button" className={styles.search} aria-label="全局搜索" aria-expanded={open} onClick={() => setOpen(true)}>
      <Search size={15} />
      <span className={styles.searchPlaceholder}>搜索教师、班级、教室或功能</span>
      <kbd>⌘ K</kbd>
    </button>
    {open && createPortal(<div className={styles.searchBackdrop} onClick={() => setOpen(false)}>
      <div className={styles.searchPanel} role="dialog" aria-label="全局搜索结果" onClick={(event) => event.stopPropagation()}>
        <input
          ref={inputRef}
          aria-label="全局搜索输入"
          placeholder="输入教师、班级、教室、走班组或功能名称"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && results[0]) go(results[0])
          }}
        />
        <div className={styles.searchResults}>
          {results.length === 0 && <div className={styles.searchEmpty}>没有匹配的结果</div>}
          {results.map((result) => <button key={`${result.group}:${result.id}`} onClick={() => go(result)}>
            <span className={styles.searchGroup}>{result.group}</span>
            <strong>{result.label}</strong>
          </button>)}
        </div>
        <small className={styles.searchHint}>回车打开第一条结果 · Esc 关闭</small>
      </div>
    </div>, document.body)}
  </>
}
