import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Plus, Search, X } from 'lucide-react'
import { Link } from 'react-router-dom'
import {
  api,
  type AdminClass,
  type Room,
  type Student,
  type Subject,
  type Teacher,
  type TeachingClass,
} from '../api/client'
import WeekSlotGrid from '../components/WeekSlotGrid'
import QueryError from '../components/QueryError'
import { canAccess } from '../components/navigation'
import { useAuth } from '../auth/AuthContext'
import { useTerm } from '../term/TermContext'
import page from './Page.module.css'
import styles from './DataPage.module.css'
import CourseSettingsPanel from './CourseSettingsPanel'
import ScheduleConfigPanel from './ScheduleConfigPanel'

type EntityKey = 'teachers' | 'admin-classes' | 'students' | 'teaching-classes' | 'rooms'
type SectionKey = EntityKey | 'schedule-config' | 'subjects' | 'course-requirements'
type Row = Teacher | AdminClass | Student | TeachingClass | Room

const tabs: { key: SectionKey; label: string }[] = [
  { key: 'schedule-config', label: '作息设置' },
  { key: 'subjects', label: '课程设置' },
  { key: 'course-requirements', label: '课程任务' },
  { key: 'teachers', label: '教师' },
  { key: 'admin-classes', label: '行政班' },
  { key: 'students', label: '学生' },
  { key: 'teaching-classes', label: '教学班' },
  { key: 'rooms', label: '教室' },
]

const columns: Record<EntityKey, { key: string; label: string }[]> = {
  teachers: [
    { key: 'employee_no', label: '工号' }, { key: 'name', label: '教师' },
    { key: 'subject_code', label: '学科' }, { key: 'weekly_capacity', label: '周课时上限' },
  ],
  'admin-classes': [
    { key: 'name', label: '行政班' }, { key: 'grade', label: '年级' },
    { key: 'class_type', label: '类型' }, { key: 'student_count', label: '人数' },
  ],
  students: [
    { key: 'student_no', label: '学号' }, { key: 'name', label: '学生' },
    { key: 'admin_class_id', label: '行政班' }, { key: 'selection', label: '选科组合' },
  ],
  'teaching-classes': [
    { key: 'name', label: '教学班' }, { key: 'grade', label: '年级' },
    { key: 'max_size', label: '人数上限' }, { key: 'weekly_lessons', label: '周课时' },
  ],
  rooms: [
    { key: 'name', label: '教室' }, { key: 'room_type', label: '类型' },
    { key: 'capacity', label: '容量' }, { key: 'allows_walking', label: '允许走班' },
  ],
}

export default function DataPage() {
  const { activeTerm } = useTerm()
  const { user } = useAuth()
  const can = (permission: string) => canAccess([permission], user?.permissions)
  const canManage = can('data.manage')
  const visibleTabs = tabs.filter((tab) => tab.key !== 'students' || can('student.pii.view'))
  const queryClient = useQueryClient()
  const [section, setSection] = useState<SectionKey>('schedule-config')
  const entity = isEntity(section) ? section : 'teachers'
  const [search, setSearch] = useState('')
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState<Row | null>(null)
  const [actionError, setActionError] = useState('')
  const remove = useMutation({
    mutationFn: (row: Row) => api.remove(entity, row.id),
    onSuccess: async () => { setActionError(''); await queryClient.invalidateQueries({ queryKey: [entity, activeTerm?.id] }) },
    onError: (reason: Error) => setActionError(reason.message),
  })
  const query = useQuery({
    queryKey: [entity, activeTerm?.id],
    queryFn: () => api.list<Row>(entity, activeTerm?.id),
    enabled: Boolean(activeTerm) && isEntity(section) && (section !== 'students' || can('student.pii.view')),
  })
  const rows = useMemo(() => (query.data ?? []).filter((row) =>
    JSON.stringify(row).toLowerCase().includes(search.toLowerCase())), [query.data, search])

  return (
    <div className="page">
      <header className="page-header">
        <div><span className="eyebrow">排课数据</span><h1>基础数据中心</h1></div>
        {canManage && isEntity(section) && <button className="button button-primary" onClick={() => setOpen(true)}><Plus size={15} />新增{tabs.find((item) => item.key === entity)?.label}</button>}
      </header>
      <section className={`${page.panel} ${styles.tabPanel}`}>
        <div className={page.tabs}>
          {visibleTabs.map((tab) => <button className={section === tab.key ? page.active : ''} key={tab.key} onClick={() => setSection(tab.key)}>{tab.label}</button>)}
        </div>
      </section>
      {section === 'schedule-config' && <ScheduleConfigPanel termId={activeTerm?.id ?? ''} />}
      {section === 'subjects' && <CourseSettingsPanel termId={activeTerm?.id ?? ''} mode="subjects" />}
      {section === 'course-requirements' && <CourseSettingsPanel termId={activeTerm?.id ?? ''} mode="requirements" />}
      {isEntity(section) && <section className={page.panel}>
        <div className={page.searchRow}>
          <label className={page.search}><Search size={14} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="搜索当前数据" /></label>
          <span className="status success">{rows.length} 条记录</span>
        </div>
        {query.isLoading ? <div className="skeleton" /> : query.error ? <QueryError error={query.error} title="基础数据加载失败" onRetry={() => void query.refetch()} /> : (
          <div className={page.tableScroll} role="region" aria-label="基础数据表格" tabIndex={0}><table className={page.table}>
            <thead><tr>{columns[entity].map((column) => <th key={column.key}>{column.label}</th>)}<th>状态</th>{canManage && <th>操作</th>}</tr></thead>
            <tbody>{rows.map((row) => (
              <tr key={row.id}>{columns[entity].map((column) => {
                const value = (row as unknown as Record<string, unknown>)[column.key]
                return <td key={column.key}>{Array.isArray(value) ? value.join('、') || '—' : typeof value === 'boolean' ? value ? '是' : '否' : String(value ?? '—')}</td>
              })}<td><span className={`status ${rowStatus(entity, row).tone}`}>{rowStatus(entity, row).label}</span></td>
                {canManage && <td><div className={styles.rowActions}><button className="button button-secondary" onClick={() => setEditing(row)}>编辑</button><button className="button button-secondary" disabled={remove.isPending} onClick={() => {
                  const label = String((row as unknown as Record<string, unknown>).name ?? (row as unknown as Record<string, unknown>).student_no ?? row.id)
                  if (window.confirm(`确认删除“${label}”？此操作不能撤销。`)) remove.mutate(row)
                }}>删除</button></div></td>}</tr>
            ))}</tbody>
          </table></div>
        )}
        {actionError && <div className="error-banner">{actionError}</div>}
        {!query.isLoading && !query.error && !rows.length && <div className="empty"><strong>当前没有数据</strong><p>{canManage ? <>可以手工新增，或前往 <Link to="/imports">数据导入中心</Link> 批量建立数据。</> : '授权范围内暂无数据。'}</p></div>}
      </section>}
      {canManage && open && <CreateEntityModal entity={entity} termId={activeTerm?.id ?? ''} onClose={() => setOpen(false)} />}
      {canManage && editing && <CreateEntityModal entity={entity} termId={activeTerm?.id ?? ''} record={editing} onClose={() => setEditing(null)} />}
    </div>
  )
}

/** Status is derived from the record itself rather than a fixed label. */
function rowStatus(entity: EntityKey, row: Row): { label: string; tone: string } {
  const value = row as unknown as Record<string, unknown>
  if (entity === 'teachers') {
    if (value.active === false) return { label: '已停用', tone: 'danger' }
    if (!Number(value.weekly_capacity ?? 0)) return { label: '待补充周容量', tone: 'warning' }
    return { label: '正常', tone: 'success' }
  }
  if (entity === 'admin-classes') {
    return value.head_teacher_id ? { label: '正常', tone: 'success' } : { label: '待补充班主任', tone: 'warning' }
  }
  if (entity === 'students') {
    return Array.isArray(value.selection) && value.selection.length
      ? { label: '正常', tone: 'success' }
      : { label: '待补充选科', tone: 'warning' }
  }
  if (entity === 'teaching-classes') {
    return value.teacher_id ? { label: '正常', tone: 'success' } : { label: '待补充教师', tone: 'warning' }
  }
  return Number(value.capacity ?? 0) > 0 ? { label: '正常', tone: 'success' } : { label: '待补充容量', tone: 'warning' }
}

function isEntity(value: SectionKey): value is EntityKey {
  return ['teachers', 'admin-classes', 'students', 'teaching-classes', 'rooms'].includes(value)
}

function CreateEntityModal({ entity, termId, record, onClose }: { entity: EntityKey; termId: string; record?: Row; onClose: () => void }) {
  const queryClient = useQueryClient()
  const { activeTerm } = useTerm()
  const [form, setForm] = useState<Record<string, unknown>>(() => {
    if (!record) return defaultPayload(entity, termId)
    // Seed the editor from the record, keeping only fields the API accepts.
    const source = record as unknown as Record<string, unknown>
    const base: Record<string, unknown> = defaultPayload(entity, termId)
    return Object.fromEntries(
      Object.keys(base).map((key) => [key, source[key] ?? base[key]]),
    )
  })
  const [error, setError] = useState('')
  const subjects = useQuery({
    queryKey: ['subjects'],
    queryFn: () => api.list<Subject>('subjects'),
    enabled: ['teachers', 'students', 'teaching-classes'].includes(entity),
  })
  const teachers = useQuery({
    queryKey: ['teachers'],
    queryFn: () => api.list<Teacher>('teachers'),
    enabled: ['admin-classes', 'teaching-classes'].includes(entity),
  })
  const rooms = useQuery({
    queryKey: ['rooms'],
    queryFn: () => api.list<Room>('rooms'),
    enabled: ['admin-classes', 'teaching-classes'].includes(entity),
  })
  const adminClasses = useQuery({
    queryKey: ['admin-classes', termId],
    queryFn: () => api.list<AdminClass>('admin-classes', termId),
    enabled: entity === 'students',
  })
  const periods = useQuery({
    queryKey: ['periods', termId],
    queryFn: () => api.periods(termId),
    enabled: Boolean(termId) && ['teachers', 'rooms'].includes(entity),
  })
  const configs = useQuery({
    queryKey: ['schedule-configs', termId],
    queryFn: () => api.scheduleConfigs(termId),
    enabled: Boolean(termId) && ['teachers', 'rooms'].includes(entity),
  })
  const scheduleDefinition = configs.data?.find((item) => item.state === 'published')?.definition
  const referenceError = subjects.error
    ?? teachers.error
    ?? rooms.error
    ?? adminClasses.error
    ?? periods.error
    ?? configs.error
  const set = (key: string, value: unknown) => setForm((current) => ({ ...current, [key]: value }))
  const mutation = useMutation({
    mutationFn: () => record
      ? api.patch<Row>(entity, record.id, record.revision, form)
      : api.create<Row>(entity, form),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: [entity, termId] })
      onClose()
    },
    onError: (reason: Error) => setError(reason.message),
  })
  const valid = Boolean(
    entity === 'teachers' ? form.employee_no && form.name && form.subject_code :
    entity === 'admin-classes' ? form.name && form.grade :
    entity === 'students' ? form.student_no && form.name && form.admin_class_id :
    entity === 'teaching-classes' ? form.name && form.grade && form.subject_id :
    form.name && Number(form.capacity) > 0,
  )
  return <div className={page.modalBackdrop} onMouseDown={onClose}>
    <div className={`${page.modal} ${styles.modal}`} onMouseDown={(event) => event.stopPropagation()}>
      <header className={page.modalHeader}><div><span className="eyebrow">{record ? '编辑数据' : '新增数据'}</span><h2>{tabs.find((item) => item.key === entity)?.label}</h2><p>按业务字段填写；批量数据仍可使用 Excel 导入。</p></div><button aria-label="关闭" onClick={onClose}><X size={16} /></button></header>
      <div className={page.form}>
        {referenceError && <QueryError error={referenceError} title="表单选项加载失败" onRetry={() => {
          void subjects.refetch()
          void teachers.refetch()
          void rooms.refetch()
          void adminClasses.refetch()
          void periods.refetch()
          void configs.refetch()
        }} />}
        {entity === 'teachers' && <>
          <div className={page.formGrid}>
            <label><span>工号</span><input value={String(form.employee_no ?? '')} onChange={(event) => set('employee_no', event.target.value)} /></label>
            <label><span>姓名</span><input value={String(form.name ?? '')} onChange={(event) => set('name', event.target.value)} /></label>
            <label><span>学科</span><select value={String(form.subject_code ?? '')} onChange={(event) => set('subject_code', event.target.value)}><option value="">请选择学科</option>{subjects.data?.map((item) => <option value={item.code} key={item.id}>{item.name}</option>)}</select></label>
            <label><span>周课时上限</span><input type="number" min="0" value={Number(form.weekly_capacity ?? 16)} onChange={(event) => set('weekly_capacity', Number(event.target.value))} /></label>
            <label><span>申报周课时</span><input type="number" min="0" value={form.declared_weekly_periods == null ? '' : Number(form.declared_weekly_periods)} onChange={(event) => set('declared_weekly_periods', event.target.value === '' ? null : Number(event.target.value))} /></label>
            <label><span>每日课时上限</span><input type="number" min="0" value={form.max_daily_periods == null ? '' : Number(form.max_daily_periods)} onChange={(event) => set('max_daily_periods', event.target.value === '' ? null : Number(event.target.value))} /></label>
            <label><span>连续课时上限</span><input type="number" min="0" value={form.max_consecutive_periods == null ? '' : Number(form.max_consecutive_periods)} onChange={(event) => set('max_consecutive_periods', event.target.value === '' ? null : Number(event.target.value))} /></label>
            <label className={styles.switch}><span><input type="checkbox" checked={Boolean(form.allow_double_period)} onChange={(event) => set('allow_double_period', event.target.checked)} /> 允许连堂</span></label>
          </div>
          <label><span>任教年级（使用顿号分隔）</span><input value={(form.grade_ids as string[]).join('、')} onChange={(event) => set('grade_ids', event.target.value.split(/[、,，]/).map((item) => item.trim()).filter(Boolean))} placeholder="例如：高一、高二" /></label>
          <div><span className={styles.fieldLabel}>不可排时间（可选）</span><WeekSlotGrid periods={periods.data ?? []} teachingDays={activeTerm?.teaching_days ?? []} definition={scheduleDefinition} values={form.unavailable_slots as string[]} onChange={(value) => set('unavailable_slots', value)} /></div>
          <div><span className={styles.fieldLabel}>偏好时间（可选）</span><WeekSlotGrid periods={periods.data ?? []} teachingDays={activeTerm?.teaching_days ?? []} definition={scheduleDefinition} values={form.preferred_slots as string[]} onChange={(value) => set('preferred_slots', value)} /></div>
          {record && Object.keys(((record as unknown as Record<string, unknown>).source_profile as Record<string, unknown> | undefined) ?? {}).length > 0 && <details><summary>查看导入来源信息</summary><pre>{JSON.stringify((record as unknown as Record<string, unknown>).source_profile, null, 2)}</pre></details>}
        </>}
        {entity === 'admin-classes' && <>
          <div className={page.formGrid}>
            <label><span>班级名称</span><input value={String(form.name ?? '')} onChange={(event) => set('name', event.target.value)} /></label>
            <label><span>年级</span><input value={String(form.grade ?? '')} onChange={(event) => set('grade', event.target.value)} placeholder="例如：高一" /></label>
            <label><span>班级类型</span><input value={String(form.class_type ?? '')} onChange={(event) => set('class_type', event.target.value)} placeholder="例如：普通班" /></label>
            <label><span>学生人数</span><input type="number" min="0" value={Number(form.student_count ?? 0)} onChange={(event) => set('student_count', Number(event.target.value))} /></label>
            <label><span>班主任（可选）</span><select value={String(form.head_teacher_id ?? '')} onChange={(event) => set('head_teacher_id', event.target.value || null)}><option value="">暂不指定</option>{teachers.data?.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
            <label><span>固定教室（可选）</span><select value={String(form.fixed_room_id ?? '')} onChange={(event) => set('fixed_room_id', event.target.value || null)}><option value="">暂不指定</option>{rooms.data?.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
          </div>
        </>}
        {entity === 'students' && <>
          <div className={page.formGrid}>
            <label><span>学号</span><input value={String(form.student_no ?? '')} onChange={(event) => set('student_no', event.target.value)} /></label>
            <label><span>姓名</span><input value={String(form.name ?? '')} onChange={(event) => set('name', event.target.value)} /></label>
          </div>
          <label><span>行政班</span><select value={String(form.admin_class_id ?? '')} onChange={(event) => set('admin_class_id', event.target.value)}><option value="">请选择行政班</option>{adminClasses.data?.map((item) => <option value={item.id} key={item.id}>{item.grade} · {item.name}</option>)}</select></label>
          <CheckboxGroup label="选科组合" options={(subjects.data ?? []).map((item) => item.code)} labels={Object.fromEntries((subjects.data ?? []).map((item) => [item.code, item.name]))} values={form.selection as string[]} onChange={(value) => set('selection', value)} />
        </>}
        {entity === 'teaching-classes' && <>
          <div className={page.formGrid}>
            <label><span>教学班名称</span><input value={String(form.name ?? '')} onChange={(event) => set('name', event.target.value)} /></label>
            <label><span>年级</span><input value={String(form.grade ?? '')} onChange={(event) => set('grade', event.target.value)} placeholder="例如：高一" /></label>
            <label><span>课程</span><select value={String(form.subject_id ?? '')} onChange={(event) => set('subject_id', event.target.value)}><option value="">请选择课程</option>{subjects.data?.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
            <label><span>任课教师（可选）</span><select value={String(form.teacher_id ?? '')} onChange={(event) => set('teacher_id', event.target.value || null)}><option value="">暂不指定</option>{teachers.data?.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
            <label><span>教室（可选）</span><select value={String(form.room_id ?? '')} onChange={(event) => set('room_id', event.target.value || null)}><option value="">暂不指定</option>{rooms.data?.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
            <label><span>人数上限</span><input type="number" min="1" value={Number(form.max_size ?? 56)} onChange={(event) => set('max_size', Number(event.target.value))} /></label>
            <label><span>每周课时</span><input type="number" min="0" value={Number(form.weekly_lessons ?? 3)} onChange={(event) => set('weekly_lessons', Number(event.target.value))} /></label>
          </div>
        </>}
        {entity === 'rooms' && <>
          <div className={page.formGrid}>
            <label><span>教室名称</span><input value={String(form.name ?? '')} onChange={(event) => set('name', event.target.value)} /></label>
            <label><span>教室类型</span><input value={String(form.room_type ?? '')} onChange={(event) => set('room_type', event.target.value)} placeholder="例如：普通教室" /></label>
            <label><span>容量</span><input type="number" min="1" value={Number(form.capacity ?? 56)} onChange={(event) => set('capacity', Number(event.target.value))} /></label>
            <label className={styles.switch}><span><input type="checkbox" checked={Boolean(form.allows_walking)} onChange={(event) => set('allows_walking', event.target.checked)} /> 允许走班使用</span></label>
          </div>
          <div><span className={styles.fieldLabel}>不可用时间（可选）</span><WeekSlotGrid periods={periods.data ?? []} teachingDays={activeTerm?.teaching_days ?? []} definition={scheduleDefinition} values={form.unavailable_slots as string[]} onChange={(value) => set('unavailable_slots', value)} /></div>
        </>}
      </div>
      {error && <div className="error-banner">{error}</div>}
      <div className={page.actions}><button className="button button-secondary" onClick={onClose}>取消</button><button className="button button-primary" onClick={() => mutation.mutate()} disabled={!valid || mutation.isPending}>{mutation.isPending ? '正在保存…' : '保存'}</button></div>
    </div>
  </div>
}

function CheckboxGroup({ label, options, labels = {}, values = [], onChange }: {
  label: string
  options: string[]
  labels?: Record<string, string>
  values?: string[]
  onChange: (value: string[]) => void
}) {
  return <fieldset className={styles.checkboxGroup}><legend>{label}</legend><div>{options.map((item) => <label key={item}><input type="checkbox" checked={values.includes(item)} onChange={() => onChange(values.includes(item) ? values.filter((value) => value !== item) : [...values, item])} />{labels[item] ?? item}</label>)}</div></fieldset>
}

function defaultPayload(entity: EntityKey, termId: string) {
  if (entity === 'teachers') return { employee_no: '', name: '', subject_code: '', weekly_capacity: 16, grade_ids: [], unavailable_slots: [], preferred_slots: [], declared_weekly_periods: null, max_daily_periods: null, max_consecutive_periods: null, allow_double_period: true }
  if (entity === 'admin-classes') return { term_id: termId, name: '', grade: '', class_type: '', student_count: 0, head_teacher_id: null, fixed_room_id: null }
  if (entity === 'students') return { student_no: '', name: '', admin_class_id: '', selection: [], special_tags: [] }
  if (entity === 'teaching-classes') return { term_id: termId, name: '', grade: '', subject_id: '', teacher_id: null, room_id: null, max_size: 56, weekly_lessons: 3 }
  return { name: '', room_type: '', capacity: 56, unavailable_slots: [], allows_walking: true }
}
