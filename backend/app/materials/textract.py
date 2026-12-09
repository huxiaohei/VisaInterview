"""从 Word、Excel 取出文字。这两类文件不能直接发给模型，要先取文字。"""

import io
from datetime import date, datetime

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
LEGACY = {"application/msword": ".docx", "application/vnd.ms-excel": ".xlsx"}

MAX_CHARS = 60_000  # 再长的文件只取前面这么多


class UnreadableFile(Exception):
    """取不出文字。异常信息是给用户看的中文。"""


def _docx(data: bytes) -> str:
    from docx import Document
    from docx.table import Table

    lines: list[str] = []
    for block in Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                cells: list[str] = []
                for cell in row.cells:
                    text = cell.text.strip()
                    # 合并单元格会重复出现，连续相同的只留一个
                    if text and (not cells or cells[-1] != text):
                        cells.append(text)
                if cells:
                    lines.append(" | ".join(cells))
        elif block.text.strip():
            lines.append(block.text.strip())
    return "\n".join(lines)


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time().isoformat() == "00:00:00" else str(value)
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()


def _xlsx(data: bytes) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        lines: list[str] = []
        for ws in wb.worksheets:
            rows = [
                " | ".join(c for c in (_cell(v) for v in row) if c)
                for row in ws.iter_rows(values_only=True)
            ]
            rows = [r for r in rows if r]
            if rows:
                lines.append(f"【工作表：{ws.title}】")
                lines.extend(rows)
        return "\n".join(lines)
    finally:
        wb.close()


def extract_text(data: bytes, content_type: str) -> str:
    if content_type in LEGACY:
        raise UnreadableFile(
            f"旧版格式的文件无法自动读取，请另存为 {LEGACY[content_type]} 或 PDF 后替换；"
            "也可以手动选择材料类型并填写字段。"
        )
    try:
        text = _docx(data) if content_type == DOCX else _xlsx(data)
    except Exception:
        raise UnreadableFile("文件打不开，可能已损坏，请重新导出后替换。") from None
    if not text.strip():
        raise UnreadableFile("文件里没有读到文字，请确认内容后替换，或手动填写字段。")
    return text[:MAX_CHARS]
