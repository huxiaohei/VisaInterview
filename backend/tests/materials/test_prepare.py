"""各种格式的材料统一成模型能读的样子：PDF、JPEG/PNG 图片，或者文字。"""

import io
from pathlib import Path

import pytest
from PIL import Image

from app.materials.textract import UnreadableFile, prepare
from tests.helpers import PDF_BYTES, PNG_BYTES
from tests.materials.helpers import DOCX, OLE_BYTES, docx_bytes

FIXTURES = Path(__file__).parent / "fixtures"


def _image(fmt: str, size=(64, 32), **save) -> bytes:
    if fmt in ("HEIF",):
        import pillow_heif

        pillow_heif.register_heif_opener()
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, format=fmt, **save)
    return out.getvalue()


def _open(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data))


def test_pdf_and_small_images_pass_through_unchanged():
    assert prepare(PDF_BYTES, "application/pdf").files == [(PDF_BYTES, "application/pdf")]
    assert prepare(PNG_BYTES, "image/png").files == [(PNG_BYTES, "image/png")]
    jpeg = _image("JPEG")
    assert prepare(jpeg, "image/jpeg").files == [(jpeg, "image/jpeg")]


@pytest.mark.parametrize(
    ("fmt", "content_type"),
    [
        ("HEIF", "image/heic"),
        ("WEBP", "image/webp"),
        ("GIF", "image/gif"),
        ("BMP", "image/bmp"),
        ("TIFF", "image/tiff"),
    ],
)
def test_other_image_formats_become_jpeg(fmt, content_type):
    prepared = prepare(_image(fmt), content_type)
    [(data, kind)] = prepared.files
    assert kind == "image/jpeg" and data[:3] == b"\xff\xd8\xff"
    assert _open(data).size == (64, 32)
    assert prepared.text == ""


def test_big_photo_is_scaled_down():
    prepared = prepare(_image("JPEG", size=(6000, 4000)), "image/jpeg")
    [(data, kind)] = prepared.files
    assert kind == "image/jpeg"
    assert max(_open(data).size) == 2400


def test_phone_photo_is_turned_upright():
    # 手机竖着拍：像素是横的，EXIF 里写着要转 90 度
    exif = Image.Exif()
    exif[0x0112] = 6
    prepared = prepare(_image("JPEG", size=(80, 40), exif=exif.tobytes()), "image/jpeg")
    [(data, _)] = prepared.files
    assert _open(data).size == (40, 80)


def test_broken_image_is_unreadable():
    with pytest.raises(UnreadableFile, match="打不开"):
        prepare(b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 20, "image/webp")
    # JPEG、PNG 本来就能直接发给模型：读不了就原样交给模型判断
    assert prepare(PNG_BYTES, "image/png").files == [(PNG_BYTES, "image/png")]


def test_legacy_word_file_is_read():
    data = (FIXTURES / "legacy-word.doc").read_bytes()
    prepared = prepare(data, "application/msword")
    assert prepared.files == []
    assert "兹派遣我司员工陈明远赴美参加会议。" in prepared.text
    assert "Dispatch letter: Overseas Marketing Manager." in prepared.text


def test_legacy_excel_file_is_read():
    import xlwt

    book = xlwt.Workbook()
    sheet = book.add_sheet("信息采集表")
    sheet.write(0, 0, "姓名")
    sheet.write(0, 1, "陈明远")
    sheet.write(1, 0, "入职日期")
    sheet.write(1, 1, 43647.0, xlwt.easyxf(num_format_str="YYYY-MM-DD"))  # 2019-07-01
    out = io.BytesIO()
    book.save(out)

    text = prepare(out.getvalue(), "application/vnd.ms-excel").text
    assert "【工作表：信息采集表】" in text
    assert "姓名 | 陈明远" in text and "入职日期 | 2019-07-01" in text


def test_password_protected_office_file_says_so():
    import olefile

    # 加了密码的 docx/xlsx 外面是一层 OLE，里面有 EncryptionInfo
    with pytest.raises(UnreadableFile, match="密码"):
        prepare(_ole_with_stream("EncryptionInfo"), DOCX)
    with pytest.raises(UnreadableFile, match="(损坏|密码)"):
        prepare(OLE_BYTES, "application/msword")
    assert olefile  # 依赖存在


def _ole_with_stream(name: str) -> bytes:
    """造一个只含一个流的 OLE 文件：拿现成的 .doc 改名不行，就直接用 olefile 写。"""
    import olefile

    data = (FIXTURES / "legacy-word.doc").read_bytes()
    ole = olefile.OleFileIO(data, write_mode=True)
    # olefile 不能新建流，只能改已有流的内容。改流名做不到，所以用 1Table 这个名字的位置：
    # 把目录项的名字直接改掉。
    entry = next(e for e in ole.direntries if e is not None and e.name == "1Table")
    raw = bytearray(data)
    offset = _dir_entry_offset(ole, entry.sid)
    encoded = name.encode("utf-16-le") + b"\x00\x00"
    raw[offset : offset + 64] = encoded.ljust(64, b"\x00")
    raw[offset + 64 : offset + 66] = len(encoded).to_bytes(2, "little")
    return bytes(raw)


def _dir_entry_offset(ole, sid: int) -> int:
    sector_size = ole.sectorsize
    per_sector = sector_size // 128
    sector = ole.first_dir_sector
    for _ in range(sid // per_sector):
        sector = ole.fat[sector]
    return (sector + 1) * sector_size + (sid % per_sector) * 128


def test_word_file_with_only_pictures_sends_the_pictures():
    from docx import Document

    doc = Document()
    picture = io.BytesIO(_image("PNG", size=(50, 50)))
    doc.add_picture(picture)
    out = io.BytesIO()
    doc.save(out)

    prepared = prepare(out.getvalue(), DOCX)
    assert len(prepared.files) == 1
    assert prepared.files[0][1] in ("image/png", "image/jpeg")


def test_word_file_with_text_still_sends_text():
    prepared = prepare(docx_bytes(["派遣函", "兹派遣我司员工赴美。"]), DOCX)
    assert prepared.files == [] and "兹派遣" in prepared.text


@pytest.mark.parametrize("encoding", ["utf-8", "gb18030", "utf-16"])
def test_plain_text_in_common_encodings(encoding):
    text = "行程安排：3 月 14 日出发。"
    assert prepare(text.encode(encoding), "text/plain").text == text


def test_rtf_is_turned_into_text():
    rtf = rb"{\rtf1\ansi\ansicpg936 {\b Invitation} Letter\par Meeting on March 15.}"
    text = prepare(rtf, "application/rtf").text
    assert "Invitation Letter" in text and "Meeting on March 15." in text
