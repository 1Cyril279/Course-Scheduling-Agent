"""Provider-facing schema normalization; business validation keeps the original schema."""

from __future__ import annotations

import copy
from typing import Any


def typed_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Add explicit types to enum/const nodes without changing their accepted values."""
    result = copy.deepcopy(schema)
    if "type" not in result and ("const" in result or "enum" in result):
        values = [result["const"]] if "const" in result else result["enum"]
        types = list(dict.fromkeys(_value_type(value) for value in values))
        if len(types) == 1:
            result["type"] = types[0]
        elif types:
            result["type"] = types
    for key in ("properties", "patternProperties", "$defs", "definitions"):
        if isinstance(result.get(key), dict):
            result[key] = {
                name: typed_json_schema(value) if isinstance(value, dict) else value
                for name, value in result[key].items()
            }
    for key in (
        "items",
        "additionalProperties",
        "additionalItems",
        "contains",
        "not",
        "if",
        "then",
        "else",
    ):
        if isinstance(result.get(key), dict):
            result[key] = typed_json_schema(result[key])
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        if isinstance(result.get(key), list):
            result[key] = [
                typed_json_schema(value) if isinstance(value, dict) else value
                for value in result[key]
            ]
    return result


def _value_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def supports_strict_schema(node: Any) -> bool:
    """Strict OpenAI schemas require typed nodes, closed objects and all fields required."""
    if not isinstance(node, dict):
        return False
    if not any(key in node for key in ("type", "anyOf", "$ref")):
        return False
    if any(key in node for key in ("oneOf", "allOf")):
        return False
    schema_type = node.get("type")
    types = schema_type if isinstance(schema_type, list) else [schema_type]
    if "object" in types:
        properties = node.get("properties", {})
        if not isinstance(properties, dict) or node.get("additionalProperties") is not False:
            return False
        if set(node.get("required", [])) != set(properties):
            return False
        if not all(supports_strict_schema(value) for value in properties.values()):
            return False
    if "array" in types and not supports_strict_schema(node.get("items")):
        return False
    for key in ("anyOf",):
        if key in node and not all(supports_strict_schema(value) for value in node[key]):
            return False
    for key in ("$defs", "definitions"):
        if key in node and not all(supports_strict_schema(value) for value in node[key].values()):
            return False
    return True
