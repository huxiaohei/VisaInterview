"""Markdown 转 PDF：中文、表格、列表都要在；在本机完成，不调外部服务。"""

import io
import re

import pytest
from pypdf import PdfReader

from app.core import pdf as pdf_module
from app.core.pdf import markdown_to_pdf

REPORT = """\
## 高风险

### 1. 停留天数和出行日期不一致

- **等级**：高
- **证据**：邀请函《06-邀请函.pdf》写 7 天
  - 行程单写 22 天
- **建议（修改材料）**：向公司和邀请方核实实际行程，以事实为准重新出具。

1. 第一步核实
2. 第二步重开

| 标题 | 等级 | 建议类型 |
|---|---|---|
| 停留天数不一致 | 高 | 修改材料 |
| 有美签拒签史 LIN XIAOWEN | 中 | 准备解释 |

> 仅供参考。来源：[签证信息服务](https://www.ustraveldocs.com/cn)

一段带 `行内代码` 和 *强调* 的文字，以及 <b>原样的尖括号</b> & 符号。
"""


def _text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    text = "".join(page.extract_text() for page in reader.pages)
    # 有的字体（CFF 轮廓的）pypdf 取出来每个字前面带一个空字节，和排版无关，去掉再比；
    # 零宽空格是 pdf.py 为了中文断行加的
    return re.sub(r"[\x00\u200b\s]", "", text)


def test_chinese_tables_and_lists_are_in_the_pdf():
    data = markdown_to_pdf(REPORT, title="材料预检报告")
    assert data.startswith(b"%PDF-")
    text = _text(data)
    for expected in (
        "停留天数和出行日期不一致",  # 标题
        "行程单写22天",  # 嵌套列表
        "第二步重开",  # 有序列表
        "建议类型",  # 表头
        "有美签拒签史LINXIAOWEN",  # 表格单元格
        "仅供参考",  # 引用
        "行内代码",
        "原样的尖括号",  # 文字里的尖括号不能把内容吃掉
    ):
        assert expected in text, expected
    assert PdfReader(io.BytesIO(data)).metadata.title == "材料预检报告"


def test_long_report_spans_pages():
    rows = "\n".join(
        f"| 第 {i} 项：出行日期在邀请函、行程单、派遣函之间不一致，需要逐份核对 | 高 | "
        f"向公司和邀请方核实实际行程后重新出具，不要只为了对齐而改日期 |"
        for i in range(60)
    )
    head = "## 问题一览\n\n| 问题 | 等级 | 建议 |\n|---|---|---|\n"
    markdown = head + rows + "\n\n" + "长段落。" * 800
    data = markdown_to_pdf(markdown, title="长报告")
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) > 1
    assert "第59项" in _text(data)


def test_empty_markdown_still_gives_a_pdf():
    assert markdown_to_pdf("", title="空").startswith(b"%PDF-")


def test_missing_font_gives_a_clear_error(monkeypatch):
    monkeypatch.setenv("PDF_FONT_PATH", "/不存在/的字体.ttf")
    monkeypatch.setattr(pdf_module, "_FONT_CANDIDATES", [])
    with pytest.raises(RuntimeError, match="PDF_FONT_PATH"):
        markdown_to_pdf("# 标题", title="x")
