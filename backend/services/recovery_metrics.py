"""Read committed recovery records across API/worker processes and restarts."""

from collections.abc import Iterator

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.infrastructure.database import SessionLocal, set_tenant
from backend.infrastructure.models import OutboxMessage, School

TOPICS = {
    "schedule.run": "schedule_jobs",
    "report.export": "export_jobs",
    "ai.convert": "ai_conversion_jobs",
    "ai.intake": "ai_conversion_jobs",
}


def _timeout(db: Session) -> None:
    # Separate sessions below preserve FORCE RLS while aggregating school totals.
    if db.bind and db.bind.dialect.name == "postgresql":
        db.execute(text("SET LOCAL statement_timeout = '3s'"))


class RecoveryCollector:
    def collect(self) -> Iterator[Metric]:
        counts = dict.fromkeys(TOPICS.values(), 0)
        try:
            with SessionLocal() as db:
                _timeout(db)
                school_ids = list(db.scalars(select(School.id)))
            for school_id in school_ids:
                with SessionLocal() as db:
                    set_tenant(db, school_id)
                    _timeout(db)
                    rows = db.execute(
                        select(OutboxMessage.topic, func.count())
                        .where(
                            OutboxMessage.school_id == school_id,
                            OutboxMessage.payload["recovery"].as_boolean().is_(True),
                        )
                        .group_by(OutboxMessage.topic)
                    )
                    for topic, count in rows:
                        if topic in TOPICS:
                            counts[TOPICS[topic]] += count
        except SQLAlchemyError:
            yield GaugeMetricFamily(
                "scheduler_job_recovery_metrics_available", "Recovery database accessible", value=0
            )
            return
        yield GaugeMetricFamily(
            "scheduler_job_recovery_metrics_available", "Recovery database accessible", value=1
        )
        recovered = CounterMetricFamily(
            "scheduler_job_recoveries", "Committed lease recoveries", labels=["kind"]
        )
        for kind, count in counts.items():
            recovered.add_metric([kind], count)
        yield recovered


def recovery_metrics() -> bytes:
    registry = CollectorRegistry(auto_describe=False)
    registry.register(RecoveryCollector())
    return generate_latest(registry)
