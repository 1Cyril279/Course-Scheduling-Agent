from __future__ import annotations

from functools import lru_cache
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.infrastructure.database import SessionLocal, set_tenant
from backend.infrastructure.file_storage import get_file_storage
from backend.infrastructure.models import (
    AdminClass,
    CourseRequirement,
    ExportJob,
    Period,
    Room,
    ScheduleEntry,
    ScheduleSnapshot,
    ScheduleVersion,
    Subject,
    Teacher,
    TeachingClass,
)
from backend.services.job_execution import current_token, is_transient_failure, leased_task


def _rows(db: Session, export: ExportJob) -> tuple[list[str], list[list[str]]]:
    version = db.get(ScheduleVersion, export.version_id)
    if version is None:
        raise ValueError("课表版本不存在")
    periods = {
        item.id: item
        for item in db.scalars(
            select(Period).where(
                Period.school_id == export.school_id, Period.term_id == version.term_id
            )
        )
    }
    teachers = {
        item.id: item.name
        for item in db.scalars(select(Teacher).where(Teacher.school_id == export.school_id))
    }
    rooms = {
        item.id: item.name
        for item in db.scalars(select(Room).where(Room.school_id == export.school_id))
    }
    admin_class_rows = list(
        db.scalars(select(AdminClass).where(AdminClass.school_id == export.school_id))
    )
    admin_classes = {item.id: item.name for item in admin_class_rows}
    admin_class_grades = {item.id: item.grade for item in admin_class_rows}
    teaching_class_rows = list(
        db.scalars(select(TeachingClass).where(TeachingClass.school_id == export.school_id))
    )
    teaching_classes = {item.id: item.name for item in teaching_class_rows}
    teaching_class_grades = {item.id: item.grade for item in teaching_class_rows}
    requirement_subject: dict[str, str] = {
        row[0]: row[1]
        for row in db.execute(
            select(CourseRequirement.id, Subject.name)
            .join(Subject, Subject.id == CourseRequirement.subject_id)
            .where(
                CourseRequirement.school_id == export.school_id,
                CourseRequirement.term_id == version.term_id,
            )
        ).all()
    }
    entries = list(
        db.scalars(
            select(ScheduleEntry)
            .where(
                ScheduleEntry.school_id == export.school_id,
                ScheduleEntry.version_id == export.version_id,
            )
            .order_by(ScheduleEntry.day, ScheduleEntry.period_id)
        )
    )
    scope_type = export.scope.get("type", "all")
    if scope_type == "grade":
        grades = set(export.scope.get("grades", []))
        entries = [
            entry
            for entry in entries
            if (
                admin_class_grades.get(entry.target_id)
                if entry.target_type == "admin_class"
                else teaching_class_grades.get(entry.target_id)
            )
            in grades
        ]
    elif scope_type == "teacher":
        teacher_ids = set(export.scope.get("teacher_ids", []))
        entries = [entry for entry in entries if entry.teacher_id in teacher_ids]
    elif scope_type == "class":
        target_ids = set(export.scope.get("target_ids", []))
        entries = [entry for entry in entries if entry.target_id in target_ids]
    headers = ["星期", "节次", "课程", "班级/教学班", "教师", "教室", "走班组"]
    day_names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    rows = [
        [
            day_names[entry.day],
            periods[entry.period_id].name,
            requirement_subject.get(entry.requirement_id, "课程"),
            (
                admin_classes.get(entry.target_id, entry.target_id)
                if entry.target_type == "admin_class"
                else teaching_classes.get(entry.target_id, entry.target_id)
            ),
            teachers.get(entry.teacher_id, entry.teacher_id),
            rooms.get(entry.room_id, "") if entry.room_id else "",
            entry.walking_group_id or "",
        ]
        for entry in entries
    ]
    time_order = {
        (day_names[entry.day], periods[entry.period_id].name): periods[entry.period_id].starts_at
        for entry in entries
    }
    if version.snapshot_id and not export.scope.get("own_only"):
        snapshot = db.get(ScheduleSnapshot, version.snapshot_id)
        payload = snapshot.payload if snapshot else {}
        slots = {
            str(item.get("key")): item
            for item in payload.get("slots", [])
            if item.get("key") is not None
        }
        for activity in payload.get("activities", []):
            if activity.get("display_mode") != "visible":
                continue
            activity_scope = activity.get("scope") or {}
            target_ids = set(activity_scope.get("target_ids") or [])
            activity_grade = activity_scope.get("grade")
            if scope_type == "grade":
                grades = set(export.scope.get("grades", []))
                target_matches = any(
                    admin_class_grades.get(target_id) in grades
                    or teaching_class_grades.get(target_id) in grades
                    for target_id in target_ids
                )
                if activity_grade not in grades and not target_matches:
                    continue
                target_ids = {
                    target_id
                    for target_id in target_ids
                    if admin_class_grades.get(target_id) in grades
                    or teaching_class_grades.get(target_id) in grades
                }
            elif scope_type == "class":
                if not target_ids.intersection(export.scope.get("target_ids", [])):
                    continue
            elif scope_type == "teacher":
                if not set(activity_scope.get("teacher_ids") or []).intersection(
                    export.scope.get("teacher_ids", [])
                ):
                    continue
            target_label = "、".join(
                admin_classes.get(target_id) or teaching_classes.get(target_id) or target_id
                for target_id in target_ids
            ) or str(activity_grade or "全校")
            for slot_key in activity.get("slots", []):
                slot = slots.get(str(slot_key))
                if not slot:
                    continue
                day = int(slot.get("day", str(slot_key).split(":", 1)[0]))
                period = periods.get(str(slot.get("id")))
                period_name = period.name if period else str(slot.get("name") or slot_key)
                time_order[(day_names[day], period_name)] = (
                    period.starts_at if period else str(slot.get("starts_at") or "99:99")
                )
                rows.append(
                    [
                        day_names[day],
                        period_name,
                        str(activity.get("name") or "固定活动"),
                        target_label,
                        "、".join(activity.get("teacher_names") or []),
                        "、".join(activity.get("room_names") or []),
                        "固定活动",
                    ]
                )
    rows.sort(key=lambda row: (day_names.index(row[0]), time_order[(row[0], row[1])], row[2]))
    return headers, rows


def _xlsx(headers: list[str], rows: list[list[str]]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "课表"
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="5964D8")
        cell.alignment = Alignment(horizontal="center")
    for row in rows:
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            cell.data_type = "s"
    widths = [10, 10, 18, 22, 14, 20, 18]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + index)].width = width
    sheet.freeze_panes = "A2"
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@lru_cache(maxsize=1)
def _pdf_font() -> str:
    name = "SchedulerCJK"
    path = Path(__file__).resolve().parents[1] / "assets/fonts/NotoSansSC-Regular.ttf"
    pdfmetrics.registerFont(TTFont(name, str(path)))
    return name


def _pdf(headers: list[str], rows: list[list[str]]) -> bytes:
    font = _pdf_font()
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=24,
        rightMargin=24,
        topMargin=24,
        bottomMargin=24,
    )
    style = ParagraphStyle(
        "schedule", fontName=font, fontSize=8, leading=11, wordWrap="CJK"
    )
    heading_style = ParagraphStyle("heading", parent=style, textColor=colors.white)
    cells = [[Paragraph(escape(value), heading_style) for value in headers]]
    cells.extend([[Paragraph(escape(value), style) for value in row] for row in rows])
    table = Table(
        cells,
        repeatRows=1,
        colWidths=[document.width * width for width in (0.07, 0.13, 0.15, 0.23, 0.14, 0.14, 0.14)],
    )
    table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#5964D8")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D9DDE4")),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                (
                    "ROWBACKGROUNDS",
                    (0, 1),
                    (-1, -1),
                    [colors.white, colors.HexColor("#F7F8FA")],
                ),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    document.build([table])
    return buffer.getvalue()


@leased_task(ExportJob)
def generate_export(
    export_id: str, school_id: str | None = None, *, execution_round: int | None = None
) -> None:
    with SessionLocal() as db:
        if school_id and db.bind is not None and db.bind.dialect.name == "postgresql":
            set_tenant(db, school_id)
        export = db.get(ExportJob, export_id)
        if export is None:
            return
        export.status = "running"
        db.commit()
        try:
            headers, rows = _rows(db, export)
            if export.format == "xlsx":
                content = _xlsx(headers, rows)
                content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            else:
                content = _pdf(headers, rows)
                content_type = "application/pdf"
            filename = f"schedule-{export.version_id}.{export.format}"
            path = f"exports/{export.school_id}/{export.id}/{current_token()}/{filename}"
            get_file_storage().put(path, content, content_type)
            export.filename = filename
            export.storage_path = path
            export.status = "completed"
        except Exception as exc:
            export.status = "failed"
            export.error = "导出处理失败"
            export.retryable = is_transient_failure(exc)
        db.commit()


def generate_published_exports(version_id: str, school_id: str) -> None:
    """Idempotently create the two standard exports emitted after publication."""
    export_ids: list[str] = []
    with SessionLocal() as db:
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            set_tenant(db, school_id)
        # Row lock serializes published export creation across consumers.
        version = db.scalar(
            select(ScheduleVersion)
            .where(
                ScheduleVersion.id == version_id,
                ScheduleVersion.school_id == school_id,
            )
            .with_for_update()
        )
        if version is None or version.state != "published":
            return
        existing = list(
            db.scalars(
                select(ExportJob).where(
                    ExportJob.school_id == school_id,
                    ExportJob.version_id == version_id,
                )
            )
        )
        for export_format in ("xlsx", "pdf"):
            export = next(
                (
                    item
                    for item in existing
                    if item.format == export_format and item.scope.get("source") == "publish"
                ),
                None,
            )
            if export is None:
                export = ExportJob(
                    school_id=school_id,
                    version_id=version_id,
                    format=export_format,
                    scope={"type": "all", "source": "publish"},
                    created_by=version.published_by or version.created_by,
                )
                db.add(export)
                db.flush()
                from backend.services.audit import enqueue_outbox

                enqueue_outbox(
                    db,
                    school_id=school_id,
                    topic="report.export",
                    aggregate_id=export.id,
                    payload={"source": "publish"},
                )
            export_ids.append(export.id)
        db.commit()
    for export_id in export_ids:
        generate_export(export_id, school_id)


def export_download(export: ExportJob) -> tuple[bytes, str, str]:
    if export.status != "completed" or not export.storage_path or not export.filename:
        raise ValueError("导出文件尚未生成")
    content_type = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if export.format == "xlsx"
        else "application/pdf"
    )
    return (
        get_file_storage().get(export.storage_path),
        export.filename,
        content_type,
    )
