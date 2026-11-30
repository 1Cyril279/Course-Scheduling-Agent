from __future__ import annotations

import json
import re
from copy import deepcopy

import httpx
import pytest

from backend.modules.ai_intake.adapters.openai_compatible import OpenAICompatibleAdapter
from backend.modules.ai_intake.domain import ModelConfiguration
from backend.modules.ai_intake.semantic import empty_semantic_draft
from backend.services.semantic_batching import structure_semantic
from backend.shared.errors import DomainError


def _draft(count: int = 157) -> dict:
    draft = empty_semantic_draft()
    draft["course_patterns"] = [
        {
            "grade": "高二",
            "class_names": [f"高二教学班{index + 1}"],
            "subject_name": "数学",
            "teacher_name": f"教师{index + 1}",
            "room_name": f"教室{index + 1}",
            "weekly_lessons": 5,
            "duration": 1,
        }
        for index in range(count)
    ]
    draft["schedule_scope"] = {
        "type": "grade",
        "grades": ["高二"],
        "class_names": [],
        "effective_from": None,
        "effective_to": None,
        "all_term": True,
    }
    draft["additional_restrictions_confirmed"] = True
    return draft


@pytest.mark.parametrize("budget", [512, 4096])
def test_fixed_budget_recovers_all_157_courses_without_losing_scope(budget: int) -> None:
    draft = _draft()
    requests = []
    successful_calls = 0
    progress = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal successful_calls
        body = json.loads(request.content)
        requests.append(body)
        assert body["max_tokens"] == budget
        schema = body["response_format"]["json_schema"]["schema"]
        fields = schema["properties"]
        truncated = "course_patterns" in fields
        if "items" in fields:
            prompt = body["messages"][0]["content"]
            offset = int(re.search(r"跳过前 (\d+) 条", prompt).group(1))
            size = fields["items"]["maxItems"]
            # Force the pagination recovery to shrink its page length too.
            truncated = size > 4
            payload = {
                "items": draft["course_patterns"][offset : offset + size],
                "has_more": offset + size < len(draft["course_patterns"]),
            }
        else:
            payload = {field: draft[field] for field in fields}
        successful_calls += not truncated
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length" if truncated else "stop",
                        "message": {"content": '{"broken":' if truncated else json.dumps(payload)},
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )

    result = structure_semantic(
        OpenAICompatibleAdapter(httpx.MockTransport(handler)),
        ModelConfiguration(
            "http://localhost/v1", "", "fixed-budget", "test", max_output_tokens=budget
        ),
        system_prompt="只提取本轮事实",
        source_text="完整高二课程资料",
        on_progress=progress.append,
    )
    assert result.payload == draft
    assert result.usage.total_tokens == successful_calls * 5
    assert result.usage.input_tokens == successful_calls * 3
    assert result.usage.output_tokens == successful_calls * 2
    assert len(requests) < 160
    assert any("课程需求" in stage and "已提取" in stage for stage in progress)
    assert all(body["messages"][1]["content"].endswith("完整高二课程资料") for body in requests)


def test_normal_extraction_uses_one_call() -> None:
    draft = _draft(1)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(draft)},
                    }
                ]
            },
        )

    result = structure_semantic(
        OpenAICompatibleAdapter(httpx.MockTransport(handler)),
        ModelConfiguration("http://localhost/v1", "", "test", "test"),
        system_prompt="test",
        source_text="test",
    )
    assert result.payload == draft
    assert len(calls) == 1


@pytest.mark.parametrize(
    "failure", ["empty", "empty_end", "duplicate", "single_truncated", "limit"]
)
def test_bad_pagination_fails_without_returning_partial_draft(monkeypatch, failure: str) -> None:
    draft = _draft(2)
    if failure == "limit":
        monkeypatch.setattr("backend.services.semantic_batching.MAX_BATCH_CALLS", 2)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        fields = body["response_format"]["json_schema"]["schema"]["properties"]
        truncated = "course_patterns" in fields
        if "items" in fields:
            truncated = failure == "single_truncated"
            prompt = body["messages"][0]["content"]
            offset = int(re.search(r"跳过前 (\d+) 条", prompt).group(1))
            empty_end = failure == "empty_end" and offset > 0
            payload = {
                "items": []
                if failure == "empty" or empty_end
                else deepcopy(draft["course_patterns"][:1]),
                "has_more": not empty_end,
            }
        else:
            payload = {field: draft[field] for field in fields}
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length" if truncated else "stop",
                        "message": {"content": json.dumps(payload)},
                    }
                ]
            },
        )

    with pytest.raises(DomainError) as error:
        structure_semantic(
            OpenAICompatibleAdapter(httpx.MockTransport(handler)),
            ModelConfiguration("http://localhost/v1", "", "test", "test"),
            system_prompt="test",
            source_text="test",
        )
    assert error.value.code == (
        "ai.response_truncated"
        if failure == "single_truncated"
        else "ai.batch_limit"
        if failure == "limit"
        else "ai.batch_no_progress"
    )


def test_auth_failure_does_not_trigger_batching() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"error": {"message": "invalid key"}})

    with pytest.raises(DomainError) as error:
        structure_semantic(
            OpenAICompatibleAdapter(httpx.MockTransport(handler)),
            ModelConfiguration("http://localhost/v1", "", "test", "test"),
            system_prompt="test",
            source_text="test",
        )
    assert error.value.code == "ai.upstream_auth"
    assert len(calls) == 1
