"""Word、Excel 取文字。"""

import datetime

import pytest

from app.materials.textract import UnreadableFile, extract_text
from tests.materials.helpers import DOCX, OLE_BYTES, XLSX, docx_bytes, xlsx_bytes


def test_docx_text_keeps_paragraphs_and_tables_in_order():
    data = docx_bytes(
        ["派遣函", "兹派遣我司员工赴美。"], table=[["姓名", "陈明远"], ["职位", "市场经理"]]
    )
    text = extract_text(data, DOCX)
    assert text.index("派遣函") < text.index("兹派遣") < text.index("姓名")
    assert "姓名 | 陈明远" in text and "职位 | 市场经理" in text


def test_xlsx_text_has_sheet_name_rows_and_iso_dates():
    data = xlsx_bytes([["姓名", "陈明远"], [None, None], ["入职日期", datetime.date(2019, 7, 1)]])
    text = extract_text(data, XLSX)
    assert "信息采集表" in text
    assert "姓名 | 陈明远" in text and "入职日期 | 2019-07-01" in text


@pytest.mark.parametrize("content_type", ["application/msword", "application/vnd.ms-excel"])
def test_broken_legacy_office_files_are_reported_unreadable(content_type):
    with pytest.raises(UnreadableFile) as e:
        extract_text(OLE_BYTES, content_type)
    assert "损坏" in str(e.value)


def test_empty_docx_is_unreadable():
    with pytest.raises(UnreadableFile):
        extract_text(docx_bytes([]), DOCX)
