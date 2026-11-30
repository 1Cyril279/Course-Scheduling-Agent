import type { Period, ScheduleDefinition } from '../api/client'
import styles from './WeekSlotGrid.module.css'

const dayNames = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']

export default function WeekSlotGrid({ periods, teachingDays, definition, values, onChange, single = false }: {
  periods: Period[]
  teachingDays: number[]
  definition?: ScheduleDefinition
  values: string[]
  onChange: (value: string[]) => void
  single?: boolean
}) {
  const dynamicSlots = definition ? buildDynamicSlots(definition) : null
  const slotDays = dynamicSlots ? Array.from(dynamicSlots.keys()) : teachingDays
  const allSlots = dynamicSlots
    ? Array.from(dynamicSlots.values()).flat()
    : teachingDays.flatMap((day) => periods.map((period) => ({ key: `${day}:${period.sequence}`, day, name: period.name, starts_at: period.starts_at, segment: period.segment })))
  const toggle = (key: string) => onChange(single ? [key] : values.includes(key) ? values.filter((item) => item !== key) : [...values, key])
  const toggleDay = (day: number) => {
    if (single) return
    const keys = allSlots.filter((slot) => slot.day === day).map((slot) => slot.key)
    const all = keys.every((key) => values.includes(key))
    onChange(all ? values.filter((key) => !keys.includes(key)) : Array.from(new Set([...values, ...keys])))
  }
  const toggleSegment = (segment: string) => {
    if (single) return
    const keys = allSlots.filter((slot) => slot.segment === segment).map((slot) => slot.key)
    const all = keys.length > 0 && keys.every((key) => values.includes(key))
    onChange(all ? values.filter((key) => !keys.includes(key)) : Array.from(new Set([...values, ...keys])))
  }
  return <div className={styles.slotEditor}>
    {!single && <div className={styles.slotActions}>{Array.from(new Set(allSlots.map((slot) => slot.segment))).map((segment) => <button type="button" key={segment} onClick={() => toggleSegment(segment)}>选择全部{segmentName(segment)}</button>)}<button type="button" onClick={() => onChange([])}>清空</button></div>}
    {dynamicSlots ? <div className={styles.dayColumns}>
      {slotDays.map((day) => <section key={day}><button type="button" className={styles.dayButton} onClick={() => toggleDay(day)}>{dayNames[day]}</button>{(dynamicSlots.get(day) ?? []).map((slot) => <button type="button" className={values.includes(slot.key) ? styles.selectedSlot : ''} aria-pressed={values.includes(slot.key)} key={slot.key} onClick={() => toggle(slot.key)}><strong>{slot.name}</strong><small>{slot.starts_at}</small><span>{values.includes(slot.key) ? single ? '固定' : '已选' : '可选'}</span></button>)}</section>)}
    </div> :
    <div className={styles.slotGrid} style={{ gridTemplateColumns: `120px repeat(${teachingDays.length}, minmax(92px, 1fr))` }}>
      <div className={styles.slotCorner}>节次</div>
      {teachingDays.map((day) => <button type="button" className={styles.dayButton} key={day} onClick={() => toggleDay(day)}>{dayNames[day]}</button>)}
      {periods.flatMap((period) => [
        <div className={styles.periodLabel} key={`label-${period.id}`}><strong>{period.name}</strong><small>{period.starts_at}–{period.ends_at}</small></div>,
        ...teachingDays.map((day) => {
          const key = `${day}:${period.sequence}`
          return <button type="button" className={values.includes(key) ? styles.selectedSlot : ''} aria-pressed={values.includes(key)} key={key} onClick={() => toggle(key)}>{values.includes(key) ? single ? '固定' : '已选' : '可选'}</button>
        }),
      ])}
    </div>}
  </div>
}

function buildDynamicSlots(definition: ScheduleDefinition) {
  const profiles = Object.fromEntries(definition.profiles.map((item) => [item.key, item]))
  const result = new Map<number, Array<{ key: string; day: number; name: string; starts_at: string; segment: string }>>()
  definition.assignments.filter((item) => item.enabled).sort((a, b) => a.day - b.day).forEach((assignment) => {
    let sequence = 0
    const slots = (profiles[assignment.profile_key]?.blocks ?? []).flatMap((block) => {
      if (!block.schedulable) return []
      sequence += 1
      return [{ key: `${assignment.day}:${sequence}`, day: assignment.day, name: block.name, starts_at: block.starts_at, segment: block.segment }]
    })
    result.set(assignment.day, slots)
  })
  return result
}

function segmentName(value: string) {
  return { early_study: '早自习', morning: '上午', afternoon: '下午', evening: '晚自习' }[value] ?? value
}
