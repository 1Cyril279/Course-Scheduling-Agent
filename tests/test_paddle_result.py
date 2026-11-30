"""Use the public PaddleX result shapes without loading model weights in unit tests."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from backend.modules.ai_intake.adapters.documents import PaddleOcrAdapter
from backend.shared.errors import DomainError


@pytest.mark.parametrize(
    "result",
    [
        {
            "res": {
                "parsing_res_list": [
                    {"block_content": "教师资料"},
                    {"block_content": "<table>数学</table>"},
                ]
            }
        },
        SimpleNamespace(
            json=json.dumps(
                {
                    "res": {
                        "parsing_res_list": [
                            {"block_content": "教师资料"},
                            {"block_content": "<table>数学</table>"},
                        ]
                    }
                }
            )
        ),
        SimpleNamespace(markdown={"markdown_text": "教师资料\n\n<table>数学</table>"}, json={}),
    ],
)
def test_structure_results_keep_text_and_tables(result: object) -> None:
    text, _ = PaddleOcrAdapter._text(result)
    assert text == "教师资料\n\n<table>数学</table>"
    assert "parsing_res_list" not in text


def test_global_ocr_fallback_and_confidence() -> None:
    text, confidence = PaddleOcrAdapter._text(
        {
            "res": {
                "overall_ocr_res": {
                    "rec_texts": ["数学", "每周五节"],
                    "rec_scores": [0.98, 0.91],
                }
            }
        }
    )
    assert text == "数学\n每周五节"
    assert confidence == 0.91


def test_empty_structured_json_is_not_recognized_text(monkeypatch: pytest.MonkeyPatch) -> None:
    pipeline = SimpleNamespace(
        predict=lambda **_: [
            SimpleNamespace(
                json='{"res":{"input_path":"image.png","parsing_res_list":[]}}',
            )
        ]
    )
    monkeypatch.setitem(
        sys.modules, "paddleocr", SimpleNamespace(PPStructureV3=lambda **_: pipeline)
    )
    with pytest.raises(DomainError) as error:
        PaddleOcrAdapter().extract(b"image", "image.png")
    assert error.value.code == "ai.ocr_empty"
