from __future__ import annotations

from typing import Any

SEMANTIC_SCHEMA_VERSION = 4

SUBJECT_ALIASES: dict[str, tuple[str, str]] = {
    "语文": ("CHN", "语文"),
    "中文": ("CHN", "语文"),
    "数学": ("MATH", "数学"),
    "英语": ("ENG", "英语"),
    "英文": ("ENG", "英语"),
    "物理": ("PHY", "物理"),
    "化学": ("CHEM", "化学"),
    "生物": ("BIO", "生物"),
    "政治": ("POL", "政治"),
    "思想政治": ("POL", "政治"),
    "历史": ("HIST", "历史"),
    "地理": ("GEO", "地理"),
    "美术": ("ART", "美术"),
    "音乐": ("MUS", "音乐"),
    "体育": ("PE", "体育"),
    "信息技术": ("IT", "信息技术"),
    "通用技术": ("GT", "通用技术"),
}


def empty_semantic_draft() -> dict[str, Any]:
    return {
        "schema_version": SEMANTIC_SCHEMA_VERSION,
        "class_groups": [],
        "teacher_assignments": [],
        "rooms": [],
        "course_patterns": [],
        "activities": [],
        "rule_intents": [],
        "evidence": [],
        "notes": [],
        "unresolved": [],
        "deletions": [],
        "resolved_fields": [],
        "reviewed_categories": [],
        "schedule_definition": None,
        "grouping_policy": None,
        "students": [],
        "schedule_scope": None,
        "additional_restrictions_confirmed": False,
        "course_priority_scheme": None,
    }


def upgrade_semantic_draft(draft: dict[str, Any]) -> dict[str, Any]:
    """Add v4 fields without replacing any facts from a persisted v3 session."""
    return {**empty_semantic_draft(), **draft, "schema_version": SEMANTIC_SCHEMA_VERSION}


def semantic_json_schema() -> dict[str, Any]:
    nullable_string = {"type": ["string", "null"]}
    nullable_integer = {"type": ["integer", "null"], "minimum": 1}
    string_array = {"type": "array", "items": {"type": "string"}}
    schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "schema_version": {"const": SEMANTIC_SCHEMA_VERSION},
            "class_groups": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "grade": {"type": "string"},
                        "class_names": string_array,
                        "class_type": nullable_string,
                        "selections": string_array,
                    },
                    "required": [
                        "grade",
                        "class_names",
                        "class_type",
                        "selections",
                    ],
                },
            },
            "teacher_assignments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "teacher_name": {"type": "string"},
                        "employee_no": nullable_string,
                        "subject_name": {"type": "string"},
                        "class_names": string_array,
                        "weekly_capacity": nullable_integer,
                        "declared_weekly_periods": {
                            "type": ["integer", "null"],
                            "minimum": 0,
                        },
                        "max_daily_periods": {
                            "type": ["integer", "null"],
                            "minimum": 0,
                        },
                        "max_consecutive_periods": {
                            "type": ["integer", "null"],
                            "minimum": 0,
                        },
                        "allow_double_period": {"type": ["boolean", "null"]},
                        "preferred_slots": string_array,
                        "unavailable_slots": string_array,
                    },
                    "required": [
                        "teacher_name",
                        "employee_no",
                        "subject_name",
                        "class_names",
                        "weekly_capacity",
                        "declared_weekly_periods",
                        "max_daily_periods",
                        "max_consecutive_periods",
                        "allow_double_period",
                        "preferred_slots",
                        "unavailable_slots",
                    ],
                },
            },
            "rooms": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "name": {"type": "string"},
                        "room_type": nullable_string,
                        "capacity": nullable_integer,
                        "allows_walking": {"type": ["boolean", "null"]},
                        "unavailable_slots": string_array,
                    },
                    "required": [
                        "name",
                        "room_type",
                        "capacity",
                        "allows_walking",
                        "unavailable_slots",
                    ],
                },
            },
            "course_patterns": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "grade": {"type": "string"},
                        "class_names": string_array,
                        "subject_name": {"type": "string"},
                        "teacher_name": nullable_string,
                        "room_name": nullable_string,
                        "weekly_lessons": nullable_integer,
                        "duration": nullable_integer,
                        "candidate_teacher_names": string_array,
                        "candidate_room_names": string_array,
                        "importance_tier": nullable_string,
                        "time_preferences": {"type": "object"},
                    },
                    "required": [
                        "grade",
                        "class_names",
                        "subject_name",
                        "teacher_name",
                        "room_name",
                        "weekly_lessons",
                        "duration",
                    ],
                },
            },
            "activities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "name": {"type": "string"},
                        "grade": nullable_string,
                        "class_names": string_array,
                        "slots": string_array,
                        "display_mode": {"enum": ["visible", "reserve_only", "unknown"]},
                        "teacher_names": string_array,
                        "room_names": string_array,
                    },
                    "required": [
                        "name",
                        "grade",
                        "class_names",
                        "slots",
                        "display_mode",
                        "teacher_names",
                        "room_names",
                    ],
                },
            },
            "rule_intents": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "rule_type": {
                            "enum": [
                                "simultaneous",
                                "not_simultaneous",
                                "fixed_time",
                                "consecutive",
                                "resource_unavailable",
                                "daily_maximum",
                                "minimum_distribution",
                                "precedence",
                                "teacher_continuity",
                                "teacher_compactness",
                                "morning_preference",
                                "slot_preference",
                                "preserve_base_schedule",
                            ]
                        },
                        "hardness": {"enum": ["hard", "soft"]},
                        "course_refs": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "properties": {
                                    "class_name": {"type": "string"},
                                    "subject_name": {"type": "string"},
                                },
                                "required": ["class_name", "subject_name"],
                            },
                        },
                        "parameters": {
                            "type": "object",
                            "additionalProperties": True,
                        },
                    },
                    "required": [
                        "rule_type",
                        "hardness",
                        "course_refs",
                        "parameters",
                    ],
                },
            },
            "evidence": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "source_ref": {"type": "string"},
                        "fact_ref": {"type": "string"},
                        "confidence": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 1,
                        },
                        "inferred": {"type": "boolean"},
                    },
                    "required": [
                        "source_ref",
                        "fact_ref",
                        "confidence",
                        "inferred",
                    ],
                },
            },
            "notes": string_array,
        },
        "required": [
            "schema_version",
            "class_groups",
            "teacher_assignments",
            "rooms",
            "course_patterns",
            "activities",
            "rule_intents",
            "evidence",
            "notes",
        ],
    }

    properties = schema["properties"]
    properties["teacher_assignments"]["items"]["properties"]["grade"] = nullable_string
    properties["teacher_assignments"]["items"]["required"].append("grade")
    properties["unresolved"] = {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {key: {"type": "string"} for key in ("field", "reason", "raw_text")},
            "required": ["field", "reason", "raw_text"],
        },
    }
    properties["deletions"] = {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"section": {"type": "string"}, "match": {"type": "object"}},
            "required": ["section", "match"],
        },
    }
    properties["resolved_fields"] = string_array
    properties["reviewed_categories"] = {
        "type": "array",
        "items": {"enum": ["teacher_limits", "room_policy", "preferences", "walking", "scope"]},
    }
    properties["schedule_definition"] = {"type": ["object", "null"]}
    properties["grouping_policy"] = {"type": ["object", "null"]}
    properties["students"] = {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "student_no": {"type": "string"},
                "name": {"type": "string"},
                "grade": {"type": "string"},
                "class_name": {"type": "string"},
                "selection": string_array,
                "special_tags": string_array,
            },
            "required": ["student_no", "name", "grade", "class_name", "selection", "special_tags"],
        },
    }
    properties["schedule_scope"] = {
        "type": ["object", "null"],
        "properties": {
            "type": {"enum": ["all", "grade", "class"]},
            "grades": string_array,
            "class_names": string_array,
            "effective_from": nullable_string,
            "effective_to": nullable_string,
            "all_term": {"type": "boolean"},
        },
        "required": ["type", "grades", "class_names", "effective_from", "effective_to", "all_term"],
        "additionalProperties": False,
    }
    properties["additional_restrictions_confirmed"] = {"type": "boolean"}
    properties["course_priority_scheme"] = {"type": ["object", "null"]}
    schema["required"].extend(
        [
            "unresolved",
            "deletions",
            "resolved_fields",
            "reviewed_categories",
            "schedule_definition",
            "grouping_policy",
            "students",
            "schedule_scope",
            "additional_restrictions_confirmed",
            "course_priority_scheme",
        ]
    )
    # Generate the model's rule contract from the same catalog as the rule UI.
    # Database-ID references are represented by course_refs at this boundary.
    from backend.modules.rules.domain import RuleRegistry

    rule_base = properties["rule_intents"]["items"]
    variants = []
    for item in RuleRegistry.default().catalog():
        if item["rule_type"] not in rule_base["properties"]["rule_type"]["enum"]:
            continue
        fields, required = {}, []
        for field in item["fields"]:
            if field["field_type"].startswith("course_requirement"):
                continue
            definition: dict[str, Any] = {"description": field["label"]}
            kind = field["field_type"]
            definition.update(
                {"type": "integer"}
                if kind == "integer"
                else {"type": "array", "items": {"type": "string"}}
                if kind == "slot_grid"
                else {"type": "string"}
            )
            for bound in ("minimum", "maximum"):
                if field.get(bound) is not None:
                    definition[bound] = field[bound]
            fields[field["key"]] = definition
            if field["required"]:
                required.append(field["key"])
        if item["rule_type"] == "precedence":
            fields["occurrence"] = {"type": "integer", "minimum": 0}
            required.append("occurrence")
        variants.append(
            {
                **rule_base,
                "properties": {
                    **rule_base["properties"],
                    "rule_type": {"const": item["rule_type"]},
                    "hardness": {"enum": item["allowed_hardness"]},
                    "parameters": {
                        "type": "object",
                        "properties": fields,
                        "required": required,
                        "additionalProperties": False,
                    },
                },
            }
        )
    properties["rule_intents"]["items"] = {"anyOf": variants}
    properties["course_patterns"]["items"]["properties"]["time_preferences"] = {
        "type": "object",
        "additionalProperties": {
            "anyOf": [
                {"enum": ["preferred", "avoid", "neutral", "forbidden"]},
                {
                    "type": "object",
                    "properties": {
                        "policy": {"enum": ["preferred", "avoid", "neutral", "forbidden"]},
                        "priority": {"type": "integer", "minimum": 1, "maximum": 5},
                    },
                    "required": ["policy", "priority"],
                    "additionalProperties": False,
                },
            ]
        },
    }
    return schema


def subject_identity(value: str) -> tuple[str, str]:
    normalized = value.strip().replace("课", "")
    known = SUBJECT_ALIASES.get(normalized)
    if known:
        return known
    code = "AI-" + "".join(character for character in normalized.upper() if character.isalnum())
    return code[:40] or "AI-SUBJECT", normalized or value.strip()
