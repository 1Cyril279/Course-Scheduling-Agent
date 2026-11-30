import { useEffect, useState, type KeyboardEvent } from 'react'
import { ArrowLeftRight } from 'lucide-react'
import type { Period, ScheduleEntry } from '../api/client'
import styles from './WorkbenchPage.module.css'

function selectWithArrows(event: KeyboardEvent<HTMLSelectElement>, choose: (value: string) => void) {
  if (event.altKey || event.ctrlKey || event.metaKey) return
  const keys = ['ArrowUp', 'ArrowDown', 'Home', 'End']
  if (!keys.includes(event.key)) return
  event.preventDefault()
  const options = Array.from(event.currentTarget.options).filter((option) => !option.disabled)
  const current = options.findIndex((option) => option.value === event.currentTarget.value)
  const index = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1
    : current + (event.key === 'ArrowDown' ? 1 : -1)
  if (options[index]) choose(options[index].value)
}

export default function WorkbenchDirectMove({
  entry, entries, days, periodsByDay, teacherMap, roomMap, targetMap, subjectOf, onMove, onSwap, busy,
}: {
  entry: ScheduleEntry
  entries: ScheduleEntry[]
  days: Array<{ day: number; label: string }>
  periodsByDay: Record<number, Period[]>
  teacherMap: Record<string, string>
  roomMap: Record<string, string>
  targetMap: Record<string, string>
  subjectOf: (entry: ScheduleEntry) => string
  onMove: (entry: ScheduleEntry, day: number, periodId: string) => void
  onSwap: (entry: ScheduleEntry, swapEntryId: string) => void
  busy: boolean
}) {
  const [moveDay, setMoveDay] = useState(entry.day ?? 0)
  const [movePeriodId, setMovePeriodId] = useState(entry.period_id ?? '')
  const [swapEntryId, setSwapEntryId] = useState('')
  useEffect(() => {
    setMoveDay(entry.day)
    setMovePeriodId(entry.period_id)
    setSwapEntryId('')
  }, [entry.id, entry.day, entry.period_id])
  const chooseDay = (value: string) => {
    const day = Number(value)
    setMoveDay(day)
    setMovePeriodId(periodsByDay[day]?.[0]?.id ?? '')
  }
  const availablePeriods = periodsByDay[moveDay] ?? []
  const swapCandidates = entries.filter((item) => item.id !== entry.id && !item.locked)
  return <section className={styles.manualActions}>
      <h3>直接调课</h3>
      <div className={styles.manualMoveFields}>
        <label><span>星期</span><select aria-label="移动到星期" disabled={busy} value={moveDay} onChange={(event) => chooseDay(event.target.value)} onKeyDown={(event) => selectWithArrows(event, chooseDay)}>{days.map((item) => <option value={item.day} key={item.day}>{item.label}</option>)}</select></label>
        <label><span>节次</span><select aria-label="移动到节次" disabled={busy || !availablePeriods.length} value={movePeriodId} onChange={(event) => setMovePeriodId(event.target.value)} onKeyDown={(event) => selectWithArrows(event, setMovePeriodId)}>{availablePeriods.map((period, index) => <option value={period.id} key={period.id}>第 {index + 1} 时段 · {period.name}</option>)}</select></label>
      </div>
      <button className="button button-secondary" disabled={busy || entry.locked || !movePeriodId || (moveDay === entry.day && movePeriodId === entry.period_id)} onClick={() => onMove(entry, moveDay, movePeriodId)}>预检并移动</button>
      <label><span>交换课程</span><select aria-label="交换课程" disabled={busy || entry.locked || !swapCandidates.length} value={swapEntryId} onChange={(event) => setSwapEntryId(event.target.value)}><option value="">选择另一节课程</option>{swapCandidates.map((item) => <option key={item.id} value={item.id}>{targetMap[item.target_id] ?? '班级'} · {subjectOf(item)} · {days.find((day) => day.day === item.day)?.label} · {periodsByDay[item.day]?.find((period) => period.id === item.period_id)?.name ?? '节次待加载'} · {teacherMap[item.teacher_id]} · {item.room_id ? roomMap[item.room_id] : '未分配教室'}</option>)}</select></label>
      <button className="button button-secondary" disabled={busy || entry.locked || !swapEntryId} onClick={() => onSwap(entry, swapEntryId)}><ArrowLeftRight size={14} />预检并交换</button>
  </section>
}
