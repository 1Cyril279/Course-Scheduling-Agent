from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.infrastructure.models import (
    CoursePriorityScheme,
    CourseRequirement,
    Period,
    ScheduleConfig,
    Subject,
    Term,
)
from backend.shared.errors import DomainError

DEFAULT_TIERS = [
    {"code": "A", "name": "A类课程", "rank": 1, "weight": 8, "color": "#4f5bd5"},
    {"code": "B", "name": "B类课程", "rank": 2, "weight": 4, "color": "#477ca8"},
    {"code": "C", "name": "C类课程", "rank": 3, "weight": 2, "color": "#5f8d79"},
    {"code": "D", "name": "D类课程", "rank": 4, "weight": 1, "color": "#8a7d66"},
]


def _minutes(value: str) -> int:
    try:
        hour, minute = (int(item) for item in value.split(":"))
    except (TypeError, ValueError) as exc:
        raise DomainError("schedule_config.invalid_time", f"时间格式不正确：{value}") from exc
    if hour not in range(24) or minute not in range(60):
        raise DomainError("schedule_config.invalid_time", f"时间格式不正确：{value}")
    return hour * 60 + minute


def _clock(value: int) -> str:
    return f"{value // 60:02d}:{value % 60:02d}"


def _block(
    key: str,
    name: str,
    starts_at: str,
    duration: int,
    segment: str,
    *,
    kind: str = "lesson",
    schedulable: bool = True,
    start_mode: str = "any",
    can_chain_next: bool = True,
) -> dict[str, Any]:
    return {
        "key": key,
        "name": name,
        "kind": kind,
        "starts_at": starts_at,
        "duration_minutes": duration,
        "segment": segment,
        "schedulable": schedulable,
        "start_mode": start_mode,
        "can_chain_next": can_chain_next,
    }


def default_definition() -> dict[str, Any]:
    weekday = [
        _block("early", "早自习", "07:10", 40, "early_study", kind="study"),
        _block("m1", "上午第1节", "08:00", 40, "morning"),
        _block("m2", "上午第2节", "08:50", 40, "morning", can_chain_next=False),
        _block(
            "big_break",
            "大课间",
            "09:30",
            25,
            "break",
            kind="break",
            schedulable=False,
            start_mode="disabled",
            can_chain_next=False,
        ),
        _block("m3", "上午第3节", "09:55", 40, "morning"),
        _block("m4", "上午第4节", "10:45", 40, "morning"),
        _block("m5", "上午第5节", "11:35", 40, "morning", can_chain_next=False),
        _block("a1", "下午第1节", "14:00", 40, "afternoon"),
        _block("a2", "下午第2节", "14:50", 40, "afternoon"),
        _block("a3", "下午第3节", "15:40", 40, "afternoon"),
        _block("a4", "下午第4节", "16:30", 40, "afternoon", can_chain_next=False),
        _block("e1", "晚自习第1节", "19:00", 50, "evening"),
        _block("e2", "晚自习第2节", "20:00", 50, "evening"),
        _block("e3", "晚自习第3节", "21:00", 50, "evening", can_chain_next=False),
    ]
    weekend: list[dict[str, Any]] = []
    starts = [
        "08:00",
        "08:50",
        "09:50",
        "10:40",
        "11:40",
        "12:30",
        "14:00",
        "14:50",
        "15:50",
        "16:40",
    ]
    for index, starts_at in enumerate(starts, 1):
        morning = index <= 6
        weekend.append(
            _block(
                f"w{index}",
                f"{'上午' if morning else '下午'}第{index if morning else index - 6}节",
                starts_at,
                40,
                "morning" if morning else "afternoon",
                start_mode="block_only" if index % 2 else "continuation",
                can_chain_next=index % 2 == 1,
            )
        )
    return {
        "profiles": [
            {"key": "weekday", "name": "周中作息", "blocks": weekday},
            {"key": "weekend", "name": "周末双节作息", "blocks": weekend},
        ],
        "assignments": [
            {
                "day": day,
                "profile_key": "weekday" if day <= 4 else "weekend",
                "enabled": day <= 4,
            }
            for day in range(7)
        ],
        "time_bands": [
            {
                "key": "afternoon_first",
                "name": "下午第一节",
                "slots": [f"{day}:7" for day in range(5)],
            },
            {
                "key": "morning_first",
                "name": "上午第一节",
                "slots": [f"{day}:2" for day in range(5)],
            },
        ],
    }


def validate_definition(definition: dict[str, Any]) -> None:
    profiles = definition.get("profiles")
    assignments = definition.get("assignments")
    time_bands = definition.get("time_bands", [])
    if not isinstance(profiles, list) or not profiles:
        raise DomainError("schedule_config.profiles_required", "至少需要一套每日作息模板")
    if not isinstance(assignments, list):
        raise DomainError("schedule_config.assignments_required", "星期分配格式不正确")
    profile_keys: set[str] = set()
    slot_sequences: dict[str, int] = {}
    for profile in profiles:
        key = str(profile.get("key", "")).strip()
        if not key or key in profile_keys:
            raise DomainError("schedule_config.profile_key", "每日作息模板标识不能为空或重复")
        profile_keys.add(key)
        blocks = profile.get("blocks", [])
        if not isinstance(blocks, list) or not blocks or len(blocks) > 64:
            raise DomainError("schedule_config.blocks", "每套作息需要1到64个时间块")
        block_keys: set[str] = set()
        ranges: list[tuple[int, int, str]] = []
        schedulable: list[dict[str, Any]] = []
        for block in blocks:
            block_key = str(block.get("key", "")).strip()
            if not block_key or block_key in block_keys:
                raise DomainError(
                    "schedule_config.block_key",
                    f"{profile.get('name')}存在重复时间块",
                )
            block_keys.add(block_key)
            start = _minutes(str(block.get("starts_at", "")))
            duration = block.get("duration_minutes")
            if (
                not isinstance(duration, int)
                or isinstance(duration, bool)
                or not 1 <= duration <= 180
            ):
                raise DomainError("schedule_config.duration", "时间块时长必须在1到180分钟之间")
            ranges.append((start, start + duration, str(block.get("name", block_key))))
            if bool(block.get("schedulable", True)):
                mode = str(block.get("start_mode", "any"))
                if mode not in {"any", "block_only", "continuation", "disabled"}:
                    raise DomainError("schedule_config.start_mode", "课程起排方式不正确")
                schedulable.append(block)
        ranges.sort()
        for (_, left_end, left_name), (right_start, _, right_name) in zip(
            ranges, ranges[1:], strict=False
        ):
            if left_end > right_start:
                raise DomainError("schedule_config.overlap", f"{left_name}与{right_name}时间重叠")
        for index, block in enumerate(schedulable):
            mode = str(block.get("start_mode", "any"))
            if mode == "block_only" and (
                index + 1 >= len(schedulable)
                or not bool(block.get("can_chain_next"))
                or str(schedulable[index + 1].get("start_mode")) != "continuation"
            ):
                raise DomainError(
                    "schedule_config.block_boundary",
                    f"{block.get('name')}没有有效的连堂后续节次",
                )
        slot_sequences[key] = len(schedulable)
    enabled_days: set[int] = set()
    for item in assignments:
        day = item.get("day")
        if not isinstance(day, int) or day not in range(7) or day in enabled_days:
            if item.get("enabled", True):
                raise DomainError("schedule_config.assignment_day", "星期分配重复或无效")
        if item.get("enabled", True):
            enabled_days.add(day)
            if item.get("profile_key") not in profile_keys:
                raise DomainError("schedule_config.assignment_profile", "星期引用了不存在的模板")
    if not enabled_days:
        raise DomainError("schedule_config.no_teaching_day", "至少启用一个教学日")
    seen_bands: set[str] = set()
    valid_slots = {
        f"{item['day']}:{sequence}"
        for item in assignments
        if item.get("enabled", True)
        for sequence in range(1, slot_sequences.get(str(item.get("profile_key")), 0) + 1)
    }
    for band in time_bands:
        key = str(band.get("key", "")).strip()
        if not key or key in seen_bands:
            raise DomainError("schedule_config.time_band", "时间质量组标识不能为空或重复")
        seen_bands.add(key)
        invalid = set(str(item) for item in band.get("slots", [])) - valid_slots
        if invalid:
            raise DomainError(
                "schedule_config.time_band_slot",
                f"{band.get('name', key)}包含无效节次：{', '.join(sorted(invalid))}",
            )


def ensure_priority_scheme(db: Session, school_id: str) -> CoursePriorityScheme:
    scheme = db.scalar(
        select(CoursePriorityScheme).where(CoursePriorityScheme.school_id == school_id)
    )
    if scheme is None:
        scheme = CoursePriorityScheme(school_id=school_id, tiers=DEFAULT_TIERS)
        db.add(scheme)
        db.flush()
    return scheme


def published_config(db: Session, school_id: str, term_id: str) -> ScheduleConfig | None:
    return db.scalar(
        select(ScheduleConfig).where(
            ScheduleConfig.school_id == school_id,
            ScheduleConfig.term_id == term_id,
            ScheduleConfig.state == "published",
        )
    )


def create_initial_config(
    db: Session, school_id: str, term_id: str, actor_id: str
) -> ScheduleConfig:
    existing = published_config(db, school_id, term_id)
    if existing is not None:
        return existing
    config = ScheduleConfig(
        school_id=school_id,
        term_id=term_id,
        name="默认作息",
        version=1,
        state="draft",
        definition=default_definition(),
        created_by=actor_id,
    )
    db.add(config)
    db.flush()
    publish_config(db, config, actor_id)
    return config


def publish_config(db: Session, config: ScheduleConfig, actor_id: str) -> None:
    if config.state != "draft":
        raise DomainError("schedule_config.not_draft", "只有草稿作息可以发布", status=409)
    validate_definition(config.definition)
    band_keys = {str(item["key"]) for item in config.definition.get("time_bands", [])}
    references: list[tuple[str, dict[str, Any]]] = [
        (item.name, item.time_preferences or {})
        for item in db.scalars(select(Subject).where(Subject.school_id == config.school_id))
    ]
    references.extend(
        (item.id, item.time_preferences or {})
        for item in db.scalars(
            select(CourseRequirement).where(
                CourseRequirement.school_id == config.school_id,
                CourseRequirement.term_id == config.term_id,
            )
        )
    )
    invalid_references = sorted(
        {
            f"{label}:{band_key}"
            for label, preferences in references
            for band_key in preferences
            if band_key not in band_keys
        }
    )
    if invalid_references:
        raise DomainError(
            "schedule_config.time_preferences_stale",
            "仍有课程引用已删除的时间质量组",
            detail="；".join(invalid_references[:20]),
        )
    for current in db.scalars(
        select(ScheduleConfig).where(
            ScheduleConfig.school_id == config.school_id,
            ScheduleConfig.term_id == config.term_id,
            ScheduleConfig.state == "published",
        )
    ):
        current.state = "archived"
        current.revision += 1
    db.query(Period).filter(Period.schedule_config_id == config.id).delete()
    profiles = {str(item["key"]): item for item in config.definition.get("profiles", [])}
    for profile_key, profile in profiles.items():
        sequence = 0
        for block in profile.get("blocks", []):
            if not block.get("schedulable", True):
                continue
            sequence += 1
            start = _minutes(str(block["starts_at"]))
            duration = int(block["duration_minutes"])
            db.add(
                Period(
                    school_id=config.school_id,
                    term_id=config.term_id,
                    schedule_config_id=config.id,
                    profile_key=profile_key,
                    block_key=str(block["key"]),
                    sequence=sequence,
                    name=str(block["name"]),
                    starts_at=str(block["starts_at"]),
                    ends_at=_clock(start + duration),
                    segment=str(block.get("segment", "other")),
                    kind=str(block.get("kind", "lesson")),
                    duration_minutes=duration,
                    schedulable=True,
                    start_mode=str(block.get("start_mode", "any")),
                    can_chain_next=bool(block.get("can_chain_next", True)),
                    allows_consecutive=bool(block.get("can_chain_next", True)),
                )
            )
    assignments = [item for item in config.definition["assignments"] if item.get("enabled", True)]
    term = db.get(Term, config.term_id)
    if term is None:
        raise DomainError("term.not_found", "学期不存在", status=404)
    term.teaching_days = sorted(int(item["day"]) for item in assignments)
    term.revision += 1
    config.state = "published"
    config.published_at = datetime.now(UTC)
    config.published_by = actor_id
    config.revision += 1
    db.flush()


def next_config_version(db: Session, term_id: str) -> int:
    return (
        int(
            db.scalar(
                select(func.max(ScheduleConfig.version)).where(ScheduleConfig.term_id == term_id)
            )
            or 0
        )
        + 1
    )


def assigned_periods(
    db: Session, config: ScheduleConfig
) -> tuple[list[dict[str, Any]], list[Period]]:
    periods = list(
        db.scalars(
            select(Period)
            .where(Period.schedule_config_id == config.id)
            .order_by(Period.profile_key, Period.sequence)
        )
    )
    by_profile: dict[str, list[Period]] = {}
    for period in periods:
        by_profile.setdefault(period.profile_key, []).append(period)
    bands_by_slot: dict[str, list[str]] = {}
    for band in config.definition.get("time_bands", []):
        for slot in band.get("slots", []):
            bands_by_slot.setdefault(str(slot), []).append(str(band["key"]))
    slots: list[dict[str, Any]] = []
    for assignment in config.definition.get("assignments", []):
        if not assignment.get("enabled", True):
            continue
        day = int(assignment["day"])
        for period in by_profile.get(str(assignment["profile_key"]), []):
            key = f"{day}:{period.sequence}"
            slots.append(
                {
                    "key": key,
                    "day": day,
                    "id": period.id,
                    "sequence": period.sequence,
                    "name": period.name,
                    "kind": period.kind,
                    "segment": period.segment,
                    "profile_key": period.profile_key,
                    "start_mode": period.start_mode,
                    "can_chain_next": period.can_chain_next,
                    "time_band_ids": bands_by_slot.get(key, []),
                }
            )
    return slots, periods
