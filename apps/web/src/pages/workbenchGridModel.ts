import type { Period, ScheduleEntry } from '../api/client'

export type ScheduleActivity = {
  id: string
  name: string
  day: number
  period_id: string
  target_ids: string[]
  grade?: string | null
  display_mode: 'visible' | 'reserve_only'
}

export type ViewMode = 'combined' | 'admin_class' | 'teaching_class' | 'teacher' | 'room' | 'walking_group'

export type WorkbenchObject = {
  id: string
  name: string
  meta: string
  badge: string
  sourceMode: Exclude<ViewMode, 'combined'>
  gradeIds?: string[]
}

export function activityMatchesObject(activity: ScheduleActivity, object: WorkbenchObject, visibleTargetIds?: ReadonlySet<string>): boolean {
  if (activity.target_ids.length > 0) return activity.target_ids.includes(object.id) || activity.target_ids.some((id) => visibleTargetIds?.has(id))
  if (activity.grade) return Boolean(object.gradeIds?.includes(activity.grade) || object.meta.includes(activity.grade))
  return true
}

export function coveredPeriods(
  entry: ScheduleEntry,
  periodsByDay: Record<number, Period[]>,
): Array<{ periodId: string; coverageIndex: number; coverageLength: number }> {
  const periods = periodsByDay[entry.day] ?? []
  const start = periods.findIndex((period) => period.id === entry.period_id)
  if (start < 0) return [{ periodId: entry.period_id, coverageIndex: 0, coverageLength: Math.max(1, entry.duration) }]
  const coverageLength = Math.max(1, entry.duration)
  return periods.slice(start, start + coverageLength).map((period, coverageIndex) => ({
    periodId: period.id,
    coverageIndex,
    coverageLength,
  }))
}


export const targetTypeLabels: Record<string, string> = {
  admin_class: "行政班课程",
  teaching_class: "教学班课程",
}
