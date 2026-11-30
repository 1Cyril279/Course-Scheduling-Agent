import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { X } from 'lucide-react'
import {
  api,
  type AdminClass,
  type CourseRequirement,
  type Period,
  type Rule,
  type RuleCatalogItem,
  type ScheduleDefinition,
  type Subject,
  type Teacher,
  type TeachingClass,
} from '../api/client'
import { useAuth } from '../auth/AuthContext'
import QueryError from '../components/QueryError'
import WeekSlotGrid from '../components/WeekSlotGrid'
import { useTerm } from '../term/TermContext'
import page from './Page.module.css'
import styles from './RulesPage.module.css'

const dayNames = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
const weightNames = ['', '较低', '一般', '较高', '很高', '极高']

type EntityOption = { id: string; label: string; detail?: string }
type EditorMode = 'create' | 'edit' | 'duplicate'

type EditorData = {
  catalog: RuleCatalogItem[]
  teachers: Teacher[]
  classes: EntityOption[]
  requirements: EntityOption[]
  periods: Period[]
  teachingDays: number[]
  grades: string[]
  requirementWeekly: Record<string, number>
  scheduleDefinition?: ScheduleDefinition
}

export default function RulesPage() {
  const { activeTerm } = useTerm()
  const { user } = useAuth()
  const queryClient = useQueryClient()
  const [category, setCategory] = useState('全部')
  const [editor, setEditor] = useState<{ mode: EditorMode; rule?: Rule; type?: string } | null>(null)
  const query = useQuery({
    queryKey: ['rules', activeTerm?.id],
    queryFn: () => api.rules(activeTerm!.id),
    enabled: Boolean(activeTerm),
  })
  const catalog = useQuery({
    queryKey: ['rule-catalog'],
    queryFn: api.ruleCatalog,
  })
  const teachers = useQuery({ queryKey: ['teachers'], queryFn: () => api.list<Teacher>('teachers') })
  const adminClasses = useQuery({
    queryKey: ['admin-classes', activeTerm?.id],
    queryFn: () => api.list<AdminClass>('admin-classes', activeTerm?.id),
    enabled: Boolean(activeTerm),
  })
  const teachingClasses = useQuery({
    queryKey: ['teaching-classes', activeTerm?.id],
    queryFn: () => api.list<TeachingClass>('teaching-classes', activeTerm?.id),
    enabled: Boolean(activeTerm),
  })
  const subjects = useQuery({ queryKey: ['subjects'], queryFn: () => api.list<Subject>('subjects') })
  const requirements = useQuery({
    queryKey: ['course-requirements', activeTerm?.id],
    queryFn: () => api.list<CourseRequirement>('course-requirements', activeTerm?.id),
    enabled: Boolean(activeTerm),
  })
  const periods = useQuery({
    queryKey: ['periods', activeTerm?.id],
    queryFn: () => api.periods(activeTerm!.id),
    enabled: Boolean(activeTerm),
  })
  const configs = useQuery({
    queryKey: ['schedule-configs', activeTerm?.id],
    queryFn: () => api.scheduleConfigs(activeTerm!.id),
    enabled: Boolean(activeTerm),
  })

  const subjectMap = useMemo(
    () => Object.fromEntries((subjects.data ?? []).map((item) => [item.id, item.name])),
    [subjects.data],
  )
  const teacherMap = useMemo(
    () => Object.fromEntries((teachers.data ?? []).map((item) => [item.id, item.name])),
    [teachers.data],
  )
  const classOptions = useMemo<EntityOption[]>(() => [
    ...(adminClasses.data ?? []).map((item) => ({ id: item.id, label: item.name, detail: `${item.grade} · 行政班` })),
    ...(teachingClasses.data ?? []).map((item) => ({ id: item.id, label: item.name, detail: `${item.grade} · 教学班` })),
  ], [adminClasses.data, teachingClasses.data])
  const classMap = useMemo(
    () => Object.fromEntries(classOptions.map((item) => [item.id, item.label])),
    [classOptions],
  )
  const requirementOptions = useMemo<EntityOption[]>(() =>
    (requirements.data ?? []).map((item) => ({
      id: item.id,
      label: `${classMap[item.target_id] ?? '未命名班级'} · ${subjectMap[item.subject_id] ?? '未命名课程'}`,
      detail: teacherMap[item.teacher_id] ?? '未分配教师',
    })),
  [requirements.data, classMap, subjectMap, teacherMap])
  const requirementMap = useMemo(
    () => Object.fromEntries(requirementOptions.map((item) => [item.id, item.label])),
    [requirementOptions],
  )
  const catalogMap = useMemo(
    () => Object.fromEntries((catalog.data ?? []).map((item) => [item.rule_type, item])),
    [catalog.data],
  )
  const display = {
    teacherMap,
    classMap,
    requirementMap,
    periodMap: Object.fromEntries((periods.data ?? []).map((item) => [String(item.sequence), item.name])),
  }
  const categories = ['全部', ...Array.from(new Set((catalog.data ?? []).map((item) => item.category)))]
  const visibleCatalog = (catalog.data ?? []).filter((item) => category === '全部' || item.category === category)

  const toggle = useMutation({
    mutationFn: (rule: Rule) => api.patch<Rule>('rules', rule.id, rule.revision, { enabled: !rule.enabled }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['rules', activeTerm?.id] }),
    onError: () => { void queryClient.invalidateQueries({ queryKey: ['rules', activeTerm?.id] }) },
  })

  const editorData: EditorData = {
    catalog: catalog.data ?? [],
    teachers: teachers.data ?? [],
    classes: classOptions,
    requirements: requirementOptions,
    periods: periods.data ?? [],
    teachingDays: activeTerm?.teaching_days ?? [0, 1, 2, 3, 4],
    grades: user?.grade_scope.length
      ? user.grade_scope
      : Array.from(new Set([...(adminClasses.data ?? []), ...(teachingClasses.data ?? [])].map((item) => item.grade))),
    requirementWeekly: Object.fromEntries((requirements.data ?? []).map((item) => [item.id, item.weekly_lessons])),
    scheduleDefinition: configs.data?.find((item) => item.state === 'published')?.definition,
  }
  const referenceError = teachers.error
    ?? adminClasses.error
    ?? teachingClasses.error
    ?? subjects.error
    ?? requirements.error
    ?? periods.error
    ?? configs.error

  return <div className="page">
    <header className="page-header">
      <div>
        <span className="eyebrow">约束设置</span>
        <h1>统一规则中心</h1>
      </div>
      <button className="button button-primary" onClick={() => setEditor({ mode: 'create' })}>新增规则</button>
    </header>
    {referenceError && <QueryError
      error={referenceError}
      title="规则选项加载失败"
      onRetry={() => {
        void teachers.refetch()
        void adminClasses.refetch()
        void teachingClasses.refetch()
        void subjects.refetch()
        void requirements.refetch()
        void periods.refetch()
        void configs.refetch()
      }}
    />}

    <section className={`${page.panel} ${styles.catalogPanel}`}>
      <div className={page.panelHeader}>
        <div><span className="eyebrow">规则模板库</span><h2>选择要解决的问题</h2></div>
      </div>
      <div className={styles.categoryTabs}>
        {categories.map((item) => <button className={item === category ? styles.selectedTab : ''} key={item} onClick={() => setCategory(item)}>{item}</button>)}
      </div>
      {catalog.isLoading ? <div className="skeleton" /> : catalog.error ? <div className="error-banner">{catalog.error.message}</div> :
        <div className={styles.templateGrid}>{visibleCatalog.map((item) =>
          <button className={styles.templateCard} key={item.rule_type} onClick={() => setEditor({ mode: 'create', type: item.rule_type })}>
            <span>{item.category}</span>
            <strong>{item.label}</strong>
            <p>{item.description}</p>
            <small>{item.default_hardness === 'hard' ? '默认硬约束' : `默认${weightNames[item.default_weight]}优先级`}</small>
          </button>,
        )}</div>}
    </section>

    <section className={page.panel}>
      <div className={page.panelHeader}>
        <div><span className="eyebrow">已配置规则</span><h2>{query.data?.length ?? 0} 条规则</h2></div>
      </div>
      {toggle.error && <div className="error-banner" role="alert">规则状态修改失败：{toggle.error.message}。已刷新当前规则，请重试。</div>}
      {query.isLoading ? <div className="skeleton" /> : query.error ? <div className="error-banner">{query.error.message}</div> : (
        <div className={styles.tableWrap}><table className={page.table}>
          <thead><tr><th>规则</th><th>作用范围</th><th>类型</th><th>优先级</th><th>生效时间</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>{query.data?.map((rule) => {
            const item = catalogMap[rule.rule_type]
            return <tr key={rule.id}>
              <td><strong>{item?.label ?? '兼容规则'}</strong><small>{ruleSummary(rule, display)}</small></td>
              <td>{scopeSummary(rule.scope as Record<string, unknown>, display)}</td>
              <td><span className={`status ${rule.hardness === 'hard' ? 'danger' : 'warning'}`}>{rule.hardness === 'hard' ? '硬约束' : '软约束'}</span></td>
              <td>{rule.hardness === 'hard' ? '必须满足' : weightNames[rule.weight_level]}</td>
              <td>{rule.effective_from || rule.effective_to ? `${rule.effective_from ?? '学期开始'} 至 ${rule.effective_to ?? '学期结束'}` : '整个学期'}</td>
              <td><span className={`status ${rule.enabled ? 'success' : ''}`}>{rule.enabled ? '已启用' : '已停用'}</span></td>
              <td><div className={styles.rowActions}>
                <button onClick={() => setEditor({ mode: 'edit', rule })}>编辑</button>
                <button onClick={() => setEditor({ mode: 'duplicate', rule })}>复制</button>
                <button disabled={toggle.isPending} onClick={() => toggle.mutate(rule)}>{rule.enabled ? '停用' : '启用'}</button>
              </div></td>
            </tr>
          })}</tbody>
        </table></div>
      )}
      {!query.isLoading && !query.data?.length && <div className="empty"><strong>尚未创建自定义规则</strong><p>先从上方模板库选择一个常见问题，系统会引导完成配置。</p></div>}
    </section>

    {editor && activeTerm && <RuleEditor
      key={`${editor.mode}-${editor.rule?.id ?? 'new'}`}
      mode={editor.mode}
      sourceRule={editor.rule}
      termId={activeTerm.id}
      data={editorData}
      initialType={editor.rule?.rule_type ?? editor.type ?? visibleCatalog[0]?.rule_type ?? catalog.data?.[0]?.rule_type}
      onClose={() => setEditor(null)}
    />}
  </div>
}

function RuleEditor({ mode, sourceRule, termId, data, initialType, onClose }: {
  mode: EditorMode
  sourceRule?: Rule
  termId: string
  data: EditorData
  initialType?: string
  onClose: () => void
}) {
  const queryClient = useQueryClient()
  const initialTemplate = data.catalog.find((item) => item.rule_type === initialType) ?? data.catalog[0]
  const sourceScope = (sourceRule?.scope ?? {}) as Record<string, unknown>
  const sourceParameters = (sourceRule?.parameters ?? {}) as Record<string, unknown>
  const [type, setType] = useState(initialTemplate?.rule_type ?? '')
  const template = data.catalog.find((item) => item.rule_type === type) ?? initialTemplate
  const [scopeMode, setScopeMode] = useState(() => inferScopeMode(sourceScope, template))
  const [grade, setGrade] = useState(String(sourceScope.grade ?? sourceScope.value ?? data.grades[0] ?? ''))
  const [scopeIds, setScopeIds] = useState<string[]>(() =>
    asStrings(sourceScope.teacher_ids ?? sourceScope.target_ids ?? sourceScope.requirement_ids),
  )
  const [relationIds, setRelationIds] = useState<string[]>(() => asStrings(sourceParameters.requirement_ids))
  const [beforeId, setBeforeId] = useState(String(sourceParameters.before_requirement_id ?? ''))
  const [afterId, setAfterId] = useState(String(sourceParameters.after_requirement_id ?? ''))
  const [slots, setSlots] = useState<string[]>(() => asStrings(sourceParameters.slots))
  const [slot, setSlot] = useState(String(sourceParameters.slot ?? ''))
  const [amount, setAmount] = useState(
    Number(
      sourceParameters.block_length ??
      sourceParameters.duration ??
      sourceParameters.maximum ??
      sourceParameters.days ??
      2,
    ),
  )
  const [blockOccurrences, setBlockOccurrences] = useState(Number(sourceParameters.block_occurrences_per_week ?? 1))
  const [singleOccurrences, setSingleOccurrences] = useState(Number(sourceParameters.single_occurrences_per_week ?? 0))
  const [occurrence, setOccurrence] = useState(Number(sourceParameters.occurrence ?? 0) + 1)
  const [hardness, setHardness] = useState<'hard' | 'soft'>((sourceRule?.hardness as 'hard' | 'soft') ?? template?.default_hardness ?? 'hard')
  const [weight, setWeight] = useState(sourceRule?.weight_level ?? template?.default_weight ?? 3)
  const [effectiveFrom, setEffectiveFrom] = useState(sourceRule?.effective_from ?? '')
  const [effectiveTo, setEffectiveTo] = useState(sourceRule?.effective_to ?? '')
  const [error, setError] = useState('')

  if (!template) return null

  const chooseTemplate = (item: RuleCatalogItem) => {
    setType(item.rule_type)
    setHardness(item.default_hardness)
    setWeight(item.default_weight)
    setScopeMode(inferScopeMode({}, item))
    setScopeIds([])
    setRelationIds([])
    setBeforeId('')
    setAfterId('')
    setSlots([])
    setSlot('')
    setAmount(item.rule_type === 'minimum_distribution' ? 3 : 2)
    setBlockOccurrences(1)
    setSingleOccurrences(0)
    setOccurrence(1)
  }
  const payload = buildPayload({
    termId, template, scopeMode, grade, scopeIds, relationIds, beforeId, afterId,
    slots, slot, amount, blockOccurrences, singleOccurrences, occurrence, hardness, weight, effectiveFrom, effectiveTo,
  })
  const valid = validateEditor(template, payload, data.requirementWeekly)
  const mutation = useMutation({
    mutationFn: () => mode === 'edit' && sourceRule
      ? api.patch<Rule>('rules', sourceRule.id, sourceRule.revision, {
          scope: payload.scope,
          hardness: payload.hardness,
          weight_level: payload.weight_level,
          parameters: payload.parameters,
          effective_from: payload.effective_from,
          effective_to: payload.effective_to,
          enabled: sourceRule.enabled,
        })
      : api.create<Rule>('rules', payload),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['rules', termId] })
      onClose()
    },
    onError: (reason: Error) => setError(reason.message),
  })
  const relationType = ['simultaneous', 'not_simultaneous'].includes(type)
  const precedence = type === 'precedence'
  const hasScope = !relationType && !precedence
  const supportedScopes = normalScopeModes(template)

  return <div className={page.modalBackdrop} onMouseDown={onClose}>
    <div className={`${page.modal} ${styles.editor}`} onMouseDown={(event) => event.stopPropagation()}>
      <header className={page.modalHeader}>
        <div><span className="eyebrow">{mode === 'edit' ? '编辑规则' : mode === 'duplicate' ? '复制规则' : '新建规则'}</span><h2>规则配置</h2></div>
        <button aria-label="关闭" onClick={onClose}><X size={17} /></button>
      </header>

      <div className={styles.editorBody}>
        <section>
          <h3>1. 选择规则模板</h3>
          <div className={styles.editorTemplates}>
            {data.catalog.map((item) => <button
              className={item.rule_type === type ? styles.selectedTemplate : ''}
              disabled={mode === 'edit'}
              key={item.rule_type}
              onClick={() => chooseTemplate(item)}
            ><strong>{item.label}</strong><span>{item.category}</span></button>)}
          </div>
          <p className={styles.templateDescription}>{template.description}</p>
        </section>

        {hasScope && <section>
          <h3>2. 选择应用对象</h3>
          {supportedScopes.length > 1 && <div className={styles.segmented}>
            {supportedScopes.map((item) => <button className={scopeMode === item ? styles.activeSegment : ''} key={item} onClick={() => { setScopeMode(item); setScopeIds([]) }}>{scopeModeName(item)}</button>)}
          </div>}
          {scopeMode === 'grade' && <label className={styles.field}><span>年级</span><select value={grade} onChange={(event) => setGrade(event.target.value)}>{data.grades.map((item) => <option key={item}>{item}</option>)}</select></label>}
          {scopeMode === 'teacher' && <MultiSelect label="教师" options={data.teachers.map((item) => ({ id: item.id, label: item.name, detail: item.subject_code }))} values={scopeIds} onChange={setScopeIds} />}
          {scopeMode === 'class' && <MultiSelect label="班级" options={data.classes} values={scopeIds} onChange={setScopeIds} />}
          {scopeMode === 'requirement' && <MultiSelect label="课程任务" options={data.requirements} values={scopeIds} onChange={setScopeIds} />}
        </section>}

        <section>
          <h3>{hasScope ? '3' : '2'}. 设置具体条件</h3>
          {type === 'resource_unavailable' && <WeekSlotGrid periods={data.periods} teachingDays={data.teachingDays} definition={data.scheduleDefinition} values={slots} onChange={setSlots} />}
          {type === 'fixed_time' && <><WeekSlotGrid single periods={data.periods} teachingDays={data.teachingDays} definition={data.scheduleDefinition} values={slot ? [slot] : []} onChange={(value) => setSlot(value[0] ?? '')} /><label className={styles.field}><span>固定第几次课</span><input type="number" min="1" value={occurrence} onChange={(event) => setOccurrence(Number(event.target.value))} /></label></>}
          {relationType && <MultiSelect label={type === 'simultaneous' ? '需要同时上课的课程' : '不得同时上课的课程'} options={data.requirements} values={relationIds} onChange={setRelationIds} />}
          {precedence && <div className={page.formGrid}><label className={styles.field}><span>先安排</span><select value={beforeId} onChange={(event) => setBeforeId(event.target.value)}><option value="">请选择课程</option>{data.requirements.map((item) => <option value={item.id} key={item.id}>{item.label}</option>)}</select></label><label className={styles.field}><span>后安排</span><select value={afterId} onChange={(event) => setAfterId(event.target.value)}><option value="">请选择课程</option>{data.requirements.map((item) => <option value={item.id} key={item.id}>{item.label}</option>)}</select></label></div>}
          {type === 'consecutive' && <><div className={page.formGrid}>
            <label className={styles.field}><span>每次连堂节数</span><input type="number" min="2" max="6" value={amount} onChange={(event) => setAmount(Number(event.target.value))} /></label>
            <label className={styles.field}><span>每周连堂次数</span><input type="number" min="1" max="20" value={blockOccurrences} onChange={(event) => setBlockOccurrences(Number(event.target.value))} /></label>
            <label className={styles.field}><span>每周单节次数</span><input type="number" min="0" max="20" value={singleOccurrences} onChange={(event) => setSingleOccurrences(Number(event.target.value))} /></label>
          </div><div className={styles.noExtra}>合计 {amount * blockOccurrences + singleOccurrences} 个基础课时；必须与所选课程任务的周课时一致。</div></>}
          {['daily_maximum', 'minimum_distribution', 'teacher_continuity'].includes(type) && <label className={styles.field}><span>{amountLabel(type)}</span><input type="number" min="1" max={type === 'minimum_distribution' ? data.teachingDays.length : 8} value={amount} onChange={(event) => setAmount(Number(event.target.value))} /></label>}
          {!template.fields.length && <div className={styles.noExtra}>这个模板不需要额外参数，选择应用对象后即可保存。</div>}
        </section>

        <section>
          <h3>{hasScope ? '4' : '3'}. 优先级与生效时间</h3>
          <div className={page.formGrid}>
            <label className={styles.field}><span>约束类型</span><select value={hardness} disabled={template.allowed_hardness.length === 1} onChange={(event) => setHardness(event.target.value as 'hard' | 'soft')}>{template.allowed_hardness.map((item) => <option value={item} key={item}>{item === 'hard' ? '硬约束 · 必须满足' : '软约束 · 尽量满足'}</option>)}</select></label>
            {hardness === 'soft' && <label className={styles.field}><span>优先级</span><select value={weight} onChange={(event) => setWeight(Number(event.target.value))}>{weightNames.slice(1).map((item, index) => <option value={index + 1} key={item}>{item}</option>)}</select></label>}
            <label className={styles.field}><span>开始日期（可选）</span><input type="date" value={effectiveFrom} onChange={(event) => setEffectiveFrom(event.target.value)} /></label>
            <label className={styles.field}><span>结束日期（可选）</span><input type="date" value={effectiveTo} onChange={(event) => setEffectiveTo(event.target.value)} /></label>
          </div>
        </section>

        <section className={styles.summary}>
          <span>保存前确认</span>
          <strong>{ruleSummary(payload as unknown as Rule, {
            teacherMap: Object.fromEntries(data.teachers.map((item) => [item.id, item.name])),
            classMap: Object.fromEntries(data.classes.map((item) => [item.id, item.label])),
            requirementMap: Object.fromEntries(data.requirements.map((item) => [item.id, item.label])),
            periodMap: Object.fromEntries(data.periods.map((item) => [String(item.sequence), item.name])),
          }, template.label)}</strong>
        </section>
      </div>
      {error && <div className="error-banner">{error}</div>}
      <div className={page.actions}>
        <button className="button button-secondary" onClick={onClose}>取消</button>
        <button className="button button-primary" disabled={!valid || mutation.isPending} onClick={() => mutation.mutate()}>{mutation.isPending ? '正在保存…' : mode === 'edit' ? '保存修改' : '保存规则'}</button>
      </div>
    </div>
  </div>
}

function MultiSelect({ label, options, values, onChange, single = false }: {
  label: string
  options: EntityOption[]
  values: string[]
  onChange: (value: string[]) => void
  single?: boolean
}) {
  const [search, setSearch] = useState('')
  const visible = options.filter((item) => `${item.label}${item.detail ?? ''}`.toLowerCase().includes(search.toLowerCase()))
  return <div className={styles.multiSelect}>
    <label><span>{label}</span><input placeholder={`搜索${label}`} value={search} onChange={(event) => setSearch(event.target.value)} /></label>
    <div className={styles.optionList}>
      {visible.map((item) => <label className={values.includes(item.id) ? styles.checkedOption : ''} key={item.id}>
        <input type={single ? 'radio' : 'checkbox'} name={single ? label : undefined} checked={values.includes(item.id)} onChange={() => onChange(single ? [item.id] : values.includes(item.id) ? values.filter((id) => id !== item.id) : [...values, item.id])} />
        <span><strong>{item.label}</strong>{item.detail && <small>{item.detail}</small>}</span>
      </label>)}
      {!visible.length && <p>没有匹配项</p>}
    </div>
    <small>已选择 {values.length} 项</small>
  </div>
}

type DisplayMaps = {
  teacherMap: Record<string, string>
  classMap: Record<string, string>
  requirementMap: Record<string, string>
  periodMap: Record<string, string>
}

export function ruleSummary(rule: Rule, display: DisplayMaps, explicitLabel?: string) {
  const params = (rule.parameters ?? {}) as Record<string, unknown>
  const scope = (rule.scope ?? {}) as Record<string, unknown>
  const label = explicitLabel ?? {
    resource_unavailable: '资源不可排',
    fixed_time: '固定时间',
    simultaneous: '同时上课',
    not_simultaneous: '不得同时上课',
    consecutive: '连堂规则',
    daily_maximum: '每日最多次数',
    minimum_distribution: '最少分布天数',
    precedence: '课程先后顺序',
    teacher_continuity: '教师连续授课上限',
    teacher_compactness: '教师课表紧凑',
    morning_preference: '主科尽量上午',
    preserve_base_schedule: '尽量少改原课表',
  }[rule.rule_type] ?? '规则'
  const target = scopeSummary(scope, display)
  if (rule.rule_type === 'resource_unavailable') return `${target}在${slotSummary(asStrings(params.slots), display)}不可排课`
  if (rule.rule_type === 'fixed_time') return `${target}固定在${slotSummary([String(params.slot ?? '')], display)}`
  if (rule.rule_type === 'simultaneous' || rule.rule_type === 'not_simultaneous') {
    const names = asStrings(params.requirement_ids).map((id) => display.requirementMap[id] ?? '所选课程')
    return `${names.join('、')}${rule.rule_type === 'simultaneous' ? '同时上课' : '不得同时上课'}`
  }
  if (rule.rule_type === 'precedence') return `${display.requirementMap[String(params.before_requirement_id)] ?? '前置课程'}应先于${display.requirementMap[String(params.after_requirement_id)] ?? '后续课程'}`
  if (rule.rule_type === 'consecutive') {
    if ('block_length' in params) return `${target}每周安排 ${Number(params.block_occurrences_per_week)} 次${Number(params.block_length)}节连堂，另有 ${Number(params.single_occurrences_per_week)} 次单节`
    return `${target}连续安排 ${Number(params.duration ?? 2)} 节`
  }
  if (rule.rule_type === 'daily_maximum') return `${target}每天最多安排 ${Number(params.maximum ?? 1)} 次`
  if (rule.rule_type === 'minimum_distribution') return `${target}每周至少分布在 ${Number(params.days ?? 1)} 天`
  if (rule.rule_type === 'teacher_continuity') return `${target}最多连续授课 ${Number(params.maximum ?? 1)} 节`
  if (rule.rule_type === 'teacher_compactness') return `${target}的教师课表尽量紧凑`
  if (rule.rule_type === 'morning_preference') return `${target}的课程尽量安排在上午`
  if (rule.rule_type === 'preserve_base_schedule') return `${target}尽量保留原课表位置`
  return `${target}应用“${label}”`
}

function scopeSummary(scope: Record<string, unknown>, display: DisplayMaps) {
  if (scope.type === 'grade') return String(scope.grade ?? scope.value ?? '所选年级')
  const teacherIds = asStrings(scope.teacher_ids)
  if (teacherIds.length) return compactNames(teacherIds.map((id) => display.teacherMap[id] ?? '所选教师'))
  const targetIds = asStrings(scope.target_ids)
  if (targetIds.length) return compactNames(targetIds.map((id) => display.classMap[id] ?? '所选班级'))
  const requirementIds = asStrings(scope.requirement_ids)
  if (requirementIds.length) return compactNames(requirementIds.map((id) => display.requirementMap[id] ?? '所选课程'))
  return '全校'
}

function slotSummary(slots: string[], display: DisplayMaps) {
  if (!slots.length) return '所选时段'
  const names = slots.map((slot) => {
    const [day, period] = slot.split(':')
    return `${dayNames[Number(day)] ?? '某天'}${display.periodMap[period] ?? `第${period}节`}`
  })
  return compactNames(names)
}

function compactNames(names: string[]) {
  return names.length > 2 ? `${names.slice(0, 2).join('、')}等 ${names.length} 项` : names.join('、')
}

function asStrings(value: unknown): string[] {
  return Array.isArray(value) ? value.map(String) : []
}

function inferScopeMode(scope: Record<string, unknown>, template?: RuleCatalogItem) {
  if (asStrings(scope.teacher_ids).length) return 'teacher'
  if (asStrings(scope.target_ids).length) return 'class'
  if (asStrings(scope.requirement_ids).length) return 'requirement'
  if (scope.type === 'grade') return 'grade'
  const modes = normalScopeModes(template)
  if (['fixed_time', 'consecutive', 'daily_maximum', 'minimum_distribution'].includes(template?.rule_type ?? '')) return 'requirement'
  if (['resource_unavailable', 'teacher_continuity', 'teacher_compactness'].includes(template?.rule_type ?? '')) return 'teacher'
  return modes.includes('all') ? 'all' : modes[0] ?? 'all'
}

function normalScopeModes(template?: RuleCatalogItem) {
  return Array.from(new Set((template?.scope_modes ?? []).map((item) =>
    item.startsWith('requirement') ? 'requirement' : item,
  ).filter((item) => ['all', 'grade', 'teacher', 'class', 'requirement'].includes(item))))
}

function scopeModeName(mode: string) {
  return { all: '全校', grade: '年级', teacher: '教师', class: '班级', requirement: '课程任务' }[mode] ?? mode
}

function amountLabel(type: string) {
  return {
    consecutive: '连续节数',
    daily_maximum: '每天最多次数',
    minimum_distribution: '最少分布天数',
    teacher_continuity: '最多连续授课节数',
  }[type] ?? '数量'
}

export function buildPayload(input: {
  termId: string
  template: RuleCatalogItem
  scopeMode: string
  grade: string
  scopeIds: string[]
  relationIds: string[]
  beforeId: string
  afterId: string
  slots: string[]
  slot: string
  amount: number
  blockOccurrences: number
  singleOccurrences: number
  occurrence: number
  hardness: 'hard' | 'soft'
  weight: number
  effectiveFrom: string
  effectiveTo: string
}) {
  const scope: Record<string, unknown> =
    input.scopeMode === 'grade' ? { type: 'grade', grade: input.grade } :
    input.scopeMode === 'teacher' ? { type: 'teacher', teacher_ids: input.scopeIds } :
    input.scopeMode === 'class' ? { type: 'class', target_ids: input.scopeIds } :
    input.scopeMode === 'requirement' ? { type: 'requirement', requirement_ids: input.scopeIds } :
    { type: 'all' }
  const parameters: Record<string, unknown> = {}
  if (input.template.rule_type === 'resource_unavailable') parameters.slots = input.slots
  if (input.template.rule_type === 'fixed_time') {
    parameters.slot = input.slot
    parameters.occurrence = Math.max(0, input.occurrence - 1)
  }
  if (['simultaneous', 'not_simultaneous'].includes(input.template.rule_type)) parameters.requirement_ids = input.relationIds
  if (input.template.rule_type === 'consecutive') {
    parameters.block_length = input.amount
    parameters.block_occurrences_per_week = input.blockOccurrences
    parameters.single_occurrences_per_week = input.singleOccurrences
  }
  if (input.template.rule_type === 'daily_maximum') parameters.maximum = input.amount
  if (input.template.rule_type === 'minimum_distribution') parameters.days = input.amount
  if (input.template.rule_type === 'teacher_continuity') parameters.maximum = input.amount
  if (input.template.rule_type === 'precedence') {
    parameters.before_requirement_id = input.beforeId
    parameters.after_requirement_id = input.afterId
  }
  return {
    term_id: input.termId,
    rule_type: input.template.rule_type,
    schema_version: input.template.schema_version,
    scope: ['simultaneous', 'not_simultaneous', 'precedence'].includes(input.template.rule_type) ? { type: 'all' } : scope,
    hardness: input.hardness,
    weight_level: input.hardness === 'hard' ? 5 : input.weight,
    parameters,
    effective_from: input.effectiveFrom || null,
    effective_to: input.effectiveTo || null,
    enabled: true,
  }
}

export function validateEditor(template: RuleCatalogItem, payload: ReturnType<typeof buildPayload>, requirementWeekly: Record<string, number> = {}) {
  const scope = payload.scope as Record<string, unknown>
  const params = payload.parameters
  const scoped = scope.type === 'all' || scope.type === 'grade' || asStrings(scope.teacher_ids ?? scope.target_ids ?? scope.requirement_ids).length > 0
  if (!scoped) return false
  if (template.rule_type === 'resource_unavailable') return asStrings(params.slots).length > 0
  if (template.rule_type === 'fixed_time') return Boolean(params.slot) && asStrings(scope.requirement_ids ?? scope.target_ids).length > 0
  if (['simultaneous', 'not_simultaneous'].includes(template.rule_type)) return asStrings(params.requirement_ids).length >= 2
  if (template.rule_type === 'precedence') return Boolean(params.before_requirement_id) && Boolean(params.after_requirement_id) && params.before_requirement_id !== params.after_requirement_id
  if (template.rule_type === 'consecutive') {
    const total = Number(params.block_length) * Number(params.block_occurrences_per_week) + Number(params.single_occurrences_per_week)
    const ids = asStrings(scope.requirement_ids)
    return ids.length > 0 && ids.every((id) => requirementWeekly[id] === undefined || requirementWeekly[id] === total)
  }
  if (template.fields.some((field) => field.field_type === 'integer')) return Object.values(params).some((value) => typeof value === 'number' && value > 0)
  return true
}
