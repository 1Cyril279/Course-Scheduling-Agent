import WorkbenchQuickMove from './WorkbenchQuickMove'
import WorkbenchReplan, { type ReplanScope } from './WorkbenchReplan'
import { useWorkbenchCommand } from './useWorkbenchCommand'
import ScheduleQuality from '../components/ScheduleQuality'
import { useWriteIntent } from '../api/intent'
import WorkbenchGrid from './WorkbenchGrid'
import Inspector from './WorkbenchInspector'
import WorkbenchComparison from './WorkbenchComparison'
import { targetTypeLabels, type ViewMode, type WorkbenchObject } from './workbenchGridModel'
export { activityMatchesObject, coveredPeriods, type WorkbenchObject } from './workbenchGridModel'
import OwnScheduleExport from './OwnScheduleExport'
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  DndContext,
  PointerSensor,
  useSensor,
  useSensors,
  DragEndEvent,
  DragOverEvent,
  DragStartEvent,
} from '@dnd-kit/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Check,
  CircleAlert,
  Lock,
  PanelBottomClose,
  PanelBottomOpen,
  RefreshCw,
  Search,
  Undo2,
} from 'lucide-react'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import {
  api,
  type AdminClass,
  type LocalReplanPreview,
  type MovePreview,
  type Period,
  type PreservationMode,
  type Room,
  type ScheduleEntry,
  type ScheduleVersion,
  type Subject,
  type Teacher,
  type TeachingClass,
  type WalkingGroup,
} from '../api/client'
import { useAuth } from '../auth/AuthContext'
import QueryError from '../components/QueryError'
import { useTerm } from '../term/TermContext'
import page from './Page.module.css'
import styles from './WorkbenchPage.module.css'

type PendingDrop = {
  entry: ScheduleEntry
  day: number
  periodId: string
  occupied?: ScheduleEntry
  preview: MovePreview
}

type MovePreviewState = {
  entryId: string
  day: number
  periodId: string
  revision: number
  result: MovePreview
}

const days = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
const OBJECT_PAGE_SIZE = 12
const COMBINED_PAGE_SIZE = 4
const versionStateLabels: Record<string, string> = {
  draft: '草稿',
  editing: '编辑中',
  incomplete_draft: '待完善草稿',
  published: '已发布',
  archived: '已归档',
}
const viewModes: { key: ViewMode; label: string }[] = [
  { key: 'combined', label: '综合视图' },
  { key: 'admin_class', label: '行政班' },
  { key: 'teaching_class', label: '教学班' },
  { key: 'teacher', label: '教师' },
  { key: 'room', label: '教室' },
  { key: 'walking_group', label: '走班组' },
]
type RelatedEntity = { id?: string; type?: string }

type DisplayRecord = {
  id: string
  name?: string
  code?: string
  grade?: string
  subject_code?: string
  subject_id?: string | null
  room_type?: string | null
  capacity?: number
  class_type?: string
  weekly_lessons?: number
  weekly_capacity?: number
  weekly_occurrences?: number
  grade_ids?: string[]
}

type WorkbenchDisplayData = {
  admin_class_teaching_classes?: Record<string, string[]>
  teachers?: DisplayRecord[]
  rooms?: DisplayRecord[]
  admin_classes?: DisplayRecord[]
  teaching_classes?: DisplayRecord[]
  walking_groups?: DisplayRecord[]
  subjects?: DisplayRecord[]
  requirements?: DisplayRecord[]
  targets?: DisplayRecord[]
}

type EntryDisplayData = {
  teacher_name?: string | null
  room_name?: string | null
  target_name?: string | null
  subject_name?: string | null
  walking_group_name?: string | null
}

function entityList(issue: unknown): RelatedEntity[] {
  if (!issue || typeof issue !== 'object') return []
  const entities = (issue as { related_entities?: unknown }).related_entities
  return Array.isArray(entities)
    ? entities.filter((item): item is RelatedEntity => Boolean(item && typeof item === 'object'))
    : []
}

export function entriesForObject(
  entries: readonly ScheduleEntry[],
  mode: Exclude<ViewMode, 'combined'>,
  objectId: string,
  adminTeachingClasses: Readonly<Record<string, readonly string[]>> = {},
): ScheduleEntry[] {
  const teachingIds = new Set(adminTeachingClasses[objectId] ?? [])
  return entries.filter((entry) => {
    if (mode === 'admin_class') return (entry.target_type === 'admin_class' && entry.target_id === objectId)
      || (entry.target_type === 'teaching_class' && teachingIds.has(entry.target_id))
    if (mode === 'teaching_class') return entry.target_type === 'teaching_class' && entry.target_id === objectId
    if (mode === 'teacher') return entry.teacher_id === objectId
    if (mode === 'room') return entry.room_id === objectId
    if (mode === 'walking_group') return entry.walking_group_id === objectId
    return false
  })
}

export function entryMode(entry: ScheduleEntry): Exclude<ViewMode, 'combined'> {
  return entry.target_type === 'teaching_class' ? 'teaching_class' : 'admin_class'
}

export function issueEntryIds(
  issues: readonly unknown[],
  entries: readonly ScheduleEntry[],
): Set<string> {
  const result = new Set<string>()
  const addMatching = (entity: RelatedEntity) => {
    const id = entity.id ? String(entity.id) : ''
    if (!id) return
    const type = entity.type ?? ''
    for (const entry of entries) {
      const sameEntry = entry.id === id
      const sameRequirement = entry.requirement_id === id && ['course_requirement', 'requirement', 'course'].includes(type)
      const sameTeacher = entry.teacher_id === id && type === 'teacher'
      const sameRoom = entry.room_id === id && type === 'room'
      const sameTarget = entry.target_id === id && ['admin_class', 'teaching_class', 'class'].includes(type)
      const sameWalkingGroup = entry.walking_group_id === id && ['walking_group', 'walk_group'].includes(type)
      if (sameEntry || sameRequirement || sameTeacher || sameRoom || sameTarget || sameWalkingGroup) result.add(entry.id)
    }
  }
  issues.forEach((issue) => entityList(issue).forEach(addMatching))
  return result
}

export function locateIssueEntry(
  issue: unknown,
  entries: readonly ScheduleEntry[],
): ScheduleEntry | null {
  const entities = entityList(issue)
  for (const entity of entities) {
    const id = entity.id ? String(entity.id) : ''
    if (!id) continue
    const direct = entries.find((entry) => entry.id === id)
    if (direct) return direct
    const matches = issueEntryIds([issue], entries)
    const match = entries.find((entry) => matches.has(entry.id) && (
      entity.type === 'schedule_entry'
      || entity.type === 'course_requirement'
      || entity.type === 'requirement'
      || entity.type === 'course'
      || entity.type === 'teacher'
      || entity.type === 'room'
      || entity.type === 'admin_class'
      || entity.type === 'teaching_class'
      || entity.type === 'class'
      || entity.type === 'walking_group'
      || entity.type === 'walk_group'
    ))
    if (match) return match
  }
  return null
}

export function shouldClearUndoContext(previousKey: string, nextKey: string): boolean {
  return previousKey !== nextKey
}

export default function WorkbenchPage() {
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }))
  const { versionId } = useParams()
  const [searchParams] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { activeTerm } = useTerm()
  const { user } = useAuth()
  const hasEditPermission = Boolean(
    user?.permissions.includes('*') || user?.permissions.includes('schedule.edit'),
  )
  const hasRunPermission = Boolean(
    user?.permissions.includes('*') || user?.permissions.includes('schedule.run'),
  )
  const versions = useQuery({
    queryKey: ['versions', activeTerm?.id],
    queryFn: ({ signal }) => api.versions(activeTerm!.id),
    enabled: Boolean(activeTerm),
  })
  const resolvedId = versionId ?? versions.data?.[0]?.id
  useEffect(() => {
    if (!versions.isSuccess || versionId) return
    // An explicit version may have been created by a just-completed replan and
    // is not necessarily in the cached list yet. Only resolve the bare route.
    const target = versions.data[0]?.id
    if (target) navigate(`/workbench/${target}${location.search}`, { replace: true })
  }, [versionId, versions.data, versions.isSuccess, navigate, location.search])
  const version = useQuery({
    queryKey: ['version', resolvedId],
    queryFn: ({ signal }) => api.version(resolvedId!, signal),
    enabled: Boolean(resolvedId),
  })
  useEffect(() => {
    if (!versionId || !activeTerm || !version.data || version.data.term_id === activeTerm.id) return
    const target = versions.data?.[0]?.id
    navigate(target ? `/workbench/${target}${location.search}` : '/workbench', { replace: true })
  }, [versionId, version.data, activeTerm?.id, versions.data, navigate, location.search])
  const parentId = version.data?.parent_version_id
  const comparison = useQuery({
    queryKey: ['version-comparison', parentId, resolvedId, version.data?.revision],
    queryFn: async () => {
      const [base, diff] = await Promise.all([
        api.version(parentId!),
        api.versionDiff(parentId!, resolvedId!),
      ])
      return { base, diff }
    },
    enabled: Boolean(parentId && resolvedId && hasRunPermission),
  })
  const hasResolvedVersion = Boolean(resolvedId)
  const teachers = useQuery({ queryKey: ['teachers'], queryFn: () => api.list<Teacher>('teachers'), enabled: hasEditPermission && hasResolvedVersion })
  const rooms = useQuery({ queryKey: ['rooms'], queryFn: () => api.list<Room>('rooms'), enabled: hasEditPermission && hasResolvedVersion })
  const adminClasses = useQuery({ queryKey: ['admin-classes', activeTerm?.id], queryFn: () => api.list<AdminClass>('admin-classes', activeTerm?.id), enabled: Boolean(activeTerm) && hasEditPermission && hasResolvedVersion })
  const teachingClasses = useQuery({ queryKey: ['teaching-classes', activeTerm?.id], queryFn: () => api.list<TeachingClass>('teaching-classes', activeTerm?.id), enabled: Boolean(activeTerm) && hasEditPermission && hasResolvedVersion })
  const subjects = useQuery({ queryKey: ['subjects'], queryFn: () => api.list<Subject>('subjects'), enabled: hasEditPermission && hasResolvedVersion })
  const walkingGroups = useQuery({ queryKey: ['walking-groups', activeTerm?.id], queryFn: () => api.walkingGroups(activeTerm!.id), enabled: Boolean(activeTerm) && hasEditPermission && hasResolvedVersion })
  const scheduleConfig = useQuery({ queryKey: ['version-schedule-config', resolvedId], queryFn: () => api.versionScheduleConfig(resolvedId!), enabled: Boolean(resolvedId) })
  const currentConfigs = useQuery({ queryKey: ['schedule-configs', activeTerm?.id], queryFn: () => api.scheduleConfigs(activeTerm!.id), enabled: Boolean(activeTerm) && hasEditPermission && hasResolvedVersion })
  const periods = useQuery({ queryKey: ['schedule-config-periods', scheduleConfig.data?.id], queryFn: () => api.scheduleConfigPeriods(scheduleConfig.data!.id), enabled: Boolean(scheduleConfig.data) })
  const requirements = useQuery({ queryKey: ['course-requirements', activeTerm?.id], queryFn: () => api.list<Record<string, unknown>>('course-requirements', activeTerm?.id), enabled: Boolean(activeTerm) && hasEditPermission && hasResolvedVersion })
  const conflicts = useQuery({
    queryKey: ['conflicts', resolvedId],
    queryFn: () => api.conflicts(resolvedId!),
    enabled: Boolean(resolvedId) && hasEditPermission,
  })
  // Readiness is the term-level gate; the version conflicts above only describe
  // this draft. Both matter, so the tray shows each.
  const readiness = useQuery({
    queryKey: ['prechecks', activeTerm?.id],
    queryFn: () => api.prechecks(activeTerm!.id),
    enabled: Boolean(activeTerm) && hasEditPermission && hasResolvedVersion,
  })

  const [viewMode, setViewMode] = useState<ViewMode>(() => {
    const requested = searchParams.get('view') as ViewMode | null
    return requested && viewModes.some((item) => item.key === requested) ? requested : 'combined'
  })
  const [viewMenuOpen, setViewMenuOpen] = useState(false)
  const [selectedObjectId, setSelectedObjectId] = useState<string | null>(
    () => searchParams.get('object'),
  )
  const [objectSearch, setObjectSearch] = useState('')
  const [problemsOnly, setProblemsOnly] = useState(false)
  const [gradeFilter, setGradeFilter] = useState('')
  const [objectPage, setObjectPage] = useState(0)
  const [combinedPage, setCombinedPage] = useState(0)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [selectedCard, setSelectedCard] = useState<string | null>(null)
  const [quickMove, setQuickMove] = useState<{
    entryId: string; opener: HTMLButtonElement
  } | null>(null)
  const [draggedId, setDraggedId] = useState<string | null>(null)
  const [preview, setPreview] = useState<MovePreview | null>(null)
  const [previewTarget, setPreviewTarget] = useState<MovePreviewState | null>(null)
  const [previewPending, setPreviewPending] = useState(false)
  const [pending, setPending] = useState<PendingDrop | null>(null)
  const [swapChoice, setSwapChoice] = useState<PendingDrop | null>(null)
  const [swapPreviewPending, setSwapPreviewPending] = useState(false)
  const [trayOpen, setTrayOpen] = useState(true)
  const [lastCommand, setLastCommand] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [replanOpen, setReplanOpen] = useState(false)
  const [replanScope, setReplanScope] = useState<ReplanScope>('class')
  const [replanObjectId, setReplanObjectId] = useState('')
  const [preservationMode, setPreservationMode] = useState<PreservationMode | ''>('')
  const [replanPreview, setReplanPreview] = useState<LocalReplanPreview | null>(null)
  const [replanPreviewMode, setReplanPreviewMode] = useState<PreservationMode | ''>('')
  const [replanPreviewPending, setReplanPreviewPending] = useState(false)
  const [replanSubmitting, setReplanSubmitting] = useState(false)
  const [replanJobId, setReplanJobId] = useState<string | null>(null)
  const lastTarget = useRef('')
  const previewToken = useRef(0)
  const previewController = useRef<AbortController | null>(null)
  useEffect(() => () => previewController.current?.abort(), [resolvedId, version.data?.revision])
  const previewFlight = useRef<{ key: string; revision: number; promise: Promise<MovePreview> } | null>(null)
  const previewTargetRef = useRef<MovePreviewState | null>(null)
  const versionIdentity = useRef('')
  const replanPreviewToken = useRef(0)
  const replanController = useRef<AbortController | null>(null)
  useEffect(() => () => replanController.current?.abort(), [resolvedId, version.data?.revision])
  const clearReplanPreview = () => {
    replanPreviewToken.current += 1
    replanController.current?.abort()
    setReplanPreview(null)
    setReplanPreviewMode('')
    setReplanPreviewPending(false)
  }

  const data = version.data
  versionIdentity.current = `${data?.id ?? ''}:${data?.revision ?? ''}`
  const editable = Boolean(
    data
      && hasEditPermission
      && ['editing', 'draft', 'incomplete_draft'].includes(data.state),
  )
  const entries = useMemo(() => data?.entries ?? [], [data])
  const displayData = useMemo(() => {
    const source = data as (ScheduleVersion & { display?: WorkbenchDisplayData; display_metadata?: WorkbenchDisplayData }) | undefined
    return source?.display_metadata ?? source?.display ?? {}
  }, [data])
  // Teacher accounts cannot call the school-wide reference endpoints. The
  // version response may provide a permission-filtered display payload; the
  // normal admin queries remain preferred when available.
  const teacherRows = (teachers.data ?? displayData.teachers ?? []) as Teacher[]
  const roomRows = (rooms.data ?? displayData.rooms ?? []) as Room[]
  const adminClassRows = (adminClasses.data ?? displayData.admin_classes ?? []) as AdminClass[]
  const teachingClassRows = (teachingClasses.data ?? displayData.teaching_classes ?? []) as TeachingClass[]
  const walkingGroupRows = (walkingGroups.data ?? displayData.walking_groups ?? []) as WalkingGroup[]
  const subjectRows = (subjects.data ?? displayData.subjects ?? []) as Subject[]
  const requirementRows = (requirements.data ?? displayData.requirements ?? []) as Array<Record<string, unknown>>
  const teacherMap = useMemo(() => ({
    ...(user?.teacher_id ? { [user.teacher_id]: user.display_name || '当前教师' } : {}),
    ...Object.fromEntries(teacherRows.map((item) => [item.id, item.name])),
    ...Object.fromEntries(entries.flatMap((item) => {
      const name = (item as ScheduleEntry & EntryDisplayData).teacher_name
      return name ? [[item.teacher_id, name] as [string, string]] : []
    })),
  }), [teacherRows, entries, user?.display_name, user?.teacher_id])
  const roomMap = useMemo(() => ({
    ...Object.fromEntries(roomRows.map((item) => [item.id, item.name])),
    ...Object.fromEntries(entries.flatMap((item) => {
      const name = (item as ScheduleEntry & EntryDisplayData).room_name
      return item.room_id && name ? [[item.room_id, name] as [string, string]] : []
    })),
  }), [roomRows, entries])
  const targetMap = useMemo(() => Object.fromEntries([
    ...adminClassRows,
    ...teachingClassRows,
    ...(displayData.targets ?? []),
    ...entries.flatMap((item) => {
      const name = (item as ScheduleEntry & EntryDisplayData).target_name
      return name ? [{ id: item.target_id, name }] : []
    }),
  ].map((item) => [item.id, item.name ?? item.id])), [adminClassRows, teachingClassRows, displayData.targets, entries])
  const subjectMap = useMemo(() => Object.fromEntries(subjectRows.map((item) => [item.id, item.name])), [subjectRows])
  const requirementMap = useMemo(() => Object.fromEntries(requirementRows.map((item) => [String(item.id), item])), [requirementRows])
  const subjectOf = (entry: ScheduleEntry) =>
    (entry as ScheduleEntry & EntryDisplayData).subject_name
      ?? subjectMap[String(requirementMap[entry.requirement_id]?.subject_id)]
      ?? '课程'
  const teacherOf = (entry: ScheduleEntry) =>
    (entry as ScheduleEntry & EntryDisplayData).teacher_name
      ?? teacherMap[entry.teacher_id]
      ?? (entry.teacher_id === user?.teacher_id ? user.display_name : '教师未匹配')
  const roomOf = (entry: ScheduleEntry) =>
    entry.room_id
      ? (entry as ScheduleEntry & EntryDisplayData).room_name ?? roomMap[entry.room_id] ?? '教室待补充'
      : '未分配'

  const writeWorkbenchState = (nextView: ViewMode, nextObjectId: string | null) => {
    const next = new URLSearchParams(location.search)
    next.set('view', nextView)
    if (nextObjectId) next.set('object', nextObjectId)
    else next.delete('object')
    const query = next.toString()
    navigate(`${location.pathname}${query ? `?${query}` : ''}`, { replace: true })
  }

  // Global search and browser navigation can change the query string while the
  // workbench stays mounted. Keep the local controls in lockstep with that URL.
  useEffect(() => {
    const requested = new URLSearchParams(location.search)
    const requestedView = requested.get('view') as ViewMode | null
    const nextView = requestedView && viewModes.some((item) => item.key === requestedView)
      ? requestedView
      : 'combined'
    const nextObject = requested.get('object')
    setViewMode((current) => current === nextView ? current : nextView)
    setSelectedObjectId((current) => current === nextObject ? current : nextObject)
  }, [location.search])

  // Switching view, term or version must drop every pending UI decision. The
  // first render is skipped so a deep link (?view=&object=) survives.
  const resetKey = `${viewMode}|${activeTerm?.id ?? ''}|${resolvedId ?? ''}`
  const lastResetKey = useRef(resetKey)
  useEffect(() => {
    if (lastResetKey.current === resetKey) return
    lastResetKey.current = resetKey
    setSelectedObjectId(new URLSearchParams(location.search).get('object'))
    setObjectPage(0)
    setCombinedPage(0)
    setObjectSearch('')
    setProblemsOnly(false)
    setSelectedId(null)
    setSelectedCard(null)
    setQuickMove(null)
    setPreview(null)
    setPreviewTarget(null)
    setPreviewPending(false)
    setPending(null)
    setSwapChoice(null)
    setSwapPreviewPending(false)
    setReplanPreview(null)
    setReplanPreviewMode('')
    setPreservationMode('')
    setReplanPreviewPending(false)
    setReplanJobId(null)
    replanPreviewToken.current += 1
  }, [resetKey, location.search])
  useEffect(() => {
    setSelectedId(null)
    setSelectedCard(null)
    setQuickMove(null)
    setPreview(null)
    setPreviewTarget(null)
    setPreviewPending(false)
    setPending(null)
    setSwapChoice(null)
    setReplanPreview(null)
    setReplanPreviewMode('')
    setPreservationMode('')
    setReplanPreviewPending(false)
    replanPreviewToken.current += 1
  }, [data?.id])
  const commandContextKey = `${activeTerm?.id ?? ''}|${resolvedId ?? ''}`
  const lastCommandContextKey = useRef(commandContextKey)
  useEffect(() => {
    if (!shouldClearUndoContext(lastCommandContextKey.current, commandContextKey)) return
    lastCommandContextKey.current = commandContextKey
    setLastCommand(resolvedId ? window.sessionStorage.getItem(`workbench-undo:${resolvedId}`) : null)
  }, [commandContextKey, resolvedId])
  useEffect(() => {
    setLastCommand(resolvedId ? window.sessionStorage.getItem(`workbench-undo:${resolvedId}`) : null)
  }, [resolvedId])

  const objectsByMode = useMemo<Record<ViewMode, WorkbenchObject[]>>(() => {
    const roomsList = roomRows.map((item) => ({
      id: item.id, name: item.name, meta: `${item.room_type ?? '教室'} · ${item.capacity ?? '—'}人`, badge: '室', sourceMode: 'room' as const,
    }))
    const targetGradeMap = new Map<string, string>([
      ...adminClassRows.map((item) => [item.id, item.grade] as [string, string]),
      ...teachingClassRows.map((item) => [item.id, item.grade] as [string, string]),
      ...(displayData.targets ?? []).filter((item) => item.grade).map((item) => [item.id, item.grade as string] as [string, string]),
    ])
    const teacherGrades = (teacherId: string, declared: string[] = []) => [...new Set([
      ...declared,
      ...entries.filter((item) => item.teacher_id === teacherId).map((item) => targetGradeMap.get(item.target_id)).filter((item): item is string => Boolean(item)),
    ])]
    const teacherFallback = user?.role === 'teacher' && user.teacher_id && !teacherRows.some((item) => item.id === user.teacher_id)
      ? [{ id: user.teacher_id, name: user.display_name || '我的课表', meta: '教师 · 仅本人', badge: '师', sourceMode: 'teacher' as const, gradeIds: teacherGrades(user.teacher_id) }]
      : []
    return {
      combined: [
        ...adminClassRows.map((item) => ({ id: item.id, name: item.name, meta: item.grade, badge: '班', sourceMode: 'admin_class' as const, gradeIds: [item.grade] })),
        ...teachingClassRows.map((item) => ({ id: item.id, name: item.name, meta: `${item.grade} · 教学班`, badge: '教', sourceMode: 'teaching_class' as const, gradeIds: [item.grade] })),
        ...teacherRows.map((item) => ({ id: item.id, name: item.name, meta: `教师 · ${item.subject_code ?? '—'}`, badge: '师', sourceMode: 'teacher' as const, gradeIds: teacherGrades(item.id, item.grade_ids) })),
        ...teacherFallback,
        ...roomsList,
        ...walkingGroupRows.map((item) => ({ id: item.id, name: item.name || item.code, meta: `${item.grade} · 走班组`, badge: '组', sourceMode: 'walking_group' as const, gradeIds: [item.grade] })),
      ],
      admin_class: adminClassRows.map((item) => ({ id: item.id, name: item.name, meta: `${item.grade} · ${item.class_type ?? '行政班'}`, badge: '班', sourceMode: 'admin_class' as const, gradeIds: [item.grade] })),
      teaching_class: teachingClassRows.map((item) => ({ id: item.id, name: item.name, meta: `${item.grade} · 周${item.weekly_lessons ?? '—'}节`, badge: '教', sourceMode: 'teaching_class' as const, gradeIds: [item.grade] })),
      teacher: [
        ...teacherRows.map((item) => ({ id: item.id, name: item.name, meta: `${item.subject_code ?? '—'} · 周上限 ${item.weekly_capacity || '未设'}`, badge: '师', sourceMode: 'teacher' as const, gradeIds: teacherGrades(item.id, item.grade_ids) })),
        ...teacherFallback,
      ],
      room: roomsList,
      walking_group: walkingGroupRows.map((item) => ({ id: item.id, name: item.name || item.code, meta: `${item.grade} · 每周${item.weekly_occurrences ?? '—'}次`, badge: '组', sourceMode: 'walking_group' as const, gradeIds: [item.grade] })),
    }
  }, [adminClassRows, teachingClassRows, teacherRows, roomRows, walkingGroupRows, user?.display_name, user?.role, user?.teacher_id])

  const adminTeachingClasses = displayData.admin_class_teaching_classes ?? {}
  const entriesForWorkbenchObject = (object: WorkbenchObject) => entriesForObject(entries, object.sourceMode, object.id, adminTeachingClasses)

  // Keep both the object IDs and the affected entry IDs. Validation issues may
  // point at a rule, teacher, room, or requirement instead of an entry.
  const problemEntryIds = useMemo(
    () => issueEntryIds(conflicts.data?.issues ?? [], entries),
    [conflicts.data, entries],
  )
  const conflictLevelByEntry = useMemo(() => {
    const levels = new Map<string, 'hard' | 'soft'>()
    for (const issue of conflicts.data?.issues ?? []) {
      const level = (issue as { level?: string }).level
      const severity = level === 'warning' || level === 'soft' ? 'soft' : 'hard'
      for (const entryId of issueEntryIds([issue], entries)) {
        if (severity === 'hard' || !levels.has(entryId)) levels.set(entryId, severity)
      }
    }
    return levels
  }, [conflicts.data, entries])
  const problemObjectIds = useMemo(() => {
    const result = new Set<string>()
    for (const issue of conflicts.data?.issues ?? []) {
      for (const entity of entityList(issue)) {
        if (entity.id) result.add(String(entity.id))
      }
    }
    for (const entry of entries) {
      if (!problemEntryIds.has(entry.id)) continue
      result.add(entry.teacher_id)
      result.add(entry.target_id)
      if (entry.room_id) result.add(entry.room_id)
      if (entry.walking_group_id) result.add(entry.walking_group_id)
    }
    return result
  }, [conflicts.data, entries, problemEntryIds])

  const grades = useMemo(
    () => [...new Set([...adminClassRows, ...teachingClassRows].map((item) => item.grade))].filter(Boolean).sort(),
    [adminClassRows, teachingClassRows],
  )

  const visibleObjects = useMemo(() => {
    const needle = objectSearch.trim().toLowerCase()
    return objectsByMode[viewMode].filter((item) => {
      if (needle && !item.name.toLowerCase().includes(needle)) return false
      if (gradeFilter && !item.meta.includes(gradeFilter)) return false
      if (problemsOnly && !problemObjectIds.has(item.id) && !entriesForWorkbenchObject(item).some((entry) => problemEntryIds.has(entry.id))) return false
      return true
    })
  }, [objectsByMode, viewMode, objectSearch, gradeFilter, problemsOnly, problemObjectIds, problemEntryIds])

  const objectPageCount = Math.max(1, Math.ceil(visibleObjects.length / OBJECT_PAGE_SIZE))
  const safeObjectPage = Math.min(objectPage, objectPageCount - 1)
  const pagedObjects = visibleObjects.slice(safeObjectPage * OBJECT_PAGE_SIZE, (safeObjectPage + 1) * OBJECT_PAGE_SIZE)

  // Default to the first object that actually has courses, so the grid is not
  // empty by accident when the list starts with an unused class.
  const effectiveObjectId = useMemo(() => {
    if (viewMode === 'combined') return null
    if (selectedObjectId && visibleObjects.some((item) => item.id === selectedObjectId)) return selectedObjectId
    const withEntries = visibleObjects.find((item) => entriesForWorkbenchObject(item).some((entry) => !problemsOnly || problemEntryIds.has(entry.id)))
    return withEntries?.id ?? visibleObjects[0]?.id ?? null
  }, [viewMode, selectedObjectId, visibleObjects, entriesForWorkbenchObject, problemsOnly, problemEntryIds])

  const gridEntries = useMemo(
    () => {
      const base = viewMode === 'combined' || !effectiveObjectId
        ? entries
        : entriesForObject(entries, viewMode, effectiveObjectId, adminTeachingClasses)
      return problemsOnly ? base.filter((entry) => problemEntryIds.has(entry.id)) : base
    },
    [viewMode, effectiveObjectId, entries, problemsOnly, problemEntryIds, adminTeachingClasses],
  )

  useEffect(() => { setSelectedId(null); setPreview(null); setPreviewTarget(null) }, [effectiveObjectId])

  const selected = gridEntries.find((entry) => entry.id === selectedId) ?? gridEntries[0] ?? null

  useEffect(() => {
    if (!selectedId || typeof document === 'undefined') return
    const timer = window.setTimeout(() => {
      const node = Array.from(document.querySelectorAll<HTMLElement>('[data-entry-id]'))
        .find((item) => item.dataset.entryId === selectedId)
      node?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    }, 0)
    return () => window.clearTimeout(timer)
  }, [selectedId, viewMode, effectiveObjectId, gridEntries])

  const submitReplan = useWriteIntent()
  const resetMoveDialogs = () => {
    setPending(null)
    setSwapChoice(null)
    setPreview(null)
    setPreviewTarget(null)
    setPreviewPending(false)
  }
  const command = useWorkbenchCommand(activeTerm?.id, (id, { versionId, payload }) => {
    if (versionId !== data?.id) return
    setLastCommand(payload.command_type === 'Undo' ? null : id)
    resetMoveDialogs()
    setMessage('课表修改已保存。')
    window.setTimeout(() => setMessage(''), 2200)
  }, (message) => {
    resetMoveDialogs()
    setMessage(message)
  })

  const strategyDecision = useMutation({
    mutationFn: (decision: 'accept' | 'manual') => {
      const review = conflicts.data?.strategy_review ?? data?.strategy_review
      if (!data || !review?.validation_digest) throw new Error('当前策略校验已过期，请刷新后重试。')
      return api.strategyDecision(data.id, {
        expected_revision: review.version_revision ?? data.revision,
        validation_digest: review.validation_digest,
        decision,
      })
    },
    onSuccess: async (result) => {
      queryClient.setQueryData<ScheduleVersion>(['version', result.version_id], (current) => current
        ? { ...current, revision: result.revision, strategy_review: result.strategy_review }
        : current)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['version', result.version_id] }),
        queryClient.invalidateQueries({ queryKey: ['conflicts', result.version_id] }),
        queryClient.invalidateQueries({ queryKey: ['versions', activeTerm?.id] }),
      ])
      setMessage(result.strategy_review.status === 'accepted' ? '已接受当前软约束取舍。' : '已转交人工处理；完成处理前不可发布。')
      window.setTimeout(() => setMessage(''), 2800)
    },
    onError: (reason: Error) => setMessage(reason.message || '策略决定保存失败'),
  })

  const sendCommand = (type: string, payload: Record<string, unknown>, allowConflictingDraft = false) => {
    if (!data || !editable || command.isPending) return
    command.mutate({ versionId: data.id, payload: {
      command_type: type,
      expected_revision: data.revision,
      payload,
      allow_conflicting_draft: allowConflictingDraft
        && ['MoveSession', 'SwapSessions', 'ChangeRoom', 'ChangeTeacher', 'MoveWalkingGroup'].includes(type),
    } })
  }

  const stageDrop = (entry: ScheduleEntry, day: number, periodId: string, result: MovePreview) => {
    const drop: PendingDrop = { entry, day, periodId, preview: result }
    const occupantId = result.occupants[0]?.entry_id
    const occupied = occupantId ? entries.find((item) => item.id === occupantId) : undefined
    if (result.requires_swap_choice || occupied) {
      setSwapChoice({ ...drop, occupied })
      return
    }
    setPending(drop)
  }

  const saveMoveAsConflict = (drop: PendingDrop) => {
    setSwapChoice(null)
    setPending(null)
    sendCommand(drop.entry.walking_group_id ? 'MoveWalkingGroup' : 'MoveSession', {
      entry_id: drop.entry.id,
      day: drop.day,
      period_id: drop.periodId,
    }, true)
  }

  const saveSwapAsConflict = (drop: PendingDrop) => {
    if (!drop.occupied) return
    setPending(null)
    sendCommand('SwapSessions', { entry_id: drop.entry.id, swap_entry_id: drop.occupied.id }, true)
  }

  const closeSwapChoice = () => {
    setSwapChoice(null)
  }

  const previewMove = (versionId: string, payload: unknown) => {
    previewController.current?.abort()
    const controller = new AbortController()
    previewController.current = controller
    return api.previewMove(versionId, payload, controller.signal)
  }

  const inspectMove = async (entry: ScheduleEntry, day: number, periodId: string) => {
    if (!data || !editable || command.isPending) return
    const expectedIdentity = `${data.id}:${data.revision}`
    const token = ++previewToken.current
    try {
      const result = await previewMove(data.id, {
        entry_id: entry.id,
        day,
        period_id: periodId,
        expected_revision: data.revision,
      })
      if (token !== previewToken.current) return
      if (versionIdentity.current !== expectedIdentity) {
        setMessage('课表版本已变化，请重新选择目标时段。')
        return
      }
      stageDrop(entry, day, periodId, result)
    } catch (reason) {
      if (token === previewToken.current) setMessage(reason instanceof Error ? reason.message : '无法检查目标时段')
    }
  }

  const inspectSwap = async (entry: ScheduleEntry, swapEntryId: string) => {
    if (!data || !editable || command.isPending) return
    const occupied = entries.find((item) => item.id === swapEntryId)
    if (!occupied) { setMessage('交换课程已不在当前版本中，请刷新后重试。'); return }
    if (occupied.locked) { setMessage('目标课程已锁定，不能作为交换对象。'); return }
    try {
      const result = await previewMove(data.id, {
        entry_id: entry.id,
        day: occupied.day,
        period_id: occupied.period_id,
        swap_entry_id: occupied.id,
        expected_revision: data.revision,
      })
      setPending({ entry, day: occupied.day, periodId: occupied.period_id, occupied, preview: result })
    } catch (reason) {
      setMessage(reason instanceof Error ? reason.message : '交换预检失败')
    }
  }

  const handleOver = async ({ active, over }: DragOverEvent) => {
    if (!data || !editable || !over || over.data.current?.kind !== 'cell') return
    const key = `${active.id}:${over.id}`
    if (lastTarget.current === key) return
    lastTarget.current = key
    const { day, periodId } = over.data.current as { day: number; periodId: string }
    const entryId = String(active.data.current?.entryId)
    const token = ++previewToken.current
    setPreview(null)
    setPreviewTarget(null)
    previewTargetRef.current = null
    setPreviewPending(true)
    try {
      const promise = previewMove(data.id, {
        entry_id: entryId,
        day,
        period_id: periodId,
        expected_revision: data.revision,
      })
      previewFlight.current = { key, revision: data.revision, promise }
      const result = await promise
      // A slower earlier preview must not overwrite the latest target.
      if (token === previewToken.current) {
        previewTargetRef.current = { entryId, day, periodId, revision: data.revision, result }
        setPreview(result)
        setPreviewTarget(previewTargetRef.current)
        setPreviewPending(false)
      }
    } catch (reason) {
      if (token === previewToken.current) {
        lastTarget.current = ''
        setPreview(null)
        setPreviewTarget(null)
        setPreviewPending(false)
        setMessage(reason instanceof Error ? reason.message : '无法检查目标时段')
      }
    }
  }
  const handleEnd = async ({ active, over }: DragEndEvent) => {
    const targetId = over ? String(over.id) : ''
    const { day, periodId } = (over?.data.current ?? {}) as { day: number; periodId: string }
    const entryId = String(active.data.current?.entryId)
    setDraggedId(null); lastTarget.current = ''
    if (!data || !editable || !over || over.data.current?.kind !== 'cell') {
      previewController.current?.abort()
      if (over == null) setMessage('未放到有效课程时段，课程位置保持原样。')
      previewToken.current += 1
      previewFlight.current = null
      previewTargetRef.current = null
      setPreview(null); setPreviewTarget(null)
      setPreviewPending(false)
      return
    }
    const entry = entries.find((item) => item.id === entryId)
    if (!entry) { setPreview(null); setPreviewTarget(null); setPreviewPending(false); return }
    const key = `${active.id}:${targetId}`
    const expectedIdentity = `${data.id}:${data.revision}`
    let targetPreview = previewTargetRef.current
    try {
      if (!targetPreview || targetPreview.entryId !== entryId || targetPreview.day !== day
        || targetPreview.periodId !== periodId || targetPreview.revision !== data.revision) {
        const flight = previewFlight.current
        const result = flight?.key === key && flight.revision === data.revision
          ? await flight.promise
          : await previewMove(data.id, {
            entry_id: entryId, day, period_id: periodId, expected_revision: data.revision,
          })
        targetPreview = { entryId, day, periodId, revision: data.revision, result }
      }
    } catch (reason) {
      setMessage(reason instanceof Error ? reason.message : '无法检查目标时段')
      setPreview(null); setPreviewTarget(null); setPreviewPending(false)
      return
    }
    previewToken.current += 1
    previewFlight.current = null
    previewTargetRef.current = null
    setPreviewPending(false)
    if (versionIdentity.current !== expectedIdentity) {
      setMessage('课表版本已变化，请重新拖动。')
      setPreview(null); setPreviewTarget(null)
      return
    }
    const result = targetPreview.result
    setPreview(null); setPreviewTarget(null)
    if (result.level === 'ok' && !result.requires_swap_choice && !result.occupants.length) {
      sendDrop({ entry, day, periodId, preview: result })
      return
    }
    stageDrop(entry, day, periodId, result)
  }
  const sendDrop = (drop: PendingDrop, allowConflictingDraft = false) => {
    if (drop.occupied) sendCommand('SwapSessions', { entry_id: drop.entry.id, swap_entry_id: drop.occupied.id }, allowConflictingDraft)
    else sendCommand(drop.entry.walking_group_id ? 'MoveWalkingGroup' : 'MoveSession', { entry_id: drop.entry.id, day: drop.day, period_id: drop.periodId }, allowConflictingDraft)
  }

  const chooseSwap = async (occupantId: string) => {
    if (!data || !swapChoice || swapPreviewPending) return
    const occupantEntry = entries.find((item) => item.id === occupantId)
    if (!occupantEntry) {
      setMessage('交换课程已不在当前版本中，请刷新后重试。')
      return
    }
    const occupant = swapChoice.preview.occupants.find((item) => item.entry_id === occupantId)
    if (occupant?.locked) {
      setMessage('目标课程已锁定，不能作为交换对象。')
      return
    }
    setSwapPreviewPending(true)
    try {
      const result = await previewMove(data.id, {
        entry_id: swapChoice.entry.id,
        day: swapChoice.day,
        period_id: swapChoice.periodId,
        swap_entry_id: occupantId,
        expected_revision: data.revision,
      })
      setPending({ ...swapChoice, occupied: occupantEntry, preview: result })
      setSwapChoice(null)
    } catch (reason) {
      setMessage(reason instanceof Error ? reason.message : '交换预检失败')
    } finally {
      setSwapPreviewPending(false)
    }
  }

  const runReplanPreview = async () => {
    if (!data || !replanObjectId || !preservationMode) return
    const token = ++replanPreviewToken.current
    replanController.current?.abort()
    const controller = new AbortController()
    replanController.current = controller
    setReplanPreview(null)
    setReplanPreviewPending(true)
    try {
      const result = await api.localReplanPreview(data.id, {
        scope: replanScope,
        object_id: replanObjectId,
        expected_revision: data.revision,
        preservation_mode: preservationMode,
      }, controller.signal)
      if (token === replanPreviewToken.current) {
        setReplanPreview(result)
        setReplanPreviewMode(preservationMode)
      }
    } catch (reason) {
      if (token === replanPreviewToken.current) setMessage(reason instanceof Error ? reason.message : '局部重排预览失败')
    } finally {
      if (token === replanPreviewToken.current) setReplanPreviewPending(false)
    }
  }
  const runReplan = async () => {
    if (!data || !replanObjectId || replanSubmitting || replanPreviewPending) return
    const previewMatches = Boolean(
      replanPreview
      && replanPreview.scope === replanScope
      && replanPreview.object_id === replanObjectId
      && replanPreview.revision === data.revision
      && replanPreviewMode === preservationMode
      && replanPreview.impact.courses > 0,
    )
    if (!previewMatches) {
      setMessage('请先完成当前范围的影响预览；没有课程受影响时不能执行重排。')
      return
    }
    setReplanSubmitting(true)
    try {
      const versionId = data.id
      const payload = {
        scope: replanScope,
        object_id: replanObjectId,
        expected_revision: data.revision,
        preservation_mode: preservationMode,
      }
      const job = await submitReplan({ versionId, payload }, (key) => api.localReplan(versionId, payload, key))
      setReplanJobId(job.id)
      setMessage('局部重排任务已提交，正在后台计算。')
    } catch (reason) {
      setMessage(reason instanceof Error ? reason.message : '局部重排提交失败')
    } finally {
      setReplanSubmitting(false)
    }
  }
  const replanJob = useQuery({
    queryKey: ['replan-job', replanJobId],
    queryFn: ({ signal }) => api.job(replanJobId!, signal),
    enabled: Boolean(replanJobId),
    refetchInterval: (query) => {
      const status = query.state.data?.status
      return status && ['completed', 'failed', 'cancelled'].includes(status) ? false : 1500
    },
  })
  useEffect(() => {
    const job = replanJob.data
    if (!job) return
    if (job.status === 'completed') {
      setReplanJobId(null)
      setReplanOpen(false)
      setMessage(`局部重排完成，已生成新的草稿（原版本未被修改）。`)
      void queryClient.invalidateQueries({ queryKey: ['versions', activeTerm?.id] })
      if (job.result_version_id) navigate(`/workbench/${job.result_version_id}`)
    } else if (job.status === 'failed' || job.status === 'cancelled') {
      setReplanJobId(null)
      setMessage(`局部重排${job.status === 'failed' ? '失败' : '已取消'}：${job.error?.title ?? job.stage ?? ''}`)
    }
  }, [replanJob.data, activeTerm?.id, navigate, queryClient])

  if (user?.role === 'teacher' && !user.teacher_id) return <div className="page"><div className="panel empty"><strong>教师档案尚未绑定</strong><p>请联系系统管理员将当前账号绑定到教师档案；绑定前课表保持为空。</p></div></div>
  if (!resolvedId && versions.isLoading) return <div className="page skeleton" />
  if (versions.error) return <div className="page"><QueryError error={versions.error} title="课表版本列表加载失败" onRetry={() => void versions.refetch()} /></div>
  if (!resolvedId) return <div className="page"><div className="panel empty"><strong>还没有课表版本</strong><p>前往自动排课创建第一份草稿。</p></div></div>
  if (version.isLoading || scheduleConfig.isLoading) return <div className="page skeleton" />
  if (version.error) return <div className="page"><QueryError error={version.error} title="课表版本加载失败" onRetry={() => void version.refetch()} /></div>
  if (scheduleConfig.error) return <div className="page"><QueryError error={scheduleConfig.error} title="课表作息快照加载失败" onRetry={() => void scheduleConfig.refetch()} /></div>
  if (!data) return <div className="page"><QueryError error={new Error('课表版本没有返回有效数据')} title="课表版本不可用" /></div>

  const assignments = scheduleConfig.data?.definition.assignments.filter((item) => item.enabled) ?? []
  const visibleDays = assignments.map((item) => item.day)
  const periodsByProfile = (periods.data ?? []).reduce<Record<string, Period[]>>((result, item) => {
    const key = (item as unknown as { profile_key: string }).profile_key
    result[key] = [...(result[key] ?? []), item]
    return result
  }, {})
  const periodsByDay = Object.fromEntries(assignments.map((item) => [item.day, periodsByProfile[item.profile_key] ?? []])) as Record<number, Period[]>
  const maxPeriods = Math.max(0, ...visibleDays.map((day) => periodsByDay[day]?.length ?? 0))
  const latestPublishedConfig = currentConfigs.data?.find((item) => item.state === 'published')
  const scheduleOutdated = Boolean(
    editable
    && latestPublishedConfig
    && scheduleConfig.data
    && latestPublishedConfig.id !== scheduleConfig.data.id,
  )
  const referenceError = teachers.error
    ?? rooms.error
    ?? adminClasses.error
    ?? teachingClasses.error
    ?? subjects.error
    ?? walkingGroups.error
    ?? currentConfigs.error
    ?? periods.error
    ?? requirements.error
    ?? conflicts.error
    ?? readiness.error
  const readinessIssues = readiness.data?.issues ?? []
  const heading = viewMode === 'combined'
    ? '综合视图'
    : visibleObjects.find((item) => item.id === effectiveObjectId)?.name ?? '全校课表'
  const pagedCombined = visibleObjects.slice(combinedPage * COMBINED_PAGE_SIZE, (combinedPage + 1) * COMBINED_PAGE_SIZE)
  const combinedPageCount = Math.max(1, Math.ceil(visibleObjects.length / COMBINED_PAGE_SIZE))
  const courseReplanObjects = [...new Map(entries.map((entry) => [entry.requirement_id, entry])).values()].map((entry) => ({
    id: entry.requirement_id,
    name: `${subjectOf(entry)} · ${targetMap[entry.target_id] ?? entry.target_id}`,
    meta: `${targetTypeLabels[entry.target_type] ?? '课程'} · ${entry.duration > 1 ? `连堂${entry.duration}节` : '单节'}`,
    badge: '课',
    sourceMode: entryMode(entry),
  }))
  const classReplanObjects = [...objectsByMode.admin_class, ...objectsByMode.teaching_class]
  const replanObjects = {
    course: courseReplanObjects,
    class: classReplanObjects,
    teacher: objectsByMode.teacher,
    room: objectsByMode.room,
    walking_group: objectsByMode.walking_group,
  }
  const currentObject = viewMode === 'combined'
    ? undefined
    : visibleObjects.find((item) => item.id === effectiveObjectId)
      ?? objectsByMode[viewMode].find((item) => item.id === effectiveObjectId)
  const canReplan = Boolean(editable && hasRunPermission)
  const strategyReview = conflicts.data?.strategy_review ?? data.strategy_review
  const softViolationCount = conflicts.data?.soft_violations ?? 0
  const strategyNeedsDecision = softViolationCount > 0
    && !['accepted', 'clear'].includes(strategyReview?.status ?? '')
  const strategyDecisionFresh = Boolean(
    strategyReview?.validation_digest
    && (strategyReview.version_revision == null || strategyReview.version_revision === data.revision),
  )

  const focusIssue = (issue: unknown) => {
    const entry = locateIssueEntry(issue, entries)
    if (!entry) return
    const entities = entityList(issue)
    const preferred = entities.find((entity) => ['teacher', 'room', 'walking_group', 'walk_group', 'admin_class', 'teaching_class', 'class'].includes(entity.type ?? ''))
    let nextView: Exclude<ViewMode, 'combined'> = entryMode(entry)
    let objectId = entry.target_id
    if (preferred?.type === 'teacher') { nextView = 'teacher'; objectId = String(preferred.id) }
    if (preferred?.type === 'room') { nextView = 'room'; objectId = String(preferred.id) }
    if (preferred?.type === 'walking_group' || preferred?.type === 'walk_group') { nextView = 'walking_group'; objectId = String(preferred.id) }
    if (preferred?.type === 'admin_class') { nextView = 'admin_class'; objectId = String(preferred.id) }
    if (preferred?.type === 'teaching_class') { nextView = 'teaching_class'; objectId = String(preferred.id) }
    if (preferred?.type === 'class') { nextView = entry.target_type === 'teaching_class' ? 'teaching_class' : 'admin_class'; objectId = String(preferred.id) }
    setViewMode(nextView)
    setSelectedObjectId(objectId)
    setSelectedId(entry.id)
    writeWorkbenchState(nextView, objectId)
  }

  const quickEntry = quickMove && entries.find((entry) => entry.id === quickMove.entryId)
  const moveFormDays = visibleDays.map((day) => ({ day, label: days[day] }))
  const renderGrid = (gridEntriesForRow: ScheduleEntry[], object?: WorkbenchObject) =>
    <WorkbenchGrid {...{
      gridEntriesForRow, object, viewMode, periodsByDay, activities: data.activities ?? [],
      visibleDays, maxPeriods, days, draggedId, preview, editable, targetMap, selected,
      teacherOf, roomOf, subjectOf, conflictLevelByEntry, selectedCard,
      onSelect: (entryId, cardId) => { setSelectedId(entryId); setSelectedCard(cardId) },
      onQuickMove: (entry, opener) => setQuickMove({ entryId: entry.id, opener }),
    }} />

  return <div className={styles.workbench}>
    {comparison.data && <WorkbenchComparison comparison={comparison.data} data={data} entries={entries}
      days={days} periods={periods.data} teacherOf={teacherOf} roomOf={roomOf} />}
    <header className={styles.toolbar}>
      <div><span className="eyebrow">课表工作台</span><div>
        <h1>{heading}</h1>
        <div className={styles.viewPicker}>
          <button aria-haspopup="listbox" aria-expanded={viewMenuOpen} onClick={() => setViewMenuOpen((value) => !value)}>
            {viewModes.find((item) => item.key === viewMode)?.label}
          </button>
          {viewMenuOpen && <div className={styles.viewMenu} role="listbox">
            {viewModes.map((item) => <button role="option" aria-selected={item.key === viewMode} key={item.key} className={item.key === viewMode ? styles.active : ''} onClick={() => { setViewMode(item.key); setSelectedObjectId(null); writeWorkbenchState(item.key, null); setViewMenuOpen(false) }}>{item.label}</button>)}
          </div>}
        </div>
      </div></div>
      <div className={styles.version}><span title={data.name}>{data.name}</span><b className={`status ${data.state === 'published' ? 'success' : data.state === 'incomplete_draft' ? 'danger' : 'purple'}`}>{versionStateLabels[data.state] ?? '处理中'}</b><small>r{data.revision}</small></div>
      <div className={styles.toolbarActions}>
        {editable && <button disabled={!lastCommand || command.isPending} onClick={() => lastCommand && sendCommand('Undo', { command_id: lastCommand })}><Undo2 size={15} />撤销</button>}
        {canReplan && <button disabled={command.isPending || replanSubmitting || Boolean(replanJobId)} onClick={() => { setReplanOpen(true); setReplanObjectId(''); setPreservationMode(''); setReplanPreview(null); setReplanPreviewMode(''); setReplanPreviewPending(false); setReplanJobId(null); replanPreviewToken.current += 1 }}><RefreshCw size={15} />局部重排</button>}
        {user?.role === 'teacher' && user.permissions.includes('report.export.own') && data.state === 'published' && <>
          <button disabled={!user.teacher_id} onClick={() => {setViewMode('teacher');setSelectedObjectId(user.teacher_id ?? null);writeWorkbenchState('teacher',user.teacher_id ?? null)}}>我的课表</button>
          <OwnScheduleExport key={`${data.id}:${user.teacher_id}`} versionId={data.id} teacherId={user.teacher_id} hasCourses={entries.some(entry => entry.teacher_id === user.teacher_id)} />
        </>}
        {!editable && <span className="status">只读</span>}
      </div>
    </header>
    <div className={styles.mainContent}>
    {referenceError && <QueryError error={referenceError} title="课表辅助数据加载失败" onRetry={() => {
      void teachers.refetch()
      void rooms.refetch()
      void adminClasses.refetch()
      void teachingClasses.refetch()
      void subjects.refetch()
      void walkingGroups.refetch()
      void currentConfigs.refetch()
      void periods.refetch()
      void requirements.refetch()
      void conflicts.refetch()
      void readiness.refetch()
    }} />}
    {scheduleOutdated && <div className="warning-banner"><strong>作息已更新，需要重新排课</strong><span>这份草稿仍按 {scheduleConfig.data?.name} 生成；当前已发布 {latestPublishedConfig?.name}。</span></div>}
    {softViolationCount > 0 && <section className={`${styles.strategyReview} ${strategyReview?.status === 'accepted' ? styles.strategyAccepted : ''}`}>
      <div><span className="eyebrow">软约束策略</span><strong>{strategyReview?.status === 'accepted' ? `已接受当前 ${softViolationCount} 项软约束取舍` : strategyReview?.status === 'manual' ? '已转人工处理，完成前不可发布' : `有 ${softViolationCount} 项软约束未满足`}</strong>
        {strategyReview?.status === 'accepted' && <small>软约束课程仍以琥珀色标记，接受策略不会隐藏偏差。</small>}
      </div>
      {!!strategyReview?.groups?.length && <ul>{strategyReview.groups.map((group, index) => <li key={`${group.code}-${index}`}><strong>{group.title} · {group.count} 项</strong><span>{group.detail}</span></li>)}</ul>}
      {strategyNeedsDecision && <div className={styles.strategyActions}>
        <button className="button button-primary" disabled={!strategyDecisionFresh || strategyDecision.isPending} onClick={() => strategyDecision.mutate('accept')}>{strategyDecision.isPending ? '正在保存…' : '接受当前软约束取舍'}</button>
        {strategyReview?.status !== 'manual' && <button className="button button-secondary" disabled={!strategyDecisionFresh || strategyDecision.isPending} onClick={() => strategyDecision.mutate('manual')}>转人工处理</button>}
        <Link className="button" to="/ai-schedule">修改偏好后用 AI 重排</Link>
        {!strategyDecisionFresh && <small>策略校验与当前版本不一致，正在刷新校验。</small>}
      </div>}
    </section>}
    <DndContext
      sensors={sensors}
      onDragStart={({ active }: DragStartEvent) => { previewToken.current += 1; previewFlight.current = null; previewTargetRef.current = null; lastTarget.current = ''; setDraggedId(String(active.data.current?.entryId)); setSelectedId(String(active.data.current?.entryId)); setPreview(null); setPreviewTarget(null); setPreviewPending(false) }}
      onDragOver={(event) => void handleOver(event)}
      onDragEnd={handleEnd}
      onDragCancel={() => { previewController.current?.abort(); previewToken.current += 1; previewFlight.current = null; previewTargetRef.current = null; lastTarget.current = ''; setDraggedId(null); setPreview(null); setPreviewTarget(null); setPreviewPending(false) }}
    >
      <div className={styles.body}>
        <aside className={styles.sidebar}>
          <label><Search size={14} /><input aria-label="搜索对象" placeholder="搜索当前视图中的对象" value={objectSearch} onChange={(event) => { setObjectSearch(event.target.value); setObjectPage(0) }} /></label>
          <div className={styles.filters}>
            <button className={!gradeFilter ? styles.active : ''} onClick={() => { setGradeFilter(''); setObjectPage(0) }}>全部</button>
            {grades.map((grade) => <button key={grade} className={gradeFilter === grade ? styles.active : ''} onClick={() => { setGradeFilter(grade); setObjectPage(0) }}>{grade}</button>)}
            <button aria-pressed={problemsOnly} className={problemsOnly ? styles.active : ''} onClick={() => { setProblemsOnly((value) => !value); setObjectPage(0) }}>只看问题</button>
          </div>
          <div className={styles.objectList}>
            {pagedObjects.length === 0 && <div className={styles.objectEmpty}>没有匹配的对象。</div>}
            {pagedObjects.map((item) => <button
              key={item.id}
              data-testid="workbench-object"
              aria-pressed={item.id === effectiveObjectId}
              disabled={viewMode === 'combined'}
              className={`${styles.object} ${item.id === effectiveObjectId ? styles.activeObject : ''}`}
              onClick={() => { setSelectedObjectId(item.id); writeWorkbenchState(viewMode, item.id) }}
            >
              <span>{item.badge}</span><div><strong>{item.name}</strong><small>{item.meta}</small></div>
              {problemObjectIds.has(item.id) && <CircleAlert size={13} className={styles.objectProblem} />}
            </button>)}
          </div>
          <div className={styles.pager}>
            <button disabled={safeObjectPage === 0} onClick={() => setObjectPage(safeObjectPage - 1)}>上一页</button>
            <span>{safeObjectPage + 1} / {objectPageCount} · 共 {visibleObjects.length}</span>
            <button disabled={safeObjectPage >= objectPageCount - 1} onClick={() => setObjectPage(safeObjectPage + 1)}>下一页</button>
          </div>
        </aside>
        <section className={styles.stage}>
          <div className={styles.legend}><span className={styles.ok}>可放置</span><span className={styles.soft}>软约束</span><span className={styles.hard}>硬冲突</span>{viewMode === 'combined' && <span className={styles.legendNote}>综合视图按对象分组，共 {visibleObjects.length} 个对象</span>}</div>
          {viewMode === 'combined' ? <>
            {pagedCombined.length === 0 && <div className="empty"><strong>没有匹配的对象</strong><p>调整搜索或筛选条件后重试。</p></div>}
            {pagedCombined.map((object) => {
              const objectEntries = entriesForWorkbenchObject(object).filter((entry) => !problemsOnly || problemEntryIds.has(entry.id))
              return <section className={styles.combinedGroup} key={`${object.sourceMode}:${object.id}`}>
                <header><strong>{object.name}</strong><span>{object.meta} · {objectEntries.length} 节课</span></header>
                {objectEntries.length === 0
                  ? <p className={styles.combinedEmpty}>该对象在本版本中没有课程。</p>
                  : renderGrid(objectEntries, object)}
              </section>
            })}
            {combinedPageCount > 1 && <div className={styles.pager}>
              <button disabled={combinedPage === 0} onClick={() => setCombinedPage(combinedPage - 1)}>上一组</button>
              <span>{combinedPage + 1} / {combinedPageCount}</span>
              <button disabled={combinedPage >= combinedPageCount - 1} onClick={() => setCombinedPage(combinedPage + 1)}>下一组</button>
            </div>}
          </> : <>
            {gridEntries.length === 0 && <div className="empty"><strong>该对象在本版本中没有课程</strong><p>从左侧选择其他对象，或切换到综合视图查看全部。</p></div>}
            {renderGrid(gridEntries, currentObject)}
          </>}
        </section>
        <Inspector entry={selected} entries={entries} days={moveFormDays} periodsByDay={periodsByDay} teacherMap={teacherMap} roomMap={roomMap} subject={selected ? subjectOf(selected) : ''} subjectOf={subjectOf} teachers={teacherRows.filter((teacher) => teacher.subject_code === subjectRows.find((subject) => subject.id === String(requirementMap[selected?.requirement_id ?? '']?.subject_id))?.code)} targetMap={targetMap} rooms={roomRows} preview={draggedId ? preview : null} onCommand={(type, payload) => sendCommand(type, payload, true)} onMove={inspectMove} onSwap={inspectSwap} editable={editable} busy={command.isPending} />
      </div>
    </DndContext>
    </div>
    <section className={`${styles.tray} ${trayOpen ? styles.trayOpen : ''}`}>
      <button className={styles.trayHandle} onClick={() => setTrayOpen((value) => !value)}>
        <span>
          <strong>硬冲突 {conflicts.data?.hard_conflicts ?? 0}</strong>
          <span className={styles.softCount}>软约束 {softViolationCount}</span>
          <span>课表安排 {entries.length}</span>
          <span>准备度 {readiness.data ? `${readiness.data.score}%` : '—'}</span>
          {readinessIssues.length > 0 && <span className={styles.trayWarn}>准备度问题 {readinessIssues.length}</span>}
          <span>{data.state === 'published' ? '已发布 · 只读' : data.state === 'incomplete_draft' ? '不可发布草稿' : editable ? '可编辑版本' : '只读版本'}</span>
        </span>
        <span>{trayOpen ? '收起问题' : '展开问题'} {trayOpen ? <PanelBottomClose size={16} /> : <PanelBottomOpen size={16} />}</span>
      </button>
      {trayOpen && <ScheduleQuality quality={data.quality} revision={data.revision} />}
      {trayOpen && <div className={styles.conflictList}>
        {readinessIssues.map((item, index) => <button className={styles.trayIssue} key={`ready-${item.code}-${index}`} onClick={() => navigate('/schedule')}>
          <AlertTriangle size={15} /><span><strong>{item.title}</strong><small>{item.detail}</small></span>
        </button>)}
        {(conflicts.data?.issues ?? []).map((item, index) => <button className={(item as { level?: string }).level === 'warning' ? styles.traySoftIssue : ''} key={`${item.code}-${index}`} onClick={() => focusIssue(item)}>
          <CircleAlert size={15} /><span><strong>{item.title}</strong><small>{item.detail}</small></span>
        </button>)}
        {!conflicts.data?.issues.length && readinessIssues.length === 0 && <div className={styles.noConflict}><Check size={15} />当前没有冲突</div>}
      </div>}
    </section>
    {quickMove && quickEntry && editable && !quickEntry.locked && <WorkbenchQuickMove
      entry={quickEntry} entries={entries} subject={subjectOf(quickEntry)} subjectOf={subjectOf}
      days={moveFormDays} periodsByDay={periodsByDay} teacherMap={teacherMap} roomMap={roomMap}
      targetMap={targetMap} onMove={inspectMove} onSwap={inspectSwap} busy={command.isPending}
      opener={quickMove.opener} close={() => setQuickMove(null)} />}
    {pending && <div className={page.modalBackdrop}><div className={page.modal} role="dialog"
      aria-modal="true" aria-label={pending.occupied ? '确认交换' : '确认移动'}>
      <header className={page.modalHeader}><div><span className="eyebrow">{pending.occupied ? '交换课程' : '确认移动'}</span><h2>{pending.preview.title}</h2>
        {pending.preview.level === 'hard' && <p>这次操作会保留硬冲突，保存后课卡仍会标红并计入问题列表。</p>}
        {pending.preview.level === 'soft' && <p>这次操作会保留软约束偏差，保存后课卡以琥珀色显示。</p>}
      </div></header>
      {pending.preview.conflicts.map((item) => <div className={`${page.notice} ${page.noticeWarning}`} key={item.code}><AlertTriangle size={15} /><span><strong>{item.title}</strong><br />{item.detail}</span></div>)}
      <div className={page.notice}><span><strong>软约束惩罚变化：{pending.preview.quality_change?.soft_penalty_delta ?? '—'}</strong><br />本次操作影响 {pending.preview.affected_entry_ids.length} 节课程，基于修订 r{pending.preview.revision}。</span></div>
      <div className={page.actions}>
        <button className="button button-secondary" disabled={command.isPending} onClick={() => setPending(null)}>取消</button>
        {pending.preview.level === 'hard'
          ? <button className="button button-primary" disabled={command.isPending} onClick={() => pending.occupied ? saveSwapAsConflict(pending) : saveMoveAsConflict(pending)}>{command.isPending ? '正在提交…' : pending.occupied ? '保留交换为冲突草稿' : '保留为冲突草稿'}</button>
          : <button className="button button-primary" disabled={command.isPending} onClick={() => sendDrop(pending)}>{command.isPending ? '正在提交…' : `确认${pending.occupied ? '交换' : '移动'}`}</button>}
      </div>
    </div></div>}
    {swapChoice && <div className={page.modalBackdrop}><div className={page.modal}>
      <header className={page.modalHeader}><div><span className="eyebrow">目标时段已有课程</span><h2>{swapChoice.preview.level === 'hard' ? '选择保留冲突或交换' : '选择要交换的课程'}</h2><p>{swapChoice.preview.level === 'hard' ? '保留会生成带硬冲突的草稿；选择交换对象后还会再次预检。' : `目标时段内有 ${swapChoice.preview.occupants.length || 1} 节课程，请明确选择交换对象。`}</p></div></header>
      {swapChoice.preview.level === 'hard' && <div className={`${page.notice} ${page.noticeError}`}><AlertTriangle size={15} /><span>此落点存在硬冲突。保存后问题会持续显示，可撤销本次操作。</span></div>}
      {swapChoice.preview.level === 'hard' && <button className={styles.conflictDraftChoice} disabled={command.isPending} onClick={() => saveMoveAsConflict(swapChoice)}>保留为冲突草稿</button>}
      {swapChoice.preview.level === 'ok' && <button className="button" disabled={command.isPending}
        onClick={() => sendDrop({ ...swapChoice, occupied: undefined })}>直接移动到此时段</button>}
      {swapChoice.preview.occupants.map((occupant) => {
        const occupantEntry = entries.find((item) => item.id === occupant.entry_id)
        return <button className={styles.swapOption} key={occupant.entry_id} disabled={!occupantEntry || occupant.locked || swapPreviewPending} onClick={() => void chooseSwap(occupant.entry_id)}>
          <strong>{occupantEntry ? subjectOf(occupantEntry) : occupant.entry_id}</strong>
          <small>{teacherMap[occupant.teacher_id ?? ''] ?? '教师未匹配'} · {targetMap[occupant.target_id] ?? occupant.target_id}{occupant.locked ? ' · 已锁定' : ''}</small>
        </button>
      })}
      <div className={page.actions}><button className="button button-secondary" disabled={swapPreviewPending || command.isPending} onClick={closeSwapChoice}>取消</button>{swapPreviewPending && <span>正在检查交换…</span>}</div>
    </div></div>}
    {replanOpen && <WorkbenchReplan {...{
      version: data, replanScope, replanObjectId, preservationMode, replanPreview,
      replanPreviewMode, replanPreviewPending, replanSubmitting, replanJobId,
      job: replanJob.data, visibleDays, days, replanObjects, runReplanPreview, runReplan,
      changeScope: (scope) => { setReplanScope(scope); setReplanObjectId(''); clearReplanPreview() },
      changeObject: (id) => { setReplanObjectId(id); clearReplanPreview() },
      changeMode: (mode) => { setPreservationMode(mode); clearReplanPreview() },
      close: () => { setReplanOpen(false); setReplanJobId(null); clearReplanPreview() },
    }} />}
    {command.uncertain?.versionId === data.id && <div className={page.notice} role="alert">
      <span>上次调课提交结果待确认。</span>
      <button className="button" disabled={command.isPending} onClick={() => command.uncertain && command.mutate(command.uncertain)}>重试上次调课</button>
    </div>}
    {message && <div className={styles.toast} role="status"><Check size={15} />{message}</div>}
  </div>
}
