import type { components } from './schema'

export type Account = components['schemas']['AccountView']
export type AccountRole = components['schemas']['RoleView']
export type AccountCreate = components['schemas']['AccountCreate']
export type AccountPatch = components['schemas']['AccountPatch']
export type AccountCredentials = components['schemas']['AccountCredentials']
export type PermissionCatalog = components['schemas']['PermissionCatalog']
export type RoleCreate = components['schemas']['RoleCreate']
export type RolePatch = components['schemas']['RolePatch']
export type AccountAudit = components['schemas']['AccountAuditView']
export type Me = components['schemas']['MeResponse']
export type Term = components['schemas']['TermView']
export type Period = components['schemas']['PeriodView']
export type Dashboard = components['schemas']['DashboardResponse']
export type Teacher = components['schemas']['TeacherView']
export type AdminClass = components['schemas']['AdminClassView']
export type Student = components['schemas']['StudentView']
export type Room = components['schemas']['RoomView']
export type Subject = components['schemas']['SubjectView']
export type TeachingClass = components['schemas']['TeachingClassView']
export type CourseRequirement = components['schemas']['CourseRequirementView']
export type WalkingGroup = components['schemas']['WalkingGroupView']
export type Rule = components['schemas']['RuleView']
export type SchedulePlan = components['schemas']['SchedulePlanView']
export type ScheduleJob = components['schemas']['ScheduleJobView']
export type StrategyReviewGroup = {
  code: string
  title: string
  detail: string
  count: number
  related_entities: Array<{ id?: string; type?: string }>
  penalty: number
}
export type StrategyReview = {
  status: 'pending' | 'accepted' | 'manual' | 'clear' | string
  validation_digest?: string
  version_revision?: number
  groups?: StrategyReviewGroup[]
}
export type ScheduleVersion = components['schemas']['ScheduleVersionView'] & {
  strategy_review?: StrategyReview
}
export type ScheduleEntry = components['schemas']['EntryView']
export type ScheduleVersionDiff = components['schemas']['ScheduleVersionDiffView']
export type MovePreview = components['schemas']['MovePreviewResponse']
export type ExportJob = components['schemas']['ExportView']
export type AIProvider = components['schemas']['AIProviderView']
export type AIProviderCreate = components['schemas']['AIProviderCreate']
export type AIProviderPatch = components['schemas']['AIProviderPatch']
export type AIModel = components['schemas']['AIModelView']
export type AIProviderTest = components['schemas']['AIProviderTestView']
export type AIConversion = components['schemas']['AIConversionView']
export type AIDataset = components['schemas']['AIDatasetView']
export type ImportWorkspace = components['schemas']['ImportWorkspaceView']

// The local-replan preview route returns a plain dict, so it has no generated
// schema entry. Scores are null until a solve actually measures them.
export type LocalReplanPreview = {
  scope: string
  object_id: string
  revision: number
  impact: {
    courses: number
    requested_courses: number
    teachers: number
    classes: number
    rooms: number
    locked_courses: number
    unchanged_courses: number
  }
  expansion: { expanded: boolean; additional_courses: number; reasons: string[] }
  predicted: {
    computed: boolean
    reason: string
    resolved_hard_conflicts: number | null
    new_soft_warnings: number | null
    score_delta: number | null
  }
}

export interface AIConversationMessage {
  id: string
  role: 'user' | 'assistant' | 'system'
  kind: string
  content: string
  contains_sensitive: boolean
  metadata_json: Record<string, unknown>
  created_at: string
}

export interface AIIntakeQuestion {
  id?: string
  reason?: string
  needs_manual_edit?: boolean
  example?: string
  code: string
  title?: string
  question: string
  context?: string
  kind?: string
  source?: string
  options?: Array<string | { value?: string; label?: string; title?: string; description?: string }>
}

export type PreservationMode = 'manual_and_locked' | 'locked_only' | 'none'

export interface AIIntakeSession {
  attempts?: number
  recovering?: boolean
  retryable?: boolean
  id: string
  term_id: string
  provider_profile_id: string
  provider_snapshot: Record<string, unknown>
  status: string
  stage: string
  progress: number
  consent_required: boolean
  semantic_draft: Record<string, unknown>
  compiled_plan: Record<string, unknown>
  findings: Array<Record<string, unknown>>
  current_question?: AIIntakeQuestion | null
  questions?: AIIntakeQuestion[]
  schedule_plan_id?: string | null
  schedule_job_id?: string | null
  result_version_id?: string | null
  error?: unknown
  input_tokens: number
  output_tokens: number
  revision: number
  created_at: string
  updated_at: string
  messages: AIConversationMessage[]
}

export interface AIProviderPreset {
  kind: AIProviderCreate['kind']
  protocol: AIProviderCreate['protocol']
  name: string
  base_url: string
  models_url: string
  website_url: string
  default_headers: Record<string, string>
}

export interface RuleCatalogField {
  key: string
  label: string
  field_type: string
  required: boolean
  minimum?: number | null
  maximum?: number | null
}

export interface RuleCatalogItem {
  rule_type: string
  schema_version: number
  label: string
  category: string
  description: string
  default_hardness: 'hard' | 'soft'
  allowed_hardness: Array<'hard' | 'soft'>
  default_weight: number
  scope_modes: string[]
  fields: RuleCatalogField[]
}

export interface ScheduleBlock {
  key: string
  name: string
  kind: 'lesson' | 'study' | 'break' | 'activity'
  starts_at: string
  duration_minutes: number
  segment: string
  schedulable: boolean
  start_mode: 'any' | 'block_only' | 'continuation' | 'disabled'
  can_chain_next: boolean
}

export interface DayProfile {
  key: string
  name: string
  blocks: ScheduleBlock[]
}

export interface ScheduleDefinition {
  profiles: DayProfile[]
  assignments: Array<{ day: number; profile_key: string; enabled: boolean }>
  time_bands: Array<{ key: string; name: string; slots: string[] }>
}

export interface ScheduleConfig {
  id: string
  term_id: string
  name: string
  version: number
  state: 'draft' | 'published' | 'archived'
  definition: ScheduleDefinition
  published_at?: string | null
  revision: number
}

export interface CoursePriorityTier {
  code: string
  name: string
  rank: number
  weight: number
  color?: string
}

export interface CoursePriorityScheme {
  id: string
  tiers: CoursePriorityTier[]
  revision: number
}

export class ApiProblem extends Error {
  status: number
  code: string
  traceId?: string
  fieldErrors: Record<string, string[]>
  relatedEntities: unknown[]

  constructor(payload: Record<string, unknown>, status: number) {
    super(String(payload.detail ?? payload.title ?? `请求失败：${status}`))
    this.name = 'ApiProblem'
    this.status = status
    this.code = String(payload.code ?? 'request.failed')
    this.traceId = payload.trace_id ? String(payload.trace_id) : undefined
    this.fieldErrors = (payload.field_errors as Record<string, string[]>) ?? {}
    this.relatedEntities = (payload.related_entities as unknown[]) ?? []
  }
}

function cookie(name: string): string | undefined {
  return document.cookie
    .split('; ')
    .find((item) => item.startsWith(`${name}=`))
    ?.split('=')
    .slice(1)
    .join('=')
}

export class TransportError extends Error {
  constructor(readonly kind: 'timeout' | 'offline' | 'cancelled' | 'network') {
    super({
      timeout: '请求超时，请核对当前状态后重试。',
      offline: '网络已断开，请恢复连接后重试。',
      cancelled: '请求已取消。',
      network: '连接中断，请核对当前状态后重试。',
    }[kind])
    this.name = 'TransportError'
  }
}

export function retryRead(failureCount: number, error: unknown): boolean {
  return failureCount < 1 && (
    (error instanceof TransportError && ['timeout', 'network'].includes(error.kind))
    || (error instanceof ApiProblem && error.status >= 500)
  )
}

async function request<T>(
  path: string,
  options: RequestInit & { idempotencyKey?: string; download?: boolean } = {},
): Promise<T> {
  const { idempotencyKey, download, signal, ...init } = options
  const headers = new Headers(init.headers)
  if (!(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  const csrf = cookie('scheduler_csrf')
  if (csrf && !['GET', 'HEAD'].includes(init.method ?? 'GET')) {
    headers.set('X-CSRF-Token', decodeURIComponent(csrf))
  }
  if (idempotencyKey) headers.set('Idempotency-Key', idempotencyKey)
  const controller = new AbortController()
  const abort = () => controller.abort()
  if (signal?.aborted) throw new TransportError('cancelled')
  signal?.addEventListener('abort', abort, { once: true })
  let timedOut = false
  const timer = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, download || init.body instanceof FormData ? 120_000 : 15_000)
  try {
    const response = await fetch(path, {
      ...init, headers, signal: controller.signal, credentials: 'include',
    })
    if (!response.ok) {
      const payload = (await response.json().catch((error: unknown) => {
        if (controller.signal.aborted) throw error
        return {}
      })) as Record<string, unknown>
      if (response.status === 401 && typeof window !== 'undefined') {
        window.dispatchEvent(new Event('scheduler:unauthorized'))
      }
      throw new ApiProblem(payload, response.status)
    }
    if (response.status === 204) return undefined as T
    if (download) return await response.blob() as T
    return await response.json() as T
  } catch (error) {
    if (timedOut) throw new TransportError('timeout')
    if (signal?.aborted) throw new TransportError('cancelled')
    if (error instanceof TypeError) {
      throw new TransportError(typeof navigator !== 'undefined' && !navigator.onLine ? 'offline' : 'network')
    }
    throw error
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', abort)
  }
}

export type BatchRow = components['schemas']['BatchRow']
export type BatchPreview = components['schemas']['BatchPreview']
export type BatchCredentials = components['schemas']['BatchCredentials']

export const api = {
  retryJob: (kind: 'schedule-jobs' | 'ai/jobs' | 'exports', id: string, revision: number, key: string) =>
    request<unknown>(`/api/v1/${kind}/${id}/retry`, {
      method: 'POST', body: JSON.stringify({ expected_revision: revision }), idempotencyKey: key,
    }),
  batchPreview: (rows: BatchRow[]) => request<BatchPreview>('/api/v1/users/batch/preview', { method: 'POST', body: JSON.stringify({ rows }) }),
  batchPreviewFile: (file: File) => { const form = new FormData(); form.append('file', file); return request<BatchPreview>('/api/v1/users/batch/preview-file', { method: 'POST', body: form }) },
  createAccountBatch: (rows: BatchRow[]) => request<BatchCredentials>('/api/v1/users/batch', { method: 'POST', body: JSON.stringify({ rows }) }),
  login: (username: string, password: string, schoolId?: string) =>
    request<Me>('/api/v1/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password, school_id: schoolId }),
    }),
  logout: () => request<void>('/api/v1/auth/logout', { method: 'POST' }),
  me: () => request<Me>('/api/v1/me'),
  changePassword: (currentPassword: string, newPassword: string) =>
    request<Me>('/api/v1/auth/password', { method: 'POST', body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }) }),
  accounts: (filters: { q?: string; role_id?: string; active?: string; offset?: number }) => {
    const params = new URLSearchParams()
    if (filters.q) params.set('q', filters.q)
    if (filters.role_id) params.set('role_id', filters.role_id)
    if (filters.active) params.set('active', filters.active)
    params.set('offset', String(filters.offset ?? 0))
    return request<components['schemas']['AccountList']>(`/api/v1/users?${params}`)
  },
  accountOptions: () => request<components['schemas']['AccountOptions']>('/api/v1/users/options'),
  createAccount: (payload: AccountCreate) => request<AccountCredentials>('/api/v1/users', { method: 'POST', body: JSON.stringify(payload) }),
  patchAccount: (id: string, payload: AccountPatch) => request<Account>(`/api/v1/users/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  resetAccountPassword: (id: string, expectedRevision: number) => request<AccountCredentials>(`/api/v1/users/${id}/reset-password`, { method: 'POST', body: JSON.stringify({ expected_revision: expectedRevision }) }),
  accountRoles: () => request<AccountRole[]>('/api/v1/account-roles'),
  permissionCatalog: () => request<PermissionCatalog>('/api/v1/account-permissions'),
  createAccountRole: (payload: RoleCreate) => request<AccountRole>('/api/v1/account-roles', { method: 'POST', body: JSON.stringify(payload) }),
  patchAccountRole: (id: string, payload: RolePatch) => request<AccountRole>(`/api/v1/account-roles/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteAccountRole: (id: string, expectedRevision: number) => request<void>(`/api/v1/account-roles/${id}`, { method: 'DELETE', body: JSON.stringify({ expected_revision: expectedRevision }) }),
  accountAudit: (offset = 0) => request<components['schemas']['AccountAuditList']>(`/api/v1/account-audit?offset=${offset}`),
  terms: () => request<Term[]>('/api/v1/terms'),
  createTerm: (payload: components['schemas']['TermCreate']) => request<Term>('/api/v1/terms', { method: 'POST', body: JSON.stringify(payload) }),
  periods: (termId: string) => request<Period[]>(`/api/v1/terms/${termId}/periods`),
  scheduleConfigs: (termId: string) =>
    request<ScheduleConfig[]>(`/api/v1/terms/${termId}/schedule-configs`),
  scheduleConfigPeriods: (configId: string) =>
    request<Period[]>(`/api/v1/schedule-configs/${configId}/periods`),
  versionScheduleConfig: (versionId: string) =>
    request<ScheduleConfig>(`/api/v1/schedule-versions/${versionId}/schedule-config`),
  createScheduleConfig: (termId: string, payload: { name: string; definition?: ScheduleDefinition }) =>
    request<ScheduleConfig>(`/api/v1/terms/${termId}/schedule-configs`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  patchScheduleConfig: (id: string, payload: { expected_revision: number; name?: string; definition?: ScheduleDefinition }) =>
    request<ScheduleConfig>(`/api/v1/schedule-configs/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  publishScheduleConfig: (id: string, expectedRevision: number) =>
    request<ScheduleConfig>(`/api/v1/schedule-configs/${id}/publish`, {
      method: 'POST',
      body: JSON.stringify({ expected_revision: expectedRevision }),
    }),
  priorityScheme: () => request<CoursePriorityScheme>('/api/v1/course-priority-scheme'),
  updatePriorityScheme: (payload: { expected_revision: number; tiers: CoursePriorityTier[] }) =>
    request<CoursePriorityScheme>('/api/v1/course-priority-scheme', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  dashboard: (termId?: string) =>
    request<Dashboard>(`/api/v1/dashboard${termId ? `?term_id=${termId}` : ''}`),
  readiness: (termId: string) =>
    request<components['schemas']['ReadinessResponse']>(
      `/api/v1/terms/${termId}/readiness`,
    ),
  list: <T>(entity: string, termId?: string) =>
    request<T[]>(`/api/v1/${entity}${termId ? `?term_id=${termId}` : ''}`),
  create: <T>(entity: string, payload: unknown) =>
    request<T>(`/api/v1/${entity}`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  patch: <T>(entity: string, id: string, expectedRevision: number, changes: unknown) =>
    request<T>(`/api/v1/${entity}/${id}`, {
      method: 'PATCH',
      body: JSON.stringify({ expected_revision: expectedRevision, changes }),
    }),
  remove: (entity: string, id: string) =>
    request<void>(`/api/v1/${entity}/${id}`, { method: 'DELETE' }),
  uploadImport: (form: FormData) =>
    request<components['schemas']['ImportSummary']>('/api/v1/imports', {
      method: 'POST',
      body: form,
    }),
  setImportMapping: (batchId: string, mapping: Record<string, string>) =>
    request<components['schemas']['ImportSummary']>(`/api/v1/imports/${batchId}/mapping`, {
      method: 'POST',
      body: JSON.stringify({ mapping }),
    }),
  validateImport: (batchId: string) =>
    request<components['schemas']['ImportSummary']>(`/api/v1/imports/${batchId}/validate`, {
      method: 'POST',
    }),
  importIssues: (batchId: string) =>
    request<components['schemas']['ImportSummary']>(`/api/v1/imports/${batchId}/issues`),
  // The key is supplied by the caller so a retry of the same submit reuses it
  // instead of starting a second operation.
  commitImport: (batchId: string, idempotencyKey: string, confirmPending = false) =>
    request<components['schemas']['ImportSummary']>(`/api/v1/imports/${batchId}/commit`, {
      method: 'POST',
      idempotencyKey,
      headers: confirmPending ? { 'X-Confirm-Pending': 'true' } : undefined,
    }),
  aiProviderPresets: () =>
    request<AIProviderPreset[]>('/api/v1/ai/provider-presets'),
  aiProviders: () => request<AIProvider[]>('/api/v1/ai/providers'),
  createAIProvider: (payload: AIProviderCreate) =>
    request<AIProvider>('/api/v1/ai/providers', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  patchAIProvider: (id: string, payload: AIProviderPatch) =>
    request<AIProvider>(`/api/v1/ai/providers/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteAIProvider: (id: string) =>
    request<void>(`/api/v1/ai/providers/${id}`, { method: 'DELETE' }),
  discoverAIModels: (id: string) =>
    request<AIModel[]>(`/api/v1/ai/providers/${id}/discover-models`, {
      method: 'POST',
    }),
  testAIProvider: (id: string) =>
    request<AIProviderTest>(`/api/v1/ai/providers/${id}/test`, {
      method: 'POST',
    }),
  createAIConversion: (form: FormData) =>
    request<AIConversion>('/api/v1/ai/conversions', {
      method: 'POST',
      body: form,
      idempotencyKey: crypto.randomUUID(),
    }),
  aiConversion: (id: string) =>
    request<AIConversion>(`/api/v1/ai/conversions/${id}`),
  consentAIConversion: (id: string) =>
    request<AIConversion>(`/api/v1/ai/conversions/${id}/consent`, {
      method: 'POST',
      body: JSON.stringify({ accepted: true }),
      idempotencyKey: crypto.randomUUID(),
    }),
  answerAIConversion: (
    id: string,
    answers: Array<{ clarification_id: string; answer: string }>,
  ) =>
    request<AIConversion>(`/api/v1/ai/conversions/${id}/answers`, {
      method: 'POST',
      body: JSON.stringify({ answers }),
      idempotencyKey: crypto.randomUUID(),
    }),
  cancelAIConversion: (id: string) =>
    request<AIConversion>(`/api/v1/ai/conversions/${id}/cancel`, {
      method: 'POST',
    }),
  updateAIDataset: (jobId: string, datasetId: string, expectedRevision: number, rows: unknown[]) =>
    request<AIDataset>(`/api/v1/ai/conversions/${jobId}/datasets/${datasetId}`, {
      method: 'PATCH',
      body: JSON.stringify({ expected_revision: expectedRevision, rows }),
    }),
  prepareAIImports: (id: string) =>
    request<ImportWorkspace>(`/api/v1/ai/conversions/${id}/prepare-imports`, {
      method: 'POST',
      idempotencyKey: crypto.randomUUID(),
    }),
  validateImportWorkspace: (id: string) =>
    request<ImportWorkspace>(`/api/v1/import-workspaces/${id}/validate`, {
      method: 'POST',
    }),
  commitImportWorkspace: (id: string) =>
    request<ImportWorkspace>(`/api/v1/import-workspaces/${id}/commit`, {
      method: 'POST',
      idempotencyKey: crypto.randomUUID(),
    }),
  createAIIntakeSession: (form: FormData) =>
    request<AIIntakeSession>('/api/v1/ai/intake-sessions', {
      method: 'POST',
      body: form,
      idempotencyKey: crypto.randomUUID(),
    }),
  editAIIntakeDraft: (id: string, expectedRevision: number, semanticDraft: Record<string, unknown>) =>
    request<AIIntakeSession>(`/api/v1/ai/intake-sessions/${id}/draft`, {
      method: 'PUT', body: JSON.stringify({ expected_revision: expectedRevision, semantic_draft: semanticDraft }),
      idempotencyKey: crypto.randomUUID(),
    }),
  aiIntakeSession: (id: string) =>
    request<AIIntakeSession>(`/api/v1/ai/intake-sessions/${id}`),
  sendAIIntakeMessage: (id: string, expectedRevision: number, content: string, questionIds: string[] = []) =>
    request<AIIntakeSession>(`/api/v1/ai/intake-sessions/${id}/messages`, {
      method: 'POST',
      body: JSON.stringify({ expected_revision: expectedRevision, content, question_ids: questionIds }),
      idempotencyKey: crypto.randomUUID(),
    }),
  consentAIIntakeSession: (id: string) =>
    request<AIIntakeSession>(`/api/v1/ai/intake-sessions/${id}/consent`, {
      method: 'POST',
      body: JSON.stringify({ accepted: true }),
      idempotencyKey: crypto.randomUUID(),
    }),
  confirmAIIntakeSession: (
    id: string,
    expectedRevision: number,
    confirmSharedPriority = false,
    options: { base_version_id?: string; base_revision?: number; preservation_mode?: PreservationMode } = {},
  ) =>
    request<AIIntakeSession>(`/api/v1/ai/intake-sessions/${id}/confirm`, {
      method: 'POST',
      body: JSON.stringify({ expected_revision: expectedRevision, confirm_shared_priority: confirmSharedPriority, ...options }),
      idempotencyKey: crypto.randomUUID(),
    }),
  walkingGroups: (termId: string) =>
    request<WalkingGroup[]>(`/api/v1/walking-groups?term_id=${termId}`),
  ruleCatalog: () => request<RuleCatalogItem[]>('/api/v1/rule-catalog'),
  rules: (termId: string) => request<Rule[]>(`/api/v1/rules?term_id=${termId}`),
  createPlan: (payload: unknown, key?: string) =>
    request<SchedulePlan>('/api/v1/schedule-plans', {
      method: 'POST', idempotencyKey: key,
      body: JSON.stringify(payload),
    }),
  startJob: (planId: string, key: string = crypto.randomUUID()) =>
    request<ScheduleJob>(`/api/v1/schedule-jobs?plan_id=${planId}`, {
      method: 'POST',
      idempotencyKey: key,
    }),
  job: (id: string, signal?: AbortSignal) => request<ScheduleJob>(`/api/v1/schedule-jobs/${id}`, { signal }),
  activeJobs: (termId: string) =>
    request<ScheduleJob[]>(`/api/v1/schedule-jobs?term_id=${termId}&active_only=true`),
  cancelJob: (id: string) =>
    request<ScheduleJob>(`/api/v1/schedule-jobs/${id}/cancel`, { method: 'POST' }),
  versions: (termId: string, signal?: AbortSignal) =>
    request<ScheduleVersion[]>(`/api/v1/schedule-versions?term_id=${termId}`, { signal }),
  version: (id: string, signal?: AbortSignal) => request<ScheduleVersion>(`/api/v1/schedule-versions/${id}`, { signal }),
  versionDiff: (versionId: string, otherVersionId: string) =>
    request<ScheduleVersionDiff>(`/api/v1/schedule-versions/${versionId}/diff?other_version_id=${encodeURIComponent(otherVersionId)}`),
  previewMove: (versionId: string, payload: unknown, signal?: AbortSignal) =>
    request<MovePreview>(`/api/v1/schedule-versions/${versionId}/move-preview`, {
      method: 'POST', signal,
      body: JSON.stringify(payload),
    }),
  command: (versionId: string, payload: unknown) =>
    request<{
      version_id: string
      revision: number
      command_id: string
      entries: ScheduleEntry[]
    }>(`/api/v1/schedule-versions/${versionId}/commands`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  prechecks: (termId: string) =>
    request<{
      score: number
      can_schedule: boolean
      metrics: { key: string; label: string; score: number; detail: string }[]
      issues: components['schemas']['IssueView'][]
    }>(`/api/v1/prechecks?term_id=${termId}`, { method: 'POST' }),
  localReplanPreview: (versionId: string, payload: unknown, signal?: AbortSignal) =>
    request<LocalReplanPreview>(
      `/api/v1/schedule-versions/${versionId}/local-replan-preview`,
      { method: 'POST', signal, body: JSON.stringify(payload) },
    ),
  localReplan: (versionId: string, payload: unknown, key: string = crypto.randomUUID()) =>
    request<ScheduleJob>(`/api/v1/schedule-versions/${versionId}/local-replan`, {
      method: 'POST',
      body: JSON.stringify(payload),
      idempotencyKey: key,
    }),
  conflicts: (versionId: string) =>
    request<{
      valid: boolean
      hard_conflicts: number
      soft_violations: number
      issues: components['schemas']['IssueView'][]
      entry_count: number
      strategy_review?: StrategyReview
    }>(`/api/v1/schedule-versions/${versionId}/conflicts`),
  strategyDecision: (versionId: string, payload: {
    expected_revision: number
    validation_digest: string
    decision: 'accept' | 'manual'
  }) =>
    request<{ version_id: string; revision: number; strategy_review: StrategyReview }>(
      `/api/v1/schedule-versions/${versionId}/strategy-decisions`,
      { method: 'POST', body: JSON.stringify(payload), idempotencyKey: crypto.randomUUID() },
    ),
  publish: (versionId: string, payload: unknown, key: string = crypto.randomUUID()) =>
    request<ScheduleVersion>(`/api/v1/schedule-versions/${versionId}/publish`, {
      method: 'POST',
      body: JSON.stringify(payload),
      idempotencyKey: key,
    }),
  createExport: (payload: unknown, key: string = crypto.randomUUID()) =>
    request<ExportJob>('/api/v1/exports', {
      method: 'POST',
      body: JSON.stringify(payload),
      idempotencyKey: key,
    }),
  downloadExport: (id: string, signal?: AbortSignal) =>
    request<Blob>(`/api/v1/exports/${id}/download`, { signal, download: true }),
  exportJob: (id: string) => request<ExportJob>(`/api/v1/exports/${id}`),
}
