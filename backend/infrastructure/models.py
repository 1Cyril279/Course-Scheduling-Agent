from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.infrastructure.database import Base
from backend.shared.ids import new_id


def utc_now() -> datetime:
    return datetime.now(UTC)


class IdMixin:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class SchoolScopedMixin:
    school_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("schools.id", ondelete="CASCADE"), index=True
    )


class RevisionMixin:
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)


class JobExecutionMixin:
    worker_claim: Mapped[str | None] = mapped_column(String(36), index=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_round: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    recovering: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    retryable: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class School(Base, IdMixin, TimestampMixin):
    __tablename__ = "schools"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Shanghai")


class AccountRole(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "account_roles"
    __table_args__ = (UniqueConstraint("school_id", "name"),)

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    base_role: Mapped[str] = mapped_column(String(40), nullable=False)
    permissions: Mapped[list[str]] = mapped_column(JSON, default=list)
    built_in: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(36))


class User(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("school_id", "username"),)

    username: Mapped[str] = mapped_column(String(80), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    role_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("account_roles.id", ondelete="RESTRICT"), index=True
    )
    assigned_role: Mapped[AccountRole | None] = relationship()
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    grade_scope: Mapped[list[str]] = mapped_column(JSON, default=list)
    teacher_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("teachers.id", ondelete="SET NULL"), index=True
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class UserSession(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "user_sessions"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Term(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "terms"
    __table_args__ = (UniqueConstraint("school_id", "academic_year", "semester"),)

    academic_year: Mapped[str] = mapped_column(String(32))
    semester: Mapped[str] = mapped_column(String(24))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    teaching_days: Mapped[list[int]] = mapped_column(JSON, default=lambda: [0, 1, 2, 3, 4])
    active: Mapped[bool] = mapped_column(Boolean, default=False)


class ScheduleConfig(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "schedule_configs"
    __table_args__ = (
        UniqueConstraint("term_id", "version", name="uq_schedule_config_term_version"),
    )

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    definition: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"))
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))


class CoursePriorityScheme(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "course_priority_schemes"
    __table_args__ = (UniqueConstraint("school_id"),)

    tiers: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)


class Period(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "periods"
    __table_args__ = (
        UniqueConstraint(
            "schedule_config_id",
            "profile_key",
            "sequence",
            name="uq_period_config_profile_sequence",
        ),
    )

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    schedule_config_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("schedule_configs.id", ondelete="RESTRICT"), index=True
    )
    profile_key: Mapped[str] = mapped_column(String(64), default="legacy")
    block_key: Mapped[str] = mapped_column(String(64), default="")
    sequence: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(40))
    starts_at: Mapped[str] = mapped_column(String(8))
    ends_at: Mapped[str] = mapped_column(String(8))
    segment: Mapped[str] = mapped_column(String(24), default="morning")
    kind: Mapped[str] = mapped_column(String(24), default="lesson")
    duration_minutes: Mapped[int] = mapped_column(Integer, default=40)
    schedulable: Mapped[bool] = mapped_column(Boolean, default=True)
    start_mode: Mapped[str] = mapped_column(String(24), default="any")
    can_chain_next: Mapped[bool] = mapped_column(Boolean, default=True)
    allows_consecutive: Mapped[bool] = mapped_column(Boolean, default=True)


class Teacher(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "teachers"
    __table_args__ = (UniqueConstraint("school_id", "employee_no"),)

    employee_no: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(80))
    subject_code: Mapped[str] = mapped_column(String(40))
    # Load ceiling enforced by the solver. Distinct from declared_weekly_periods,
    # which is the workload stated by the school and is not a cap.
    weekly_capacity: Mapped[int] = mapped_column(Integer, default=0)
    grade_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    unavailable_slots: Mapped[list[str]] = mapped_column(JSON, default=list)
    preferred_slots: Mapped[list[str]] = mapped_column(JSON, default=list)
    declared_weekly_periods: Mapped[int | None] = mapped_column(Integer)
    max_daily_periods: Mapped[int | None] = mapped_column(Integer)
    max_consecutive_periods: Mapped[int | None] = mapped_column(Integer)
    allow_double_period: Mapped[bool] = mapped_column(Boolean, default=True)
    source_profile: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class AdminClass(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "admin_classes"
    __table_args__ = (UniqueConstraint("school_id", "term_id", "name"),)

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    grade: Mapped[str] = mapped_column(String(24), index=True)
    class_type: Mapped[str] = mapped_column(String(32), default="普通班")
    head_teacher_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("teachers.id", ondelete="SET NULL")
    )
    fixed_room_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("rooms.id", ondelete="SET NULL")
    )
    student_count: Mapped[int] = mapped_column(Integer, default=0)
    source_profile: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Student(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "students"
    __table_args__ = (UniqueConstraint("school_id", "student_no"),)

    student_no: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(80))
    admin_class_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("admin_classes.id", ondelete="RESTRICT"), index=True
    )
    selection: Mapped[list[str]] = mapped_column(JSON, default=list)
    special_tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    source_profile: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Room(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "rooms"
    __table_args__ = (UniqueConstraint("school_id", "name"),)

    name: Mapped[str] = mapped_column(String(80))
    room_type: Mapped[str] = mapped_column(String(40), default="普通教室")
    capacity: Mapped[int] = mapped_column(Integer)
    unavailable_slots: Mapped[list[str]] = mapped_column(JSON, default=list)
    allows_walking: Mapped[bool] = mapped_column(Boolean, default=True)


class Subject(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "subjects"
    __table_args__ = (UniqueConstraint("school_id", "code"),)

    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(80))
    room_type: Mapped[str | None] = mapped_column(String(40))
    importance_tier: Mapped[str] = mapped_column(String(24), default="C")
    time_preferences: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class TeachingClass(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "teaching_classes"
    __table_args__ = (UniqueConstraint("school_id", "term_id", "name"),)

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    grade: Mapped[str] = mapped_column(String(24))
    subject_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("subjects.id", ondelete="RESTRICT")
    )
    teacher_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("teachers.id", ondelete="SET NULL")
    )
    room_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("rooms.id", ondelete="SET NULL")
    )
    max_size: Mapped[int] = mapped_column(Integer, default=56)
    weekly_lessons: Mapped[int] = mapped_column(Integer, default=0)
    walking_group_id: Mapped[str | None] = mapped_column(String(36), index=True)


class TeachingClassMembership(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "teaching_class_memberships"
    __table_args__ = (UniqueConstraint("teaching_class_id", "student_id"),)

    teaching_class_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("teaching_classes.id", ondelete="CASCADE"), index=True
    )
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("students.id", ondelete="CASCADE"), index=True
    )


class WalkingGroup(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "walking_groups"
    __table_args__ = (UniqueConstraint("school_id", "term_id", "code"),)

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(100))
    grade: Mapped[str] = mapped_column(String(24))
    weekly_occurrences: Mapped[int] = mapped_column(Integer, default=1)
    duration: Mapped[int] = mapped_column(Integer, default=1)
    admin_class_ids: Mapped[list[str]] = mapped_column(JSON, default=list)


class CourseRequirement(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "course_requirements"

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    subject_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("subjects.id", ondelete="RESTRICT")
    )
    target_type: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[str] = mapped_column(String(36), index=True)
    teacher_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("teachers.id", ondelete="RESTRICT"), index=True
    )
    room_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("rooms.id", ondelete="SET NULL"), index=True
    )
    weekly_lessons: Mapped[int] = mapped_column(Integer)
    duration: Mapped[int] = mapped_column(Integer, default=1)
    resource_options: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default="{}"
    )
    walking_group_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("walking_groups.id", ondelete="SET NULL"), index=True
    )
    locked_slots: Mapped[list[str]] = mapped_column(JSON, default=list)
    importance_tier: Mapped[str | None] = mapped_column(String(24))
    time_preferences: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class RuleRecord(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "rules"

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    rule_type: Mapped[str] = mapped_column(String(64), index=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    scope: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    hardness: Mapped[str] = mapped_column(String(16), default="hard")
    weight_level: Mapped[int] = mapped_column(Integer, default=3)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    updated_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))


class ImportBatch(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "import_batches"

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    import_type: Mapped[str] = mapped_column(String(48))
    mode: Mapped[str] = mapped_column(String(24), default="upsert")
    filename: Mapped[str] = mapped_column(String(255))
    storage_path: Mapped[str] = mapped_column(String(512))
    file_sha256: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default="uploaded")
    mapping: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    rows: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))


class ImportIssue(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "import_issues"

    batch_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("import_batches.id", ondelete="CASCADE"), index=True
    )
    row_number: Mapped[int] = mapped_column(Integer)
    field: Mapped[str | None] = mapped_column(String(80))
    level: Mapped[str] = mapped_column(String(16))
    code: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)


class ImportWorkspace(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "import_workspaces"

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    source_type: Mapped[str] = mapped_column(String(32), default="ai_conversion")
    source_id: Mapped[str | None] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    batch_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AIProviderProfile(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "ai_provider_profiles"
    __table_args__ = (Index("ix_ai_provider_visibility", "school_id", "scope", "owner_user_id"),)

    kind: Mapped[str] = mapped_column(String(32))
    protocol: Mapped[str] = mapped_column(
        String(32), default="openai_chat", server_default="openai_chat"
    )
    name: Mapped[str] = mapped_column(String(120))
    scope: Mapped[str] = mapped_column(String(16), default="personal")
    owner_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    base_url: Mapped[str] = mapped_column(String(512))
    models_url: Mapped[str] = mapped_column(String(512))
    model: Mapped[str] = mapped_column(String(160), default="")
    encrypted_api_key: Mapped[str] = mapped_column(Text, default="")
    api_key_hint: Mapped[str] = mapped_column(String(16), default="")
    encrypted_headers: Mapped[str] = mapped_column(Text, default="")
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    updated_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))


class AIConversionJob(
    Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin, JobExecutionMixin
):
    __tablename__ = "ai_conversion_jobs"
    __table_args__ = (
        Index("ix_ai_conversion_created", "school_id", "created_at"),
        UniqueConstraint(
            "school_id",
            "created_by",
            "idempotency_key",
            name="uq_ai_conversion_idempotency",
        ),
    )

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    provider_profile_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_provider_profiles.id", ondelete="RESTRICT"), index=True
    )
    provider_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="created", index=True)
    stage: Mapped[str] = mapped_column(String(120), default="任务已创建")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    consent_required: Mapped[bool] = mapped_column(Boolean, default=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    prompt_version: Mapped[int] = mapped_column(Integer, default=1)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    event_sequence: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost: Mapped[str | None] = mapped_column(String(40))
    assumptions: Mapped[list[str]] = mapped_column(JSON, default=list)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    workspace_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("import_workspaces.id", ondelete="SET NULL"), index=True
    )
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    mode: Mapped[str] = mapped_column(String(24), default="conversion", index=True)
    semantic_draft: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    compiled_plan: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    current_question: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    schedule_plan_id: Mapped[str | None] = mapped_column(String(36), index=True)
    schedule_job_id: Mapped[str | None] = mapped_column(String(36), index=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AIInputAsset(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "ai_input_assets"

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_conversion_jobs.id", ondelete="CASCADE"), index=True
    )
    filename: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(120))
    storage_path: Mapped[str] = mapped_column(String(512))
    file_sha256: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="uploaded")
    contains_sensitive: Mapped[bool] = mapped_column(Boolean, default=False)
    extracted_text_path: Mapped[str | None] = mapped_column(String(512))
    extraction_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class AIConversionDataset(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "ai_conversion_datasets"
    __table_args__ = (UniqueConstraint("job_id", "import_type", name="uq_ai_job_import_type"),)

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_conversion_jobs.id", ondelete="CASCADE"), index=True
    )
    import_type: Mapped[str] = mapped_column(String(48))
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    rows: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    validation_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    artifact_path: Mapped[str | None] = mapped_column(String(512))
    import_batch_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("import_batches.id", ondelete="SET NULL"), index=True
    )


class AIClarification(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "ai_clarifications"

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_conversion_jobs.id", ondelete="CASCADE"), index=True
    )
    dataset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("ai_conversion_datasets.id", ondelete="CASCADE")
    )
    question: Mapped[str] = mapped_column(Text)
    field: Mapped[str | None] = mapped_column(String(80))
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    answer: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="open")
    answered_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AIConversationMessage(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "ai_conversation_messages"
    __table_args__ = (Index("ix_ai_conversation_job_created", "job_id", "created_at"),)

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_conversion_jobs.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(32), default="message")
    content: Mapped[str] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(String(64), index=True)
    contains_sensitive: Mapped[bool] = mapped_column(Boolean, default=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class AIConsentRecord(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "ai_consent_records"
    __table_args__ = (UniqueConstraint("job_id", name="uq_ai_consent_job"),)

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_conversion_jobs.id", ondelete="CASCADE"), index=True
    )
    actor_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    provider_name: Mapped[str] = mapped_column(String(120))
    model: Mapped[str] = mapped_column(String(160))
    notice_version: Mapped[int] = mapped_column(Integer, default=1)
    asset_hashes: Mapped[list[str]] = mapped_column(JSON, default=list)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AIJobEvent(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "ai_job_events"
    __table_args__ = (Index("ix_ai_job_events_job_sequence", "job_id", "sequence", unique=True),)

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_conversion_jobs.id", ondelete="CASCADE"), index=True
    )
    event_type: Mapped[str] = mapped_column(String(64))
    sequence: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class SchedulePlan(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "schedule_plans"

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    scope: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    profile: Mapped[str] = mapped_column(String(40), default="balanced")
    base_version_id: Mapped[str | None] = mapped_column(String(36))
    preserve_locked: Mapped[bool] = mapped_column(Boolean, default=True)
    preservation_mode: Mapped[str | None] = mapped_column(String(32))
    base_revision: Mapped[int | None] = mapped_column(Integer)
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))


class ScheduleSnapshot(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "schedule_snapshots"

    plan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("schedule_plans.id", ondelete="CASCADE"), index=True
    )
    term_id: Mapped[str] = mapped_column(String(36), ForeignKey("terms.id"))
    data_version: Mapped[int] = mapped_column(Integer)
    rule_version: Mapped[int] = mapped_column(Integer)
    input_hash: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class ScheduleJob(
    Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin, JobExecutionMixin
):
    __tablename__ = "schedule_jobs"

    plan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("schedule_plans.id", ondelete="CASCADE"), index=True
    )
    snapshot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("schedule_snapshots.id"), index=True
    )
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(80), default="任务已创建")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    feasible: Mapped[bool] = mapped_column(Boolean, default=False)
    score: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    result_version_id: Mapped[str | None] = mapped_column(String(36))
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    event_sequence: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))


class JobEvent(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "job_events"
    __table_args__ = (
        Index("ix_job_events_job_created", "job_id", "created_at"),
        Index("ix_job_events_job_sequence", "job_id", "sequence", unique=True),
    )

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("schedule_jobs.id", ondelete="CASCADE"), index=True
    )
    event_type: Mapped[str] = mapped_column(String(48))
    sequence: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ScheduleVersion(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "schedule_versions"
    __table_args__ = (Index("ix_schedule_versions_term_state", "term_id", "state"),)

    term_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("terms.id", ondelete="CASCADE"), index=True
    )
    parent_version_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("schedule_versions.id")
    )
    snapshot_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("schedule_snapshots.id"))
    name: Mapped[str] = mapped_column(String(120))
    state: Mapped[str] = mapped_column(String(32), default="draft")
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    quality_score: Mapped[int] = mapped_column(Integer, default=0)
    incomplete_reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    validation_version: Mapped[int] = mapped_column(Integer, default=0)
    validation_report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    strategy_review: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"))
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))


class ScheduleEntry(Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin):
    __tablename__ = "schedule_entries"
    __table_args__ = (Index("ix_schedule_entries_version_slot", "version_id", "day", "period_id"),)

    version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("schedule_versions.id", ondelete="CASCADE"), index=True
    )
    requirement_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("course_requirements.id"), index=True
    )
    occurrence: Mapped[int] = mapped_column(Integer, default=0)
    day: Mapped[int] = mapped_column(Integer)
    period_id: Mapped[str] = mapped_column(String(36), ForeignKey("periods.id"))
    teacher_id: Mapped[str] = mapped_column(String(36), ForeignKey("teachers.id"))
    target_type: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[str] = mapped_column(String(36), index=True)
    room_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("rooms.id"))
    walking_group_id: Mapped[str | None] = mapped_column(String(36), index=True)
    duration: Mapped[int] = mapped_column(Integer, default=1)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ScheduleCommand(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "schedule_commands"
    __table_args__ = (
        UniqueConstraint("school_id", "idempotency_key"),
        UniqueConstraint("reverts_command_id"),
    )

    version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("schedule_versions.id", ondelete="CASCADE"), index=True
    )
    command_type: Mapped[str] = mapped_column(String(48))
    expected_revision: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    inverse_payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    resulting_revision: Mapped[int] = mapped_column(Integer)
    reverts_command_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("schedule_commands.id"), index=True
    )


class IdempotencyRecord(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint(
            "school_id",
            "actor_id",
            "operation",
            "idempotency_key",
            name="uq_idempotency_operation_key",
        ),
    )

    actor_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    operation: Mapped[str] = mapped_column(String(80))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    request_hash: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[str | None] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(24), default="completed")


class AuditLog(Base, IdMixin, SchoolScopedMixin):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_created", "school_id", "created_at"),)

    actor_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity_type: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str | None] = mapped_column(String(36))
    trace_id: Mapped[str] = mapped_column(String(36), index=True)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class OutboxMessage(Base, IdMixin, SchoolScopedMixin, TimestampMixin):
    __tablename__ = "outbox_messages"

    topic: Mapped[str] = mapped_column(String(80), index=True)
    aggregate_id: Mapped[str] = mapped_column(String(36), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExportJob(
    Base, IdMixin, SchoolScopedMixin, TimestampMixin, RevisionMixin, JobExecutionMixin
):
    __tablename__ = "export_jobs"

    version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("schedule_versions.id"), index=True
    )
    format: Mapped[str] = mapped_column(String(16))
    scope: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="queued")
    filename: Mapped[str | None] = mapped_column(String(255))
    storage_path: Mapped[str | None] = mapped_column(String(512))
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
