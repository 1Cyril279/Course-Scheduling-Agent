from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class EntityPatch(BaseModel):
    expected_revision: int = Field(ge=1)
    changes: dict[str, Any]


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)
    school_id: str | None = None


class MeResponse(BaseModel):
    id: str
    school_id: str
    school_name: str
    username: str
    display_name: str
    role: str
    grade_scope: list[str]
    teacher_id: str | None = None
    permissions: list[str] = []
    csrf_token: str
    role_id: str | None = None
    role_name: str = ""
    must_change_password: bool = False


class UserTeacherLinkRequest(BaseModel):
    teacher_id: str | None
    expected_revision: int = Field(ge=1)


class UserAccessView(ORMModel):
    id: str
    username: str
    display_name: str
    role: str
    grade_scope: list[str]
    teacher_id: str | None
    active: bool
    revision: int


class TermCreate(BaseModel):
    academic_year: str = Field(min_length=1, max_length=32)
    semester: str = Field(min_length=1, max_length=24)
    starts_on: date
    ends_on: date
    teaching_days: list[int] = Field(
        default_factory=lambda: [0, 1, 2, 3, 4], min_length=1, max_length=7
    )
    active: bool = False

    @field_validator("academic_year", "semester")
    @classmethod
    def nonblank_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("名称不能为空")
        return value.strip()

    @field_validator("teaching_days", mode="before")
    @classmethod
    def valid_teaching_days(cls, value: Any) -> Any:
        if not isinstance(value, list) or any(
            type(day) is not int or not 0 <= day <= 6 for day in value
        ):
            raise ValueError("教学日必须为0到6之间的整数")
        if len(set(value)) != len(value):
            raise ValueError("教学日不能重复")
        return value

    @model_validator(mode="after")
    def valid_dates(self) -> TermCreate:
        if self.ends_on < self.starts_on:
            raise ValueError("学期结束日期不能早于开始日期")
        return self


class TermView(ORMModel):
    id: str
    academic_year: str
    semester: str
    starts_on: date
    ends_on: date
    teaching_days: list[int]
    active: bool
    revision: int


class PeriodView(ORMModel):
    id: str
    schedule_config_id: str | None
    profile_key: str
    block_key: str
    sequence: int
    name: str
    starts_at: str
    ends_at: str
    segment: str
    kind: str
    duration_minutes: int
    schedulable: bool
    start_mode: str
    can_chain_next: bool


class ScheduleConfigCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "周中与周末作息",
                    "definition": {
                        "profiles": [
                            {
                                "key": "weekday",
                                "name": "周中作息",
                                "blocks": [
                                    {
                                        "key": "m1",
                                        "name": "上午第1节",
                                        "kind": "lesson",
                                        "starts_at": "08:00",
                                        "duration_minutes": 40,
                                        "segment": "morning",
                                        "schedulable": True,
                                        "start_mode": "any",
                                        "can_chain_next": True,
                                    }
                                ],
                            }
                        ],
                        "assignments": [{"day": 0, "profile_key": "weekday", "enabled": True}],
                        "time_bands": [
                            {
                                "key": "morning_first",
                                "name": "上午第一节",
                                "slots": ["0:1"],
                            }
                        ],
                    },
                }
            ]
        }
    )
    name: str = Field(min_length=1, max_length=120)
    definition: dict[str, Any] | None = None


class ScheduleConfigPatch(BaseModel):
    expected_revision: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    definition: dict[str, Any] | None = None


class ScheduleConfigPublish(BaseModel):
    expected_revision: int = Field(ge=1)


class ScheduleConfigView(ORMModel):
    id: str
    term_id: str
    name: str
    version: int
    state: str
    definition: dict[str, Any]
    published_at: datetime | None
    revision: int


class CoursePrioritySchemeUpdate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "expected_revision": 2,
                    "tiers": [
                        {"code": "A", "name": "核心理科", "rank": 1, "weight": 8},
                        {"code": "B", "name": "重点课程", "rank": 2, "weight": 4},
                        {"code": "C", "name": "基础课程", "rank": 3, "weight": 2},
                        {"code": "D", "name": "艺体课程", "rank": 4, "weight": 1},
                    ],
                }
            ]
        }
    )
    expected_revision: int = Field(ge=1)
    tiers: list[dict[str, Any]]


class CoursePrioritySchemeView(ORMModel):
    id: str
    tiers: list[dict[str, Any]]
    revision: int


class TeacherCreate(BaseModel):
    employee_no: str
    name: str
    subject_code: str
    weekly_capacity: int = Field(default=0, ge=0)
    grade_ids: list[str] = []
    unavailable_slots: list[str] = []
    preferred_slots: list[str] = []
    declared_weekly_periods: int | None = Field(default=None, ge=0)
    max_daily_periods: int | None = Field(default=None, ge=0)
    max_consecutive_periods: int | None = Field(default=None, ge=0)
    allow_double_period: bool = True


class TeacherView(ORMModel):
    id: str
    employee_no: str
    name: str
    subject_code: str
    weekly_capacity: int
    grade_ids: list[str]
    unavailable_slots: list[str]
    preferred_slots: list[str]
    declared_weekly_periods: int | None
    max_daily_periods: int | None
    max_consecutive_periods: int | None
    allow_double_period: bool
    source_profile: dict[str, Any]
    active: bool
    revision: int


class AdminClassCreate(BaseModel):
    term_id: str
    name: str
    grade: str
    class_type: str = "普通班"
    head_teacher_id: str | None = None
    fixed_room_id: str | None = None
    student_count: int = Field(default=0, ge=0)


class AdminClassView(ORMModel):
    id: str
    term_id: str
    name: str
    grade: str
    class_type: str
    head_teacher_id: str | None
    fixed_room_id: str | None
    student_count: int
    revision: int


class StudentCreate(BaseModel):
    student_no: str
    name: str
    admin_class_id: str
    selection: list[str] = []
    special_tags: list[str] = []


class StudentView(ORMModel):
    id: str
    student_no: str
    name: str
    admin_class_id: str
    selection: list[str]
    special_tags: list[str]
    revision: int


class RoomCreate(BaseModel):
    name: str
    room_type: str = "普通教室"
    capacity: int = Field(gt=0)
    unavailable_slots: list[str] = []
    allows_walking: bool = True


class RoomView(ORMModel):
    id: str
    name: str
    room_type: str
    capacity: int
    unavailable_slots: list[str]
    allows_walking: bool
    revision: int


class SubjectCreate(BaseModel):
    code: str
    name: str
    room_type: str | None = None
    importance_tier: str = "C"
    time_preferences: dict[str, Any] = {}


class SubjectView(ORMModel):
    id: str
    code: str
    name: str
    room_type: str | None
    importance_tier: str
    time_preferences: dict[str, Any]
    revision: int


class TeachingClassCreate(BaseModel):
    term_id: str
    name: str
    grade: str
    subject_id: str
    teacher_id: str | None = None
    room_id: str | None = None
    max_size: int = Field(default=56, gt=0)
    weekly_lessons: int = Field(default=0, ge=0)
    walking_group_id: str | None = None


class TeachingClassView(ORMModel):
    id: str
    term_id: str
    name: str
    grade: str
    subject_id: str
    teacher_id: str | None
    room_id: str | None
    max_size: int
    weekly_lessons: int
    walking_group_id: str | None
    revision: int


class MembershipReplace(BaseModel):
    student_ids: list[str]
    expected_revision: int


class WalkingGroupCreate(BaseModel):
    term_id: str
    code: str
    name: str
    grade: str
    weekly_occurrences: int = Field(ge=1)
    duration: int = Field(default=1, ge=1, le=3)
    admin_class_ids: list[str]
    teaching_class_ids: list[str]


class WalkingGroupView(ORMModel):
    id: str
    term_id: str
    code: str
    name: str
    grade: str
    weekly_occurrences: int
    duration: int
    admin_class_ids: list[str]
    revision: int
    teaching_class_ids: list[str] = []


class CourseRequirementCreate(BaseModel):
    term_id: str
    subject_id: str
    target_type: Literal["admin_class", "teaching_class"]
    target_id: str
    teacher_id: str
    room_id: str | None = None
    weekly_lessons: int = Field(ge=1)
    duration: int = Field(default=1, ge=1, le=3)
    walking_group_id: str | None = None
    locked_slots: list[str] = []
    importance_tier: str | None = None
    time_preferences: dict[str, Any] = {}


class CourseRequirementView(ORMModel):
    id: str
    term_id: str
    subject_id: str
    target_type: str
    target_id: str
    teacher_id: str
    room_id: str | None
    weekly_lessons: int
    duration: int
    walking_group_id: str | None
    locked_slots: list[str]
    importance_tier: str | None
    time_preferences: dict[str, Any]
    revision: int


class RuleCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "term_id": "term-id",
                    "rule_type": "consecutive",
                    "schema_version": 2,
                    "scope": {
                        "type": "requirement",
                        "requirement_ids": ["requirement-id"],
                    },
                    "hardness": "hard",
                    "weight_level": 5,
                    "parameters": {
                        "block_length": 2,
                        "block_occurrences_per_week": 2,
                        "single_occurrences_per_week": 1,
                    },
                    "enabled": True,
                }
            ]
        }
    )
    term_id: str
    rule_type: str
    schema_version: int = 1
    scope: dict[str, Any]
    hardness: Literal["hard", "soft"] = "hard"
    weight_level: int = Field(default=3, ge=1, le=5)
    parameters: dict[str, Any]
    effective_from: date | None = None
    effective_to: date | None = None
    enabled: bool = True


class RuleView(ORMModel):
    id: str
    term_id: str
    rule_type: str
    schema_version: int
    scope: dict[str, Any]
    hardness: str
    weight_level: int
    parameters: dict[str, Any]
    effective_from: date | None
    effective_to: date | None
    enabled: bool
    revision: int


class RuleCatalogFieldView(BaseModel):
    key: str
    label: str
    field_type: str
    required: bool = False
    minimum: int | None = None
    maximum: int | None = None


class RuleCatalogItemView(BaseModel):
    rule_type: str
    schema_version: int
    label: str
    category: str
    description: str
    default_hardness: Literal["hard", "soft"]
    allowed_hardness: list[Literal["hard", "soft"]]
    default_weight: int = Field(ge=1, le=5)
    scope_modes: list[str]
    fields: list[RuleCatalogFieldView]


class ReadinessMetric(BaseModel):
    key: str
    label: str
    value: int
    status: str
    detail: str


class IssueView(BaseModel):
    level: str
    code: str
    title: str
    detail: str
    related_entities: list[dict[str, Any]] = []
    remediation: list[str] = []
    # Import issues locate the problem to a file row and column.
    row_number: int | None = None
    field: str | None = None


class ReadinessResponse(BaseModel):
    score: int
    can_schedule: bool
    metrics: list[ReadinessMetric]
    issues: list[IssueView]


class DashboardResponse(BaseModel):
    school: str
    term: TermView | None
    current_version: dict[str, Any] | None
    readiness: ReadinessResponse
    recent_jobs: list[dict[str, Any]]


class ImportMappingRequest(BaseModel):
    mapping: dict[str, str]


class AIProviderCreate(BaseModel):
    kind: Literal["openai", "anthropic", "gemini", "deepseek", "kimi", "openrouter", "custom"]
    protocol: Literal[
        "openai_chat", "openai_responses", "anthropic_messages", "gemini_generate_content"
    ] = "openai_chat"
    name: str = Field(min_length=1, max_length=120)
    scope: Literal["school", "personal"] = "personal"
    base_url: str = Field(min_length=8, max_length=512)
    models_url: str = Field(default="", max_length=512)
    model: str = Field(default="", max_length=160)
    api_key: str = Field(default="", max_length=4096)
    custom_headers: dict[str, str] = {}
    settings: dict[str, Any] = {}
    is_default: bool = False
    enabled: bool = True
    notes: str = Field(default="", max_length=2000)


class AIProviderPatch(BaseModel):
    expected_revision: int = Field(ge=1)
    protocol: (
        Literal["openai_chat", "openai_responses", "anthropic_messages", "gemini_generate_content"]
        | None
    ) = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    base_url: str | None = Field(default=None, min_length=8, max_length=512)
    models_url: str | None = Field(default=None, max_length=512)
    model: str | None = Field(default=None, max_length=160)
    api_key: str | None = Field(default=None, max_length=4096)
    custom_headers: dict[str, str] | None = None
    settings: dict[str, Any] | None = None
    is_default: bool | None = None
    enabled: bool | None = None
    notes: str | None = Field(default=None, max_length=2000)


class AIProviderView(ORMModel):
    id: str
    kind: str
    protocol: str
    name: str
    scope: str
    owner_user_id: str | None
    base_url: str
    models_url: str
    model: str
    api_key_hint: str
    settings: dict[str, Any]
    capabilities: dict[str, Any]
    is_default: bool
    enabled: bool
    notes: str
    revision: int


class AIModelView(BaseModel):
    id: str
    name: str
    context_length: int | None = None
    supports_structured_output: bool | None = None
    supports_vision: bool | None = None


class AIProviderTestView(BaseModel):
    model_catalog_status: Literal["available", "unavailable", "not_provided"] = "not_provided"
    models_ok: bool = False
    structured_ok: bool = False
    ok: bool
    latency_ms: int
    model_count: int
    selected_model_available: bool


class AIAssetView(ORMModel):
    id: str
    filename: str
    media_type: str
    size_bytes: int
    status: str
    contains_sensitive: bool
    extraction_summary: dict[str, Any]


class AIDatasetView(ORMModel):
    id: str
    import_type: str
    schema_version: int
    rows: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    warnings: list[str]
    validation_summary: dict[str, Any]
    artifact_path: str | None
    import_batch_id: str | None
    revision: int


class AIClarificationView(ORMModel):
    id: str
    question: str
    field: str | None
    required: bool
    answer: str | None
    status: str


class AIConversionView(ORMModel):
    id: str
    attempts: int = 0
    recovering: bool = False
    retryable: bool = False
    term_id: str
    provider_profile_id: str
    provider_snapshot: dict[str, Any]
    status: str
    stage: str
    progress: int
    consent_required: bool
    cancel_requested: bool
    input_tokens: int
    output_tokens: int
    assumptions: list[str]
    error: dict[str, Any] | None
    workspace_id: str | None
    revision: int
    created_at: datetime
    updated_at: datetime
    assets: list[AIAssetView] = []
    datasets: list[AIDatasetView] = []
    clarifications: list[AIClarificationView] = []


class AIConsentRequest(BaseModel):
    accepted: bool


class AIAnswerItem(BaseModel):
    clarification_id: str
    answer: str = Field(min_length=1, max_length=4000)


class AIAnswersRequest(BaseModel):
    answers: list[AIAnswerItem] = Field(min_length=1)


class AIConversationMessageView(ORMModel):
    id: str
    role: str
    kind: str
    content: str
    contains_sensitive: bool
    metadata_json: dict[str, Any]
    created_at: datetime


class AIIntakeSessionView(BaseModel):
    id: str
    attempts: int = 0
    recovering: bool = False
    retryable: bool = False
    term_id: str
    provider_profile_id: str
    provider_snapshot: dict[str, Any]
    status: str
    stage: str
    progress: int
    consent_required: bool
    semantic_draft: dict[str, Any]
    compiled_plan: dict[str, Any]
    findings: list[dict[str, Any]]
    current_question: dict[str, Any] | None
    questions: list[dict[str, Any]] = []
    schedule_plan_id: str | None
    schedule_job_id: str | None
    result_version_id: str | None = None
    error: dict[str, Any] | None
    input_tokens: int
    output_tokens: int
    revision: int
    created_at: datetime
    updated_at: datetime
    messages: list[AIConversationMessageView] = []


class AIIntakeMessageRequest(BaseModel):
    question_ids: list[str] = []
    expected_revision: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=20_000)


class AIIntakeDraftPatch(BaseModel):
    expected_revision: int = Field(ge=1)
    semantic_draft: dict[str, Any]


class AIIntakeConfirmRequest(BaseModel):
    expected_revision: int = Field(ge=1)
    scope: dict[str, Any] | None = None
    profile: str = Field(default="balanced", max_length=40)
    confirm_shared_priority: bool = False
    base_version_id: str | None = None
    base_revision: int | None = Field(default=None, ge=1)
    preservation_mode: Literal["manual_and_locked", "locked_only", "none"] | None = None


class AIDatasetPatch(BaseModel):
    expected_revision: int = Field(ge=1)
    rows: list[dict[str, Any]]


class ImportWorkspaceView(ORMModel):
    id: str
    term_id: str
    source_type: str
    source_id: str | None
    status: str
    batch_ids: list[str]
    summary: dict[str, Any]
    revision: int
    committed_at: datetime | None


class ImportFieldResult(BaseModel):
    field: str
    label: str
    kind: str
    required: bool
    source_column: str | None


class ImportSummary(BaseModel):
    batch_id: str
    status: str
    filename: str
    import_type: str
    mapping: dict[str, str]
    summary: dict[str, Any]
    issues: list[IssueView]
    headers: list[str] = []
    unmapped_columns: list[str] = []
    field_results: list[ImportFieldResult] = []
    pending: list[IssueView] = []
    # First rows after mapping, so the operator can eyeball the data before committing.
    preview_rows: list[dict[str, Any]] = []


class SchedulePlanCreate(BaseModel):
    term_id: str
    name: str
    scope: dict[str, Any] = {"type": "grade", "grades": ["高一"]}
    profile: str = "balanced"
    base_version_id: str | None = None
    preserve_locked: bool = True
    preservation_mode: Literal["manual_and_locked", "locked_only", "none"] | None = None
    base_revision: int | None = Field(default=None, ge=1)
    effective_from: date | None = None
    effective_to: date | None = None


class SchedulePlanView(ORMModel):
    id: str
    term_id: str
    name: str
    scope: dict[str, Any]
    profile: str
    base_version_id: str | None
    preserve_locked: bool
    preservation_mode: str | None = None
    base_revision: int | None = None
    effective_from: date | None
    effective_to: date | None
    revision: int


class ScheduleJobView(ORMModel):
    id: str
    revision: int
    attempts: int = 0
    recovering: bool = False
    retryable: bool = False
    plan_id: str
    snapshot_id: str
    status: str
    stage: str
    progress: int
    feasible: bool
    score: int
    cancel_requested: bool
    result_version_id: str | None
    error: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime


class EntryView(ORMModel):
    id: str
    requirement_id: str
    occurrence: int
    day: int
    period_id: str
    teacher_id: str
    target_type: str
    target_id: str
    room_id: str | None
    walking_group_id: str | None
    duration: int
    locked: bool
    revision: int
    manual_fields: list[str] = []
    # Safe display metadata is attached only to entries already visible to the
    # caller.  It lets read-only users render their own schedule without
    # granting access to the underlying entity lists.
    teacher_name: str | None = None
    room_name: str | None = None
    target_name: str | None = None
    subject_name: str | None = None
    walking_group_name: str | None = None


class VersionDiffPosition(BaseModel):
    day: int
    period_id: str
    teacher_id: str
    room_id: str | None


class VersionDiffOccurrence(BaseModel):
    requirement_id: str
    occurrence: int
    before: VersionDiffPosition | None
    after: VersionDiffPosition | None


class VersionDiffAssignment(VersionDiffPosition):
    occurrence: int
    target_type: str
    target_id: str
    duration: int
    walking_group_id: str | None


class VersionDiffActualChange(BaseModel):
    requirement_id: str
    before: list[VersionDiffAssignment]
    after: list[VersionDiffAssignment]


class ScheduleVersionDiffView(BaseModel):
    changes: list[VersionDiffOccurrence]
    count: int
    actual_changes: list[VersionDiffActualChange]
    actual_count: int
    actual_moved: int
    actual_added: int
    actual_removed: int
    affected_students: int | None
    affected_students_status: Literal["counted", "roster_incomplete", "not_visible"]


class ScheduleActivityView(BaseModel):
    id: str
    name: str
    day: int
    period_id: str
    target_ids: list[str] = []
    grade: str | None = None
    display_mode: Literal["visible", "reserve_only"]


class PreferenceQuality(BaseModel):
    met: int
    total: int


class SolverLayerView(BaseModel):
    name: str
    objective: float
    bound: float
    optimal: bool


class ScheduleQualityView(BaseModel):
    scheduled_occurrences: int
    expected_occurrences: int
    scheduled_periods: int
    expected_periods: int
    hard_conflicts: int
    soft_violations: int
    soft_penalty: int
    teacher_preference: PreferenceQuality | None
    course_preference: PreferenceQuality | None
    teacher_gaps: int | None
    solver_status: str | None = None
    generated_revision: int | None = None
    layers: list[SolverLayerView] = Field(default_factory=list)


class MoveQualityChange(BaseModel):
    soft_violations_delta: int
    soft_penalty_delta: int
    hard_conflicts: int


class ScheduleVersionView(ORMModel):
    id: str
    term_id: str
    parent_version_id: str | None
    name: str
    state: str
    effective_from: date | None
    effective_to: date | None
    quality_score: int
    quality: ScheduleQualityView | None = None
    incomplete_reasons: list[dict[str, Any]]
    validation_version: int
    validation_report: dict[str, Any]
    strategy_review: dict[str, Any] = {}
    revision: int
    display_metadata: dict[str, Any] = Field(default_factory=dict)
    entries: list[EntryView] = []
    activities: list[ScheduleActivityView] = []


class ScheduleValidationResponse(BaseModel):
    valid: bool
    hard_conflicts: int
    soft_violations: int
    score_delta: int
    issues: list[IssueView]
    rule_evidence: list[dict[str, Any]] = []
    entry_count: int
    strategy_review: dict[str, Any] = {}


class MovePreviewRequest(BaseModel):
    entry_id: str
    day: int = Field(ge=0, le=6)
    period_id: str
    swap_entry_id: str | None = None
    # The revision the client believes is current. A mismatch means the preview
    # was computed against a stale timetable, so it must not be applied.
    expected_revision: int | None = Field(default=None, ge=1)


class MoveTargetOccupant(BaseModel):
    entry_id: str
    teacher_id: str | None = None
    target_type: str
    target_id: str
    duration: int
    locked: bool


class MovePreviewResponse(BaseModel):
    quality_change: MoveQualityChange | None = None
    level: Literal["ok", "soft", "hard"]
    title: str
    conflicts: list[IssueView]
    score_delta: int
    affected_entry_ids: list[str]
    # Revision this result was computed against; echo it back with the command.
    revision: int = 0
    # Courses already sitting in the target slot. When more than one is present
    # the operator must pick a swap target explicitly.
    occupants: list[MoveTargetOccupant] = []
    requires_swap_choice: bool = False


class ScheduleCommandRequest(BaseModel):
    command_type: Literal[
        "MoveSession",
        "SwapSessions",
        "ChangeRoom",
        "ChangeTeacher",
        "LockSession",
        "UnlockSession",
        "MoveWalkingGroup",
        "Undo",
    ]
    expected_revision: int
    payload: dict[str, Any]
    idempotency_key: str = Field(min_length=8, max_length=100)
    allow_conflicting_draft: bool = False


class LocalReplanRequest(BaseModel):
    scope: Literal["course", "class", "teacher", "day", "walking_group", "room"]
    object_id: str
    expected_revision: int
    preservation_mode: Literal["manual_and_locked", "locked_only", "none"] | None = None


class StrategyDecisionRequest(BaseModel):
    expected_revision: int = Field(ge=1)
    validation_digest: str = Field(min_length=64, max_length=64)
    decision: Literal["accept", "manual"]


class PublishRequest(BaseModel):
    name: str
    effective_from: date
    effective_to: date
    expected_revision: int
    notes: str = ""


class ExportRequest(BaseModel):
    version_id: str
    format: Literal["xlsx", "pdf"]
    scope: dict[str, Any] = {"type": "all"}


class ExportView(ORMModel):
    id: str
    revision: int
    attempts: int = 0
    recovering: bool = False
    retryable: bool = False
    version_id: str
    format: str
    scope: dict[str, Any]
    status: str
    filename: str | None
    storage_path: str | None
    error: str | None
    created_at: datetime
