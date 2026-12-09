"""Markdown 转 PDF。预检报告、DS-160 核对报告、评估报告的"下载 PDF"都用这里。

    from app.core.pdf import markdown_to_pdf

    data = markdown_to_pdf(report.markdown, title="材料预检报告")

全部在本机完成，不调外部服务：markdown-it-py 把 Markdown 变成 HTML，fpdf2 排成 PDF。
两个都是纯 Python 的库，`uv sync` 就装好，不需要另装系统软件。

中文字体用机器上已有的（清单见 _FONT_CANDIDATES，macOS、常见 Linux 发行版装了中文字体包后、
Windows 都能找到）。找不到，或想换字体时，设环境变量：

    PDF_FONT_PATH=/path/to/中文字体.ttf        正文字体（.ttf / .otf / .ttc）
    PDF_FONT_BOLD_PATH=/path/to/粗体.ttf      粗体，可不设（不设时粗体和正文同一个字体）

这个函数是同步的，长报告要算一两秒。在接口里用 `await run_in_threadpool(markdown_to_pdf, ...)`
调，别堵住事件循环。
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from fpdf import FPDF
from fpdf.enums import XPos, YPos
from fpdf.fonts import FontFace
from markdown_it import MarkdownIt

__all__ = ["markdown_to_pdf"]


@dataclass(frozen=True)
class _Font:
    path: str
    index: int = 0  # .ttc 字体集里的第几个


# (正文, 粗体)，按顺序找第一个正文字体存在的。粗体不存在时用正文代替。
_FONT_CANDIDATES: list[tuple[_Font, _Font]] = [
    # macOS
    (
        _Font("/System/Library/Fonts/STHeiti Light.ttc"),
        _Font("/System/Library/Fonts/STHeiti Medium.ttc"),
    ),
    (
        _Font("/System/Library/Fonts/Hiragino Sans GB.ttc", 0),
        _Font("/System/Library/Fonts/Hiragino Sans GB.ttc", 1),
    ),
    (
        _Font("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
        _Font("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
    ),
    # Linux：Noto CJK（Debian/Ubuntu 的 fonts-noto-cjk；字体集里第 2 个是简体中文）
    (
        _Font("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
        _Font("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),
    ),
    (
        _Font("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc", 2),
        _Font("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc", 2),
    ),
    # Linux：文泉驿（fonts-wqy-microhei）
    (
        _Font("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        _Font("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    ),
    # Windows：微软雅黑
    (_Font("C:/Windows/Fonts/msyh.ttc"), _Font("C:/Windows/Fonts/msyhbd.ttc")),
]

_FAMILY = "cjk"
_ZWSP = "\u200b"
_BODY_SIZE = 10.5
_INK = "#1f1f1f"
_MUTED = "#595959"

_md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


def _pick_fonts() -> tuple[_Font, _Font]:
    env = os.environ.get("PDF_FONT_PATH", "").strip()
    if env and Path(env).is_file():
        bold = os.environ.get("PDF_FONT_BOLD_PATH", "").strip()
        return _Font(env), _Font(bold if bold and Path(bold).is_file() else env)
    for regular, bold in _FONT_CANDIDATES:
        if Path(regular.path).is_file():
            return regular, bold if Path(bold.path).is_file() else regular
    raise RuntimeError(
        "找不到可用的中文字体，无法生成 PDF。请安装中文字体（如 Noto Sans CJK），"
        "或用环境变量 PDF_FONT_PATH 指定一个中文字体文件（.ttf / .otf / .ttc）。"
    )


class _Document(FPDF):
    def __init__(self, title: str) -> None:
        super().__init__(format="A4")
        self._title = title
        self.set_margins(18, 18, 18)
        self.set_auto_page_break(True, margin=18)
        regular, bold = _pick_fonts()
        for style, font in (("", regular), ("B", bold), ("I", regular), ("BI", bold)):
            self.add_font(_FAMILY, style, font.path, collection_font_number=font.index)
            # 多数中文字体里没有零宽空格这个字形，排版时会按"缺字"的默认宽度算它；它本来就该是 0 宽
            self.fonts[_FAMILY + style].cw[ord(_ZWSP)] = 0
        self.set_title(title)
        self.set_creator("VisaInterview")
        self.set_font(_FAMILY, size=_BODY_SIZE)
        self.set_text_color(_INK)

    def header(self) -> None:
        self.set_font(_FAMILY, size=8)
        self.set_text_color(_MUTED)
        self.set_y(8)
        self.cell(0, 5, self._title, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_y(18)
        self.set_text_color(_INK)
        self.set_font(_FAMILY, size=_BODY_SIZE)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font(_FAMILY, size=8)
        self.set_text_color(_MUTED)
        self.cell(0, 5, f"第 {self.page_no()} / {{nb}} 页", align="C")
        self.set_text_color(_INK)
        self.set_font(_FAMILY, size=_BODY_SIZE)


def _heading(size: float) -> FontFace:
    return FontFace(family=_FAMILY, emphasis="B", size_pt=size, color=_INK)


_TAG_STYLES = {
    "h1": _heading(18),
    "h2": _heading(14.5),
    "h3": _heading(12),
    "h4": _heading(11),
    "h5": _heading(_BODY_SIZE),
    "h6": _heading(_BODY_SIZE),
    "a": FontFace(color="#1677ff", emphasis="U"),
    # 默认用等宽的内置西文字体，写不了中文
    "code": FontFace(family=_FAMILY, color="#8c3b00"),
    "pre": FontFace(family=_FAMILY, color=_INK),
    "blockquote": FontFace(color=_MUTED),
}


_CJK = r"\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef"
_NO_BREAK_AFTER = "《（“‘【〈「『［｛"  # 开头的标点后面不断行
_NO_BREAK_BEFORE = "，。、；：？！）》”’】〉」』］｝…—"  # 收尾的标点不放到行首
# 排版引擎只在空格处断行：一长串中文里夹一个空格，就会在空格那里提前断开，右边参差不齐。
# 在每个中文字后面放一个零宽空格，告诉它"这里可以断"；英文单词中间不放，所以不会被拆开。
_BREAKABLE = re.compile(f"([{_CJK}])(?=[^\\s{re.escape(_NO_BREAK_BEFORE)}])")


def _allow_cjk_breaks(text: str) -> str:
    return _BREAKABLE.sub(lambda m: m[1] if m[1] in _NO_BREAK_AFTER else m[1] + _ZWSP, text)


_ROW = re.compile(r"<tr>(.*?)</tr>", re.DOTALL)
_CELL = re.compile(r"<t[hd]>(.*?)</t[hd]>", re.DOTALL)


def _text_width(cell_html: str) -> int:
    """单元格文字大致有多宽：中文算 2，其他算 1。"""
    text = re.sub(r"<[^>]+>", "", cell_html).replace(_ZWSP, "")
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in text)


def _size_columns(table_html: str) -> str:
    """给表头每一栏写上宽度百分比：按各栏最长内容的比例分，最宽的不超过最窄的 6 倍。"""
    rows = [_CELL.findall(r) for r in _ROW.findall(table_html)]
    count = len(rows[0]) if rows else 0
    if count < 2 or any(len(r) != count for r in rows):
        return table_html
    longest = [max(_text_width(r[i]) for r in rows) for i in range(count)]
    floor = max(min(longest), 4)
    weights = [min(max(w, floor), floor * 6) for w in longest]
    total = sum(weights)
    widths = [max(round(w * 100 / total), 8) for w in weights]
    cells = iter(widths)
    head, rest = table_html.split("</tr>", 1)
    head = re.sub(r"<th>", lambda _: f'<th width="{next(cells)}%">', head)
    return head + "</tr>" + rest


def _to_html(markdown: str) -> str:
    html = _md.render(markdown)
    # 只动标签之间的文字，不动标签本身（链接地址等）
    parts = re.split(r"(<[^>]+>)", html)
    html = "".join(p if p.startswith("<") else _allow_cjk_breaks(p) for p in parts)
    # 表格画出边框、占满版心；单元格左对齐（默认是两端对齐，窄栏里字距会被拉得很开）；
    # 栏宽按内容长短分配（默认各栏等宽，"序号"和"问题"一样宽，长的那栏会折成很多行）
    html = re.sub(r"<table>.*?</table>", lambda m: _size_columns(m[0]), html, flags=re.DOTALL)
    html = html.replace("<table>", '<br><table border="1" width="100%" cellpadding="3">')
    html = re.sub(r"<(td|th)>", r'<\1 align="left">', html)
    # 正文和列表的行距放宽一点，中文挤在一起不好读
    html = re.sub(r"<(p|ul|ol)>", r'<\1 line-height="1.45">', html)
    # fpdf2 不认识这几个标签的话会把里面的文字丢掉，换成它认识的
    html = re.sub(r"<(/?)s>", r"<\1del>", html)
    return html


def markdown_to_pdf(markdown: str, *, title: str) -> bytes:
    """把 Markdown 排成 A4 的 PDF。title 写进文件属性和每页页眉。

    支持标题、段落、粗体、列表（可嵌套）、表格、引用、链接、代码。Markdown 里夹带的 HTML
    不解释，原样当文字显示。找不到中文字体时抛 RuntimeError。
    """
    doc = _Document(title)
    doc.add_page()
    html = _to_html(markdown)
    if html.strip():
        doc.write_html(
            html, tag_styles=_TAG_STYLES, table_line_separators=True, li_prefix_color=_INK
        )
    return bytes(doc.output())
