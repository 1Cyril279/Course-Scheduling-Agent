import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, GitBranch, Users } from 'lucide-react'
import { api, type TeachingClass } from '../api/client'
import QueryError from '../components/QueryError'
import { useTerm } from '../term/TermContext'
import page from './Page.module.css'

export default function WalkingPage() {
  const { activeTerm } = useTerm()
  const groups = useQuery({
    queryKey: ['walking-groups', activeTerm?.id],
    queryFn: () => api.walkingGroups(activeTerm!.id),
    enabled: Boolean(activeTerm),
  })
  const classes = useQuery({
    queryKey: ['teaching-classes', activeTerm?.id],
    queryFn: () => api.list<TeachingClass>('teaching-classes', activeTerm!.id),
    enabled: Boolean(activeTerm),
  })

  return <div className="page">
    <header className="page-header">
      <div><span className="eyebrow">选科与走班</span><h1>同步走班组</h1><p>组内教学班必须同时开始、同时结束并作为整体调整。</p></div>
    </header>
    {(groups.isLoading || classes.isLoading) ? <div className="skeleton" /> : groups.error || classes.error ? <QueryError error={groups.error ?? classes.error} title="走班数据加载失败" onRetry={() => {
      void groups.refetch()
      void classes.refetch()
    }} /> : (
      <div className={page.grid}>
        {(groups.data ?? []).map((group) => {
          const members = (classes.data ?? []).filter((item) => item.walking_group_id === group.id)
          const hasProblem = members.length < 2 || members.some((item) => !item.teacher_id || !item.room_id)
          return <section className={page.panel} key={group.id}>
            <div className={page.panelHeader}>
              <div><span className="eyebrow">{group.code}</span><h2>{group.name}</h2><p>{group.grade} · 每周同步 {group.weekly_occurrences} 次 · 每次 {group.duration} 节</p></div>
              <span className={`status ${hasProblem ? 'danger' : 'success'}`}>{hasProblem ? '必须修复' : '配置完整'}</span>
            </div>
            <div className={`${page.grid} ${page.twoColumns}`}>
              <div className={page.notice}><GitBranch /><span><strong>涉及行政班</strong><br />{group.admin_class_ids.length} 个行政班，{members.length} 个同步教学班。</span></div>
              <div className={page.notice}><Users /><span><strong>资源检查</strong><br />{members.filter((item) => item.teacher_id).length} 位教师，{members.filter((item) => item.room_id).length} 间已分配教室。</span></div>
            </div>
            <div className={page.tableScroll} role="region" aria-label={`${group.name}教学班`} tabIndex={0}><table className={page.table}>
              <thead><tr><th>教学班</th><th>年级</th><th>周课时</th><th>教师</th><th>教室</th><th>状态</th></tr></thead>
              <tbody>{members.map((item) => <tr key={item.id}><td><strong>{item.name}</strong></td><td>{item.grade}</td><td>{item.weekly_lessons}</td><td>{item.teacher_id ?? '未分配'}</td><td>{item.room_id ?? '未分配'}</td><td>{item.teacher_id && item.room_id ? <CheckCircle2 size={15} color="var(--success)" /> : <AlertTriangle size={15} color="var(--danger)" />}</td></tr>)}</tbody>
            </table></div>
          </section>
        })}
        {!groups.data?.length && <section className={page.panel}><div className="empty"><GitBranch /><strong>尚未建立同步走班组</strong><p>请先在基础数据中创建教学班。</p></div></section>}
      </div>
    )}
  </div>
}
