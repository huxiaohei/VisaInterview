"""生成两套假个案的材料文件。内容全部编造，人名、公司、证件号、电话、地址都不是真的。

生成好的文件已经提交在 case-a-complete/ 和 case-b-problems/ 里，平时不需要重新跑。
要改材料内容时改这个脚本，然后在仓库根目录运行（用到 macOS 自带的中文字体）：

    cd backend && uv run --with pillow python ../evals/fixtures/generate.py

第二套（case-b-problems）里故意埋的问题见同目录的 README.md，改了这里要同步改那边。
"""

from pathlib import Path

from docx import Document
from docx.shared import Pt
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).parent
_SUP = "/System/Library/Fonts/Supplemental/"
SONG = (_SUP + "Songti.ttc", 6)
SONG_BOLD = (_SUP + "Songti.ttc", 1)
HEI = ("/System/Library/Fonts/STHeiti Medium.ttc", 1)
MONO = ("/System/Library/Fonts/Menlo.ttc", 0)
TIMES = (_SUP + "Times New Roman.ttf", 0)
TIMES_BOLD = (_SUP + "Times New Roman Bold.ttf", 0)
SCRIPT = (_SUP + "SnellRoundhand.ttc", 1)

INK = (25, 25, 30)
GREY = (110, 110, 115)
RED = (200, 30, 30)

COMPANY = "深圳星屿互动科技有限公司"
COMPANY_EN = "Shenzhen Xingyu Interactive Technology Co., Ltd."
COMPANY_ADDR = "深圳市南山区科苑南路 1088 号星屿大厦 12 层"
COMPANY_TEL = "0755-5550-0118"
HR_NAME = "周立群"
INVITER = "Northgate Interactive Inc."
INVITER_ADDR = "2150 Harbor Bay Parkway, Suite 300, San Mateo, CA 94404, USA"
INVITER_CONTACT = "Daniel Whitmore, VP of Partnerships, +1 (650) 555-0142, d.whitmore@northgate.example"
EVENT = "Pacific Game Developers Summit 2027"
EVENT_VENUE = "Bayfront Convention Center, San Francisco, CA"


def font(spec, size):
    return ImageFont.truetype(spec[0], size, index=spec[1])


def wrap(draw, text, fnt, width):
    """按宽度折行。英文按词，中文按字。"""
    lines = []
    for para in text.split("\n"):
        tokens, line = [], ""
        word = ""
        for ch in para:
            if ch.isascii() and not ch.isspace():
                word += ch
            else:
                if word:
                    tokens.append(word)
                    word = ""
                tokens.append(ch)
        if word:
            tokens.append(word)
        for tok in tokens:
            if draw.textlength(line + tok, font=fnt) <= width:
                line += tok
            else:
                lines.append(line.rstrip())
                line = tok.lstrip()
        lines.append(line)
    return lines


class Page:
    """一页 A4（150 dpi）。从上往下排。"""

    W, H, M = 1240, 1754, 130

    def __init__(self):
        self.img = Image.new("RGB", (self.W, self.H), (255, 255, 255))
        self.d = ImageDraw.Draw(self.img)
        self.y = 120

    def text(self, s, spec=SONG, size=28, align="left", color=INK, gap=14, indent=0):
        fnt = font(spec, size)
        for line in wrap(self.d, s, fnt, self.W - 2 * self.M - indent):
            w = self.d.textlength(line, font=fnt)
            x = {
                "left": self.M + indent,
                "center": (self.W - w) / 2,
                "right": self.W - self.M - w,
            }[align]
            self.d.text((x, self.y), line, font=fnt, fill=color)
            self.y += int(size * 1.55)
        self.y += gap
        return self

    def space(self, h):
        self.y += h
        return self

    def rule(self):
        self.d.line([(self.M, self.y), (self.W - self.M, self.y)], fill=GREY, width=2)
        self.y += 24
        return self

    def table(self, rows, spec=SONG, size=24, col=320):
        fnt = font(spec, size)
        x0, x1 = self.M, self.W - self.M
        for row in rows:
            cells = [wrap(self.d, c, fnt, (col if i == 0 else x1 - x0 - col) - 24)
                     for i, c in enumerate(row)]  # fmt: skip
            h = max(len(c) for c in cells) * int(size * 1.5) + 20
            self.d.rectangle([x0, self.y, x1, self.y + h], outline=GREY, width=1)
            self.d.line([(x0 + col, self.y), (x0 + col, self.y + h)], fill=GREY, width=1)
            for i, lines in enumerate(cells):
                for j, line in enumerate(lines):
                    self.d.text(
                        (x0 + (col if i else 0) + 12, self.y + 10 + j * int(size * 1.5)),
                        line, font=fnt, fill=INK,
                    )  # fmt: skip
            self.y += h
        self.y += 24
        return self

    def stamp(self, name, cx=None, cy=None):
        """红色圆章。"""
        cx = cx or self.W - self.M - 400
        cy = cy or self.y - 110
        layer = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        r = 140
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=RED + (210,), width=6)
        d.regular_polygon((cx, cy - 8, 30), 5, fill=RED + (210,))
        fnt = font(HEI, 19)
        w = d.textlength(name, font=fnt)
        d.text((cx - w / 2, cy - 84), name, font=fnt, fill=RED + (220,))
        fnt2 = font(HEI, 22)
        w = d.textlength("人力资源部", font=fnt2)
        d.text((cx - w / 2, cy + 54), "人力资源部", font=fnt2, fill=RED + (220,))
        self.img = Image.alpha_composite(self.img.convert("RGBA"), layer).convert("RGB")
        self.d = ImageDraw.Draw(self.img)
        return self

    def signature(self, name, x=None, spec=SCRIPT, size=52):
        x = x or self.M
        self.d.text((x, self.y), name, font=font(spec, size), fill=(20, 30, 110))
        self.y += int(size * 1.4)
        return self

    def footer_note(self):
        fnt = font(SONG, 18)
        s = "虚构材料 · 仅供系统测试 · FICTIONAL SAMPLE FOR TESTING"
        w = self.d.textlength(s, font=fnt)
        self.d.text(((self.W - w) / 2, self.H - 70), s, font=fnt, fill=(170, 170, 170))
        return self


def save_pdf(pages, path):
    imgs = [p.footer_note().img for p in pages]
    imgs[0].save(path, "PDF", resolution=150, save_all=True, append_images=imgs[1:])


def silhouette(d, box, shade=(150, 155, 165)):
    """示意用的人形剪影，不是任何真人的照片。"""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    cx = x0 + w / 2
    d.ellipse([cx - w * 0.2, y0 + h * 0.16, cx + w * 0.2, y0 + h * 0.58], fill=shade)
    d.pieslice([x0 + w * 0.08, y0 + h * 0.62, x1 - w * 0.08, y1 + h * 0.5], 180, 360, fill=shade)


def passport(p, path):
    img = Image.new("RGB", (1250, 880), (232, 238, 244))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1250, 96], fill=(120, 30, 40))
    d.text((40, 16), "中华人民共和国", font=font(HEI, 34), fill="white")
    d.text((40, 58), "PEOPLE'S REPUBLIC OF CHINA", font=font(TIMES_BOLD, 24), fill="white")
    d.text((1010, 16), "护照", font=font(HEI, 34), fill="white")
    d.text((1010, 58), "PASSPORT", font=font(TIMES_BOLD, 24), fill="white")
    d.rectangle([50, 150, 350, 540], fill=(250, 250, 250), outline=GREY)
    silhouette(d, (50, 150, 350, 540))

    def item(x, y, label, value, vfont=HEI, vsize=30):
        d.text((x, y), label, font=font(SONG, 19), fill=GREY)
        d.text((x, y + 26), value, font=font(vfont, vsize), fill=INK)

    item(400, 130, "类型 / Type", "P")
    item(600, 130, "国家码 / Country Code", "CHN")
    item(900, 130, "护照号 / Passport No.", p["passport_no"], MONO, 34)
    item(400, 215, "姓名 / Name", f"{p['name_zh']}  {p['surname']}, {p['given']}")
    item(400, 300, "性别 / Sex", p["sex"])
    item(600, 300, "国籍 / Nationality", "中国 / CHINESE")
    item(900, 300, "出生日期 / Date of birth", p["birth"])
    item(400, 385, "出生地点 / Place of birth", p["birth_place"])
    item(900, 385, "签发日期 / Date of issue", p["issue"])
    item(400, 470, "签发地点 / Place of issue", p["issue_place"])
    item(900, 470, "有效期至 / Date of expiry", p["expiry"])
    item(400, 555, "签发机关 / Authority", "中华人民共和国国家移民管理局", HEI, 26)
    d.text((60, 560), "持照人签名 / Bearer's signature", font=font(SONG, 17), fill=GREY)
    d.text((70, 590), p["name_zh"], font=font(SONG_BOLD, 40), fill=(30, 30, 90))

    d.rectangle([0, 700, 1250, 880], fill=(245, 247, 250))
    surname, given = p["surname"], p["given"]
    line1 = f"POCHN{surname}<<{given}".ljust(44, "<")
    b = p["mrz_birth"], p["mrz_expiry"], p["mrz_sex"]
    line2 = f"{p['passport_no']}7CHN{b[0]}3{b[2]}{b[1]}4".ljust(42, "<") + "08"
    d.text((40, 735), line1, font=font(MONO, 40), fill=INK)
    d.text((40, 795), line2, font=font(MONO, 40), fill=INK)

    mark = Image.new("RGBA", img.size, (0, 0, 0, 0))
    md = ImageDraw.Draw(mark)
    md.text((330, 640), "样本 SPECIMEN · 虚构材料 仅供测试", font=font(HEI, 30),
            fill=(150, 40, 40, 110))  # fmt: skip
    img = Image.alpha_composite(img.convert("RGBA"), mark).convert("RGB")
    img.save(path, quality=92)


def business_card(c, path, blurry=False):
    img = Image.new("RGB", (1050, 600), (252, 252, 250))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1050, 14], fill=(30, 90, 160))
    d.text((60, 60), COMPANY, font=font(HEI, 30), fill=(30, 90, 160))
    d.text((60, 104), COMPANY_EN, font=font(TIMES, 22), fill=GREY)
    d.text((60, 210), c["name_zh"], font=font(HEI, 54), fill=INK)
    d.text((60 + 54 * len(c["name_zh"]) + 30, 232), c["name_en"], font=font(TIMES_BOLD, 30),
           fill=INK)  # fmt: skip
    d.text((60, 300), f"{c['department']}  {c['position']}", font=font(SONG, 28), fill=INK)
    d.text((60, 342), c["position_en"], font=font(TIMES, 24), fill=GREY)
    d.line([(60, 400), (990, 400)], fill=(200, 200, 200), width=2)
    d.text((60, 425), f"手机 Mobile：{c['phone']}", font=font(SONG, 24), fill=INK)
    d.text((60, 465), f"邮箱 Email：{c['email']}", font=font(SONG, 24), fill=INK)
    d.text((60, 505), f"地址：{COMPANY_ADDR}", font=font(SONG, 24), fill=INK)
    if blurry:  # 手机随手拍的效果：略歪、略糊
        img = img.rotate(2.5, expand=True, fillcolor=(90, 80, 70), resample=Image.BICUBIC)
        img = img.filter(ImageFilter.GaussianBlur(1.1))
    img.save(path, quality=80)


def visa_photo(path):
    img = Image.new("RGB", (600, 600), (255, 255, 255))
    silhouette(ImageDraw.Draw(img), (90, 40, 510, 600), shade=(120, 125, 135))
    img.save(path, quality=90)


def employment_cert(c, path):
    p = Page()
    p.text(COMPANY, HEI, 34, "center", gap=4)
    p.text(COMPANY_EN, TIMES, 22, "center", GREY).rule()
    p.space(30).text("在 职 证 明", SONG_BOLD, 44, "center", gap=50)
    p.text("致：美国驻华使领馆签证处", size=28, gap=24)
    for para in c["cert_paragraphs"]:
        p.text("　　" + para, size=28, gap=22)
    p.text("　　特此证明。", size=28, gap=70)
    if c["cert_contact"]:
        p.text(f"联系人：{HR_NAME}（人力资源部经理）　联系电话：{COMPANY_TEL}", size=24)
        p.text(f"公司地址：{COMPANY_ADDR}", size=24, gap=50)
    else:
        p.space(60)
    p.text(COMPANY, size=28, align="right", gap=6)
    if c["cert_signed"]:
        p.text("人力资源部经理（签字）：", size=26, align="right", gap=0, indent=0)
        p.signature(HR_NAME, x=820, spec=SONG_BOLD, size=40)
    if c["cert_date"]:
        p.text(c["cert_date"], size=28, align="right")
    if c["cert_stamped"]:
        p.stamp(COMPANY)
    save_pdf([p], path)


def invitation(c, path):
    p = Page()
    p.text(INVITER, TIMES_BOLD, 40, gap=2)
    p.text(INVITER_ADDR, TIMES, 22, color=GREY).rule()
    p.text(c["inv_date"], TIMES, 26, gap=30)
    p.text("U.S. Consulate General\nNonimmigrant Visa Section", TIMES, 26, gap=30)
    p.text(f"RE: Invitation Letter for {c['inv_name']} (Passport No. {c['passport_no']})",
           TIMES_BOLD, 27, gap=30)  # fmt: skip
    p.text("Dear Consular Officer,", TIMES, 27, gap=22)
    for para in c["inv_paragraphs"]:
        p.text(para, TIMES, 27, gap=22)
    p.text("Sincerely,", TIMES, 27, gap=10)
    p.signature("Daniel Whitmore")
    p.text("Daniel Whitmore\nVice President of Partnerships\n" + INVITER, TIMES, 26, gap=6)
    p.text("Tel: +1 (650) 555-0142   Email: d.whitmore@northgate.example", TIMES, 24)
    save_pdf([p], path)


def itinerary(c, path):
    p = Page()
    p.text("赴美行程安排", SONG_BOLD, 42, "center", gap=8)
    p.text("Travel Itinerary", TIMES, 26, "center", GREY, gap=30)
    p.table(c["itin_head"], size=24, col=260)
    p.text("每日安排", SONG_BOLD, 28)
    p.table(c["itin_days"], size=22, col=300)
    if c.get("itin_note"):
        p.text(c["itin_note"], size=22, color=GREY)
    save_pdf([p], path)


def event_registration(c, path):
    p = Page()
    p.H = 1100
    p.img = p.img.crop((0, 0, p.W, 1100))
    p.d = ImageDraw.Draw(p.img)
    p.d.rectangle([0, 0, p.W, 90], fill=(20, 60, 120))
    p.d.text((p.M, 26), EVENT, font=font(TIMES_BOLD, 36), fill="white")
    p.y = 140
    p.text("Registration Confirmation", TIMES_BOLD, 38, gap=24)
    p.text(f"Dear {c['name_en_title']},", TIMES, 27, gap=16)
    p.text(
        "Thank you for registering. Your registration is confirmed. Please bring this "
        "confirmation and a government-issued photo ID to pick up your badge.",
        TIMES, 26, gap=24,
    )  # fmt: skip
    p.table(
        [
            ["Attendee", c["name_en_title"]],
            ["Company", COMPANY_EN],
            ["Job Title", c["position_en"]],
            ["Pass Type", "Summit Pass (All Access)"],
            ["Event Dates", "March 15 - 19, 2027"],
            ["Venue", EVENT_VENUE],
            ["Confirmation No.", "PGDS27-0048213"],
            ["Amount Paid", "USD 1,499.00 (paid by company card)"],
        ],
        TIMES, 25, col=300,
    )  # fmt: skip
    p.footer_note().img.save(path)


def dispatch_letter(c, path):
    doc = Document()
    style = doc.styles["Normal"]
    style.font.size = Pt(12)
    h = doc.add_paragraph()
    run = h.add_run("派 遣 函")
    run.bold = True
    run.font.size = Pt(20)
    h.alignment = 1
    doc.add_paragraph("致：美国驻华使领馆签证处")
    for para in c["dispatch_paragraphs"]:
        doc.add_paragraph("　　" + para)
    t = doc.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    for k, v in c["dispatch_table"]:
        cells = t.add_row().cells
        cells[0].text, cells[1].text = k, v
    doc.add_paragraph("")
    for line in c["dispatch_closing"]:
        doc.add_paragraph(line).alignment = 2
    doc.add_paragraph("（虚构材料，仅供系统测试）")
    doc.save(path)


def info_form(c, path):
    wb = Workbook()
    ws = wb.active
    ws.title = "信息采集表"
    ws.append(["美国签证申请信息采集表（旅行社用）"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append(["说明：请如实、完整填写。（虚构材料，仅供系统测试）"])
    for section, rows in c["form"]:
        ws.append([])
        ws.append([section])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
        for k, v in rows:
            ws.append([k, v])
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 70
    for row in ws.iter_rows(min_col=2, max_col=2):
        row[0].alignment = Alignment(wrap_text=True, vertical="top")
    wb.save(path)


# ---------------------------------------------------------------- 个案 A：齐全且一致

A = {
    "name_zh": "陈明远", "surname": "CHEN", "given": "MINGYUAN", "name_en": "Chen Mingyuan",
    "name_en_title": "Mr. Chen Mingyuan", "inv_name": "Mr. CHEN MINGYUAN",
    "sex": "男 / M", "mrz_sex": "M", "birth": "1988.06.15", "mrz_birth": "880615",
    "birth_place": "广东 / GUANGDONG", "passport_no": "EK7203561",
    "issue": "2022.04.12", "expiry": "2032.04.11", "mrz_expiry": "320411",
    "issue_place": "广东 / GUANGDONG",
    "department": "海外市场部", "position": "海外市场经理",
    "position_en": "Overseas Marketing Manager",
    "phone": "138-5550-0137", "email": "chen.mingyuan@xingyu-interactive.example",
}  # fmt: skip
A["cert_paragraphs"] = [
    f"兹证明陈明远（CHEN MINGYUAN），男，1988 年 6 月 15 日出生，护照号码 EK7203561，自 2019 年 7 月 1 日起"
    f"在我公司任职，现任海外市场部海外市场经理（Overseas Marketing Manager），月收入为人民币 32,000 元（税前）。",
    f"因业务需要，我公司安排陈明远于 2027 年 3 月 14 日至 2027 年 3 月 21 日前往美国旧金山，参加 {EVENT}"
    f"（太平洋游戏开发者峰会），并拜访合作方 {INVITER} 商谈海外发行合作事宜。",
    "此次出行的往返机票、住宿、会议注册费及保险等全部费用由我公司承担。我公司保证其在美期间遵守当地法律，"
    "并在行程结束后按期回国，继续在我公司担任原职务。",
]
A.update(cert_contact=True, cert_signed=True, cert_stamped=True, cert_date="2026 年 11 月 26 日")
A["inv_date"] = "November 20, 2026"
A["inv_paragraphs"] = [
    f"On behalf of {INVITER}, I am pleased to invite Mr. CHEN MINGYUAN, Overseas Marketing "
    f"Manager of {COMPANY_EN}, to visit our office in San Mateo, California and to attend "
    f"the {EVENT} in San Francisco.",
    "Mr. Chen will stay in the United States from March 14, 2027 to March 21, 2027, for a "
    "period of 8 days. During the visit he will attend the summit (March 15 - 19, 2027) and "
    "hold business meetings with our partnerships team on March 20, 2027 to discuss the "
    "overseas publishing cooperation between our two companies.",
    f"Mr. Chen will remain an employee of {COMPANY_EN} throughout the visit and will not "
    "receive any salary or remuneration from our company. All expenses of the trip, including "
    "international airfare, accommodation and meals, will be borne by his employer, "
    f"{COMPANY_EN}.",
    "Should you need any further information, please do not hesitate to contact me.",
]
A["itin_head"] = [
    ["出行人", "陈明远（CHEN MINGYUAN）"],
    ["出行日期", "2027 年 3 月 14 日 至 2027 年 3 月 21 日，共 8 天"],
    ["目的地", "美国加利福尼亚州 旧金山、圣马特奥"],
    ["去程航班", "3 月 14 日 XY801 深圳（SZX）—旧金山（SFO）"],
    ["回程航班", "3 月 21 日 XY802 旧金山（SFO）—深圳（SZX）"],
    ["住宿", "Harborview Business Hotel, 480 Embarcadero St, San Francisco（3 月 14 日至 21 日，7 晚）"],
    ["邀请方", INVITER],
]  # fmt: skip
A["itin_days"] = [
    ["3 月 14 日（周日）", "深圳出发，抵达旧金山，入住酒店"],
    ["3 月 15 日至 19 日", f"参加 {EVENT}（{EVENT_VENUE}）"],
    ["3 月 20 日（周六）", f"拜访 {INVITER} 圣马特奥办公室，商谈海外发行合作"],
    ["3 月 21 日（周日）", "退房，乘机返回深圳"],
]
A["dispatch_paragraphs"] = [
    f"兹派遣我公司员工陈明远（CHEN MINGYUAN，护照号码 EK7203561，职务：海外市场经理）于 2027 年 3 月 14 日"
    f"至 2027 年 3 月 21 日赴美国旧金山进行短期商务访问，停留 8 天。",
    f"此行目的：参加 {EVENT}（2027 年 3 月 15 日至 19 日），并应 {INVITER} 邀请，于 3 月 20 日"
    f"到该公司圣马特奥办公室商谈海外发行合作事宜。",
    "陈明远在美期间不在美国境内受雇，不从美国境内任何单位领取报酬，其工资仍由我公司在中国境内发放。"
    "此行的全部费用由我公司承担。访问结束后其将按期回国继续履行原岗位职责。",
]
A["dispatch_table"] = [
    ["被派遣人", "陈明远（CHEN MINGYUAN）"],
    ["所在部门及职务", "海外市场部 海外市场经理"],
    ["出行日期", "2027 年 3 月 14 日 至 2027 年 3 月 21 日（8 天）"],
    ["目的地", "美国加利福尼亚州旧金山"],
    ["邀请方", INVITER],
    ["费用承担", f"{COMPANY}承担全部费用"],
]
A["dispatch_closing"] = [
    COMPANY + "（盖章）",
    f"负责人：{HR_NAME}（人力资源部经理）",
    f"联系电话：{COMPANY_TEL}",
    "2026 年 11 月 26 日",
]
A["form"] = [
    ("一、个人信息", [
        ["中文姓名", "陈明远"], ["姓名拼音", "CHEN MINGYUAN"], ["性别", "男"],
        ["出生日期", "1988-06-15"], ["出生地", "广东省韶关市"],
        ["护照号码", "EK7203561"], ["身份证号码", "440203198806150019"],
        ["婚姻状况", "已婚"], ["配偶姓名", "许静怡"],
        ["家庭住址", "深圳市南山区蛇口望海路 66 号海悦花园 3 栋 1502"],
        ["手机", "138-5550-0137"], ["邮箱", "chen.mingyuan@xingyu-interactive.example"],
        ["最高学历", "本科，华南理工大学，市场营销专业，2010 年毕业"],
    ]),
    ("二、工作信息", [
        ["工作单位", COMPANY], ["单位地址", COMPANY_ADDR],
        ["部门", "海外市场部"], ["职位", "海外市场经理"], ["入职日期", "2019-07-01"],
        ["月收入（税前，人民币）", "32000"],
        ["工作职责", "负责公司游戏产品在北美和东南亚市场的推广、渠道合作与发行商对接"],
    ]),
    ("三、本次出行", [
        ["出行目的", f"参加 {EVENT}，并拜访合作方 {INVITER} 商谈海外发行合作"],
        ["计划出发日期", "2027-03-14"], ["计划返回日期", "2027-03-21"], ["停留天数", "8"],
        ["目的地", "美国加利福尼亚州旧金山"], ["邀请方", INVITER],
        ["费用承担方", f"所在公司（{COMPANY}）"],
    ]),
    ("四、出行和签证记录", [
        ["过往出境记录", "2023 年 5 月 日本（旅游，6 天）；2024 年 9 月 新加坡（参展，5 天）；"
                   "2025 年 8 月 德国（参加科隆游戏展，7 天）"],
        ["是否办过美国签证", "否，本次为首次申请"],
        ["是否有任何国家的拒签记录", "无"],
        ["是否有直系亲属在美国", "无"],
    ]),
]  # fmt: skip

# ---------------------------------------------------------------- 个案 B：故意埋了问题
# 埋了什么见 README.md。下面用【埋点】标出。

B = {
    "name_zh": "林晓雯", "surname": "LIN", "given": "XIAOWEN", "name_en": "Lin Xiaowen",
    "inv_name": "Ms. LIN XIAOWAN",  # 【埋点】邀请函把姓名拼错：XIAOWAN
    "sex": "女 / F", "mrz_sex": "F", "birth": "1996.11.02", "mrz_birth": "961102",
    "birth_place": "湖南 / HUNAN", "passport_no": "EJ5518347",
    "issue": "2017.08.21", "expiry": "2027.08.20",  # 【埋点】回国后有效期不足 6 个月
    "mrz_expiry": "270820", "issue_place": "湖南 / HUNAN",
    "department": "商务拓展部",
    "position": "商务拓展经理",  # 【埋点】名片写"经理"，在职证明写"专员"
    "position_en": "Business Development Manager",
    "phone": "139-5550-0164", "email": "lin.xiaowen@xingyu-interactive.example",
}  # fmt: skip
B["cert_paragraphs"] = [
    # 【埋点】入职 2026-08-17，不满半年；职位"商务拓展专员"与名片不同
    "兹证明林晓雯（LIN XIAOWEN），女，1996 年 11 月 2 日出生，护照号码 EJ5518347，自 2026 年 8 月 17 日起"
    "在我公司任职，现任商务拓展部商务拓展专员，月收入为人民币 15,000 元（税前）。",
    # 【埋点】出行目的笼统："商务考察"
    "因业务需要，我公司安排林晓雯于 2027 年 3 月赴美国进行商务考察。此次出行的费用由我公司承担。",
]
# 【埋点】在职证明没有盖章、没有签字、没有联系方式
B.update(cert_contact=False, cert_signed=False, cert_stamped=False, cert_date="2026 年 11 月 30 日")
B["inv_date"] = "November 18, 2026"
B["inv_paragraphs"] = [
    f"On behalf of {INVITER}, I am pleased to invite Ms. LIN XIAOWAN, Business Development "
    f"Manager of {COMPANY_EN}, to visit our office in San Mateo, California.",
    # 【埋点】邀请函：3 月 15 日至 21 日，7 天
    "Ms. Lin will stay in the United States from March 15, 2027 to March 21, 2027, for a "
    "period of 7 days. During the visit she will hold business meetings with our partnerships "
    "team to discuss a co-publishing agreement between our two companies.",
    # 【埋点】邀请函说住宿和当地费用由邀请方承担，与在职证明、派遣函"公司承担"不同
    f"{INVITER} will cover Ms. Lin's hotel accommodation and local transportation during "
    "her stay. International airfare will be paid by her employer.",
    "Should you need any further information, please do not hesitate to contact me.",
]
B["itin_head"] = [
    ["出行人", "林晓雯（LIN XIAOWEN）"],
    # 【埋点】行程单：3 月 14 日至 4 月 4 日，22 天，远长于邀请函的 7 天
    ["出行日期", "2027 年 3 月 14 日 至 2027 年 4 月 4 日，共 22 天"],
    ["目的地", "美国加利福尼亚州 圣马特奥、洛杉矶"],
    ["去程航班", "3 月 14 日 XY801 深圳（SZX）—旧金山（SFO）"],
    ["回程航班", "4 月 4 日 XY836 洛杉矶（LAX）—深圳（SZX）"],
    ["住宿", "3 月 14 日至 21 日 Harborview Business Hotel（圣马特奥）；3 月 21 日至 4 月 4 日 住亲属家（洛杉矶）"],
    ["邀请方", INVITER],
]  # fmt: skip
B["itin_days"] = [
    ["3 月 14 日（周日）", "深圳出发，抵达旧金山"],
    ["3 月 15 日至 19 日", f"在 {INVITER} 办公室开会"],
    ["3 月 20 日至 21 日", "休息，前往洛杉矶"],
    # 【埋点】两周无商务安排
    ["3 月 22 日至 4 月 3 日", "洛杉矶，探望姐姐，自由活动"],
    ["4 月 4 日（周日）", "乘机返回深圳"],
]
B["dispatch_paragraphs"] = [
    # 【埋点】表述风险："赴美工作""任职""参与项目开发"；停留"约三周"与邀请函 7 天不同
    "兹派遣我公司员工林晓雯（LIN XIAOWEN，护照号码 EJ5518347，职务：商务拓展专员）于 2027 年 3 月 14 日起"
    f"赴美工作，在 {INVITER} 圣马特奥办公室任职，参与联合发行项目的开发与运营支持，为期约三周。",
    "林晓雯在美期间的工作由对方公司安排，此行的全部费用由我公司承担。",
]
B["dispatch_table"] = [
    ["被派遣人", "林晓雯（LIN XIAOWEN）"],
    ["所在部门及职务", "商务拓展部 商务拓展专员"],
    ["出行日期", "2027 年 3 月 14 日起，约三周"],
    ["目的地", "美国加利福尼亚州圣马特奥"],
    ["接收单位", INVITER],
    ["费用承担", f"{COMPANY}承担全部费用"],
]
B["dispatch_closing"] = [COMPANY, "2026 年 11 月 30 日"]
B["form"] = [
    ("一、个人信息", [
        ["中文姓名", "林晓雯"], ["姓名拼音", "LIN XIAOWEN"], ["性别", "女"],
        ["出生日期", "1996-11-02"], ["出生地", "湖南省长沙市"],
        ["护照号码", "EJ5518347"], ["身份证号码", "430102199611020026"],
        ["婚姻状况", ""],  # 【埋点】必填项为空
        ["配偶姓名", ""],
        ["家庭住址", "深圳市宝安区新安街道创业二路 19 号青年公寓 B 座 807"],
        ["手机", "139-5550-0164"], ["邮箱", "lin.xiaowen@xingyu-interactive.example"],
        ["最高学历", "本科，湖南师范大学，英语专业，2018 年毕业"],
    ]),
    ("二、工作信息", [
        ["工作单位", COMPANY],
        ["单位地址", ""],  # 【埋点】必填项为空
        ["部门", "商务拓展部"], ["职位", "商务拓展专员"], ["入职日期", "2026-08-17"],
        ["月收入（税前，人民币）", "15000"],
        ["工作职责", "协助对接海外发行商，整理合作资料"],
    ]),
    ("三、本次出行", [
        ["出行目的", "商务考察"],  # 【埋点】笼统
        ["计划出发日期", "2027-03-14"], ["计划返回日期", "2027-04-04"], ["停留天数", "22"],
        ["目的地", "美国加利福尼亚州"], ["邀请方", INVITER],
        ["费用承担方", "所在公司"],
    ]),
    ("四、出行和签证记录", [
        ["过往出境记录", "无"],  # 【埋点】无出境记录
        # 【埋点】拒签史
        ["是否办过美国签证", "2024 年 6 月申请过 B1/B2 签证，被拒签"],
        ["是否有任何国家的拒签记录", "有。2024 年 6 月在广州申请美国 B1/B2 签证被拒（214(b)），当时在读研备考期间、无工作"],
        # 【埋点】直系亲属在美
        ["是否有直系亲属在美国", "有。姐姐林晓岚，在洛杉矶工作（H-1B）"],
    ]),
]  # fmt: skip


def main():
    a = HERE / "case-a-complete"
    b = HERE / "case-b-problems"
    a.mkdir(exist_ok=True)
    b.mkdir(exist_ok=True)

    passport(A, a / "01-护照信息页.png")
    info_form(A, a / "02-信息采集表.xlsx")
    employment_cert(A, a / "03-在职证明.pdf")
    dispatch_letter(A, a / "04-派遣函.docx")
    business_card({**A, "name_en": "Chen Mingyuan"}, a / "05-名片.jpg")
    invitation(A, a / "06-邀请函.pdf")
    itinerary(A, a / "07-行程安排.pdf")
    event_registration(A, a / "08-会议注册确认.png")
    visa_photo(a / "09-签证照片.jpg")

    passport(B, b / "01-护照信息页.jpg")
    info_form(B, b / "02-信息采集表.xlsx")
    employment_cert(B, b / "03-在职证明.pdf")
    dispatch_letter(B, b / "04-派遣函.docx")
    business_card(B, b / "05-名片.jpg", blurry=True)
    invitation(B, b / "06-邀请函.pdf")
    itinerary(B, b / "07-行程安排.pdf")
    # 【埋点】没有签证照片


if __name__ == "__main__":
    main()
