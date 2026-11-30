import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, Plus, Save, Trash2, X } from 'lucide-react'
import {
  api,
  type AdminClass,
  type CoursePriorityScheme,
  type CourseRequirement,
  type Room,
  type ScheduleConfig,
  type Subject,
  type Teacher,
  type TeachingClass,
} from '../api/client'
import QueryError from '../components/QueryError'
import { canAccess } from '../components/navigation'
import { useAuth } from '../auth/AuthContext'
import page from './Page.module.css'
import styles from './CourseSettingsPanel.module.css'

type SubjectPolicy = Subject & { importance_tier: string; time_preferences: Record<string, TimePolicy> }
type RequirementPolicy = CourseRequirement & { importance_tier?: string | null; time_preferences: Record<string, TimePolicy> }
type TimePolicy = { policy: 'preferred' | 'neutral' | 'avoid' | 'forbidden'; priority: number }
const policies = [
  ['preferred', '优先占用'],
  ['neutral', '中性'],
  ['avoid', '尽量避开'],
  ['forbidden', '禁止'],
] as const

export default function CourseSettingsPanel({ termId, mode }: { termId: string; mode: 'subjects' | 'requirements' }) {
  const { user } = useAuth()
  const can = (permission: string) => canAccess([permission], user?.permissions)
  const canManage = can('data.manage')
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState<SubjectPolicy | RequirementPolicy | null>(null)
  const [creating, setCreating] = useState(false)
  const scheme = useQuery({ queryKey: ['course-priority-scheme'], queryFn: api.priorityScheme })
  const configs = useQuery({ queryKey: ['schedule-configs', termId], queryFn: () => api.scheduleConfigs(termId), enabled: Boolean(termId) })
  const subjects = useQuery({ queryKey: ['subjects'], queryFn: () => api.list<SubjectPolicy>('subjects') })
  const requirements = useQuery({
    queryKey: ['course-requirements', termId],
    queryFn: () => api.list<RequirementPolicy>('course-requirements', termId),
    enabled: Boolean(termId) && mode === 'requirements',
  })
  const classes = useQuery({
    queryKey: ['admin-classes', termId],
    queryFn: () => api.list<AdminClass>('admin-classes', termId),
    enabled: Boolean(termId) && mode === 'requirements',
  })
  const teaching = useQuery({
    queryKey: ['teaching-classes', termId],
    queryFn: () => api.list<TeachingClass>('teaching-classes', termId),
    enabled: Boolean(termId) && mode === 'requirements',
  })
  const activeConfig = configs.data?.find((item) => item.state === 'published')
  const rows = mode === 'subjects' ? subjects.data ?? [] : requirements.data ?? []
  const subjectMap = useMemo(() => Object.fromEntries((subjects.data ?? []).map((item) => [item.id, item.name])), [subjects.data])
  const subjectTierMap = useMemo(() => Object.fromEntries((subjects.data ?? []).map((item) => [item.id, item.importance_tier])), [subjects.data])
  const targetNames = useMemo(() => Object.fromEntries([
    ...(classes.data ?? []), ...(teaching.data ?? []),
  ].map((item) => [item.id, item.name])), [classes.data, teaching.data])
  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: [mode === 'subjects' ? 'subjects' : 'course-requirements'] })
    setEditing(null); setCreating(false)
  }
  const patch = useMutation({
    mutationFn: (item: SubjectPolicy | RequirementPolicy) => api.patch(
      mode === 'subjects' ? 'subjects' : 'course-requirements',
      item.id,
      item.revision,
      { importance_tier: item.importance_tier || null, time_preferences: item.time_preferences },
    ),
    onSuccess: refresh,
  })
  const remove = useMutation({
    mutationFn: (item: RequirementPolicy) => api.remove('course-requirements', item.id),
    onSuccess: refresh,
  })
  const relevantError = scheme.error
    ?? configs.error
    ?? subjects.error
    ?? (mode === 'requirements' ? requirements.error : null)
  if (
    scheme.isLoading
    || configs.isLoading
    || subjects.isLoading
    || (mode === 'requirements' && requirements.isLoading)
  ) return <div className="skeleton" />
  if (relevantError || !scheme.data) {
    return <QueryError
      error={relevantError}
      title={mode === 'subjects' ? '课程设置加载失败' : '课程任务加载失败'}
      onRetry={() => {
        void scheme.refetch()
        void configs.refetch()
        void subjects.refetch()
        if (mode === 'requirements') void requirements.refetch()
      }}
    />
  }
  return <div className={styles.layout}>
    {!activeConfig && <div className="warning-banner"><strong>尚未发布作息方案</strong><span>可以维护课程重要性；时间质量策略需在作息发布后配置。</span></div>}
    {canManage && mode === 'subjects' && <PrioritySchemeEditor scheme={scheme.data} onSaved={() => queryClient.invalidateQueries({ queryKey: ['course-priority-scheme'] })} />}
    <section className={page.panel}>
      <div className={page.panelHeader}>
        <div><span className="eyebrow">{mode === 'subjects' ? '课程库' : '课程任务'}</span><h2>{mode === 'subjects' ? '课程重要性与默认时段策略' : '班级课程与覆盖策略'}</h2><p>{mode === 'subjects' ? '课程设置作为全校默认值，具体班级课程任务可以覆盖。' : '重要性留空时继承课程设置；时段策略按时间组逐项覆盖。'}</p></div>
        {canManage && <button className="button button-primary" onClick={() => setCreating(true)}><Plus size={15} />新增{mode === 'subjects' ? '课程' : '课程任务'}</button>}
      </div>
      <div className={styles.tableWrap}><table className={page.table}>
        <thead><tr><th>{mode === 'subjects' ? '课程' : '班级课程'}</th><th>重要性</th><th>时段策略</th>{canManage && <th>操作</th>}</tr></thead>
        <tbody>{rows.map((raw) => {
          const item = raw as SubjectPolicy | RequirementPolicy
          const title = mode === 'subjects' ? (item as SubjectPolicy).name : subjectMap[(item as RequirementPolicy).subject_id] ?? '未命名课程'
          const inheritedTier = mode === 'requirements' && !item.importance_tier ? subjectTierMap[(item as RequirementPolicy).subject_id] : null
          return <tr key={item.id}><td><strong>{title}</strong>{mode === 'subjects' ? <small>{(item as SubjectPolicy).code}</small> : <small>{targetNames[(item as RequirementPolicy).target_id] ?? '目标班级待加载'} · 每周 {(item as RequirementPolicy).weekly_lessons} 节</small>}</td><td><span className="status purple">{item.importance_tier || '继承课程'}</span>{inheritedTier && <small>{inheritedTier}</small>}</td><td>{policySummary(item.time_preferences, activeConfig)}</td>{canManage && <td><button className="button button-secondary" onClick={() => setEditing(JSON.parse(JSON.stringify(item)))}>设置</button>{mode === 'requirements' && user?.role !== 'grade_scheduler' && <button className="button button-secondary" disabled={remove.isPending} onClick={() => {
            if (window.confirm(`确认删除“${targetNames[(item as RequirementPolicy).target_id] ?? '该班级'} · ${title}”课程任务？`)) remove.mutate(item as RequirementPolicy)
          }}><Trash2 size={14} />删除</button>}</td>}</tr>
        })}</tbody>
      </table></div>
      {!rows.length && <div className="empty"><strong>{mode === 'subjects' ? '还没有课程' : '还没有课程任务'}</strong><p>{canManage ? '使用右上角按钮创建第一条记录。' : '授权范围内暂无数据。'}</p></div>}
      {patch.error && <QueryError error={patch.error} title="策略保存失败" />}
      {remove.error && <QueryError error={remove.error} title="课程任务删除失败" />}
    </section>
    {canManage && editing && <PolicyModal item={editing} mode={mode} scheme={scheme.data} config={activeConfig} saving={patch.isPending} onClose={() => setEditing(null)} onSave={(value) => patch.mutate(value)} />}
    {canManage && creating && <CreateCourseModal mode={mode} termId={termId} scheme={scheme.data} config={activeConfig} subjects={subjects.data ?? []} onClose={() => setCreating(false)} onSaved={refresh} />}
  </div>
}

function PrioritySchemeEditor({ scheme, onSaved }: { scheme: CoursePriorityScheme; onSaved: () => void }) {
  const [tiers, setTiers] = useState(scheme.tiers)
  const mutation = useMutation({ mutationFn: () => api.updatePriorityScheme({ expected_revision: scheme.revision, tiers: tiers.map((item, index) => ({ ...item, rank: index + 1 })) }), onSuccess: onSaved })
  return <section className={page.panel}>
    <div className={page.panelHeader}><div><span className="eyebrow">课程重要性</span><h2>高等级课程优先满足时段偏好</h2></div><button className="button button-secondary" disabled={mutation.isPending} onClick={() => mutation.mutate()}><Save size={15} />{mutation.isPending ? '保存中…' : '保存分级'}</button></div>
    <div className={styles.tiers}>{tiers.map((tier, index) => <div key={`${tier.code}-${index}`}>
      <input aria-label={`第${index + 1}档代码`} value={tier.code} onChange={(event) => setTiers(tiers.map((item, i) => i === index ? { ...item, code: event.target.value.toUpperCase() } : item))} />
      <input aria-label={`${tier.code}名称`} value={tier.name} onChange={(event) => setTiers(tiers.map((item, i) => i === index ? { ...item, name: event.target.value } : item))} />
      <label>权重<input type="number" min="1" max="100" value={tier.weight} onChange={(event) => setTiers(tiers.map((item, i) => i === index ? { ...item, weight: Number(event.target.value) } : item))} /></label>
      <button aria-label={`${tier.code}上移`} disabled={index === 0} onClick={() => setTiers(move(tiers, index, index - 1))}><ArrowUp size={14} /></button>
      <button aria-label={`${tier.code}下移`} disabled={index === tiers.length - 1} onClick={() => setTiers(move(tiers, index, index + 1))}><ArrowDown size={14} /></button>
      <button aria-label={`删除${tier.code}`} onClick={() => setTiers(tiers.filter((_, i) => i !== index))}><X size={14} /></button>
    </div>)}</div>
    <button className="button button-secondary" onClick={() => setTiers([...tiers, { code: String.fromCharCode(65 + tiers.length), name: '新分类', rank: tiers.length + 1, weight: 1 }])}><Plus size={14} />新增等级</button>
    {mutation.error && <QueryError error={mutation.error} title="课程分级保存失败" />}
  </section>
}

function PolicyModal({ item, mode, scheme, config, saving, onClose, onSave }: { item: SubjectPolicy | RequirementPolicy; mode: 'subjects' | 'requirements'; scheme: CoursePriorityScheme; config?: ScheduleConfig; saving: boolean; onClose: () => void; onSave: (item: SubjectPolicy | RequirementPolicy) => void }) {
  const [draft, setDraft] = useState(item)
  return <div className={page.modalBackdrop} onMouseDown={onClose}><div className={`${page.modal} ${styles.modal}`} onMouseDown={(event) => event.stopPropagation()}>
    <header className={page.modalHeader}><div><span className="eyebrow">课程排课策略</span><h2>重要性与时间偏好</h2></div><button aria-label="关闭" onClick={onClose}><X size={16} /></button></header>
    <label className={styles.field}><span>课程重要性</span><select value={draft.importance_tier ?? ''} onChange={(event) => setDraft({ ...draft, importance_tier: event.target.value || null } as typeof draft)}>{mode === 'requirements' && <option value="">继承课程默认</option>}{scheme.tiers.map((tier) => <option value={tier.code} key={tier.code}>{tier.code} · {tier.name}</option>)}</select></label>
    <PolicyRows config={config} value={draft.time_preferences} onChange={(value) => setDraft({ ...draft, time_preferences: value })} />
    <div className={page.actions}><button className="button button-secondary" onClick={onClose}>取消</button><button className="button button-primary" disabled={saving} onClick={() => onSave(draft)}>{saving ? '保存中…' : '保存策略'}</button></div>
  </div></div>
}

function PolicyRows({ config, value, onChange }: { config?: ScheduleConfig; value: Record<string, TimePolicy>; onChange: (value: Record<string, TimePolicy>) => void }) {
  return <div className={styles.policyRows}>{(config?.definition.time_bands ?? []).map((band) => {
    const policy = value[band.key] ?? { policy: 'neutral', priority: 5 }
    return <div key={band.key}><strong>{band.name}</strong><select value={policy.policy} onChange={(event) => onChange({ ...value, [band.key]: { ...policy, policy: event.target.value as TimePolicy['policy'] } })}>{policies.map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select>{policy.policy !== 'forbidden' && policy.policy !== 'neutral' ? <select value={policy.priority} onChange={(event) => onChange({ ...value, [band.key]: { ...policy, priority: Number(event.target.value) } })}>{['较低', '一般', '较高', '很高', '极高'].map((label, index) => <option value={index + 1} key={label}>{label}</option>)}</select> : <span>{policy.policy === 'forbidden' ? '硬限制' : '不计权重'}</span>}</div>
  })}{!config?.definition.time_bands.length && <div className="empty"><strong>还没有时间质量组</strong><p>请先在作息设置中建立垃圾时间或特殊时段。</p></div>}</div>
}

function CreateCourseModal({ mode, termId, scheme, config, subjects, onClose, onSaved }: { mode: 'subjects' | 'requirements'; termId: string; scheme: CoursePriorityScheme; config?: ScheduleConfig; subjects: SubjectPolicy[]; onClose: () => void; onSaved: () => void }) {
  const [form, setForm] = useState<Record<string, unknown>>(mode === 'subjects' ? { code: '', name: '', room_type: null, importance_tier: scheme.tiers[0]?.code ?? 'A', time_preferences: {} } : { term_id: termId, subject_id: '', target_type: 'admin_class', target_id: '', teacher_id: '', room_id: null, weekly_lessons: 5, duration: 1, locked_slots: [], importance_tier: null, time_preferences: {} })
  const classes = useQuery({ queryKey: ['admin-classes', termId], queryFn: () => api.list<AdminClass>('admin-classes', termId), enabled: mode === 'requirements' })
  const teaching = useQuery({ queryKey: ['teaching-classes', termId], queryFn: () => api.list<TeachingClass>('teaching-classes', termId), enabled: mode === 'requirements' })
  const teachers = useQuery({ queryKey: ['teachers'], queryFn: () => api.list<Teacher>('teachers'), enabled: mode === 'requirements' })
  const rooms = useQuery({ queryKey: ['rooms'], queryFn: () => api.list<Room>('rooms'), enabled: mode === 'requirements' })
  const mutation = useMutation({ mutationFn: () => api.create(mode === 'subjects' ? 'subjects' : 'course-requirements', form), onSuccess: onSaved })
  const referenceError = mode === 'requirements'
    ? classes.error ?? teaching.error ?? teachers.error ?? rooms.error
    : null
  const set = (key: string, value: unknown) => setForm((current) => ({ ...current, [key]: value }))
  const targets = form.target_type === 'admin_class' ? classes.data ?? [] : teaching.data ?? []
  return <div className={page.modalBackdrop} onMouseDown={onClose}><div className={`${page.modal} ${styles.modal}`} onMouseDown={(event) => event.stopPropagation()}>
    <header className={page.modalHeader}><div><span className="eyebrow">新增{mode === 'subjects' ? '课程' : '课程任务'}</span><h2>{mode === 'subjects' ? '声明课程重要性' : '建立班级课程任务'}</h2></div><button aria-label="关闭" onClick={onClose}><X size={16} /></button></header>
    <div className={page.formGrid}>{mode === 'subjects' ? <>
      <label><span>课程代码</span><input value={String(form.code)} onChange={(event) => set('code', event.target.value)} /></label><label><span>课程名称</span><input value={String(form.name)} onChange={(event) => set('name', event.target.value)} /></label>
    </> : <>
      <label><span>课程</span><select value={String(form.subject_id)} onChange={(event) => set('subject_id', event.target.value)}><option value="">请选择</option>{subjects.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
      <label><span>目标类型</span><select value={String(form.target_type)} onChange={(event) => { set('target_type', event.target.value); set('target_id', '') }}><option value="admin_class">行政班</option><option value="teaching_class">教学班</option></select></label>
      <label><span>班级</span><select value={String(form.target_id)} onChange={(event) => set('target_id', event.target.value)}><option value="">请选择</option>{targets.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
      <label><span>教师</span><select value={String(form.teacher_id)} onChange={(event) => set('teacher_id', event.target.value)}><option value="">请选择</option>{teachers.data?.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
      <label><span>教室（可选）</span><select value={String(form.room_id ?? '')} onChange={(event) => set('room_id', event.target.value || null)}><option value="">未指定</option>{rooms.data?.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
      <label><span>每周基础课时</span><input type="number" min="1" value={Number(form.weekly_lessons)} onChange={(event) => set('weekly_lessons', Number(event.target.value))} /></label>
    </>}</div>
    <label className={styles.field}><span>课程重要性</span><select value={String(form.importance_tier ?? '')} onChange={(event) => set('importance_tier', event.target.value || null)}>{mode === 'requirements' && <option value="">继承课程默认</option>}{scheme.tiers.map((tier) => <option value={tier.code} key={tier.code}>{tier.code} · {tier.name}</option>)}</select></label>
    <PolicyRows config={config} value={form.time_preferences as Record<string, TimePolicy>} onChange={(value) => set('time_preferences', value)} />
    {referenceError && <QueryError error={referenceError} title="课程任务选项加载失败" onRetry={() => {
      void classes.refetch()
      void teaching.refetch()
      void teachers.refetch()
      void rooms.refetch()
    }} />}
    {mutation.error && <div className="error-banner">{mutation.error.message}</div>}
    <div className={page.actions}><button className="button button-secondary" onClick={onClose}>取消</button><button className="button button-primary" disabled={mutation.isPending} onClick={() => mutation.mutate()}>{mutation.isPending ? '保存中…' : '保存'}</button></div>
  </div></div>
}

function policySummary(value: Record<string, TimePolicy>, config?: ScheduleConfig) {
  const names = Object.fromEntries((config?.definition.time_bands ?? []).map((item) => [item.key, item.name]))
  const entries = Object.entries(value).filter(([, item]) => (typeof item === 'string' ? item : item.policy) !== 'neutral')
  if (!entries.length) return '使用中性策略'
  return entries.map(([key, item]) => `${names[key] ?? key}：${policies.find(([policy]) => policy === (typeof item === 'string' ? item : item.policy))?.[1] ?? '中性'}`).join('；')
}

function move<T>(items: T[], from: number, to: number) {
  if (to < 0 || to >= items.length) return items
  const next = [...items]
  const [item] = next.splice(from, 1)
  next.splice(to, 0, item)
  return next
}
