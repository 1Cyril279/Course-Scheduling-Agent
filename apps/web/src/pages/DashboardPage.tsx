import { useQuery } from '@tanstack/react-query'
import { AlertCircle, ArrowRight, CheckCircle2, Clock3 } from 'lucide-react'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useTerm } from '../term/TermContext'
import styles from './DashboardPage.module.css'
import page from './Page.module.css'

export default function DashboardPage() {
  const { activeTerm } = useTerm()
  const { user } = useAuth()
  const can = (permission: string) => Boolean(
    user?.permissions.includes('*') || user?.permissions.includes(permission),
  )
  const query = useQuery({
    queryKey: ['dashboard', activeTerm?.id],
    queryFn: () => api.dashboard(activeTerm?.id),
    enabled: Boolean(activeTerm),
  })
  if (query.isLoading) return <div className="page skeleton" />
  if (query.error) return <div className="page error-banner">{query.error.message}</div>
  const data = query.data
  if (!data) return null
  if (user?.role === 'teacher') {
    return <div className="page">
      <section className={styles.hero}>
        <div>
          <span className="eyebrow">{data.school} · 当前学期</span>
          <h1>我的课表</h1>
          <p>{data.current_version ? `当前可查看：${String(data.current_version.name)}` : '当前还没有可查看的课表版本。'}</p>
        </div>
        {can('schedule.view.own') && <Link className="button button-primary" to="/workbench">打开我的课表 <ArrowRight size={15} /></Link>}
      </section>
    </div>
  }

  return (
    <div className="page">
      <section className={styles.hero}>
        <div>
          <span className="eyebrow">{data.school} · 当前学期</span>
          <h1>排课准备度 <em>{data.readiness.score}%</em></h1>
          <p>
            {data.readiness.can_schedule
              ? '数据和硬约束检查已通过，可以开始生成新的排课方案。'
              : `还有 ${data.readiness.issues.filter((item) => item.level === 'error').length} 个必须修复的问题，修复后才能开始排课。`}
          </p>
        </div>
        <div>
          {can('schedule.run') && <Link className="button button-primary" to="/schedule">
            开始排课 <ArrowRight size={15} />
          </Link>}
          {(can('schedule.view.all') || can('schedule.view.own')) && <Link className="button button-secondary" to="/workbench">打开课表工作台</Link>}
        </div>
      </section>

      <section className={styles.metrics}>
        {data.readiness.metrics.map((metric) => (
          <article className={page.metric} key={metric.key}>
            <div><span>{metric.label}</span><strong>{metric.value}%</strong></div>
            <div className={page.progress}><i style={{ width: `${metric.value}%` }} /></div>
            <small>{metric.detail}</small>
          </article>
        ))}
      </section>

      <section className={`${page.grid} ${page.twoColumns} ${styles.sections}`}>
        <article className={page.panel}>
          <div className={page.panelHeader}>
            <div><span className="eyebrow">待处理问题</span><h2>现在影响排课的事项</h2></div>
            {can('rules.manage') && <Link to="/rules">全部问题</Link>}
          </div>
          {data.readiness.issues.length ? (
            data.readiness.issues.slice(0, 5).map((item) => (
              <div className={page.issue} key={`${item.code}-${item.title}`}>
                {item.level === 'error' ? <AlertCircle size={17} /> : <Clock3 size={17} />}
                <span><strong>{item.title}</strong><small>{item.detail}</small></span>
                <b className={`status ${item.level === 'error' ? 'danger' : 'warning'}`}>
                  {item.level === 'error' ? '必须修复' : '待确认'}
                </b>
              </div>
            ))
          ) : (
            <div className="empty"><CheckCircle2 /><strong>排课准备检查已通过</strong><p>当前没有阻止自动排课的问题。</p></div>
          )}
        </article>
        <article className={page.panel}>
          <div className={page.panelHeader}>
            <div><span className="eyebrow">最近任务</span><h2>排课与调整记录</h2></div>
          </div>
          {data.recent_jobs.length ? data.recent_jobs.map((job) => (
            <div className={styles.job} key={String(job.id)}>
              <span><strong>{String(job.stage)}</strong><small>{new Date(String(job.created_at)).toLocaleString('zh-CN')}</small></span>
              <span><b>{String(job.status)}</b><em>{Number(job.score) || '—'}</em></span>
            </div>
          )) : <div className="empty"><strong>尚无排课任务</strong><p>完成数据检查后创建第一份排课方案。</p></div>}
        </article>
      </section>

    </div>
  )
}
