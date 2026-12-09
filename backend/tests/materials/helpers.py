"""材料测试共用：造 Word / Excel 文件、预置模型回复、上传并建材料。"""

import io
import json

from app.llm.providers import ProviderResult
from tests.helpers import PDF_BYTES

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# 旧版 .doc / .xls 的文件头（OLE），内容不重要
OLE_BYTES = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64


def docx_bytes(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    from docx import Document

    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    if table:
        t = doc.add_table(rows=len(table), cols=len(table[0]))
        for i, row in enumerate(table):
            for j, cell in enumerate(row):
                t.cell(i, j).text = cell
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def xlsx_bytes(rows: list[list], title: str = "信息采集表") -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = title
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def field(key: str, value: str, confidence: str = "high", evidence: str = "", label: str = ""):
    return {
        "key": key,
        "label": label,
        "value": value,
        "confidence": confidence,
        "evidence": evidence,
    }


def model_reply(
    material_type: str,
    fields: list[dict],
    *,
    type_confidence: str = "high",
    summary: str = "",
    full_text: str = "",
) -> ProviderResult:
    body = {
        "material_type": material_type,
        "type_confidence": type_confidence,
        "summary": summary,
        "fields": fields,
        "full_text": full_text,
    }
    return ProviderResult(
        text=json.dumps(body, ensure_ascii=False), input_tokens=10, output_tokens=10
    )


PASSPORT_REPLY_FIELDS = [
    field("name_zh", "陈明远"),
    field("name_en", "CHEN MINGYUAN"),
    field("passport_no", "EK7203561", "low", "EK7203561"),
    field("birth_date", "1988-06-15"),
    field("passport_expiry_date", "2032-04-11"),
]


async def upload(client, case_id, name="护照.pdf", data=PDF_BYTES, content_type="application/pdf"):
    r = await client.post(
        "/api/files", files={"file": (name, data, content_type)}, data={"case_id": str(case_id)}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def add_material(client, case_id, **upload_kw) -> dict:
    replaces_id = upload_kw.pop("replaces_id", None)
    f = await upload(client, case_id, **upload_kw)
    body = {"case_id": str(case_id), "file_id": f["id"]}
    if replaces_id:
        body["replaces_id"] = replaces_id
    r = await client.post("/api/materials", json=body)
    assert r.status_code == 201, r.text
    return r.json()
