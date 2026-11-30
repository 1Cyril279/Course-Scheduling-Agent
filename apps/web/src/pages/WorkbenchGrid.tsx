import { Fragment } from 'react'
import { useDraggable, useDroppable } from '@dnd-kit/core'
import { Link2, Lock } from 'lucide-react'
import type { MovePreview, Period, ScheduleEntry } from '../api/client'
import { activityMatchesObject, coveredPeriods, type ScheduleActivity, type ViewMode, type WorkbenchObject } from './workbenchGridModel'
import styles from './WorkbenchPage.module.css'

export default function WorkbenchGrid({
  gridEntriesForRow, object, viewMode, periodsByDay, activities, visibleDays, maxPeriods,
  days, draggedId, preview, editable, targetMap, selected, teacherOf, roomOf,
  subjectOf, conflictLevelByEntry, selectedCard, onSelect, onQuickMove,
}: {
  gridEntriesForRow: ScheduleEntry[]
  object?: WorkbenchObject
  viewMode: ViewMode
  periodsByDay: Record<number, Period[]>
  activities: ScheduleActivity[]
  visibleDays: number[]
  maxPeriods: number
  days: string[]
  draggedId: string | null
  preview: MovePreview | null
  editable: boolean
  targetMap: Record<string, string>
  selected: ScheduleEntry | null
  teacherOf: (entry: ScheduleEntry) => string
  roomOf: (entry: ScheduleEntry) => string
  subjectOf: (entry: ScheduleEntry) => string
  conflictLevelByEntry: Map<string, 'hard' | 'soft'>
  selectedCard: string | null
  onSelect: (entryId: string, cardId: string) => void
  onQuickMove: (entry: ScheduleEntry, opener: HTMLButtonElement) => void
}) {
  const gridId = `${object?.sourceMode ?? viewMode}:${object?.id ?? 'all'}`
  const cells = new Map<string, Array<{ entry: ScheduleEntry; coverageIndex: number; coverageLength: number }>>()
  gridEntriesForRow.forEach((entry) => {
    for (const coverage of coveredPeriods(entry, periodsByDay)) {
      const key = `${entry.day}:${coverage.periodId}`
      cells.set(key, [...(cells.get(key) ?? []), { entry, ...coverage }])
    }
  })
  const visibleActivities = activities
    .filter((activity) => {
      if (!object) return true
      const visibleTargetIds = new Set(gridEntriesForRow.map((entry) => entry.target_id))
      return activityMatchesObject(activity, object, visibleTargetIds)
    })
  const activitiesByCell = new Map<string, ScheduleActivity[]>()
  visibleActivities.forEach((activity) => {
    const key = `${activity.day}:${activity.period_id}`
    activitiesByCell.set(key, [...(activitiesByCell.get(key) ?? []), activity])
  })
  return <div className={styles.grid} style={{ gridTemplateColumns: `86px repeat(${visibleDays.length}, minmax(160px, 1fr))` }}>
    <div className={styles.corner}>节次</div>
    {visibleDays.map((day) => <div className={styles.day} key={day}><strong>{days[day]}</strong><small>正常教学</small></div>)}
    {Array.from({ length: maxPeriods }, (_, periodIndex) => <div className={styles.row} key={periodIndex}>
      <div className={styles.period}><strong>第 {periodIndex + 1} 时段</strong></div>
      {visibleDays.map((day) => {
        const period = periodsByDay[day]?.[periodIndex]
        if (!period) return <div className={styles.emptyCell} key={`${day}:empty:${periodIndex}`}>—</div>
        return <Cell key={`${day}:${period.id}`} gridId={gridId} day={day} periodId={period.id} preview={draggedId ? preview : null} active={editable && draggedId !== null} editable={editable}>
          <span className={styles.slotCaption}>{period.name} · {period.starts_at}</span>
          {(activitiesByCell.get(`${day}:${period.id}`) ?? []).map((activity) => <ActivityCard key={activity.id} activity={activity} targetMap={targetMap} />)}
          {(cells.get(`${day}:${period.id}`) ?? []).map(({ entry, coverageIndex, coverageLength }) => {
            const cardId = `${gridId}:${entry.id}:${coverageIndex}`
            const activeCard = selected?.id === entry.id && selectedCard === cardId
            return <Fragment key={cardId}>
              <CourseCard instanceId={cardId} entry={entry} coverageIndex={coverageIndex}
                coverageLength={coverageLength} selected={selected?.id === entry.id}
                teacher={teacherOf(entry)} room={roomOf(entry)} subject={subjectOf(entry)}
                walkingClassName={(object?.sourceMode ?? viewMode) === 'admin_class' && entry.target_type === 'teaching_class' ? targetMap[entry.target_id] : undefined}
                severity={conflictLevelByEntry.get(entry.id)}
                onSelect={(id) => onSelect(id, cardId)} editable={editable} />
              {activeCard && editable && !entry.locked && !draggedId && <button
                className={styles.quickMoveButton} type="button" aria-haspopup="dialog"
                onClick={(event) => onQuickMove(entry, event.currentTarget)}>调课</button>}
            </Fragment>
          })}
        </Cell>
      })}
    </div>)}
  </div>
}

function ActivityCard({ activity, targetMap }: { activity: ScheduleActivity; targetMap: Record<string, string> }) {
  const scope = activity.target_ids.map((id) => targetMap[id] ?? id).join('、')
    || activity.grade
    || '全校'
  return <div className={styles.activity} title={`${activity.name} · ${scope}`}>
    <span><strong>{activity.name}</strong><Lock size={11} /></span>
    <small>{scope}</small>
    <em>固定活动</em>
  </div>
}

function CourseCard({ instanceId, entry, coverageIndex, coverageLength, selected, teacher, room, subject, walkingClassName, severity, onSelect, editable }: { instanceId: string; entry: ScheduleEntry; coverageIndex: number; coverageLength: number; selected: boolean; teacher: string; room: string; subject: string; walkingClassName?: string; severity?: 'hard' | 'soft'; onSelect: (id: string) => void; editable: boolean }) {
  const { attributes, listeners, setNodeRef, transform, isDragging } = useDraggable({ id: `course:${instanceId}`, data: { entryId: entry.id }, disabled: entry.locked || !editable })
  const manualFields = entry.manual_fields ?? []
  return <button ref={setNodeRef} data-entry-id={entry.id} data-conflict-level={severity ?? ''} data-manual-fields={manualFields.join(',')} title={manualFields.length ? `人工调整：${manualFields.join('、')}` : undefined} {...listeners} {...attributes} onClick={() => onSelect(entry.id)} className={`${styles.course} ${selected ? styles.selected : ''} ${entry.locked ? styles.locked : ''} ${severity === 'hard' ? styles.hardConflict : ''} ${severity === 'soft' ? styles.softConflict : ''} ${manualFields.length ? styles.manualEntry : ''} ${coverageIndex > 0 ? styles.continuation : ''}`} style={{ transform: transform ? `translate3d(${transform.x}px, ${transform.y}px, 0)` : undefined, opacity: isDragging ? 0.6 : 1 }}>
    <span><strong>{subject}</strong>{manualFields.length > 0 && <small className={styles.manualTag}>人工</small>}{entry.walking_group_id && <Link2 size={11} />}{entry.locked && <Lock size={11} />}</span><small>{teacher}</small><small>{room}</small>{walkingClassName && <em>走班 · {walkingClassName}</em>}{entry.duration > 1 && <em>连堂 {coverageIndex + 1}/{coverageLength}</em>}{entry.duration <= 1 && entry.walking_group_id && <em>同步组</em>}
  </button>
}

function Cell({ gridId, day, periodId, children, preview, active, editable }: { gridId: string; day: number; periodId: string; children: React.ReactNode; preview: MovePreview | null; active: boolean; editable: boolean }) {
  const { setNodeRef, isOver } = useDroppable({ id: `cell:${gridId}:${day}:${periodId}`, data: { kind: 'cell', day, periodId }, disabled: !editable })
  return <div ref={setNodeRef} data-day={day} data-period-id={periodId} className={`${styles.cell} ${isOver && active ? styles[`drop_${preview?.level ?? 'ok'}`] : ''}`}>{children}{isOver && active && <span className={styles.dropLabel}>{preview?.level === 'hard' ? '存在硬冲突' : preview?.level === 'soft' ? '需确认软约束' : '可放置'}</span>}</div>
}
