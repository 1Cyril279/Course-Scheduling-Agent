"""Shared build/runtime model choices for the CPU document worker."""

from __future__ import annotations

from typing import Any, Literal

OcrProfile = Literal["cpu", "accurate"]


def pipeline_options(profile: OcrProfile, unwarp: bool = False) -> dict[str, Any]:
    # The pinned layout models trigger a oneDNN PIR attribute conversion error.
    options: dict[str, Any] = {
        "device": "cpu",
        "enable_mkldnn": False,
        "cpu_threads": 2,
        "use_doc_unwarping": unwarp,
    }
    if profile == "cpu":
        options.update(
            layout_detection_model_name="PP-DocLayout-S",
            text_detection_model_name="PP-OCRv5_mobile_det",
            text_recognition_model_name="PP-OCRv5_mobile_rec",
            use_region_detection=False,
            use_formula_recognition=False,
        )
    return options
