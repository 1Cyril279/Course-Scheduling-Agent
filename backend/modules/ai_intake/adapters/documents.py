from __future__ import annotations

import csv
import json
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from openpyxl import load_workbook

from backend.modules.ai_intake.adapters.ocr_profiles import pipeline_options
from backend.modules.ai_intake.domain import ExtractedDocument, ExtractedSegment
from backend.modules.ai_intake.ports import OcrPort
from backend.shared.config import get_settings
from backend.shared.errors import DomainError

TEXT_EXTENSIONS = {".txt", ".md", ".csv"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


class PaddleOcrAdapter:
    """Lazy PaddleOCR adapter kept out of the API process."""

    @staticmethod
    def _text(result: Any) -> tuple[str, float]:
        # PaddleX exposes Markdown separately from JSON. JSON wraps reading-order
        # blocks in `res`; serializing that entire object would send metadata as text.
        markdown = getattr(result, "markdown", None)
        if callable(markdown):
            markdown = markdown()
        if isinstance(markdown, dict):
            markdown = markdown.get("markdown_text")
        payload = getattr(result, "json", result)
        if callable(payload):
            payload = payload()
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                return payload, 0.75
        payload = dict(payload or {})
        payload = payload.get("res", payload)
        if not isinstance(payload, dict):
            payload = {}
        ocr = payload.get("overall_ocr_res") or {}
        scores = [float(score) for score in ocr.get("rec_scores", [])]
        confidence = min(scores) if scores else float(payload.get("confidence") or 0.75)
        text = markdown if isinstance(markdown, str) else ""
        if not text.strip():
            text = "\n\n".join(
                str(block.get("block_content") or "")
                for block in payload.get("parsing_res_list", [])
            )
        if not text.strip():
            text = "\n".join(str(value) for value in ocr.get("rec_texts", []))
        if not text.strip():
            text = str(payload.get("markdown_text") or payload.get("text") or "")
        return text, confidence

    def extract(self, content: bytes, filename: str) -> list[ExtractedSegment]:
        try:
            from paddleocr import PPStructureV3
        except ImportError as exc:
            raise DomainError(
                "ai.ocr_unavailable",
                "本地 OCR 服务尚未安装",
                status=503,
                detail="请启动带 PaddleOCR 模型的 ai-worker。",
            ) from exc
        with TemporaryDirectory(prefix="scheduler-ocr-") as directory:
            path = Path(directory) / Path(filename).name
            path.write_bytes(content)
            settings = get_settings()
            pipeline = PPStructureV3(
                **pipeline_options(settings.ocr_profile, settings.ocr_use_doc_unwarping)
            )
            results: Any = pipeline.predict(input=str(path))
            segments: list[ExtractedSegment] = []
            for index, result in enumerate(results, start=1):
                text, confidence = self._text(result)
                if text.strip():
                    segments.append(
                        ExtractedSegment(
                            source_ref=f"{filename} 第 {index} 页 OCR",
                            page=index,
                            text=text,
                            confidence=confidence,
                            kind="ocr",
                        )
                    )
            if not segments:
                raise DomainError("ai.ocr_empty", "OCR 未识别到可用文字")
            return segments


class LocalDocumentExtractor:
    def __init__(self, ocr: OcrPort | None = None) -> None:
        self.ocr = ocr

    def extract(
        self,
        content: bytes,
        filename: str,
        media_type: str,
    ) -> ExtractedDocument:
        extension = Path(filename).suffix.lower()
        if extension in {".txt", ".md"}:
            text = self._decode_text(content)
            return self._document(filename, media_type, [("正文", text)])
        if extension == ".csv":
            text = self._decode_text(content)
            reader = csv.reader(StringIO(text))
            normalized = "\n".join(" | ".join(cell.strip() for cell in row) for row in reader)
            return self._document(filename, media_type, [("CSV", normalized)])
        if extension == ".xlsx":
            return self._xlsx(content, filename, media_type)
        if extension == ".docx":
            return self._docx(content, filename, media_type)
        if extension == ".pdf":
            return self._pdf(content, filename, media_type)
        if extension in IMAGE_EXTENSIONS:
            return self._ocr(content, filename, media_type)
        raise DomainError("ai.file_type", f"不支持的文件类型：{extension or '未知'}")

    @staticmethod
    def _decode_text(content: bytes) -> str:
        for encoding in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return content.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise DomainError("ai.text_encoding", "文本文件编码无法识别")

    @staticmethod
    def _document(
        filename: str,
        media_type: str,
        parts: list[tuple[str, str]],
    ) -> ExtractedDocument:
        segments = tuple(
            ExtractedSegment(source_ref=f"{filename} {label}", text=text)
            for label, text in parts
            if text.strip()
        )
        if not segments:
            raise DomainError("ai.document_empty", "文件没有可提取的文字")
        return ExtractedDocument(filename, media_type, segments)

    def _xlsx(self, content: bytes, filename: str, media_type: str) -> ExtractedDocument:
        try:
            workbook = load_workbook(BytesIO(content), data_only=True, read_only=True)
        except Exception as exc:
            raise DomainError("ai.invalid_xlsx", "Excel 文件无法读取") from exc
        parts: list[tuple[str, str]] = []
        for sheet in workbook.worksheets:
            rows = sheet.iter_rows(values_only=True)
            first_row = next(rows, ())
            headers = {str(value or "") for value in first_row}
            if {"student_no", "name", "admin_class_name"} <= headers or {
                "学号",
                "姓名",
                "行政班",
            } <= headers:
                row_count = sum(any(value not in (None, "") for value in row) for row in rows)
                parts.append(
                    (
                        f"工作表 {sheet.title}",
                        f"学生名册已保留在本地，共 {row_count} 行。"
                        "需通过标准导入核对学生和选科；学生逐行信息不发送给模型。",
                    )
                )
                continue
            if {"student_no", "teaching_class_name"} <= headers:
                row_count = sum(any(value not in (None, "") for value in row) for row in rows)
                parts.append(
                    (
                        f"工作表 {sheet.title}",
                        f"教学班成员明细已保留在本地，共 {row_count} 行。"
                        "复用标准导入核验的教学班成员关系，学生逐行信息不发送给模型。",
                    )
                )
                continue
            lines = [
                f"第 {row_number} 行："
                + " | ".join("" if value is None else str(value) for value in row)
                for row_number, row in enumerate(sheet.iter_rows(values_only=True), start=1)
                if any(value not in (None, "") for value in row)
            ]
            if lines:
                parts.append((f"工作表 {sheet.title}", "\n".join(lines)))
        workbook.close()
        return self._document(filename, media_type, parts)

    def _docx(self, content: bytes, filename: str, media_type: str) -> ExtractedDocument:
        try:
            from docx import Document
        except ImportError as exc:
            raise DomainError("ai.docx_unavailable", "Word 解析组件尚未安装") from exc
        try:
            document = Document(BytesIO(content))
        except Exception as exc:
            raise DomainError("ai.invalid_docx", "Word 文件无法读取") from exc
        parts: list[tuple[str, str]] = []
        for index, paragraph in enumerate(document.paragraphs, start=1):
            if paragraph.text.strip():
                parts.append((f"正文第 {index} 段", paragraph.text))
        for table_index, table in enumerate(document.tables, start=1):
            for row_index, row in enumerate(table.rows, start=1):
                table_text = " | ".join(cell.text.strip() for cell in row.cells)
                if table_text.strip():
                    parts.append((f"表格 {table_index} 第 {row_index} 行", table_text))
        return self._document(filename, media_type, parts)

    def _pdf(self, content: bytes, filename: str, media_type: str) -> ExtractedDocument:
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise DomainError("ai.pdf_unavailable", "PDF 解析组件尚未安装") from exc
        try:
            reader = PdfReader(BytesIO(content))
            if len(reader.pages) > 100:
                raise DomainError("ai.pdf_pages", "PDF 不能超过 100 页")
            segments = tuple(
                ExtractedSegment(
                    source_ref=f"{filename} 第 {index} 页",
                    page=index,
                    text=page.extract_text() or "",
                )
                for index, page in enumerate(reader.pages, start=1)
                if (page.extract_text() or "").strip()
            )
        except DomainError:
            raise
        except Exception as exc:
            raise DomainError("ai.invalid_pdf", "PDF 文件无法读取") from exc
        # A PDF with no text layer is delegated to the OCR service as one asset.
        if not segments:
            return self._ocr(content, filename, media_type)
        return ExtractedDocument(filename, media_type, segments)

    def _ocr(self, content: bytes, filename: str, media_type: str) -> ExtractedDocument:
        if self.ocr is None:
            raise DomainError("ai.ocr_unavailable", "当前 Worker 未配置本地 OCR", status=503)
        return ExtractedDocument(
            filename,
            media_type,
            tuple(self.ocr.extract(content, filename)),
            used_ocr=True,
        )
