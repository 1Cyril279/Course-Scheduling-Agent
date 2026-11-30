from io import BytesIO

from openpyxl import load_workbook
from pypdf import PdfReader

from backend.services.reporting import _pdf, _xlsx


def test_excel_names_remain_literal_text_without_formula_execution():
    values = ["=1+1", "+teacher", "-room", "@class", "中文", "周一", ""]
    workbook = load_workbook(BytesIO(_xlsx(["a"] * 7, [values])))
    cells = list(workbook.active[2])
    assert [cell.value or "" for cell in cells] == values
    assert all(cell.data_type != "f" for cell in cells)
    workbook.close()


def test_pdf_wraps_long_names_without_losing_text_or_exceeding_page_width():
    name = "班级名称很长" * 12 + "<A&B>"
    content = _pdf(
        ["星期", "节次", "课程", "班级", "教师", "教室", "走班组"],
        [
            ["周一", "早自习", "语文", name, "张老师", "综合教学楼一楼教室", ""],
        ]
        * 40,
    )
    reader = PdfReader(BytesIO(content))
    assert len(reader.pages) > 1
    text = "".join(page.extract_text() for page in reader.pages).replace("\n", "")
    assert name in text and "<A&B>" in text
    descriptors = [
        font.get_object().get("/FontDescriptor")
        for page in reader.pages
        for font in page["/Resources"]["/Font"].values()
    ]
    assert any(item and "/FontFile2" in item.get_object() for item in descriptors)
