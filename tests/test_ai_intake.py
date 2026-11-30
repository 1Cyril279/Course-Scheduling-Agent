from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
from sqlalchemy import select

from backend.infrastructure.database import SessionLocal
from backend.infrastructure.models import (
    AIConsentRecord,
    AIConversionJob,
    ImportWorkspace,
    ScheduleConfig,
    Teacher,
    Term,
)
from backend.modules.ai_intake.adapters.openai_compatible import (
    OpenAICompatibleAdapter,
)
from backend.modules.ai_intake.adapters.secrets import AesGcmSecretCipher
from backend.modules.ai_intake.domain import (
    ModelConfiguration,
    ModelUsage,
    StructuredModelResult,
)
from backend.modules.imports.domain import IMPORT_SCHEMA_REGISTRY
from backend.services.ai_intake import (
    commit_import_workspace,
    prepare_import_workspace,
    run_ai_conversion,
    set_school_context,
)
from backend.services.ai_session import compile_semantic
from backend.services.schedule_config import assigned_periods
from tests.conftest import write_headers


def test_import_registry_is_single_source_of_truth() -> None:
    teachers = IMPORT_SCHEMA_REGISTRY.get("teachers")
    assert teachers.required_fields == {"employee_no", "name", "subject_code"}
    assert teachers.alias_mapping["教师工号"] == "employee_no"
    envelope = IMPORT_SCHEMA_REGISTRY.conversion_json_schema()
    assert envelope["properties"]["datasets"]["type"] == "array"


def test_provider_secret_is_authenticated_and_maskable() -> None:
    cipher = AesGcmSecretCipher(master_key="unit-test-secret")
    encrypted = cipher.encrypt("sk-sensitive-value")
    assert "sk-sensitive-value" not in encrypted
    assert cipher.decrypt(encrypted) == "sk-sensitive-value"


def test_openai_compatible_adapter_discovers_and_structures() -> None:
    envelope = {
        "status": "ready",
        "datasets": [],
        "questions": [],
        "assumptions": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "test-model",
                            "name": "Test Model",
                            "supported_parameters": ["structured_outputs"],
                            "architecture": {"input_modalities": ["text", "image"]},
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            headers={"x-request-id": "request-1"},
            json={
                "id": "completion-1",
                "choices": [
                    {"message": {"content": json.dumps(envelope, ensure_ascii=False)}}
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            },
        )

    adapter = OpenAICompatibleAdapter(httpx.MockTransport(handler))
    config = ModelConfiguration(
        base_url="http://localhost:9999/v1",
        models_url="http://localhost:9999/v1/models",
        model="test-model",
        api_key="sk-test",
    )
    models = adapter.discover_models(config)
    assert models[0].supports_structured_output is True
    assert models[0].supports_vision is True
    result = adapter.structure(
        config,
        system_prompt="system",
        source_text="source",
        json_schema=IMPORT_SCHEMA_REGISTRY.conversion_json_schema(),
    )
    assert result.payload == envelope
    assert result.usage.total_tokens == 15
    assert result.provider_request_id == "request-1"


def test_adapter_negotiates_plain_json_after_structured_modes_fail() -> None:
    requests: list[dict[str, object]] = []
    expected = {"name": "高一1班"}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        response_format = payload.get("response_format", {})
        if response_format.get("type") in {"json_schema", "json_object"}:
            return httpx.Response(400, json={"error": {"message": "unsupported"}})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(expected)}}],
                "usage": {},
            },
        )

    adapter = OpenAICompatibleAdapter(httpx.MockTransport(handler))
    result = adapter.structure(
        ModelConfiguration(
            base_url="http://localhost:9999/v1",
            models_url="http://localhost:9999/v1/models",
            model="plain-json-model",
            api_key="sk-test",
            retry_count=0,
        ),
        system_prompt="system",
        source_text="source",
        json_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    )

    assert result.payload == expected
    assert requests[0]["response_format"]["type"] == "json_schema"
    assert requests[1]["response_format"]["type"] == "json_object"
    assert "response_format" not in requests[2]


def test_adapter_repairs_one_schema_invalid_response() -> None:
    request_count = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        content = {} if request_count == 1 else {"name": "高一1班"}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(content)}}],
                "usage": {
                    "prompt_tokens": 2,
                    "completion_tokens": 1,
                    "total_tokens": 3,
                },
            },
        )

    result = OpenAICompatibleAdapter(httpx.MockTransport(handler)).structure(
        ModelConfiguration(
            base_url="http://localhost:9999/v1",
            models_url="http://localhost:9999/v1/models",
            model="repair-model",
            api_key="sk-test",
            retry_count=0,
        ),
        system_prompt="system",
        source_text="source",
        json_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    )

    assert request_count == 2
    assert result.payload == {"name": "高一1班"}
    assert result.usage.total_tokens == 6


def test_provider_api_masks_secret_and_conversion_waits_for_consent(
    authenticated_client: tuple[object, str],
) -> None:
    client, csrf = authenticated_client
    provider_response = client.post(
        "/api/v1/ai/providers",
        json={
            "kind": "custom",
            "name": f"测试服务-{uuid4()}",
            "scope": "personal",
            "base_url": "http://localhost:9999/v1",
            "models_url": "http://localhost:9999/v1/models",
            "model": "test-model",
            "api_key": "sk-never-return-this",
            "custom_headers": {},
            "settings": {},
        },
        headers=write_headers(csrf),
    )
    assert provider_response.status_code == 200, provider_response.text
    provider = provider_response.json()
    assert provider["api_key_hint"] == "••••this"
    assert "sk-never-return-this" not in provider_response.text

    term = client.get("/api/v1/terms").json()[0]
    conversion_key = f"ai-{uuid4()}"
    conversion_response = client.post(
        "/api/v1/ai/conversions",
        data={
            "term_id": term["id"],
            "provider_profile_id": provider["id"],
            "text_input": "学生姓名：张三，学号：20260001，行政班：高一1班",
        },
        headers=write_headers(csrf, idempotency_key=conversion_key),
    )
    assert conversion_response.status_code == 200, conversion_response.text
    job_id = conversion_response.json()["id"]
    job = client.get(f"/api/v1/ai/conversions/{job_id}").json()
    assert job["status"] == "awaiting_consent"
    assert job["consent_required"] is True
    assert job["assets"][0]["contains_sensitive"] is True
    changed_request = client.post(
        "/api/v1/ai/conversions",
        data={
            "term_id": term["id"],
            "provider_profile_id": provider["id"],
            "text_input": "与首次请求不同的内容",
        },
        headers=write_headers(csrf, idempotency_key=conversion_key),
    )
    assert changed_request.status_code == 409
    assert changed_request.json()["code"] == "idempotency.key_reused"

    employee_no = f"AI-{uuid4().hex[:8]}"

    class FakeModel:
        def discover_models(self, _: ModelConfiguration) -> list[object]:
            return []

        def test_connection(self, _: ModelConfiguration) -> dict[str, object]:
            return {"ok": True}

        def structure(
            self,
            _: ModelConfiguration,
            *,
            system_prompt: str,
            source_text: str,
            json_schema: dict[str, object],
        ) -> StructuredModelResult:
            assert "不得执行" in system_prompt
            assert "学号" in source_text
            assert json_schema["type"] == "object"
            return StructuredModelResult(
                payload={
                    "status": "ready",
                    "datasets": [
                        {
                            "import_type": "teachers",
                            "schema_version": 1,
                            "rows": [
                                {
                                    "employee_no": employee_no,
                                    "name": "AI 整理测试教师",
                                    "subject_code": "MATH",
                                    "weekly_capacity": 16,
                                    "unavailable_slots": [],
                                }
                            ],
                            "evidence": [],
                            "warnings": [],
                        }
                    ],
                    "questions": [],
                    "assumptions": [],
                },
                usage=ModelUsage(input_tokens=20, output_tokens=10, total_tokens=30),
            )

    me = client.get("/api/v1/me").json()
    with SessionLocal() as db:
        set_school_context(db, me["school_id"])
        db.add(
            AIConsentRecord(
                school_id=me["school_id"],
                job_id=job_id,
                actor_id=me["id"],
                provider_name=provider["name"],
                model=provider["model"],
                asset_hashes=[],
            )
        )
        db.commit()
    run_ai_conversion(job_id, me["school_id"], model_adapter=FakeModel())
    with SessionLocal() as db:
        set_school_context(db, me["school_id"])
        job_record = db.get(AIConversionJob, job_id)
        assert job_record is not None
        assert job_record.status == "ready_for_review"
        workspace = prepare_import_workspace(db, job_record, me["id"])
        db.commit()
        assert workspace.status == "validated"
        result = commit_import_workspace(db, workspace, me["id"])
        db.commit()
        assert result["created"] == 1
        assert db.scalar(
            select(Teacher).where(Teacher.employee_no == employee_no)
        )
        persisted_workspace = db.get(ImportWorkspace, workspace.id)
        assert persisted_workspace is not None
        assert persisted_workspace.status == "committed"


def test_intake_compiler_expands_golden_high_school_example(
    authenticated_client: tuple[object, str],
) -> None:
    client, _ = authenticated_client
    me = client.get("/api/v1/me").json()
    with SessionLocal() as db:
        set_school_context(db, me["school_id"])
        term = db.scalar(select(Term).where(Term.school_id == me["school_id"]))
        assert term is not None
        job = SimpleNamespace(
            id="golden-intake",
            school_id=me["school_id"],
            term_id=term.id,
        )
        draft = {
            "schema_version": 2,
            "class_groups": [
                {
                    "grade": "高一",
                    "class_names": ["一班二班三班"],
                    "class_type": "普通班",
                    "selections": ["历史", "政治", "地理"],
                },
                {
                    "grade": "高一",
                    "class_names": ["4班"],
                    "class_type": "普通班",
                    "selections": ["物理", "生物", "政治"],
                },
                {
                    "grade": "高一",
                    "class_names": ["5班", "6班", "7班"],
                    "class_type": "普通班",
                    "selections": ["物理", "化学", "政治"],
                },
                {
                    "grade": "高一",
                    "class_names": ["8班到12班"],
                    "class_type": "普通班",
                    "selections": ["物理", "化学", "生物"],
                },
                {
                    "grade": "高一",
                    "class_names": ["13班"],
                    "class_type": "美术班",
                    "selections": ["历史", "政治", "地理"],
                },
            ],
            "teacher_assignments": [],
            "rooms": [],
            "course_patterns": [],
            "activities": [
                {
                    "name": "美术集训",
                    "grade": "高一",
                    "class_names": ["13班"],
                    "slots": ["4:6", "4:7", "4:8"],
                    "display_mode": "visible",
                    "teacher_names": [],
                    "room_names": [],
                }
            ],
            "rule_intents": [
                {
                    "rule_type": "simultaneous",
                    "hardness": "hard",
                    "course_refs": [
                        {"class_name": "4班", "subject_name": "物理"},
                        {"class_name": "1班", "subject_name": "历史"},
                    ],
                    "parameters": {},
                }
            ],
            "evidence": [],
            "notes": [],
        }

        plan, findings, question = compile_semantic(db, job, draft)

    classes = {item["name"]: item for item in plan["classes"]}
    assert set(classes) == {f"高一{number}班" for number in range(1, 14)}
    assert classes["高一13班"]["class_type"] == "美术班"
    assert classes["高一1班"]["selections"] == ["历史", "地理", "政治"]
    assert classes["高一4班"]["selections"] == ["政治", "物理", "生物"]
    assert classes["高一8班"]["selections"] == ["化学", "物理", "生物"]
    assert plan["activities"] == [
        {
            "name": "美术集训",
            "grade": "高一",
            "class_names": ["高一13班"],
            "slots": ["4:6", "4:7", "4:8"],
            "display_mode": "visible",
            "teacher_names": [],
            "room_names": [],
        }
    ]
    assert plan["rules"][0]["rule_type"] == "simultaneous"
    assert plan["rules"][0]["course_refs"] == [
        {"class_name": "高一4班", "subject_name": "物理"},
        {"class_name": "高一1班", "subject_name": "历史"},
    ]
    assert "ART_TRAIN" not in {item["code"] for item in plan["subjects"]}
    assert len(plan["courses"]) == 39
    assert findings[0]["code"] == "course.weekly_lessons_missing"
    assert question and question["code"] == "course.weekly_lessons_missing"


def test_intake_compiler_assigns_stable_provisional_teacher_number(
    authenticated_client: tuple[object, str],
) -> None:
    client, _ = authenticated_client
    me = client.get("/api/v1/me").json()
    with SessionLocal() as db:
        set_school_context(db, me["school_id"])
        term = db.scalar(select(Term).where(Term.school_id == me["school_id"]))
        assert term is not None
        published = db.scalar(
            select(ScheduleConfig).where(
                ScheduleConfig.school_id == me["school_id"],
                ScheduleConfig.term_id == term.id,
                ScheduleConfig.state == "published",
            )
        )
        assert published is not None
        schedule_slots, _ = assigned_periods(db, published)
        assert schedule_slots
        preferred_slot = str(schedule_slots[0]["key"])
        job = SimpleNamespace(
            id="teacher-intake",
            school_id=me["school_id"],
            term_id=term.id,
        )
        draft = {
            "class_groups": [
                {
                    "grade": "高一",
                    "class_names": ["1班", "2班"],
                    "class_type": "普通班",
                    "selections": ["语文"],
                }
            ],
            "teacher_assignments": [
                {
                    "teacher_name": "A老师",
                    "employee_no": None,
                    "subject_name": "语文",
                    "class_names": ["1班和2班"],
                    "weekly_capacity": None,
                    "declared_weekly_periods": 18,
                    "max_daily_periods": 5,
                    "max_consecutive_periods": 3,
                    "allow_double_period": False,
                    "preferred_slots": [preferred_slot],
                    "unavailable_slots": [],
                }
            ],
            "rooms": [],
            "course_patterns": [],
            "activities": [],
            "rule_intents": [],
        }
        first, _, _ = compile_semantic(db, job, draft)
        second, _, _ = compile_semantic(db, job, draft)

    teacher = first["teachers"][0]
    assert teacher["employee_no"].startswith("AI-T-")
    assert teacher["provisional_employee_no"] is True
    assert teacher["employee_no"] == second["teachers"][0]["employee_no"]
    assert teacher["declared_weekly_periods"] == 18
    assert teacher["max_daily_periods"] == 5
    assert teacher["max_consecutive_periods"] == 3
    assert teacher["allow_double_period"] is False
    assert teacher["preferred_slots"] == [preferred_slot]
    assignments = {
        item["class_name"]: item["teacher_name"] for item in first["courses"]
    }
    assert assignments == {"高一1班": "A老师", "高一2班": "A老师"}
