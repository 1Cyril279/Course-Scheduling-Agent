from __future__ import annotations

import json

from sqlalchemy import select

from backend.infrastructure.database import SessionLocal, set_tenant
from backend.infrastructure.models import School
from backend.services.data_audit import audit_school_data


def main() -> int:
    with SessionLocal() as db:
        school_ids = list(db.scalars(select(School.id)))
    reports = []
    for school_id in school_ids:
        with SessionLocal() as db:
            if db.bind is not None and db.bind.dialect.name == "postgresql":
                set_tenant(db, school_id)
            reports.append(audit_school_data(db, school_id))
            db.rollback()
    result = {
        "ok": all(report["ok"] for report in reports),
        "schools": reports,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
