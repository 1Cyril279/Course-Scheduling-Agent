import ScheduleFailure from '../components/ScheduleFailure'
import ScheduleQuality from '../components/ScheduleQuality'
import { useWriteIntent } from '../api/intent'
import { useScheduleProgress } from './useScheduleProgress'
import RetryJobButton from '../components/RetryJobButton'
import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Check, LoaderCircle, Play, RotateCcw, ShieldCheck, Square } from 'lucide-react'
import { Link } from 'react-router-dom'
import { api, type AdminClass, type ScheduleJob } from '../api/client'
import QueryError from '../components/QueryError'
import { useAuth } from '../auth/AuthContext'
import { useTerm } from '../term/TermContext'
import page from './Page.module.css'
import styles from './SchedulePage.module.css'

export default function SchedulePage() {
  const { activeTerm } = useTerm()
  const { user } = useAuth()
  const queryClient = useQueryClient()
  const readiness = useQuery({
    queryKey: ['readiness', activeTerm?.id],
    queryFn: () => api.readiness(activeTerm!.id),
    enabled: Boolean(activeTerm),
  })
  const classes = useQuery({
    queryKey: ['admin-classes', activeTerm?.id],
    queryFn: () => api.list<AdminClass>('admin-classes', activeTerm!.id),
    enabled: Boolean(activeTerm),
  })
  const [job, setJob] = useState<ScheduleJob | null>(null)
  const [event, setEvent] = useState<Record<string, unknown> | null>(null)
  const [error, setError] = useState('')
  const dismissedJobs = useRef<Set<string>>(new Set())
  const grades = user?.grade_scope.length
    ? user.grade_scope
    : Array.from(new Set((classes.data ?? []).map((item) => item.grade)))
  const [grade, setGrade] = useState(grades[0] ?? '')
  const gradeOptionsKey = grades.join('|')

  useEffect(() => {
    dismissedJobs.current.clear()
    setJob(null)
    setEvent(null)
    setError('')
  }, [activeTerm?.id, user?.id])
  useEffect(() => {
    if (!grades.includes(grade)) setGrade(grades[0] ?? '')
  }, [gradeOptionsKey, grade])

  const submitSchedule = useWriteIntent()
  const start = useMutation({
    mutationFn: async () => {
      const payload = {
        term_id: activeTerm!.id,
        name: `${activeTerm!.academic_year}${activeTerm!.semester}自动排课`,
        scope: { type: 'grade', grades: [grade] },
        profile: 'balanced',
        preserve_locked: true,
      }
      return submitSchedule(payload, async (key) => {
        const plan = await api.createPlan(payload, key)
        return api.startJob(plan.id, key)
      })
    },
    onSuccess: (created) => { setJob(created); void queryClient.invalidateQueries({ queryKey: ['active-jobs', activeTerm?.id] }) },
    onError: (reason: Error) => setError(reason.message),
  })

  const cancel = useMutation({
    mutationFn: () => api.cancelJob(job!.id),
    onSuccess: (result) => { setJob(result); void queryClient.invalidateQueries({ queryKey: ['active-jobs', activeTerm?.id] }) },
    onError: (reason: Error) => setError(reason.message),
  })

  // Recover an in-flight run after a reload instead of silently losing it.
  const activeJobs = useQuery({
    queryKey: ['active-jobs', activeTerm?.id],
    queryFn: () => api.activeJobs(activeTerm!.id),
    enabled: Boolean(activeTerm) && user?.role !== 'teacher',
  })
  useEffect(() => {
    if (job) return
    const running = (activeJobs.data ?? []).find(
      (item) => !dismissedJobs.current.has(item.id) && !['completed', 'failed', 'cancelled'].includes(item.status),
    )
    if (running) setJob(running)
  }, [activeJobs.data, job])

  useScheduleProgress(
    job?.id, Boolean(job && !['completed', 'failed', 'cancelled'].includes(job.status)),
    activeTerm?.id, setJob, setEvent, setError,
  )
  const resultVersion = useQuery({
    queryKey: ['version', job?.result_version_id],
    queryFn: ({ signal }) => api.version(job!.result_version_id!, signal),
    enabled: job?.status === 'completed' && Boolean(job.result_version_id),
  })

  useEffect(() => {
    if (job?.status === 'completed') {
      void queryClient.invalidateQueries({ queryKey: ['versions', activeTerm?.id] })
    }
  }, [job?.status, activeTerm?.id, queryClient])

  if (readiness.isLoading) return <div className="page skeleton" />
  if (readiness.error) {
    return <div className="page"><QueryError error={readiness.error} title="排课前检查失败" onRetry={() => void readiness.refetch()} /></div>
  }
  if (classes.error) {
    return <div className="page"><QueryError error={classes.error} title="年级数据加载失败" onRetry={() => void classes.refetch()} /></div>
  }
  const result = readiness.data
  return <div className="page">
    <header className="page-header"><div><span className="eyebrow">自动排课</span><h1>创建排课任务</h1></div></header>
    {!job ? <div className={`${page.grid} ${page.twoColumns}`}>
      <section className={page.panel}>
        <div className={page.panelHeader}><div><span className="eyebrow">排课前检查</span><h2>{result?.can_schedule ? '可以开始排课' : '仍有必须修复的问题'}</h2></div>{result?.can_schedule ? <ShieldCheck color="var(--success)" /> : <AlertTriangle color="var(--danger)" />}</div>
        {result?.metrics.map((metric) => <div className={styles.check} key={metric.key}><span className={metric.status === 'ok' ? styles.ok : styles.bad}>{metric.status === 'ok' ? <Check size={14} /> : <AlertTriangle size={14} />}</span><div><strong>{metric.label}</strong><small>{metric.detail}</small></div><b>{metric.value}%</b></div>)}
        {result?.issues.slice(0, 4).map((item) => <div className={`${page.notice} ${page.noticeError}`} key={`${item.code}-${item.title}`}><span><strong>{item.title}</strong><br />{item.detail}</span></div>)}
      </section>
      <section className={page.panel}>
        <div className={page.panelHeader}><div><span className="eyebrow">任务配置</span><h2>{grade || '所选年级'}自动排课</h2><p>其他年级共享资源将作为锁定占用。</p></div></div>
        <div className={page.form}>
          <div className={page.formGrid}><label><span>排课范围</span><select value={grade} onChange={(event) => setGrade(event.target.value)}>{grades.map((item) => <option key={item}>{item}</option>)}</select></label><label><span>软约束方案</span><select defaultValue="balanced"><option value="balanced">均衡方案</option></select></label></div>
          <div className={page.notice}><Check /><span><strong>保留已锁定课程</strong><br />局部修改和已发布基础版本不会被无关重排破坏。</span></div>
          {error && <div className="error-banner">{error}</div>}
          {activeJobs.error && <QueryError error={activeJobs.error} title="运行中的排课任务加载失败" onRetry={() => void activeJobs.refetch()} />}
          <button className="button button-primary" disabled={!result?.can_schedule || start.isPending || activeJobs.isLoading || Boolean(activeJobs.error) || Boolean(activeJobs.data?.some((item) => !['completed', 'failed', 'cancelled'].includes(item.status)))} onClick={() => start.mutate()}>{start.isPending ? <LoaderCircle className={styles.spin} size={16} /> : <Play size={16} />}开始排课</button>
        </div>
      </section>
    </div> : <section className={`${page.panel} ${styles.progressPanel}`}>
      <div className={styles.progressHero}><span className={`${styles.orb} ${job.status === 'completed' ? styles.complete : ''}`}>{job.status === 'completed' ? <Check /> : <LoaderCircle className={styles.spin} />}</span><div><span className="eyebrow">{job.status === 'completed' ? '排课结果' : ['failed', 'cancelled'].includes(job.status) ? '任务已结束' : '后台任务运行中'}</span><h2>{String(['completed', 'failed', 'cancelled'].includes(job.status) ? job.stage : event?.stage ?? job.stage)}</h2><p>{job.status === 'completed' ? job.feasible ? '已找到无硬冲突完整方案，可以进入工作台微调。' : '已保存不可发布草稿，请根据失败原因调整数据。' : job.status === 'failed' ? `任务执行失败：${String((job.error as { detail?: string; title?: string } | null)?.detail ?? (job.error as { title?: string } | null)?.title ?? '请检查排课数据后重试。')}` : job.status === 'cancelled' ? '任务已取消，可以调整范围或数据后重新运行。' : '任务在独立工作进程中运行，关闭页面不会中断。'}</p></div><strong>{Number(['completed', 'failed', 'cancelled'].includes(job.status) ? job.progress : event?.progress ?? job.progress)}%</strong></div>
      {error && <div className="error-banner">{error}</div>}
      <div className={styles.largeProgress}><i style={{ width: `${Number(['completed', 'failed', 'cancelled'].includes(job.status) ? job.progress : event?.progress ?? job.progress)}%` }} /></div>
      <div className={styles.progressMetrics}><div><span>完整可行方案</span><strong>{job.feasible ? '已找到' : '搜索中'}</strong></div><div><span>任务状态</span><strong>{{ queued: '等待中', running: '运行中', completed: '已完成', failed: '失败', cancelled: '已取消' }[job.status] ?? '处理中'}</strong></div></div>
      {job.status === 'failed' && <ScheduleFailure error={job.error} />}
      {resultVersion.data && <ScheduleQuality quality={resultVersion.data.quality} revision={resultVersion.data.revision} />}
      {job.recovering && <p role="status">正在恢复任务，已尝试 {job.attempts ?? 0} 次</p>}
      {job.status === 'failed' && job.retryable && <RetryJobButton kind="schedule-jobs" id={job.id} revision={job.revision ?? 1} onRetried={async () => { setJob(await api.job(job.id)); setEvent(null) }} />}
      {job.status === 'completed' && job.result_version_id && <Link className="button button-primary" to={`/workbench/${job.result_version_id}`}>打开课表工作台</Link>}
      {!['completed', 'failed', 'cancelled'].includes(job.status) && <button className="button" disabled={cancel.isPending} onClick={() => cancel.mutate()}><Square size={15} />{cancel.isPending ? '正在取消…' : '取消任务'}</button>}
      {['failed', 'cancelled'].includes(job.status) && <button className="button button-primary" onClick={() => { dismissedJobs.current.add(job.id); setJob(null); setEvent(null); setError(''); void queryClient.invalidateQueries({ queryKey: ['active-jobs', activeTerm?.id] }) }}><RotateCcw size={15} />重新配置并重试</button>}
    </section>}
  </div>
}
