import type { Period, ScheduleEntry, ScheduleVersion, ScheduleVersionDiff } from '../api/client'
import page from './Page.module.css'
import styles from './WorkbenchPage.module.css'

function entryKey(requirementId: string, occurrence: number) {
  return JSON.stringify([requirementId, occurrence])
}

export default function WorkbenchComparison({
  comparison, data, entries, days, periods, teacherOf, roomOf,
}: {
  comparison: { base: ScheduleVersion; diff: ScheduleVersionDiff }
  data: ScheduleVersion
  entries: ScheduleEntry[]
  days: string[]
  periods?: Period[]
  teacherOf: (entry: ScheduleEntry) => string
  roomOf: (entry: ScheduleEntry) => string
}) {
  const before = new Map(comparison.base.entries.map((entry) => [entryKey(entry.requirement_id, entry.occurrence), entry]))
  const after = new Map(entries.map((entry) => [entryKey(entry.requirement_id, entry.occurrence), entry]))
  const periodNames = new Map(periods?.map((period) => [period.id, period.name]))
  const describeEntry = (entry: ScheduleEntry | undefined) => entry
    ? [days[entry.day], periodNames.get(entry.period_id) ?? '未知节次',
      entry.target_name, entry.teacher_name ?? teacherOf(entry), entry.room_name ?? roomOf(entry),
      entry.duration > 1 ? `连堂 ${entry.duration} 节` : null,
      entry.walking_group_name].filter(Boolean).join(' · ')
    : '未安排'
  const diff = comparison.diff
  const count = diff.actual_count
  const parts = [
    diff.actual_moved ? `调整 ${diff.actual_moved}` : null,
    diff.actual_added ? `新增 ${diff.actual_added}` : null,
    diff.actual_removed ? `移除 ${diff.actual_removed}` : null,
  ].filter(Boolean)

  return <details className={`${page.panel} ${styles.comparison}`} open={count > 0 && count <= 4}>
    <summary><strong>与基础版本比较</strong> · 实际变动 {count} 课次
      {diff.affected_students_status === 'counted' && ` · 涉及 ${diff.affected_students} 名学生（按快照名册）`}
      {diff.affected_students_status === 'roster_incomplete' && ' · 名册缺失或不完整，影响人数暂不可计算'}
    </summary>
    <p>{comparison.base.name} r{comparison.base.revision} → {data.name} r{data.revision}</p>
    {parts.length > 0 && <p>{parts.join(' · ')}</p>}
    {count === 0 && <p>课表安排无实际变动。</p>}
    {diff.actual_changes.map((change) => {
      const original = change.before.map(({ occurrence }) => before.get(entryKey(change.requirement_id, occurrence)))
      const current = change.after.map(({ occurrence }) => after.get(entryKey(change.requirement_id, occurrence)))
      const course = current.find(Boolean) ?? original.find(Boolean)
      return <section key={change.requirement_id} className={styles.comparisonChange}>
        <strong>{course?.subject_name ?? '课程'} · {course?.target_name ?? '班级'}</strong>
        <div className={styles.comparisonSides}>
          {([{ label: '原安排', rows: original }, { label: '新安排', rows: current }]).map(({ label, rows }) =>
            <div key={label}><small>{label}</small>
              {rows.length > 0 ? <ul>{rows.map((row, index) =>
                <li key={row?.id ?? index}>{describeEntry(row)}</li>)}</ul> : <p>未安排</p>}
            </div>)}
        </div>
      </section>
    })}
    {diff.count > 0 && <details className={styles.comparisonAudit}>
      <summary>按课次编号比较 · {diff.count} 项</summary>
      {diff.changes.map((change) => {
        const key = entryKey(change.requirement_id, change.occurrence)
        const original = before.get(key)
        const current = after.get(key)
        const entry = current ?? original
        return <p key={key}><strong>{entry?.subject_name ?? '课程'} · {entry?.target_name ?? '班级'} · 第 {change.occurrence + 1} 次</strong>
          <br />{describeEntry(original)} → {describeEntry(current)}</p>
      })}
    </details>}
  </details>
}
