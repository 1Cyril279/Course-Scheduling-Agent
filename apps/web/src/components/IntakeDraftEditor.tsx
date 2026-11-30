import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { useTerm } from '../term/TermContext'
import styles from './IntakeDraftEditor.module.css'

type Row = Record<string, unknown>
const sections: Record<string, { label: string; fields: string[] }> = {
  class_groups: { label: '班级', fields: ['grade', 'class_names', 'class_type', 'selections'] },
  teacher_assignments: { label: '教师', fields: ['teacher_name', 'employee_no', 'grade', 'subject_name', 'class_names', 'weekly_capacity', 'allow_double_period', 'unavailable_slots', 'preferred_slots'] },
  rooms: { label: '教室', fields: ['name', 'room_type', 'capacity', 'allows_walking', 'unavailable_slots'] },
  course_patterns: { label: '课程', fields: ['grade', 'class_names', 'subject_name', 'teacher_name', 'room_name', 'weekly_lessons', 'duration'] },
}
const labels: Record<string, string> = {
  grade: '年级', class_names: '班级（顿号分隔）', class_type: '班型', selections: '选科（顿号分隔）',
  teacher_name: '教师姓名', employee_no: '工号', subject_name: '科目', weekly_capacity: '教师每周最多节数',
  name: '名称', room_type: '教室类型', capacity: '座位数', allows_walking: '允许走班',
  room_name: '教室', weekly_lessons: '每周总节数', duration: '每次连续节数',
  unavailable_slots: '不可排时段（周一为0，例4:6）', preferred_slots: '偏好时段（顿号分隔）',
  allow_double_period: '允许教师连堂',
}
const numeric = new Set(['weekly_capacity', 'capacity', 'weekly_lessons', 'duration'])
const multiple = new Set(['class_names', 'selections', 'unavailable_slots', 'preferred_slots'])
const split = (value: string) => value.split(/[、,，;；]/).map(v => v.trim()).filter(Boolean)

export default function IntakeDraftEditor({ initial, busy, onSave, onCancel }: {
  initial: Row; busy: boolean; onSave: (draft: Row) => void; onCancel: () => void
}) {
  const [draft, setDraft] = useState(initial)
  const { activeTerm } = useTerm()
  const catalog = useQuery({ queryKey: ['rule-catalog'], queryFn: api.ruleCatalog })
  const configs = useQuery({ queryKey: ['schedule-configs', activeTerm?.id], queryFn: () => api.scheduleConfigs(activeTerm!.id), enabled: Boolean(activeTerm) })
  const bands = configs.data?.find(config => config.state === 'published')?.definition.time_bands ?? []
  const rules = (draft.rule_intents ?? []) as Row[]
  const courses = (draft.course_patterns ?? []) as Row[]
  const remove = (section: string, index: number) => setDraft({ ...draft, [section]: ((draft[section] ?? []) as Row[]).filter((_, i) => i !== index) })
  const scope = (draft.schedule_scope ?? {}) as Row
  const updateScope = (changes: Row) => setDraft({
    ...draft,
    schedule_scope: {
      type: 'all', grades: [], class_names: [], effective_from: null, effective_to: null, all_term: false,
      ...scope, ...changes,
    },
  })
  const change = (section: string, index: number, field: string, value: unknown) => {
    const rows = (draft[section] as Row[]).map((row, i) => i === index ? { ...row, [field]: value } : row)
    setDraft({ ...draft, [section]: rows })
  }
  return <form className={styles.editor} aria-label="编辑排课资料" onSubmit={event => { event.preventDefault(); onSave(draft) }}>
    <p>修改资料后重新检查。可编辑连堂规则、不可排时段和课程时间组偏好；留空表示未知。</p>
    {Object.entries(sections).map(([section, definition]) => {
      const rows = (draft[section] ?? []) as Row[]
      if (!rows.length) return null
      return <details key={section} open><summary>{definition.label} · {rows.length} 项</summary>
        <div style={{ overflowX: 'auto', maxHeight: 320 }}><table>
          <thead><tr>{definition.fields.map(field => <th key={field}>{labels[field]}</th>)}</tr></thead>
          <tbody>{rows.map((row, index) => <tr key={index}>{definition.fields.map(field => <td key={field}>
            {['allows_walking', 'allow_double_period'].includes(field) ? <select aria-label={`${definition.label} ${index + 1} ${labels[field]}`} value={row[field] == null ? '' : String(row[field])} onChange={event => change(section, index, field, event.target.value === '' ? null : event.target.value === 'true')}>
              <option value="">未知</option><option value="true">允许</option><option value="false">不允许</option>
            </select> : <input aria-label={`${definition.label} ${index + 1} ${labels[field]}`} type={numeric.has(field) ? 'number' : 'text'} min={numeric.has(field) ? 1 : undefined}
              value={Array.isArray(row[field]) ? (row[field] as string[]).join('、') : String(row[field] ?? '')}
              onChange={event => change(section, index, field, multiple.has(field) ? event.target.value.split(/[、,，;；]/).map(v => v.trim()).filter(Boolean) : numeric.has(field) ? (event.target.value === '' ? null : Number(event.target.value)) : event.target.value || null)} />}
          </td>)}</tr>)}</tbody>
        </table></div>
      </details>
    })}
    <button type="button" className="button" onClick={() => setDraft({ ...draft, course_patterns: [...courses, { grade: '', class_names: [], subject_name: '', teacher_name: null, room_name: null, weekly_lessons: null, duration: 1, time_preferences: {} }] })}>添加课程资料</button>
    <details open><summary>课程时间偏好</summary>
      {courses.map((course, index) => {
        const preferences = (course.time_preferences ?? {}) as Row
        const keys = [...new Set([...bands.map(band => band.key), ...Object.keys(preferences)])]
        return <fieldset key={index}><legend>{(course.class_names as string[] ?? []).join('、')} {String(course.subject_name ?? '')}</legend>
          {keys.map(key => { const value = preferences[key]; const policy = typeof value === 'object' && value ? (value as Row).policy : value
            return <label key={key}>{bands.find(band => band.key === key)?.name ?? `未匹配时间组：${key}`}
              <select aria-label={`课程 ${index + 1} 时间组 ${key}`} value={String(policy ?? '')} onChange={event => { const next = { ...preferences }; if (event.target.value) next[key] = { policy: event.target.value, priority: 3 }; else delete next[key]; change('course_patterns', index, 'time_preferences', next) }}>
                <option value="">继承科目设置</option><option value="preferred">偏好</option><option value="avoid">避开</option><option value="neutral">中性</option><option value="forbidden">禁止</option>
              </select>
              {Boolean(policy) && <input aria-label={`课程 ${index + 1} 时间组 ${key} 优先级`} type="number" min={1} max={5} value={Number(typeof value === 'object' && value ? (value as Row).priority ?? 3 : 3)} onChange={event => change('course_patterns', index, 'time_preferences', { ...preferences, [key]: { policy, priority: Number(event.target.value) } })} />}
            </label>
          })}
          <button type="button" onClick={() => change('course_patterns', index, 'time_preferences', {})}>清除课程时间偏好</button>
        </fieldset>
      })}
    </details>
    <details open><summary>排课规则 · {rules.length} 项</summary>
      {catalog.isError && <p role="alert">规则模板加载失败 <button type="button" onClick={() => void catalog.refetch()}>重试</button></p>}
      {rules.map((rule, index) => {
        const template = catalog.data?.find(item => item.rule_type === rule.rule_type)
        const params = (rule.parameters ?? {}) as Row
        const refs = (rule.course_refs ?? []) as Row[]
        const fields = template?.fields.filter(field => !field.field_type.startsWith('course_requirement')) ?? []
        if (rule.rule_type === 'precedence') fields.push({ key: 'occurrence', label: '课次（从0开始）', field_type: 'integer', required: true, minimum: 0 })
        return <fieldset key={index}><legend>{template?.label ?? String(rule.rule_type)}</legend>
          <label>约束<select aria-label={`规则 ${index + 1} 约束`} value={String(rule.hardness)} onChange={event => change('rule_intents', index, 'hardness', event.target.value)}>{(template?.allowed_hardness ?? ['hard', 'soft']).map(value => <option value={value} key={value}>{value === 'hard' ? '必须满足' : '尽量满足'}</option>)}</select></label>
          {refs.map((ref, refIndex) => <div key={refIndex}>
            {['class_name', 'subject_name'].map(field => <label key={field}>{field === 'class_name' ? '班级' : '科目'}<input required aria-label={`规则 ${index + 1} 对象 ${refIndex + 1} ${field === 'class_name' ? '班级' : '科目'}`} value={String(ref[field] ?? '')} onChange={event => change('rule_intents', index, 'course_refs', refs.map((r, i) => i === refIndex ? { ...r, [field]: event.target.value } : r))} /></label>)}
            <button type="button" onClick={() => change('rule_intents', index, 'course_refs', refs.filter((_, i) => i !== refIndex))}>移除规则对象</button>
          </div>)}
          <button type="button" onClick={() => change('rule_intents', index, 'course_refs', [...refs, { class_name: '', subject_name: '' }])}>添加规则对象</button>
          {fields.map(field => <label key={field.key}>{field.label}<input aria-label={`规则 ${index + 1} ${field.label}`} required={field.required} type={field.field_type === 'integer' ? 'number' : 'text'} min={field.minimum ?? undefined} max={field.maximum ?? undefined} value={Array.isArray(params[field.key]) ? (params[field.key] as string[]).join('、') : String(params[field.key] ?? '')} onChange={event => {
            const next = Object.fromEntries(Object.entries(params).filter(([key]) => fields.some(f => f.key === key)))
            next[field.key] = field.field_type === 'integer' ? (event.target.value === '' ? null : Number(event.target.value)) : field.field_type === 'slot_grid' ? split(event.target.value) : event.target.value
            change('rule_intents', index, 'parameters', next)
          }} /></label>)}
          <button type="button" onClick={() => remove('rule_intents', index)}>删除此规则</button>
        </fieldset>
      })}
      <label>添加规则<select aria-label="添加排课规则" value="" onChange={event => { const template = catalog.data?.find(item => item.rule_type === event.target.value); if (template) setDraft({ ...draft, rule_intents: [...rules, { rule_type: template.rule_type, hardness: template.default_hardness, course_refs: [], parameters: {} }] }) }}><option value="">选择规则类型</option>{catalog.data?.filter(item => item.rule_type !== 'fixed_activity').map(item => <option key={item.rule_type} value={item.rule_type}>{item.label}</option>)}</select></label>
    </details>
    {!!((draft.unresolved ?? []) as Row[]).length && <fieldset><legend>待确认事实</legend>{((draft.unresolved ?? []) as Row[]).map((item, index) => <div key={index}><span>{String(item.reason ?? '待确认')}</span><button type="button" onClick={() => remove('unresolved', index)}>已核实并在上方修正，清除此疑问</button></div>)}</fieldset>}
    <fieldset><legend>配置与确认</legend>
      <button type="button" onClick={() => setDraft({ ...draft, schedule_definition: null })}>沿用已发布作息</button>
      <button type="button" onClick={() => setDraft({ ...draft, grouping_policy: null })}>取消新增走班编班方案</button>
      <button type="button" onClick={() => setDraft({ ...draft, course_priority_scheme: null })}>沿用课程重要性方案</button>
      <label><input type="checkbox" checked={Boolean(draft.additional_restrictions_confirmed)} onChange={event => setDraft({ ...draft, additional_restrictions_confirmed: event.target.checked })} />已核实，无其他额外限制</label>
      {['teacher_limits', 'room_policy', 'preferences', 'walking', 'scope'].map((category, index) => <label key={category}><input aria-label={`确认${['教师限制', '教室分配', '软偏好', '走班', '范围'][index]}`} type="checkbox" checked={((draft.reviewed_categories ?? []) as string[]).includes(category)} onChange={event => setDraft({ ...draft, reviewed_categories: event.target.checked ? [...new Set([...(draft.reviewed_categories as string[] ?? []), category])] : ((draft.reviewed_categories ?? []) as string[]).filter(value => value !== category) })} />已核实{['教师限制', '教室分配', '软偏好', '走班', '范围'][index]}</label>)}
    </fieldset>
    <fieldset>
      <legend>生效范围</legend>
      <label>排课范围 <select aria-label="排课范围" value={String(scope.type ?? 'all')} onChange={event => updateScope({
        type: event.target.value,
        grades: event.target.value === 'all' ? [] : scope.grades ?? [],
        class_names: event.target.value === 'class' ? scope.class_names ?? [] : [],
      })}>
        <option value="all">全校</option><option value="grade">年级</option><option value="class">班级</option>
      </select></label>
      {scope.type !== 'all' && <label>年级 <input aria-label="生效年级" value={Array.isArray(scope.grades) ? scope.grades.join('、') : ''} onChange={event => updateScope({ grades: event.target.value.split(/[、,，;；]/).map(value => value.trim()).filter(Boolean) })} /></label>}
      {scope.type === 'class' && <label>班级 <input aria-label="生效班级" value={Array.isArray(scope.class_names) ? scope.class_names.join('、') : ''} onChange={event => updateScope({ class_names: event.target.value.split(/[、,，;；]/).map(value => value.trim()).filter(Boolean) })} /></label>}
      <label><input aria-label="整个学期" type="checkbox" checked={Boolean(scope.all_term)} onChange={event => updateScope({ all_term: event.target.checked, ...(event.target.checked ? { effective_from: null, effective_to: null } : {}) })} />整个学期</label>
      {!scope.all_term && <>
        <label>开始日期 <input aria-label="开始日期" type="date" value={String(scope.effective_from ?? '')} onChange={event => updateScope({ effective_from: event.target.value || null })} /></label>
        <label>结束日期 <input aria-label="结束日期" type="date" value={String(scope.effective_to ?? '')} onChange={event => updateScope({ effective_to: event.target.value || null })} /></label>
      </>}
    </fieldset>
    <button type="submit" className="button button-primary" disabled={busy || catalog.isLoading}>保存并重新检查</button>
    <button type="button" className="button" disabled={busy} onClick={onCancel}>取消编辑</button>
  </form>
}
