import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.files import ALLOWED_CONTENT_TYPES, delete_file
from app.core.models import File
from app.core.storage import LocalStorage, get_storage
from tests.helpers import PDF_BYTES


def _pdf(name="a.pdf", data=PDF_BYTES):
    return {"file": (name, data, "application/pdf")}


async def test_local_storage_roundtrip_and_delete(tmp_path):
    s = LocalStorage(tmp_path)
    key = await s.put(b"hello")
    assert await s.get(key) == b"hello"
    await s.delete(key)
    with pytest.raises(FileNotFoundError):
        await s.get(key)
    await s.delete(key)  # 重复删除不报错


async def test_local_storage_rejects_keys_outside_root(tmp_path):
    s = LocalStorage(tmp_path / "root")
    (tmp_path / "secret.txt").write_text("x")
    for key in ("../secret.txt", "/etc/passwd", "a/../../secret.txt", ""):
        with pytest.raises(ValueError):
            await s.get(key)


def test_allowed_types_cover_plan_list():
    assert set(ALLOWED_CONTENT_TYPES) >= {
        ".pdf", ".jpg", ".jpeg", ".png", ".doc", ".docx", ".xls", ".xlsx"
    }  # fmt: skip


def _image(fmt: str) -> bytes:
    import io

    from PIL import Image

    if fmt == "HEIF":
        import pillow_heif

        pillow_heif.register_heif_opener()
    out = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(out, format=fmt)
    return out.getvalue()


async def _upload(client, name: str, data: bytes):
    return await client.post("/api/files", files={"file": (name, data, "application/octet-stream")})


@pytest.mark.parametrize(
    ("name", "fmt", "content_type"),
    [
        ("照片.HEIC", "HEIF", "image/heic"),
        ("照片.webp", "WEBP", "image/webp"),
        ("扫描.tif", "TIFF", "image/tiff"),
        ("扫描.bmp", "BMP", "image/bmp"),
        ("截图.gif", "GIF", "image/gif"),
    ],
)
async def test_phone_and_scanner_image_formats_are_accepted(client, name, fmt, content_type):
    r = await _upload(client, name, _image(fmt))
    assert r.status_code == 201, r.text
    assert r.json()["content_type"] == content_type


async def test_plain_text_and_rtf_are_accepted(client):
    r = await _upload(client, "行程.txt", "3 月 14 日出发".encode())
    assert (r.status_code, r.json()["content_type"]) == (201, "text/plain")
    r = await _upload(client, "邀请函.rtf", rb"{\rtf1\ansi Invitation}")
    assert (r.status_code, r.json()["content_type"]) == (201, "application/rtf")
    # 带 0 字节的不是文本文件
    r = await _upload(client, "x.txt", b"abc\x00\x00def")
    assert r.status_code == 415


async def test_office_file_type_follows_its_content_not_its_name(client):
    """WPS 等软件常把新版文件存成 .doc、把 RTF 存成 .doc：按内容认，不按扩展名。"""
    import io

    from docx import Document

    out = io.BytesIO()
    Document().save(out)
    r = await _upload(client, "派遣函.doc", out.getvalue())
    assert r.status_code == 201, r.text
    assert r.json()["content_type"].endswith("wordprocessingml.document")

    r = await _upload(client, "邀请函.doc", rb"{\rtf1\ansi Invitation}")
    assert (r.status_code, r.json()["content_type"]) == (201, "application/rtf")

    # 图片改成了 .doc 这种明显不符的，仍然拒收
    r = await _upload(client, "x.doc", PDF_BYTES)
    assert r.status_code == 415


async def test_upload_then_download_roundtrip(client, make_case, db):
    case = await make_case()
    c = client
    r = await c.post("/api/files", files=_pdf("护照.pdf"), data={"case_id": str(case.id)})
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"id", "filename", "content_type", "size"}
    assert (body["filename"], body["content_type"], body["size"]) == (
        "护照.pdf", "application/pdf", len(PDF_BYTES)
    )  # fmt: skip
    row = await db.get(File, body["id"])
    assert row.sha256 == hashlib.sha256(PDF_BYTES).hexdigest()
    assert row.case_id == case.id

    d = await c.get(f"/api/files/{body['id']}/content")
    assert d.status_code == 200 and d.content == PDF_BYTES
    assert d.headers["content-type"] == "application/pdf"
    assert "no-store" in d.headers["cache-control"]
    assert d.headers["x-content-type-options"] == "nosniff"
    assert "UTF-8''" in d.headers["content-disposition"]


async def test_oversize_is_413(client):
    c = client
    r = await c.post("/api/files", files=_pdf(data=b"x" * (20 * 1024 * 1024 + 1)))
    assert r.status_code == 413 and "20MB" in r.json()["message"]


async def test_exactly_max_size_is_accepted(client, settings):
    settings.MAX_UPLOAD_MB = 1
    c = client
    data = PDF_BYTES + b"x" * (1024 * 1024 - len(PDF_BYTES))
    assert (await c.post("/api/files", files=_pdf(data=data))).status_code == 201
    assert (await c.post("/api/files", files=_pdf(data=data + b"x"))).status_code == 413


async def test_disallowed_type_is_415(client, tmp_storage):
    c = client
    r = await c.post("/api/files", files={"file": ("a.exe", b"MZ\x90", "application/pdf")})
    assert r.status_code == 415
    assert "不支持" in r.json()["message"] and "PDF" in r.json()["message"]
    assert not any(p.is_file() for p in tmp_storage.rglob("*"))


async def test_content_must_match_extension(client):
    c = client
    r = await c.post("/api/files", files=_pdf("fake.pdf", b"MZ\x90 this is an exe"))
    assert r.status_code == 415 and "扩展名" in r.json()["message"]


async def test_empty_file_is_rejected(client):
    c = client
    r = await c.post("/api/files", files=_pdf(data=b""))
    assert r.status_code == 400 and r.json()["message"] == "文件为空"


async def test_traversal_and_chinese_filenames_are_safe(client, tmp_storage, db):
    c = client
    for name in ("../../etc/passwd.pdf", "护照 信息页.pdf", "..\\..\\evil.pdf"):
        r = await c.post("/api/files", files=_pdf(name))
        assert r.status_code == 201
        assert "/" not in r.json()["filename"] and "\\" not in r.json()["filename"]
        assert (await c.get(f"/api/files/{r.json()['id']}/content")).content == PDF_BYTES
    stored = [p for p in tmp_storage.rglob("*") if p.is_file()]
    assert len(stored) == 3
    assert all(p.resolve().is_relative_to(tmp_storage) for p in tmp_storage.rglob("*"))
    # 存储键由存储层生成，与原文件名无关
    assert not any("passwd" in p.name or "护照" in p.name or "evil" in p.name for p in stored)
    names = set((await db.scalars(select(File.filename))).all())
    assert names == {"passwd.pdf", "护照 信息页.pdf", "evil.pdf"}


async def test_unknown_file_is_404(client):
    r = await client.get(f"/api/files/{uuid4()}/content")
    assert r.status_code == 404 and r.json()["message"] == "文件不存在"


async def test_upload_into_unknown_case_is_404_and_saves_nothing(client, db, tmp_storage):
    r = await client.post("/api/files", files=_pdf(), data={"case_id": str(uuid4())})
    assert r.status_code == 404 and r.json()["message"] == "个案不存在"
    assert (await db.scalars(select(File))).first() is None
    assert not any(p.is_file() for p in tmp_storage.rglob("*"))


async def test_delete_file_removes_content_and_record(client, db, tmp_storage):
    c = client
    f = (await c.post("/api/files", files=_pdf())).json()
    row = await db.get(File, f["id"])
    key = row.storage_key
    await delete_file(db, row)
    assert await db.get(File, f["id"]) is None
    with pytest.raises(FileNotFoundError):
        await get_storage().get(key)
    assert isinstance(tmp_storage, Path)


# ---------- save_bytes：系统自己生成的文件（如模拟面签录音） ----------

WAV_BYTES = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 24


async def test_save_bytes_roundtrip(db, make_case):
    from app.core.files import read_file, save_bytes

    case = await make_case()
    file = await save_bytes(
        db, WAV_BYTES, filename="../录音.wav", content_type="audio/wav", case_id=case.id
    )
    assert file.filename == "录音.wav"  # 文件名只取名字本身
    assert file.content_type == "audio/wav"
    assert file.size == len(WAV_BYTES)
    assert file.sha256 == hashlib.sha256(WAV_BYTES).hexdigest()
    assert file.case_id == case.id
    assert "录音" not in file.storage_key  # 文件名不参与存储路径
    got, data = await read_file(db, file.id)
    assert got.id == file.id and data == WAV_BYTES


async def test_save_bytes_can_be_deleted(db):
    from app.core.files import save_bytes

    file = await save_bytes(db, WAV_BYTES, filename="a.wav", content_type="audio/wav")
    key = file.storage_key
    await delete_file(db, file)
    assert await db.get(File, file.id) is None
    with pytest.raises(FileNotFoundError):
        await get_storage().get(key)


async def test_save_bytes_rejects_types_not_listed(db):
    from app.core.errors import AppError
    from app.core.files import save_bytes

    for content_type in ("application/pdf", "audio/mpeg", "text/plain"):
        with pytest.raises(AppError) as err:
            await save_bytes(db, PDF_BYTES, filename="a.pdf", content_type=content_type)
        assert err.value.code == "unsupported_file_type"
    assert (await db.scalars(select(File))).first() is None


async def test_save_bytes_rejects_oversize_and_empty(db, settings):
    from app.core.errors import AppError
    from app.core.files import save_bytes

    settings.MAX_UPLOAD_MB = 1
    with pytest.raises(AppError) as err:
        await save_bytes(
            db, WAV_BYTES + b"\x00" * (1024 * 1024), filename="a.wav", content_type="audio/wav"
        )
    assert err.value.code == "file_too_large"
    with pytest.raises(AppError) as err:
        await save_bytes(db, b"", filename="a.wav", content_type="audio/wav")
    assert err.value.code == "empty_file"


async def test_save_bytes_checks_the_file_header(db):
    from app.core.errors import AppError
    from app.core.files import save_bytes

    with pytest.raises(AppError) as err:
        await save_bytes(db, PDF_BYTES, filename="a.wav", content_type="audio/wav")
    assert err.value.code == "unsupported_file_type"


async def test_uploads_still_refuse_audio(client):
    resp = await client.post("/api/files", files={"file": ("a.wav", WAV_BYTES, "audio/wav")})
    assert resp.status_code == 415
