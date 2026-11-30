import RetryJobButton from '../components/RetryJobButton'
import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  FileText,
  LoaderCircle,
  Send,
  Sparkles,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import {
  ApiProblem,
  api,
  type AIIntakeSession,
  type AIProvider,
  type Period,
  type PreservationMode,
  type ScheduleVersionDiff,
  type ScheduleVersion,
} from '../api/client'
import IntakeDraftEditor from '../components/IntakeDraftEditor'
import { useTerm } from '../term/TermContext'
import page from './Page.module.css'
import styles from './AIImportPanel.module.css'

const activeStatuses = new Set(['analyzing', 'structuring', 'validating', 'importing', 'scheduling'])

const statusLabels: Record<string, string> = {
  analyzing: '正在理解资料',
  awaiting_consent: '等待发送确认',
  awaiting_answer: '等待补充信息',
  ready_for_confirmation: '等待汇总确认',
  importing: '正在原子导入',
  scheduling: '正在生成草稿课表',
  completed: '等待后续指令',
  ready_for_action: '等待操作确认',
  failed: '处理失败',
}

const sectionLabels: Record<string, string> = {
  classes: '班级',
  teachers: '教师',
  courses: '课程需求',
  rooms: '教室',
  activities: '固定活动',
  rules: '排课规则',
}

const changeSectionLabels: Record<string, string> = {
  class_groups: '班级',
  teacher_assignments: '教师',
  rooms: '教室',
  course_patterns: '课程',
  activities: '固定活动',
  rule_intents: '排课规则',
  students: '学生',
}

const changeFieldLabels: Record<string, string> = {
  grade: '年级',
  class_names: '班级',
  class_type: '班型',
  teacher_name: '任课教师',
  employee_no: '工号',
  subject_name: '科目',
  name: '名称',
  room_name: '教室',
  room_type: '教室类型',
  capacity: '座位数',
  allows_walking: '可用于走班',
  weekly_capacity: '教师每周上限',
  declared_weekly_periods: '申报周课时',
  weekly_lessons: '每周课时',
  duration: '连续节数',
  importance_tier: '课程优先级',
  time_preferences: '时间偏好',
  max_daily_periods: '每日上限',
  max_consecutive_periods: '连续授课上限',
  allow_double_period: '允许连堂',
  unavailable_slots: '不可排时间',
  preferred_slots: '偏好时间',
}

const replanPreservationModes: Array<{ value: PreservationMode; label: string; detail: string }> = [
  { value: 'manual_and_locked', label: '保留人工修改与锁定课程', detail: '人工指定的时段、教师、教室和锁定课程都作为固定安排。' },
  { value: 'locked_only', label: '只保留锁定课程', detail: '允许重排未锁定的人工修改课程。' },
  { value: 'none', label: '不保留范围内安排', detail: '所选范围内重新求解；范围外课程保持固定。' },
]

type CompletedReplanComparison = {
  base: ScheduleVersion
  result: ScheduleVersion
  diff: ScheduleVersionDiff
  periods: Period[]
}

function replanEntryTitle(entry: ScheduleVersion['entries'][number] | undefined, occurrence: number): string {
  if (!entry) return `课程需求 · 第 ${occurrence + 1} 次`
  const subject = entry.subject_name || '课程'
  const target = entry.target_name || entry.target_id
  return `${subject} · ${target} · 第 ${occurrence + 1} 次`
}

function replanEntryLocation(entry: ScheduleVersion['entries'][number] | undefined, periods: Period[]): string {
  if (!entry) return '未安排'
  const dayLabels = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
  const day = dayLabels[entry.day] ?? `第 ${entry.day + 1} 天`
  const period = periods.find((item) => item.id === entry.period_id)
  const slot = `${day} · ${period?.name ?? entry.period_id}`
  const teacher = entry.teacher_name ? ` · ${entry.teacher_name}` : ''
  const room = entry.room_name ? ` · ${entry.room_name}` : ''
  return `${slot}${teacher}${room}`
}

function questionOptions(question: AIIntakeSession['current_question']): Array<{ value: string; label: string }> {
  return (question?.options ?? []).flatMap((option) => {
    if (typeof option === 'string') return [{ value: option, label: option }]
    const record = option as { value?: string; label?: string; title?: string; name?: string }
    const value = record.value ?? record.label ?? record.title ?? record.name
    const label = record.label ?? record.title ?? record.name ?? record.value
    return value && label ? [{ value, label }] : []
  })
}

function changeTitle(change: Record<string, unknown>): string {
  const section = changeSectionLabels[String(change.section ?? '')] ?? '排课资料'
  const field = changeFieldLabels[String(change.field ?? '')] ?? '内容'
  return `${section} · ${field}`
}

function errorText(value: unknown): string {
  if (!value) return ''
  if (typeof value === 'string') return value
  if (typeof value === 'object' && value) {
    const problem = value as { detail?: unknown; title?: unknown; code?: unknown }
    return String(problem.detail || problem.title || problem.code || '处理没有完成，请查看问题后重试。')
  }
  return '处理没有完成，请查看问题后重试。'
}

function rowTitle(section: string, row: Record<string, unknown>): string {
  if (section === 'classes') return String(row.name ?? '未命名班级')
  if (section === 'teachers') return `${String(row.name ?? '未命名教师')} · ${String(row.subject_code ?? '')}`
  if (section === 'courses') return `${String(row.class_name ?? '')}${String(row.subject_name ?? '')}`
  if (section === 'activities') return String(row.name ?? '固定活动')
  if (section === 'rules') return row.rule_type === 'consecutive' ? '连堂规则' : String(row.rule_type ?? '排课规则')
  return String(row.name ?? row.subject_name ?? '待确认项目')
}

function rowDetail(section: string, row: Record<string, unknown>): string {
  if (section === 'classes') {
    return [row.grade, ...(Array.isArray(row.selections) ? row.selections : [])]
      .filter(Boolean).join(' · ')
  }
  if (section === 'teachers') {
    const provisional = row.provisional_employee_no ? '临时内部编号，待完善' : row.employee_no
    return [provisional, row.operation === 'reuse' ? '复用已有教师' : '新增']
      .filter(Boolean).join(' · ')
  }
  if (section === 'courses') {
    return [
      row.teacher_name ?? '教师待补充',
      row.weekly_lessons == null ? '周课时待补充' : `每周 ${String(row.weekly_lessons)} 节`,
      row.operation === 'reuse' ? '复用' : '新增',
    ].join(' · ')
  }
  if (section === 'rules' && row.rule_type === 'consecutive') {
    const params = (row.parameters ?? {}) as Record<string, unknown>
    return `每周 ${String(params.block_occurrences_per_week ?? '?')} 次连堂 × ${String(params.block_length ?? '?')} 节 + ${String(params.single_occurrences_per_week ?? '?')} 次单节`
  }
  if (section === 'activities') {
    const slots = Array.isArray(row.slots) ? row.slots.join('、') : ''
    return `${row.display_mode === 'visible' ? '课表可见' : '仅占用'} · ${slots}`
  }
  if (section === 'rules') {
    const refs = Array.isArray(row.course_refs)
      ? row.course_refs.map((item) => {
        const ref = item as Record<string, unknown>
        return `${String(ref.class_name ?? '')}${String(ref.subject_name ?? '')}`
      }).join(' ↔ ')
      : ''
    return `${String(row.hardness ?? 'hard')} · ${refs}`
  }
  return row.operation === 'reuse' ? '复用已有对象' : '新增'
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '未填写'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (Array.isArray(value)) return value.length ? value.map(displayValue).join('、') : '无'
  if (typeof value === 'object') return Object.keys(value).length ? '已设置' : '无'
  return String(value)
}

export default function AIImportPanel() {
  const { activeTerm } = useTerm()
  const [providers, setProviders] = useState<AIProvider[]>([])
  const [providerId, setProviderId] = useState('')
  const [textInput, setTextInput] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const [session, setSession] = useState<AIIntakeSession | null>(null)
  const [reply, setReply] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [draftEditor, setDraftEditor] = useState<Record<string, unknown> | null>(null)
  const [pages, setPages] = useState<Record<string, number>>({})
  const [confirmSharedPriority, setConfirmSharedPriority] = useState(false)
  const [scheduleVersions, setScheduleVersions] = useState<ScheduleVersion[]>([])
  const [replanBaseVersionId, setReplanBaseVersionId] = useState('')
  const [replanPreservationMode, setReplanPreservationMode] = useState<PreservationMode | ''>('')
  const [replanComparisonBaseVersionId, setReplanComparisonBaseVersionId] = useState('')
  const [replanComparison, setReplanComparison] = useState<CompletedReplanComparison | null>(null)
  const [replanComparisonLoading, setReplanComparisonLoading] = useState(false)
  const [replanComparisonError, setReplanComparisonError] = useState('')
  useEffect(() => {
    const id = activeTerm ? window.localStorage.getItem(`intake:${activeTerm.id}`) : null
    if (id) void api.aiIntakeSession(id).then(setSession).catch(() => undefined)
    else setSession(null)
  }, [activeTerm?.id])
  useEffect(() => {
    if (session && activeTerm) window.localStorage.setItem(`intake:${activeTerm.id}`, session.id)
  }, [session?.id, activeTerm?.id])
  useEffect(() => {
    if (!session) { setReplanComparisonBaseVersionId(''); return }
    setReplanComparisonBaseVersionId(window.localStorage.getItem(`ai-replan-base:${session.id}`) ?? '')
  }, [session?.id])
  useEffect(() => setConfirmSharedPriority(false), [session?.revision])

  useEffect(() => {
    if (!activeTerm) { setScheduleVersions([]); return }
    let active = true
    void api.versions(activeTerm.id).then((rows) => { if (active) setScheduleVersions(rows) }).catch(() => {
      if (active) setScheduleVersions([])
    })
    return () => { active = false }
  }, [activeTerm?.id])

  useEffect(() => {
    void api.aiProviders().then((rows) => {
      const enabled = rows.filter((item) => item.enabled)
      setProviders(enabled)
      setProviderId(enabled.find((item) => item.is_default)?.id ?? enabled[0]?.id ?? '')
    }).catch((reason: unknown) => {
      setError(reason instanceof Error ? reason.message : 'AI 接入配置加载失败')
    })
  }, [])

  useEffect(() => {
    if (!session || !activeStatuses.has(session.status)) return
    const timer = window.setInterval(() => {
      void api.aiIntakeSession(session.id).then(setSession).catch(() => undefined)
    }, 1200)
    return () => window.clearInterval(timer)
  }, [session?.id, session?.status])

  useEffect(() => {
    const resultVersionId = session?.result_version_id
    if (session?.status !== 'completed' || !resultVersionId || !replanComparisonBaseVersionId || !activeTerm) {
      setReplanComparison(null)
      setReplanComparisonLoading(false)
      setReplanComparisonError('')
      return
    }
    let active = true
    setReplanComparisonLoading(true)
    setReplanComparisonError('')
    void Promise.all([
      // The endpoint compares version_id against other_version_id. Passing
      // parent first makes its before/after fields read old -> new.
      api.versionDiff(replanComparisonBaseVersionId, resultVersionId),
      api.version(replanComparisonBaseVersionId),
      api.version(resultVersionId),
      api.periods(activeTerm.id),
    ]).then(([diff, base, result, periods]) => {
      if (active) setReplanComparison({ diff, base, result, periods })
    }).catch((reason: unknown) => {
      if (active) setReplanComparisonError(reason instanceof Error ? reason.message : '重排版本对比加载失败')
    }).finally(() => {
      if (active) setReplanComparisonLoading(false)
    })
    return () => { active = false }
  }, [session?.status, session?.result_version_id, replanComparisonBaseVersionId, activeTerm?.id])

  const planSections = useMemo(() => {
    if (!session) return []
    return Object.entries(sectionLabels).map(([key, label]) => ({
      key,
      label,
      rows: Array.isArray(session.compiled_plan[key])
        ? session.compiled_plan[key] as Array<Record<string, unknown>>
        : [],
    })).filter((section) => section.rows.length > 0)
  }, [session])

  const run = async (action: () => Promise<AIIntakeSession>, fallback: string) => {
    setBusy(true)
    setError('')
    try {
      setSession(await action())
      return true
    } catch (reason) {
      if (session && reason instanceof ApiProblem && reason.status === 409) {
        try {
          setSession(await api.aiIntakeSession(session.id))
          setError(reason.code === 'ai.question_stale'
            ? '问题已过期，已刷新会话。请核对最新问题后再回答。'
            : '会话已更新，资料已刷新。请核对后重试。')
        } catch {
          setError(reason.message || fallback)
        }
      } else {
        setError(reason instanceof Error ? reason.message : fallback)
      }
      return false
    } finally {
      setBusy(false)
    }
  }

  const start = () => {
    if (!activeTerm || !providerId || (!textInput.trim() && files.length === 0)) return
    const form = new FormData()
    form.append('term_id', activeTerm.id)
    form.append('provider_profile_id', providerId)
    form.append('text_input', textInput)
    files.forEach((file) => form.append('files', file))
    void run(() => api.createAIIntakeSession(form), '排课会话创建失败')
  }

  const sendReply = () => {
    if (!session || !reply.trim()) return
    const content = reply.trim()
    const questionIds = questions.map((question) => question.id).filter((id): id is string => Boolean(id))
    void run(
      () => api.sendAIIntakeMessage(session.id, session.revision, content, questionIds),
      '补充信息提交失败',
    ).then((sent) => { if (sent) setReply('') })
  }

  const answerOption = (question: NonNullable<AIIntakeSession['current_question']>, value: string) => {
    if (!session) return
    void run(
      () => api.sendAIIntakeMessage(session.id, session.revision, value, question.id ? [question.id] : []),
      '选项提交失败',
    ).then((sent) => { if (sent) setReply('') })
  }

  const summary = session?.compiled_plan.summary as Record<string, number> | undefined
  const questions = session?.questions?.length
    ? session.questions
    : session?.current_question ? [session.current_question] : []
  const changes = Array.isArray(session?.compiled_plan.changes)
    ? session.compiled_plan.changes as Array<Record<string, unknown>>
    : []
  const pendingChanges = changes.filter((change) => change.state === 'proposed')
  const changesConfirmed = session?.status === 'completed'
  const scheduleScope = session?.semantic_draft.schedule_scope as Record<string, unknown> | null | undefined
  const scopeDescription = scheduleScope
    ? [
      ...(Array.isArray(scheduleScope.grades) ? scheduleScope.grades : []),
      ...(Array.isArray(scheduleScope.class_names) ? scheduleScope.class_names : []),
      scheduleScope.all_term
        ? '整个学期'
        : [scheduleScope.effective_from, scheduleScope.effective_to].filter(Boolean).join(' 至 '),
    ].filter(Boolean).join(' · ')
    : ''
  const priorityScheme = session?.compiled_plan.course_priority_scheme as Record<string, unknown> | null | undefined
  const hasPriorityScheme = Boolean(priorityScheme)
  const priorityTiers = Array.isArray(priorityScheme?.tiers)
    ? priorityScheme.tiers as Array<Record<string, unknown>>
    : []
  const sourceLocations = Array.isArray(session?.semantic_draft._source_locations)
    ? session.semantic_draft._source_locations as Array<{ source_ref?: string; raw_text?: string }>
    : []
  const evidence = Array.isArray(session?.semantic_draft.evidence)
    ? session.semantic_draft.evidence as Array<{ source_ref?: string; fact_ref?: string }>
    : []
  const confirmedCount = planSections.reduce((total, section) => total + section.rows.length, 0)
  const pendingAction = session?.compiled_plan.pending_action as Record<string, unknown> | null | undefined
  const isReplanAction = session?.status === 'ready_for_action' && pendingAction?.action === 'replan'
  const pendingVersionId = typeof pendingAction?.version_id === 'string' ? pendingAction.version_id : ''
  const pendingVersionRevision = typeof pendingAction?.version_revision === 'number' ? pendingAction.version_revision : undefined
  const selectedReplanBase = scheduleVersions.find((item) => item.id === replanBaseVersionId)
  const replanBaseRevision = selectedReplanBase?.revision
    ?? (replanBaseVersionId === pendingVersionId ? pendingVersionRevision : undefined)

  const confirmAction = () => {
    if (!session) return
    if (isReplanAction) {
      if (!replanBaseVersionId || replanBaseRevision == null || !replanPreservationMode) {
        setError('请选择基础课表版本和保留方式后再确认重排。')
        return
      }
      window.localStorage.setItem(`ai-replan-base:${session.id}`, replanBaseVersionId)
      setReplanComparisonBaseVersionId(replanBaseVersionId)
      void run(() => api.confirmAIIntakeSession(session.id, session.revision, false, {
        base_version_id: replanBaseVersionId,
        base_revision: replanBaseRevision,
        preservation_mode: replanPreservationMode,
      }), '重排操作失败')
      return
    }
    void run(() => api.confirmAIIntakeSession(session.id, session.revision), '操作失败')
  }

  useEffect(() => {
    if (!isReplanAction) {
      setReplanBaseVersionId('')
      setReplanPreservationMode('')
      return
    }
    setReplanBaseVersionId((current) => current || pendingVersionId || scheduleVersions[0]?.id || '')
  }, [isReplanAction, pendingVersionId, session?.id, scheduleVersions])

  return <div className={styles.shell}>
    <header className={`page-header ${styles.hero}`}>
      <div><span className="eyebrow">排课</span><h1>AI 对话排课</h1></div>
      {session && <div className={styles.sessionStatus}>
        {activeStatuses.has(session.status)
          ? <LoaderCircle className={styles.spin} size={18} />
          : session.status === 'completed'
            ? <CheckCircle2 size={18} />
            : <Bot size={18} />}
        <span><strong>{statusLabels[session.status] ?? session.stage}</strong><small>修订 r{session.revision}</small></span>
      </div>}
    </header>

    {error && <div className={`${page.notice} ${page.noticeError}`}><AlertTriangle size={16} />{error}</div>}
    {session?.recovering && <div role="status">正在恢复资料处理，已尝试 {session.attempts ?? 0} 次</div>}
    {session?.status === 'failed' && session.retryable && <RetryJobButton kind="ai/jobs" id={session.id} revision={session.revision} onRetried={async () => setSession(await api.aiIntakeSession(session.id))} />}
    {Boolean(session?.error) && <div className={`${page.notice} ${page.noticeError}`}><AlertTriangle size={16} /><span>{errorText(session?.error)}</span><Link className="button" to="/imports">使用结构化资料导入</Link></div>}

    <div className={styles.layout}>
      <section className={styles.conversation}>
        {!session ? <div className={`${page.panel} ${styles.startCard}`}>
          <div className={page.panelHeader}>
            <div><span className="eyebrow">新会话</span><h2>描述排课资料</h2></div>
            <Sparkles size={21} />
          </div>
          <div className={page.form}>
            <label><span>AI 接入配置</span><select value={providerId} onChange={(event) => setProviderId(event.target.value)}>
              {!providers.length && <option value="">暂无可用配置</option>}
              {providers.map((provider) => <option key={provider.id} value={provider.id}>{provider.name} · {provider.model || '未选择模型'}</option>)}
            </select></label>
            <label><span>排课资料</span><textarea value={textInput} onChange={(event) => setTextInput(event.target.value)} placeholder="描述班级、教师、课程、作息或排课要求" /></label>
            <label className={styles.filePicker}><FileText size={17} /><span>{files.length ? `已选择 ${files.length} 个文件` : '添加文件'}</span><input type="file" multiple onChange={(event) => setFiles(Array.from(event.target.files ?? []))} /></label>
            {!providers.length && <Link className="button" to="/ai-settings">前往 AI 接入配置</Link>}
            <button className="button button-primary" disabled={busy || !providerId || (!textInput.trim() && !files.length)} onClick={start}>
              {busy ? <LoaderCircle className={styles.spin} size={15} /> : <Sparkles size={15} />}开始对话
            </button>
          </div>
        </div> : <div className={`${page.panel} ${styles.chatCard}`}>
          <div className={page.panelHeader}><div><span className="eyebrow">持续对话</span><h2>排课资料与回答</h2></div></div>
          <div className={styles.messages}>
            {session.messages.map((message) => <article key={message.id} className={`${styles.message} ${message.role === 'user' ? styles.userMessage : styles.assistantMessage}`}>
              <span>{message.role === 'user' ? '你' : 'AI'}</span><p>{message.content}</p>
            </article>)}
            {activeStatuses.has(session.status) && <article className={`${styles.message} ${styles.assistantMessage}`}><span>AI</span><p><LoaderCircle className={styles.spin} size={14} /> {session.stage}</p></article>}
          </div>

          {session.status === 'awaiting_consent' && <div className={`${page.notice} ${page.noticeWarning}`}>
            <Bot size={17} /><span>使用 {String(session.provider_snapshot.name ?? '当前接入')} 解析排课资料</span>
            <button className="button button-primary" disabled={busy} onClick={() => void run(() => api.consentAIIntakeSession(session.id), '开始解析失败')}>开始解析</button>
          </div>}

          {questions.map((question) => <div key={question.id ?? question.code} className={styles.question}>
            <span>{question.reason ?? '待补充'}{question.source ? ` · ${question.source}` : ''}</span>
            <strong>{question.question}</strong>
            {question.needs_manual_edit && <p>{question.example}</p>}
            {!!questionOptions(question).length && <div className={styles.questionChoices}>
              {questionOptions(question).map((option) => <button key={`${question.id ?? question.code}:${option.value}`} disabled={busy} onClick={() => answerOption(question, option.value)}>{option.label}</button>)}
            </div>}
          </div>)}

          {['awaiting_answer', 'failed', 'ready_for_confirmation', 'completed', 'ready_for_action'].includes(session.status) && <div className={styles.composer}>
            <textarea value={reply} onChange={(event) => setReply(event.target.value)} placeholder={session.status === 'failed' ? '补充说明或输入“重试”' : '输入回答或继续补充排课资料'} />
            <button className="button button-primary" disabled={busy || !reply.trim()} onClick={sendReply}><Send size={15} />发送</button>
          </div>}

          {session.status === 'ready_for_action' && <div className={styles.confirm}>
            <div><strong>待确认操作</strong><p>{String(pendingAction?.summary ?? '请核对对话中的操作内容')}</p></div>
            {isReplanAction && <div className={styles.replanControls}>
              <label><span>基础课表版本</span><select aria-label="基础课表版本" value={replanBaseVersionId} disabled={busy} onChange={(event) => setReplanBaseVersionId(event.target.value)}>
                <option value="">请选择基础课表</option>
                {pendingVersionId && !scheduleVersions.some((item) => item.id === pendingVersionId) && <option value={pendingVersionId}>{pendingVersionId} · r{pendingVersionRevision ?? '未知'}</option>}
                {scheduleVersions.map((item) => <option value={item.id} key={item.id}>{item.name} · r{item.revision} · {item.state}</option>)}
              </select></label>
              <label><span>重排时如何保留安排</span><select aria-label="保留方式" value={replanPreservationMode} disabled={busy} onChange={(event) => setReplanPreservationMode(event.target.value as PreservationMode | '')}>
                <option value="">请选择保留方式</option>
                {replanPreservationModes.map((item) => <option value={item.value} key={item.value}>{item.label}</option>)}
              </select><small>{replanPreservationModes.find((item) => item.value === replanPreservationMode)?.detail ?? '请选择本次重排采用的保留策略。'}</small></label>
            </div>}
            <button className="button button-primary" disabled={busy || (Boolean(isReplanAction) && (!replanBaseVersionId || replanBaseRevision == null || !replanPreservationMode))} onClick={confirmAction}>{isReplanAction ? '确认并重排' : '确认应用此操作'}</button>
          </div>}
          {session.status === 'ready_for_confirmation' && <div className={styles.confirm}>
            <span><strong>排课前检查已通过</strong><small>确认后将导入资料并生成未发布的草稿课表。</small></span>
            <button className="button button-primary" disabled={busy || (hasPriorityScheme && !confirmSharedPriority)} onClick={() => void run(() => api.confirmAIIntakeSession(session.id, session.revision, confirmSharedPriority), '确认排课失败')}>确认并生成草稿</button>
          </div>}

          <button className="button" onClick={() => { if (activeTerm) window.localStorage.removeItem(`intake:${activeTerm.id}`); setSession(null) }}>新建会话</button>
          {session.status === 'completed' && session.result_version_id && <div className={styles.completed}>
            <CheckCircle2 size={20} /><span><strong>{pendingAction?.action === 'replan' ? '重排草稿已生成' : '草稿课表已生成'}</strong><small>状态：未发布</small></span>
            <Link className="button button-primary" to={`/workbench/${session.result_version_id}`}>打开课表工作台</Link>
          </div>}
          {session.status === 'completed' && session.result_version_id && replanComparisonBaseVersionId && <section className={styles.replanDiff}>
            <header><div><strong>重排版本对照</strong><small>比较基础课表与新草稿中的课程时段、教师和教室变化。</small></div>
              <span className={styles.replanVersionLinks}>
                <Link to={`/workbench/${replanComparison?.base.id ?? replanComparisonBaseVersionId}`}>{replanComparison?.base.name ?? scheduleVersions.find((item) => item.id === replanComparisonBaseVersionId)?.name ?? '基础课表'}</Link>
                <span>→</span>
                <Link to={`/workbench/${session.result_version_id}`}>{replanComparison?.result.name ?? '重排草稿'}</Link>
              </span>
            </header>
            {replanComparisonLoading && <p className={styles.replanDiffMessage}>正在读取版本差异…</p>}
            {replanComparisonError && <p className={styles.replanDiffError}>{replanComparisonError}</p>}
            {replanComparison && <>
              <strong className={styles.replanDiffCount}>变更 {replanComparison.diff.count} 项</strong>
              {replanComparison.diff.count === 0
                ? <p className={styles.replanDiffMessage}>新旧课表安排一致，没有课程位置或资源变化。</p>
                : <div className={styles.replanDiffList}>{replanComparison.diff.changes.map((change) => {
                  const key = `${change.requirement_id}:${change.occurrence}`
                  const baseEntry = replanComparison.base.entries.find((entry) => `${entry.requirement_id}:${entry.occurrence}` === key)
                  const resultEntry = replanComparison.result.entries.find((entry) => `${entry.requirement_id}:${entry.occurrence}` === key)
                  return <article key={key}>
                    <strong>{replanEntryTitle(resultEntry ?? baseEntry, change.occurrence)}</strong>
                    <span><small>原安排</small>{replanEntryLocation(baseEntry, replanComparison.periods)}</span>
                    <span><small>新安排</small>{replanEntryLocation(resultEntry, replanComparison.periods)}</span>
                  </article>
                })}</div>}
            </>}
          </section>}
        </div>}
      </section>

      <aside className={`${page.panel} ${styles.understanding}`}>
        <div className={page.panelHeader}><div><span className="eyebrow">摘要</span><h2>排课进度</h2></div></div>
        <div className={styles.summary}>
          <span><strong>{confirmedCount}</strong>{changesConfirmed ? '已确认资料' : '已识别资料'}</span>
          <span className={questions.length ? styles.warningMetric : ''}><strong>{questions.length}</strong>待补充</span>
          <span className={pendingChanges.length && !changesConfirmed ? styles.warningMetric : ''}><strong>{pendingChanges.length}</strong>{changesConfirmed ? '已确认变更' : '待确认变更'}</span>
        </div>
        {!session && <div className={styles.empty}><Bot size={24} /><strong>尚无会话</strong><Link to="/imports">使用结构化资料导入</Link></div>}
        {session && <section className={styles.summarySection} aria-label="资料核对">
          <h3>资料核对 · r{session.revision}</h3>
          {planSections.find((section) => section.key === 'courses')?.rows.slice(0, 4).map((row, index) =>
            <div className={styles.summaryItem} key={index}><strong>{rowTitle('courses', row)}</strong><small>{rowDetail('courses', row)}</small></div>,
          )}
          {sourceLocations.length > 0 && <details open={questions.length > 0}>
            <summary>原文与出处 · {sourceLocations.length}</summary>
            {sourceLocations.map((source, index) => <div className={styles.summaryItem} key={index}><strong>{source.source_ref}</strong><small>{source.raw_text}</small></div>)}
          </details>}
          {evidence.length > 0 && <details>
            <summary>提取依据 · {evidence.length}</summary>
            {evidence.map((item, index) => <div className={styles.summaryItem} key={index}><strong>{item.fact_ref}</strong><small>{item.source_ref}</small></div>)}
          </details>}
        </section>}
        {!!questions.length && <section className={styles.summarySection}>
          <h3>待补充</h3>
          {questions.map((question) => <div className={styles.summaryItem} key={question.id ?? question.code}><strong>{question.question}</strong>{question.source && <small>{question.source}</small>}{question.context && <small>{question.context}</small>}</div>)}
        </section>}
        {scopeDescription && <section className={styles.summarySection}>
          <h3>排课范围</h3>
          <div className={styles.summaryItem}>{scopeDescription}</div>
        </section>}
        {!!pendingChanges.length && <details className={styles.changesDetails} open={session?.status === 'ready_for_confirmation'}>
          <summary>查看 {pendingChanges.length} 项资料变更</summary>
          <section className={styles.summarySection}>
            {pendingChanges.map((change, index) => <div className={styles.summaryItem} key={`${String(change.field ?? 'change')}-${index}`}>
              <strong>{changeTitle(change)}</strong>
              <small>{displayValue(change.before)} → {displayValue(change.after)}</small>
              {(change.scope === 'school' || change.shared === true) && <small>学校共享设置 · 需单独确认</small>}
            </div>)}
          </section>
        </details>}
        {hasPriorityScheme && <section className={`${styles.summarySection} ${styles.priorityImpact}`}>
          <h3>全校课程重要性方案</h3>
          <p>影响：更新学校共享方案，后续排课将使用新的课程等级。</p>
          {priorityTiers.length > 0 && <div className={styles.priorityTiers}>
            {priorityTiers.map((tier, index) => <div className={styles.priorityTier} key={`${String(tier.code ?? tier.name ?? 'tier')}-${index}`}>
              <strong>{String(tier.name ?? tier.code ?? `等级 ${index + 1}`)}</strong>
              <small>{tier.rank == null ? '' : `排序 ${String(tier.rank)}`}{tier.weight == null ? '' : ` · 权重 ${String(tier.weight)}`}</small>
            </div>)}
          </div>}
          {session?.status === 'ready_for_confirmation' && <label className={styles.sharedConfirm}>
            <input type="checkbox" checked={confirmSharedPriority} onChange={(event) => setConfirmSharedPriority(event.target.checked)} />
            <span><strong>单独确认共享设置</strong><small>我确认更新全校课程重要性方案。</small></span>
          </label>}
        </section>}
        {!!summary?.blocking && <div className={`${page.notice} ${page.noticeWarning}`}><AlertTriangle size={14} /><span>还有 {summary.blocking} 项阻塞资料。</span></div>}
        {session && <details className={styles.factsDetails} open={session.status === 'ready_for_confirmation'}>
          <summary>已识别资料 · {confirmedCount}</summary>
          <div className={styles.factSections}>
            {planSections.map((section) => <section key={section.key}>
              <h3>{section.label}<span>{section.rows.length}</span></h3>
              {section.rows.slice((pages[section.key] ?? 0) * 20, ((pages[section.key] ?? 0) + 1) * 20).map((row, index) => <div className={styles.fact} key={`${section.key}-${index}`}>
                <span className={row.operation === 'reuse' ? styles.reuse : styles.create}>{row.operation === 'reuse' ? '复用' : section.key === 'rules' ? '规则' : '新增'}</span>
                <div><strong>{rowTitle(section.key, row)}</strong><small>{rowDetail(section.key, row)}</small></div>
              </div>)}
              {section.rows.length > 20 && <div className={styles.pagination}>
                <button className="button" disabled={!pages[section.key]} onClick={() => setPages({ ...pages, [section.key]: (pages[section.key] ?? 0) - 1 })}>上一页</button>
                <span>{(pages[section.key] ?? 0) + 1} / {Math.ceil(section.rows.length / 20)}</span>
                <button className="button" disabled={((pages[section.key] ?? 0) + 1) * 20 >= section.rows.length} onClick={() => setPages({ ...pages, [section.key]: (pages[section.key] ?? 0) + 1 })}>下一页</button>
              </div>}
            </section>)}
          </div>
        </details>}
        {session && <>
          {['awaiting_answer', 'ready_for_confirmation', 'failed'].includes(session.status) && !session.schedule_job_id && <button className="button" onClick={() => setDraftEditor(Object.fromEntries(Object.entries(session.semantic_draft).filter(([key]) => !key.startsWith('_'))))}>编辑资料</button>}
          {draftEditor !== null && <IntakeDraftEditor initial={draftEditor} busy={busy} onCancel={() => setDraftEditor(null)} onSave={async draft => {
            // Keep the editor open on failure so a revision conflict (409) does
            // not silently discard the operator's edits.
            const saved = await run(() => api.editAIIntakeDraft(session.id, session.revision, draft), '资料校验失败')
            if (saved) setDraftEditor(null)
          }} />}
        </>}
        {!!session?.findings.length && <section className={styles.findings}>
          <h3>检查结果</h3>
          {session.findings.map((finding, index) => <div key={`${String(finding.code)}-${index}`}><AlertTriangle size={14} /><span><strong>{String(finding.title ?? '需要补充')}</strong><small>{String(finding.detail ?? '')}</small></span></div>)}
        </section>}
      </aside>
    </div>
  </div>
}
