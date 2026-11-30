"""Deterministic tabular parsing shared by standard import and AI intake.

The parser never guesses an encoding. A file that is not valid UTF-8 is rejected
so the caller can ask the user to confirm GB18030 explicitly, instead of
silently importing mojibake.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any

from openpyxl import load_workbook

from backend.shared.errors import DomainError

XLSX_SUFFIXES = (".xlsx",)
CSV_SUFFIXES = (".csv",)
SUPPORTED_SUFFIXES = XLSX_SUFFIXES + CSV_SUFFIXES

# gbk/gb2312 are strict subsets of gb18030, which decodes their byte streams.
_ENCODING_ALIASES = {
    "utf8": "utf-8",
    "utf-8": "utf-8",
    "utf-8-sig": "utf-8-sig",
    "gb18030": "gb18030",
    "gbk": "gb18030",
    "gb2312": "gb18030",
    "cp936": "gb18030",
}
SUPPORTED_ENCODINGS = ("utf-8", "gb18030")
_DEFAULT_ENCODING = "utf-8"


@dataclass(frozen=True, slots=True)
class ParsedTable:
    headers: tuple[str, ...]
    rows: list[dict[str, Any]]
    encoding: str | None = None
    sheet_name: str | None = None
    # Rows carrying more values than there are headers, or fewer. Both are
    # reported so a malformed file is never truncated in silence.
    overflow_rows: tuple[int, ...] = ()
    short_rows: tuple[int, ...] = ()
    unnamed_columns: tuple[int, ...] = field(default=())


def suffix_of(filename: str | None) -> str:
    if not filename:
        return ""
    lowered = filename.lower()
    for suffix in SUPPORTED_SUFFIXES:
        if lowered.endswith(suffix):
            return suffix
    return ""


def normalize_encoding(value: str) -> str:
    normalized = _ENCODING_ALIASES.get(value.strip().lower())
    if normalized is None:
        raise DomainError(
            "import.encoding_unsupported",
            "不支持的文件编码",
            status=422,
            detail="可选编码：UTF-8、GB18030。",
        )
    return normalized


def parse_tabular(
    content: bytes,
    filename: str | None,
    *,
    encoding: str | None = None,
) -> ParsedTable:
    suffix = suffix_of(filename)
    if not suffix:
        raise DomainError(
            "import.file_type",
            "仅支持 Excel 或 CSV 文件",
            detail="可上传 .xlsx 或 .csv。",
        )
    if not content:
        raise DomainError("import.empty", "文件没有数据")
    if suffix in CSV_SUFFIXES:
        return _parse_csv(content, encoding)
    return _parse_workbook(content)


def _decode_csv(content: bytes, encoding: str | None) -> tuple[str, str]:
    if encoding:
        normalized = normalize_encoding(encoding)
        try:
            text = content.decode(normalized)
        except UnicodeDecodeError as exc:
            raise DomainError(
                "import.invalid_encoding",
                f"文件无法按 {normalized} 解码",
                status=422,
                detail="请确认导出编码后重新上传。",
            ) from exc
    else:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise DomainError(
                "import.encoding_required",
                "文件不是 UTF-8 编码",
                status=422,
                detail="请选择原始编码（常见为 GB18030）后重新检查，系统不会按乱码继续导入。",
            ) from exc
        normalized = _DEFAULT_ENCODING
    if "�" in text:
        raise DomainError(
            "import.invalid_encoding",
            "文件内容包含无法识别的字符",
            status=422,
            detail="解码结果出现替换字符，请改用正确的原始编码。",
        )
    return text.lstrip("﻿"), normalized


def _parse_csv(content: bytes, encoding: str | None) -> ParsedTable:
    text, used_encoding = _decode_csv(content, encoding)
    try:
        # ``csv.reader`` otherwise treats an unterminated quote as ordinary
        # text and the import silently shifts the remainder of the file into
        # one cell.  Strict parsing lets validation report a malformed source
        # instead of importing truncated/merged data.
        records = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise DomainError(
            "import.invalid_file",
            "CSV 文件无法解析",
            detail=f"请检查引号、分隔符与换行是否配对：{exc}",
        ) from exc
    return _build(records, encoding=used_encoding)


def _parse_workbook(content: bytes) -> ParsedTable:
    try:
        workbook = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception as exc:
        raise DomainError(
            "import.invalid_file",
            "Excel 文件无法读取",
            detail="请确认文件为有效的 .xlsx 工作簿。",
        ) from exc
    sheet = workbook.active
    records = [list(row) for row in sheet.iter_rows(values_only=True)]
    return _build(records, sheet_name=sheet.title)


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _build(
    records: list[list[Any]],
    *,
    encoding: str | None = None,
    sheet_name: str | None = None,
) -> ParsedTable:
    if not records:
        raise DomainError("import.empty", "文件没有数据")
    raw_headers = [_cell(value) for value in records[0]]
    if not raw_headers or not any(raw_headers):
        raise DomainError(
            "import.empty",
            "文件没有表头",
            detail="首行应为字段名称。",
        )
    duplicates = sorted({name for name in raw_headers if name and raw_headers.count(name) > 1})
    if duplicates:
        raise DomainError(
            "import.duplicate_header",
            "表头存在重复列名",
            detail="；".join(duplicates),
        )
    unnamed_columns = tuple(
        index + 1 for index, name in enumerate(raw_headers) if not name
    )
    # Blank header cells cannot be mapped; keep them out of the row payload so a
    # stray column never collapses onto a named field.
    headers = tuple(name for name in raw_headers if name)

    rows: list[dict[str, Any]] = []
    overflow: list[int] = []
    short: list[int] = []
    for index, record in enumerate(records[1:], start=2):
        values = [_cell(value) for value in record]
        if not any(values):
            continue
        if len(values) > len(raw_headers):
            overflow.append(index)
        elif len(values) < len(raw_headers):
            short.append(index)
        row: dict[str, Any] = {"__row__": index}
        for position, name in enumerate(raw_headers):
            if not name or position >= len(values):
                continue
            row[name] = values[position]
        rows.append(row)

    if not rows:
        raise DomainError("import.empty", "文件只有表头，没有数据行")
    return ParsedTable(
        headers=headers,
        rows=rows,
        encoding=encoding,
        sheet_name=sheet_name,
        overflow_rows=tuple(overflow),
        short_rows=tuple(short),
        unnamed_columns=unnamed_columns,
    )
