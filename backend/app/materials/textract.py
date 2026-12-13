"""把各种格式的材料统一成模型能读的样子。

申请人交来的文件五花八门：手机拍的照片（HEIC、横着放、十几兆）、旧版 Word/Excel、
WPS 存的文件、纯文本……这里统一转成两种之一：
  - 文件：PDF，或 JPEG/PNG 图片（大小、方向都处理好）
  - 文字：从 Word、Excel、文本文件里取出的文字

原文件照原样保存，只在发给模型前转换。
"""

import io
import struct
from dataclasses import dataclass, field
from datetime import date, datetime

PDF = "application/pdf"
JPEG = "image/jpeg"
PNG = "image/png"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOC = "application/msword"
XLS = "application/vnd.ms-excel"
TXT = "text/plain"
RTF = "application/rtf"
# 要转成 JPEG 才发的图片格式
OTHER_IMAGES = {"image/heic", "image/heif", "image/webp", "image/gif", "image/bmp", "image/tiff"}

MAX_CHARS = 60_000  # 再长的文件只取前面这么多
# 图片的长边最多多少像素、最大多少字节：超过的缩小重存。模型对单张图片有大小限制，
# 太大的图也只会被模型自己缩小，白白多花上传时间。
IMAGE_MAX_SIDE = 2400
IMAGE_MAX_BYTES = 3_500_000
# Word 里只有图片（例如把扫描件贴进 Word）时，最多发几张
MAX_EMBEDDED_IMAGES = 10
# Word 里的文字少于这么多字时，当作"只有图片"
_FEW_CHARS = 30

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class UnreadableFile(Exception):
    """取不出内容。异常信息是给用户看的中文。"""


@dataclass
class Prepared:
    """准备发给模型的内容。files 非空时发文件，否则发 text。"""

    files: list[tuple[bytes, str]] = field(default_factory=list)  # （内容，类型）
    text: str = ""


# ---------- 图片 ----------


def _image(data: bytes, content_type: str) -> tuple[bytes, str]:
    """转正、缩小，必要时转成 JPEG。本来就合适的图片原样返回。"""
    from PIL import Image, ImageOps, UnidentifiedImageError

    if content_type in ("image/heic", "image/heif"):
        import pillow_heif

        pillow_heif.register_heif_opener()
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError):
        if content_type in (JPEG, PNG):
            return data, content_type  # 模型本来就收这两种，读不了就原样交给它判断
        raise UnreadableFile("图片打不开，可能已损坏，请重新拍照或导出后替换。") from None

    orientation = image.getexif().get(0x0112, 1)
    fits = (
        content_type in (JPEG, PNG)
        and orientation in (0, 1)
        and max(image.size) <= IMAGE_MAX_SIDE
        and len(data) <= IMAGE_MAX_BYTES
    )
    if fits:
        return data, content_type

    image = ImageOps.exif_transpose(image)  # 手机照片按 EXIF 转正
    image.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
    if image.mode != "RGB":
        # 透明背景垫白，免得变黑
        background = Image.new("RGB", image.size, "white")
        rgba = image.convert("RGBA")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=88)
    return out.getvalue(), JPEG


# ---------- Word ----------


def _docx_text(data: bytes) -> str:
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


_EMBEDDED = {".png": PNG, ".jpg": JPEG, ".jpeg": JPEG, ".gif": "image/gif", ".bmp": "image/bmp"}


def _docx_images(data: bytes) -> list[tuple[bytes, str]]:
    """Word 里贴的图片，按文件里的顺序。"""
    import zipfile

    images = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in sorted(z.namelist()):
            suffix = name[name.rfind(".") :].lower()
            if name.startswith("word/media/") and suffix in _EMBEDDED:
                images.append(_image(z.read(name), _EMBEDDED[suffix]))
            if len(images) >= MAX_EMBEDDED_IMAGES:
                break
    return images


def _doc_text(data: bytes) -> str:
    """旧版 Word（.doc，Word 97-2003）：按文件格式规范读出"分段表"，拼出全文。"""
    import olefile

    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        word = ole.openstream("WordDocument").read()
        flags = struct.unpack_from("<H", word, 0x0A)[0]
        if flags & 0x0100:
            raise UnreadableFile("文件设了打开密码，请去掉密码后重新导出再替换。")
        table = ole.openstream("1Table" if flags & 0x0200 else "0Table").read()
    finally:
        ole.close()

    fc_clx, lcb_clx = struct.unpack_from("<II", word, 0x01A2)
    clx = table[fc_clx : fc_clx + lcb_clx]
    pos = 0
    while pos < len(clx) and clx[pos] == 0x01:  # 跳过格式信息
        pos += 3 + struct.unpack_from("<H", clx, pos + 1)[0]
    if pos >= len(clx) or clx[pos] != 0x02:
        raise ValueError("找不到分段表")
    size = struct.unpack_from("<I", clx, pos + 1)[0]
    plc = clx[pos + 5 : pos + 5 + size]
    count = (size - 4) // 12
    positions = struct.unpack_from(f"<{count + 1}I", plc, 0)

    pieces: list[str] = []
    for i in range(count):
        fc = struct.unpack_from("<I", plc, 4 * (count + 1) + 8 * i + 2)[0]
        length = positions[i + 1] - positions[i]
        if fc & 0x40000000:  # 单字节存的（只有西文字符的段）
            start = (fc & 0x3FFFFFFF) // 2
            pieces.append(word[start : start + length].decode("cp1252", errors="replace"))
        else:
            pieces.append(word[fc : fc + 2 * length].decode("utf-16-le", errors="replace"))
    return _clean_word_text("".join(pieces))


def _clean_word_text(text: str) -> str:
    """去掉 Word 的控制字符：域代码只留显示的结果，表格的单元格用 | 隔开。"""
    out: list[str] = []
    depth = 0  # 在域代码（\x13 和 \x14 之间）里面的层数
    for ch in text:
        if ch == "\x13":
            depth += 1
        elif ch == "\x14":
            depth = max(depth - 1, 0)
        elif ch == "\x15":
            continue
        elif depth:
            continue
        elif ch in "\r\x0b\x0c":
            out.append("\n")
        elif ch == "\x07":
            out.append(" | ")
        elif ch == "\t" or ch >= " ":
            out.append(ch)
    lines = (line.strip(" |") for line in "".join(out).split("\n"))
    return "\n".join(line for line in lines if line)


# ---------- Excel ----------


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time().isoformat() == "00:00:00" else str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _sheet_lines(title: str, rows) -> list[str]:
    lines = [" | ".join(c for c in (_cell(v) for v in row) if c) for row in rows]
    lines = [line for line in lines if line]
    return [f"【工作表：{title}】", *lines] if lines else []


def _xlsx_text(data: bytes) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        lines: list[str] = []
        for ws in wb.worksheets:
            lines += _sheet_lines(ws.title, ws.iter_rows(values_only=True))
        return "\n".join(lines)
    finally:
        wb.close()


def _xls_text(data: bytes) -> str:
    """旧版 Excel（.xls）。"""
    import xlrd

    try:
        book = xlrd.open_workbook(file_contents=data)
    except xlrd.biffh.XLRDError as exc:
        if "encrypt" in str(exc).lower():
            raise UnreadableFile("文件设了打开密码，请去掉密码后重新导出再替换。") from None
        raise

    def value(cell):
        if cell.ctype == xlrd.XL_CELL_DATE:
            return xlrd.xldate.xldate_as_datetime(cell.value, book.datemode)
        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
            return None
        return cell.value

    lines: list[str] = []
    for sheet in book.sheets():
        rows = ([value(c) for c in sheet.row(r)] for r in range(sheet.nrows))
        lines += _sheet_lines(sheet.name, rows)
    return "\n".join(lines)


# ---------- 纯文本 ----------


def _plain_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise UnreadableFile("文字的编码认不出来，请另存为 UTF-8 编码后替换。")


def _rtf_text(data: bytes) -> str:
    from striprtf.striprtf import rtf_to_text

    return rtf_to_text(data.decode("latin-1"), encoding="gb18030", errors="replace")


# ---------- 入口 ----------


def _encrypted_ole(data: bytes) -> bool:
    """加了密码的 docx/xlsx 外面会包一层 OLE，里面有 EncryptionInfo。"""
    if not data.startswith(_OLE):
        return False
    import olefile

    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except OSError:
        return False
    try:
        return ole.exists("EncryptionInfo")
    finally:
        ole.close()


def prepare(data: bytes, content_type: str) -> Prepared:
    """把一份材料转成模型能读的内容。取不出内容时抛 UnreadableFile。"""
    if content_type == PDF:
        return Prepared(files=[(data, PDF)])
    if content_type in (JPEG, PNG) or content_type in OTHER_IMAGES:
        return Prepared(files=[_image(data, content_type)])

    if _encrypted_ole(data):
        raise UnreadableFile("文件设了打开密码，请去掉密码后重新导出再替换。")
    readers = {
        DOCX: _docx_text,
        XLSX: _xlsx_text,
        DOC: _doc_text,
        XLS: _xls_text,
        TXT: _plain_text,
        RTF: _rtf_text,
    }
    if content_type not in readers:
        raise UnreadableFile("这种文件格式不能自动读取，请转成 PDF 或图片后替换。")
    try:
        text = readers[content_type](data).strip()
    except UnreadableFile:
        raise
    except Exception:
        raise UnreadableFile("文件打不开，可能已损坏，请重新导出后替换。") from None

    if content_type == DOCX and len(text) < _FEW_CHARS:
        # 扫描件贴进 Word 的情况：把里面的图片发给模型看
        try:
            images = _docx_images(data)
        except UnreadableFile:
            images = []
        if images:
            return Prepared(files=images, text=text)
    if not text:
        raise UnreadableFile("文件里没有读到文字，请确认内容后替换，或手动填写字段。")
    return Prepared(text=text[:MAX_CHARS])


def extract_text(data: bytes, content_type: str) -> str:
    """只要文字的地方用：Word、Excel、文本文件。"""
    prepared = prepare(data, content_type)
    if not prepared.text:
        raise UnreadableFile("文件里没有读到文字，请确认内容后替换，或手动填写字段。")
    return prepared.text
