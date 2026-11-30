import { describe, expect, it } from 'vitest'
import type { Period, ScheduleEntry } from '../api/client'
import {
  activityMatchesObject,
  coveredPeriods,
  entriesForObject,
  issueEntryIds,
  locateIssueEntry,
  shouldClearUndoContext,
  type WorkbenchObject,
} from './WorkbenchPage'

const entry = (overrides: Partial<ScheduleEntry> = {}): ScheduleEntry => ({
  id: 'entry-1',
  requirement_id: 'requirement-1',
  occurrence: 0,
  day: 0,
  period_id: 'period-1',
  teacher_id: 'teacher-1',
  target_type: 'admin_class',
  target_id: 'class-1',
  room_id: 'room-1',
  walking_group_id: null,
  duration: 1,
  locked: false,
  revision: 1,
  manual_fields: [],
  ...overrides,
})

const periods = (ids: string[]): Period[] => ids.map((id, index) => ({
  id,
  term_id: 'term-1',
  schedule_config_id: 'config-1',
  day: 0,
  sequence: index,
  key: id,
  name: `第${index + 1}节`,
  starts_at: `${index + 8}:00`,
  ends_at: `${index + 9}:00`,
  profile_key: 'weekday',
  enabled: true,
  block_key: id,
  segment: 'lesson',
  kind: 'lesson',
  duration_minutes: 40,
  schedulable: true,
  start_mode: 'any',
  can_chain_next: true,
})) as unknown as Period[]

const object = (sourceMode: WorkbenchObject['sourceMode'], id = 'class-1'): WorkbenchObject => ({
  id,
  name: id,
  meta: '高一',
  badge: '班',
  sourceMode,
})

describe('Workbench helpers', () => {
  it('keeps combined object identity when selecting entries', () => {
    const admin = entry({ id: 'admin-entry', target_type: 'admin_class', target_id: 'shared-id' })
    const teacher = entry({ id: 'teacher-entry', target_type: 'teaching_class', target_id: 'shared-id' })

    expect(entriesForObject([admin, teacher], 'admin_class', 'shared-id')).toEqual([admin])
    expect(entriesForObject([admin, teacher], 'teaching_class', 'shared-id')).toEqual([teacher])
  })

  it('includes walking lessons only through actual administrative class membership', () => {
    const common = entry({ id: 'common', target_id: 'class-1' })
    const walking = entry({ id: 'walking', target_type: 'teaching_class', target_id: 'group-1' })
    const unrelated = entry({ id: 'unrelated', target_type: 'teaching_class', target_id: 'group-2' })
    const mapping = { 'class-1': ['group-1'], 'class-2': ['group-1', 'group-2'] }
    expect(entriesForObject([common, walking, unrelated], 'admin_class', 'class-1', mapping)).toEqual([common, walking])
    expect(entriesForObject([common, walking, unrelated], 'admin_class', 'class-2', mapping)).toEqual([walking, unrelated])
    expect(entriesForObject([common, walking, unrelated], 'teacher', 'teacher-1', mapping)).toEqual([common, walking, unrelated])
    expect(entriesForObject([walking], 'admin_class', 'class-1', {})).toEqual([])
  })

  it('expands a continuous lesson across all visible periods', () => {
    const result = coveredPeriods(
      entry({ duration: 2, period_id: 'period-2' }),
      { 0: periods(['period-1', 'period-2', 'period-3']) },
    )

    expect(result).toEqual([
      { periodId: 'period-2', coverageIndex: 0, coverageLength: 2 },
      { periodId: 'period-3', coverageIndex: 1, coverageLength: 2 },
    ])
  })

  it('maps rule entities back to affected entries for the problem filter', () => {
    const first = entry()
    const second = entry({ id: 'entry-2', requirement_id: 'requirement-2', teacher_id: 'teacher-2' })
    const issues = [{
      related_entities: [
        { type: 'rule', id: 'rule-1' },
        { type: 'teacher', id: 'teacher-2' },
      ],
    }, {
      related_entities: [{ type: 'course_requirement', id: 'requirement-1' }],
    }]

    expect(issueEntryIds(issues, [first, second])).toEqual(new Set(['entry-1', 'entry-2']))
    expect(locateIssueEntry(issues[0], [first, second])).toEqual(second)
  })

  it('shows a fixed activity only for its target or grade scope', () => {
    const activity = {
      id: 'activity-1',
      name: '年级活动',
      day: 0,
      period_id: 'period-1',
      target_ids: [],
      grade: '高一',
      display_mode: 'visible' as const,
    }

    expect(activityMatchesObject(activity, object('admin_class'))).toBe(true)
    expect(activityMatchesObject(activity, object('admin_class', 'class-2'))).toBe(true)
    expect(activityMatchesObject(activity, { ...object('teacher'), meta: '教师 · 语文' })).toBe(false)

    expect(activityMatchesObject({ ...activity, target_ids: ['class-1'] }, object('admin_class', 'class-2'))).toBe(false)
  })

  it('keeps undo available across revisions but clears it on version or term changes', () => {
    expect(shouldClearUndoContext('term-1|version-1', 'term-1|version-1')).toBe(false)
    expect(shouldClearUndoContext('term-1|version-1', 'term-1|version-2')).toBe(true)
    expect(shouldClearUndoContext('term-1|version-1', 'term-2|version-1')).toBe(true)
  })
})
