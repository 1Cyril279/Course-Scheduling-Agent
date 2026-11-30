from __future__ import annotations

import ast
from pathlib import Path

FORBIDDEN_DOMAIN_IMPORTS = ("fastapi", "sqlalchemy", "celery", "ortools")


def test_domain_layer_has_no_framework_dependencies() -> None:
    root = Path("backend/modules")
    violations: list[str] = []
    for path in root.glob("*/domain.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = [
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        ]
        imports.extend(
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        )
        for imported in imports:
            if imported.startswith(FORBIDDEN_DOMAIN_IMPORTS):
                violations.append(f"{path}: {imported}")

    assert violations == []


def test_historical_migrations_do_not_import_live_metadata() -> None:
    violations: list[str] = []
    for path in Path("migrations/versions").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (
                node.module or ""
            ).startswith("backend.infrastructure"):
                violations.append(f"{path}: {node.module}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("backend.infrastructure"):
                        violations.append(f"{path}: {alias.name}")

    assert violations == []
