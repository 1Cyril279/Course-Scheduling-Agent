import ScheduleQuality from '../components/ScheduleQuality'
import { useWriteIntent } from '../api/intent'
import RetryJobButton from '../components/RetryJobButton'
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CalendarCheck2, Download, ExternalLink, FileSpreadsheet, LockKeyhole } from 'lucide-react'
import { Link } from 'react-router-dom'
import { api, type ExportJob, type ScheduleVersion } from '../api/client'
import QueryError from '../components/QueryError'
import { useAuth } from '../auth/AuthContext'
import { useTerm } from '../term/TermContext'
import page from './Page.module.css'

export default function VersionsPage() {
  const { activeTerm } = useTerm()
  const { user } = useAuth()
  const canPublish = Boolean(user?.permissions.includes('*') || user?.permissions.includes('schedule.publish'))
  const canExport = Boolean(user?.permissions.includes('*') || user?.permissions.includes('report.export'))
  const exportStorageKeyFor = (versionId: string) => `schedule-export:${user?.school_id ?? ''}:${user?.id ?? ''}:${activeTerm?.id ?? ''}:${versionId}`
  const queryClient = useQueryClient()
  const versions = useQuery({ queryKey: ['versions', activeTerm?.id], queryFn: ({ signal }) => api.versions(activeTerm!.id, signal), enabled: Boolean(activeTerm) })
  const [selected, setSelected] = useState<ScheduleVersion | null>(null)
  useEffect(() => {
    if (!versions.data) return
    setSelected((current) => versions.data?.find((item) => item.id === current?.id) ?? versions.data?.[0] ?? null)
  }, [versions.data])
  const [from, setFrom] = useState(activeTerm?.starts_on ?? '')
  const [to, setTo] = useState(activeTerm?.ends_on ?? '')
  const [exportJob, setExportJob] = useState<ExportJob | null>(null)
  const visibleExportJob = exportJob?.version_id === selected?.id ? exportJob : null
  const validationReport = selected?.validation_report as Record<string, unknown> | undefined
  const strategyReview = selected?.strategy_review
    ?? validationReport?.strategy_review as ScheduleVersion['strategy_review'] | undefined
  const softViolations = Number(validationReport?.soft_violations ?? 0)
  const strategyAccepted = strategyReview?.status === 'accepted' || strategyReview?.status === 'clear'
  const strategyBlocked = !strategyAccepted && (softViolations > 0 || strategyReview?.status === 'pending' || strategyReview?.status === 'manual')
  const [exportError, setExportError] = useState('')
  useEffect(() => {
    setSelected(null)
    setFrom(activeTerm?.starts_on ?? '')
    setTo(activeTerm?.ends_on ?? '')
  }, [activeTerm?.id, activeTerm?.starts_on, activeTerm?.ends_on])
  useEffect(() => {
    setExportJob(null)
    setExportError('')
    if (!canExport || !selected?.id) return
    const storageKey = exportStorageKeyFor(selected.id)
    const savedJobId = window.sessionStorage.getItem(storageKey)
    if (!savedJobId) return
    let current = true
    void api.exportJob(savedJobId).then((found) => {
      if (!current) return
      if (found.version_id !== selected.id) {
        window.sessionStorage.removeItem(storageKey)
        setExportError('上次导出任务与当前版本不符，请重新生成。')
        return
      }
      setExportJob(found)
    }).catch((reason: Error) => {
      window.sessionStorage.removeItem(storageKey)
      if (current) setExportError(`无法恢复上次导出任务：${reason.message}`)
    })
    return () => { current = false }
  }, [selected?.id, activeTerm?.id, user?.school_id, user?.id, canExport])
  const details = useQuery({
    queryKey: ['version', selected?.id],
    queryFn: ({ signal }) => api.version(selected!.id, signal),
    enabled: Boolean(selected?.id),
  })
  const submitPublish = useWriteIntent()
  const submitExport = useWriteIntent()
  const publish = useMutation({
    mutationFn: () => {
      const versionId = selected!.id
      const payload = { name: selected!.name, effective_from: from, effective_to: to, expected_revision: selected!.revision, notes: '' }
      return submitPublish({ versionId, payload }, (key) => api.publish(versionId, payload, key))
    },
    onSuccess: async (value) => {
      setSelected(value)
      await queryClient.invalidateQueries({ queryKey: ['version', value.id] })
      await queryClient.invalidateQueries({ queryKey: ['versions', activeTerm?.id] })
    },
  })
  const createExport = useMutation({
    mutationFn: (format: 'xlsx' | 'pdf') => {
      const payload = { version_id: selected!.id, format, scope: { type: 'all' } }
      return submitExport(payload, (key) => api.createExport(payload, key))
    },
    onSuccess: (job) => {
      window.sessionStorage.setItem(exportStorageKeyFor(job.version_id), job.id)
      setExportError('')
      setExportJob(job)
    },
    onError: (reason: Error) => { setExportJob(null); setExportError(`导出创建失败：${reason.message}`) },
  })
  // Downloading through fetch surfaces a failure instead of silently doing
  // nothing the way a bare <a href> would.
  const downloadExport = async (id: string, filename: string) => {
    setExportError('')
    try {
      const blob = await api.downloadExport(id)
      // Guard against an error page arriving with a 200 and being saved as a file.
      if (blob.size === 0) throw new Error('下载内容为空')
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = filename
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      URL.revokeObjectURL(url)
    } catch (reason) {
      setExportError(`下载失败：${reason instanceof Error ? reason.message : '未知原因'}`)
    }
  }
  useEffect(() => {
    if (!visibleExportJob || ['completed', 'failed', 'cancelled'].includes(visibleExportJob.status)) return
    let current = true
    const timer = window.setInterval(() => {
      void api.exportJob(visibleExportJob.id).then((found) => {
        if (current && found.version_id === selected?.id) {
          setExportJob((active) => active?.id === found.id ? found : active)
        }
      }).catch((reason: Error) => {
        if (current) setExportError(reason.message)
        window.clearInterval(timer)
      })
    }, 900)
    return () => { current = false; window.clearInterval(timer) }
  }, [visibleExportJob?.id, visibleExportJob?.status, selected?.id])

  if (versions.isLoading) return <div className="page skeleton" />
  if (versions.error) {
    return <div className="page"><QueryError error={versions.error} title="课表版本加载失败" onRetry={() => void versions.refetch()} /></div>
  }

  return <div className="page">
    <header className="page-header"><div><span className="eyebrow">版本与发布</span><h1>课表版本中心</h1><p>已发布版本不可修改，调整需从历史版本派生。</p></div></header>
    <div className={`${page.grid} ${page.twoColumns}`}>
      <section className={page.panel}>
        <div className={page.panelHeader}><div><span className="eyebrow">版本列表</span><h2>{versions.data?.length ?? 0} 个课表版本</h2></div><CalendarCheck2 color="var(--accent)" /></div>
        {versions.data?.map((version) => <button className={page.issue} data-version-id={version.id} key={version.id} onClick={() => setSelected(version)}><span style={{ color: 'var(--accent)' }}><LockKeyhole size={16} /></span><span><strong>{version.name}</strong><small>修订 r{version.revision}</small></span><b className={`status ${version.state === 'published' ? 'success' : version.state === 'incomplete_draft' ? 'danger' : 'purple'}`}>{version.state}</b></button>)}
        {!versions.data?.length && <div className="empty"><strong>{user?.role === 'teacher' && !user.teacher_id ? '教师档案尚未绑定' : '尚无课表版本'}</strong><p>{user?.role === 'teacher' && !user.teacher_id ? '请联系系统管理员完成教师档案绑定。' : '完成自动排课后，结果会出现在这里。'}</p></div>}
      </section>
      <section className={page.panel}>
        {!selected ? <div className="empty"><strong>选择一个版本</strong></div> : <>
          <div className={page.panelHeader}><div><span className="eyebrow">当前选择</span><h2>{selected.name}</h2><p>{selected.state}</p></div><Link to={`/workbench/${selected.id}`}><ExternalLink size={17} /></Link></div>
          <ScheduleQuality quality={details.data?.quality} revision={selected.revision} />
          {selected.incomplete_reasons.map((reason, index) => <div className={`${page.notice} ${page.noticeError}`} key={index}><span><strong>{String(reason.title)}</strong><br />{String(reason.direct_reason)}</span></div>)}
          {canPublish && selected.state !== 'published' && selected.state !== 'incomplete_draft' && <div className={page.form}><div className={page.formGrid}><label><span>生效日期</span><input type="date" value={from} onChange={(event) => setFrom(event.target.value)} /></label><label><span>结束日期</span><input type="date" value={to} onChange={(event) => setTo(event.target.value)} /></label></div><div className={page.notice}><LockKeyhole /><span><strong>发布前最终检查</strong><br />系统会重新检查硬冲突、周课时、走班组和生效日期重叠。</span></div>{strategyBlocked && <div className={`${page.notice} ${page.noticeWarning}`} role="status"><LockKeyhole size={15} /><span><strong>{softViolations || strategyReview?.groups?.length || 1} 项软约束取舍尚未接受</strong><br />请先到工作台接受当前策略，或转人工处理后调整偏好再重排。</span><Link className="button" to={`/workbench/${selected.id}`}>前往工作台</Link></div>}{publish.error && <div className="error-banner">{publish.error.message}</div>}<button className="button button-primary" onClick={() => publish.mutate()} disabled={publish.isPending || strategyBlocked}>检查并发布</button></div>}
          {canExport && <><div className={page.panelHeader} style={{ marginTop: 22 }}><div><span className="eyebrow">统计与导出</span><h2>生成正式文件</h2></div><Download size={17} /></div>
            <div className={page.actions}><button className="button button-secondary" disabled={createExport.isPending} onClick={() => createExport.mutate('xlsx')}><FileSpreadsheet size={15} />Excel</button><button className="button button-secondary" disabled={createExport.isPending} onClick={() => createExport.mutate('pdf')}>PDF</button></div>
            {visibleExportJob?.recovering && <p role="status">正在恢复导出任务</p>}
            {visibleExportJob?.status === 'failed' && visibleExportJob.retryable && <RetryJobButton kind="exports" id={visibleExportJob.id} revision={visibleExportJob.revision ?? 1} onRetried={async () => setExportJob(await api.exportJob(visibleExportJob.id))} />}
            {visibleExportJob && <div className={page.notice}><span><strong>导出任务：{visibleExportJob.status}</strong><br />{visibleExportJob.status === 'completed'
              ? <button className="button button-secondary" onClick={() => void downloadExport(visibleExportJob.id, visibleExportJob.filename ?? 'schedule.xlsx')}>下载 {visibleExportJob.filename}</button>
              : visibleExportJob.status === 'failed'
                ? `生成失败：${String((visibleExportJob.error as { title?: string } | null)?.title ?? '后台任务失败，请重试或检查数据完整性')}`
                : '文件正在后台生成。'}</span></div>}
            {exportError && <div className="error-banner">{exportError}</div>}</>}
        </>}
      </section>
    </div>
  </div>
}
