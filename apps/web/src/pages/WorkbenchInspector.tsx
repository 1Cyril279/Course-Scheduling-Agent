import WorkbenchDirectMove from './WorkbenchDirectMove'
import { targetTypeLabels } from './workbenchGridModel'
import { History, Lock, LockOpen } from 'lucide-react'
import type { MovePreview, Period, Room, ScheduleEntry, Teacher } from '../api/client'
import styles from './WorkbenchPage.module.css'

export default function Inspector({ entry, entries, days, periodsByDay, teacherMap, roomMap, subject, subjectOf, teachers, targetMap, rooms, preview, onCommand, onMove, onSwap, editable, busy }: {
  entry: ScheduleEntry | null
  entries: ScheduleEntry[]
  days: Array<{ day: number; label: string }>
  periodsByDay: Record<number, Period[]>
  teacherMap: Record<string, string>
  roomMap: Record<string, string>
  subject: string
  subjectOf: (entry: ScheduleEntry) => string
  teachers: Teacher[]
  targetMap: Record<string, string>
  rooms: Room[]
  preview: MovePreview | null
  onCommand: (type: string, payload: Record<string, unknown>) => void
  onMove: (entry: ScheduleEntry, day: number, periodId: string) => void
  onSwap: (entry: ScheduleEntry, swapEntryId: string) => void
  editable: boolean
  busy: boolean
}) {
  if (!entry) return <aside className={`${styles.inspector} ${styles.emptyInspector}`}><strong>选择一节课程</strong><p>查看教师、教室、规则和修改历史。</p></aside>
  return <aside className={styles.inspector}><header><span className="eyebrow">课程详情</span><h2>{subject}</h2><p>{targetTypeLabels[entry.target_type] ?? '课程任务'}</p></header>
    {preview && <div className={`${styles.preview} ${styles[preview.level]}`}><span /><div><strong>{preview.title}</strong><small>{preview.conflicts[0]?.detail ?? '没有资源冲突'}</small></div><b>{preview.quality_change ? `软惩罚 ${preview.quality_change.soft_penalty_delta}` : '—'}</b></div>}
    {editable && <div className={styles.form}>
      <label><span>任课教师</span><select disabled={busy} value={entry.teacher_id} onChange={(event) => onCommand('ChangeTeacher', { entry_id: entry.id, teacher_id: event.target.value })}>{!teachers.some(teacher => teacher.id === entry.teacher_id) && <option value={entry.teacher_id} disabled>{teacherMap[entry.teacher_id] ?? "当前教师"} · 学科待核实，请重新选择</option>}{teachers.map((teacher) => <option value={teacher.id} key={teacher.id}>{teacher.name}</option>)}</select></label>
      <label><span>上课教室</span><select disabled={busy} value={entry.room_id ?? ''} onChange={(event) => onCommand('ChangeRoom', { entry_id: entry.id, room_id: event.target.value })}><option value="">未分配</option>{rooms.map((room) => <option value={room.id} key={room.id}>{room.name} · {room.capacity}人</option>)}</select></label>
    </div>}
    {editable && <div className={styles.desktopDirectMove}><WorkbenchDirectMove {...{
      entry, entries, days, periodsByDay, teacherMap, roomMap, targetMap, subjectOf, onMove, onSwap, busy,
    }} /></div>}
    <div className={styles.details}><div><span>教师</span><strong>{teacherMap[entry.teacher_id]}</strong></div><div><span>教室</span><strong>{entry.room_id ? roomMap[entry.room_id] : '未分配'}</strong></div></div>
    {editable && <button className={styles.lockButton} disabled={busy} onClick={() => onCommand(entry.locked ? 'UnlockSession' : 'LockSession', { entry_id: entry.id })}>{entry.locked ? <Lock /> : <LockOpen />}<span><strong>{entry.locked ? '已锁定' : '未锁定'}</strong><small>{entry.locked ? '自动排课不会移动本课程' : '允许拖动和自动优化'}</small></span></button>}
    <section><h3>生效关系</h3><span className={styles.ruleChip}>周课时需求</span>{entry.walking_group_id && <span className={styles.ruleChip}>同步走班组</span>}</section>
    {Boolean(entry.manual_fields?.length) && <section><h3>人工修改</h3><div className={styles.manualFields}>{entry.manual_fields?.map((field) => <span className={styles.ruleChip} key={field}>{field}</span>)}</div></section>}
    <section><h3>修改记录</h3><div className={styles.history}><History size={13} /><span>当前记录版本 r{entry.revision}</span></div></section>
  </aside>
}
