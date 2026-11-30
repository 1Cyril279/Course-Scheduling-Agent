from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook

from backend.services.account_batch import workbook_bytes


def test_credentials_preserve_literal_passwords_without_excel_formulas() -> None:
    values = ["-random_password", "+random_password", "=1+1", "@SUM(A1)", "00123", 12]
    content = workbook_bytes(["value"], [[value] for value in values], "credentials")
    sheet = load_workbook(BytesIO(content), data_only=False).active
    cells = list(sheet.iter_rows(min_row=2))
    assert [row[0].value for row in cells] == values
    assert all(row[0].data_type == "s" for row in cells[:-1])
    assert cells[-1][0].data_type == "n"
    with ZipFile(BytesIO(content)) as archive:
        assert b"<f>" not in archive.read("xl/worksheets/sheet1.xml")
