"""生成两套假个案的 DS-160 假样本，给"DS-160 核对"的开发和验收用。

内容全部编造，和 generate.py 里两个假个案的人物、公司一致。栏目名称和分节参照 DS-160 申请表打印页
和确认页，但这是测试样本：每页顶部有红色的 "SAMPLE / 测试样本" 标注和斜向水印，没有官方徽标、
没有条形码，确认号是 "AA00SAMPLE…"，不能当作真实文件使用。页面是整页图片（没有文字层），
和扫描件、截图一样要靠模型看图识别。

生成好的文件已经提交在 ds160/ 里，平时不需要重新跑。要改内容时改这个脚本，然后运行
（用到 macOS 自带的字体）：

    cd backend && uv run --with pillow python ../evals/fixtures/generate_ds160.py

个案 B 里故意埋的差异见同目录的 README-ds160.md，改了这里要同步改那边。
"""

import copy
from pathlib import Path

from generate import GREY, HEI, INK, RED, SONG, SONG_BOLD, TIMES_BOLD, Page, font, silhouette
from PIL import Image, ImageDraw

HERE = Path(__file__).parent
OUT = HERE / "ds160"

EMPLOYER = "SHENZHEN XINGYU INTERACTIVE TECHNOLOGY CO., LTD."
EMPLOYER_ADDR = (
    "12F XINGYU BUILDING, NO. 1088 KEYUAN SOUTH ROAD, NANSHAN DISTRICT, SHENZHEN, GUANGDONG, CHINA"
)
CONTACT = [
    ["Contact Person - Surnames / Given Names", "WHITMORE, DANIEL"],
    ["Organization Name", "NORTHGATE INTERACTIVE INC."],
    ["Relationship to You", "BUSINESS ASSOCIATE"],
    ["U.S. Contact Address", "2150 HARBOR BAY PARKWAY, SUITE 300, SAN MATEO, CALIFORNIA 94404"],
    ["Phone Number", "6505550142"],
    ["Email Address", "d.whitmore@northgate.example"],
]
SECURITY = [
    ["Do you have a communicable disease of public health significance?", "NO"],
    ["Have you ever been arrested or convicted for any offense or crime?", "NO"],
    ["Have you ever violated, or engaged in a conspiracy to violate, any law relating to "
     "controlled substances?", "NO"],
    ["Have you ever been unlawfully present, overstayed the amount of time granted by an "
     "immigration official or otherwise violated the terms of a U.S. visa?", "NO"],
    ["Have you ever sought to obtain a visa or other U.S. immigration benefit by fraud or "
     "willful misrepresentation?", "NO"],
    ["All other questions in Security and Background Parts 1 - 5", "NO"],
]  # fmt: skip

# ---------------------------------------------------------------- 个案 A：与材料一致

A = {
    "photo_shade": (150, 155, 165),
    "confirmation": [
        ["Name Provided", "CHEN, MINGYUAN"],
        ["Date Of Birth", "15 JUN 1988"],
        ["Place of Birth", "SHAOGUAN, GUANGDONG, CHINA"],
        ["Gender", "MALE"],
        ["Country/Region of Origin (Nationality)", "CHINA"],
        ["Passport Number", "EK7203561"],
        ["Purpose of Travel", "BUSINESS/CONFERENCE (B1)"],
        ["Location Selected", "GUANGZHOU, CHINA"],
        ["Completed On", "03 DEC 2026"],
        ["Confirmation No", "AA00SAMPLE1A"],
    ],
    "sections": [
        ("Personal Information 1", [
            ["Surnames", "CHEN"],
            ["Given Names", "MINGYUAN"],
            ["Full Name in Native Alphabet", "陈明远"],
            ["Have you ever used other names (i.e., maiden, religious, professional, alias, etc.)?", "NO"],
            ["Sex", "MALE"],
            ["Marital Status", "MARRIED"],
            ["Date of Birth", "15 JUNE 1988"],
            ["City of Birth", "SHAOGUAN"],
            ["State/Province of Birth", "GUANGDONG"],
            ["Country/Region of Birth", "CHINA"],
        ]),
        ("Personal Information 2", [
            ["Country/Region of Origin (Nationality)", "CHINA"],
            ["Do you hold or have you held any nationality other than the one indicated above?", "NO"],
            ["National Identification Number", "440203198806150019"],
            ["U.S. Social Security Number", "DOES NOT APPLY"],
        ]),
        ("Travel Information", [
            ["Purpose of Trip to the U.S.", "TEMP. BUSINESS VISITOR (B)"],
            ["Specify", "BUSINESS/CONFERENCE (B1)"],
            ["Intended Date of Arrival", "14 MARCH 2027"],
            ["Intended Length of Stay in U.S.", "8 DAYS"],
            ["Address Where You Will Stay in the U.S.",
             "HARBORVIEW BUSINESS HOTEL, 480 EMBARCADERO ST, SAN FRANCISCO, CALIFORNIA"],
            ["Person/Entity Paying for Your Trip", "PRESENT EMPLOYER"],
        ]),
        ("Travel Companions Information", [
            ["Are there other persons traveling with you?", "NO"],
        ]),
        ("Previous U.S. Travel Information", [
            ["Have you ever been in the U.S.?", "NO"],
            ["Have you ever been issued a U.S. Visa?", "NO"],
            ["Have you ever been refused a U.S. Visa, or been refused admission to the United "
             "States, or withdrawn your application for admission at the port of entry?", "NO"],
            ["Has anyone ever filed an immigrant petition on your behalf with the United States "
             "Citizenship and Immigration Services?", "NO"],
        ]),
        ("Address and Phone Information", [
            ["Home Address", "ROOM 1502, BUILDING 3, HAIYUE GARDEN, NO. 66 WANGHAI ROAD, SHEKOU, "
                             "NANSHAN DISTRICT, SHENZHEN, GUANGDONG, CHINA"],
            ["Primary Phone Number", "13855500137"],
            ["Email Address", "chen.mingyuan@xingyu-interactive.example"],
        ]),
        ("Passport Information", [
            ["Passport/Travel Document Type", "REGULAR"],
            ["Passport/Travel Document Number", "EK7203561"],
            ["Country/Authority that Issued Passport/Travel Document", "CHINA"],
            ["State/Province Where Passport Was Issued", "GUANGDONG"],
            ["Issuance Date", "12 APRIL 2022"],
            ["Expiration Date", "11 APRIL 2032"],
            ["Have you ever lost a passport or had one stolen?", "NO"],
        ]),
        ("U.S. Point of Contact Information", CONTACT),
        ("Family Information: Relatives", [
            ["Father's Surnames / Given Names", "CHEN, GUOQIANG"],
            ["Father's Date of Birth", "03 MARCH 1960"],
            ["Is your father in the U.S.?", "NO"],
            ["Mother's Surnames / Given Names", "LIU, XIULAN"],
            ["Mother's Date of Birth", "21 SEPTEMBER 1962"],
            ["Is your mother in the U.S.?", "NO"],
            ["Do you have any immediate relatives, not including parents, in the United States?", "NO"],
            ["Do you have any other relatives in the United States?", "NO"],
        ]),
        ("Family Information: Spouse", [
            ["Spouse's Surnames / Given Names", "XU, JINGYI"],
            ["Spouse's Date of Birth", "08 OCTOBER 1989"],
            ["Spouse's Country/Region of Origin (Nationality)", "CHINA"],
            ["Spouse's Address", "SAME AS HOME ADDRESS"],
        ]),
        ("Present Work/Education/Training Information", [
            ["Primary Occupation", "BUSINESS"],
            ["Present Employer or School Name", EMPLOYER],
            ["Present Employer or School Address", EMPLOYER_ADDR],
            ["Phone Number", "075555500118"],
            ["Start Date", "01 JULY 2019"],
            ["Monthly Income in Local Currency (if employed)", "32000"],
            ["Briefly Describe Your Duties",
             "OVERSEAS MARKETING MANAGER. RESPONSIBLE FOR PROMOTING THE COMPANY'S GAME PRODUCTS "
             "IN NORTH AMERICA AND SOUTHEAST ASIA, CHANNEL COOPERATION AND LIAISON WITH PUBLISHERS."],
        ]),
        ("Previous Work/Education/Training Information", [
            ["Were you previously employed?", "YES"],
            ["Previous Employer Name", "GUANGZHOU LANFAN NETWORK TECHNOLOGY CO., LTD."],
            ["Job Title", "MARKETING SPECIALIST"],
            ["Employment Date From / To", "01 JULY 2010 / 30 JUNE 2019"],
            ["Have you attended any educational institutions at a secondary level or above?", "YES"],
            ["Name of Institution", "SOUTH CHINA UNIVERSITY OF TECHNOLOGY"],
            ["Course of Study", "MARKETING"],
            ["Date of Attendance From / To", "01 SEPTEMBER 2006 / 30 JUNE 2010"],
        ]),
        ("Additional Work/Education/Training Information", [
            ["Language Name", "CHINESE; ENGLISH"],
            ["Have you traveled to any countries/regions within the last five years?", "YES"],
            ["Country/Region Visited", "JAPAN; SINGAPORE; GERMANY"],
            ["Have you ever served in the military?", "NO"],
        ]),
        ("Security and Background", SECURITY),
    ],
}  # fmt: skip

# ---------------------------------------------------------------- 个案 B：故意埋了差异
# 埋了什么见 README-ds160.md。下面用【埋点 D-xx】标出，"改好的"一版在 B_FIXES 里。

B = {
    "photo_shade": (165, 150, 160),
    "confirmation": [
        ["Name Provided", "LIN, XIAOWEN"],
        ["Date Of Birth", "02 NOV 1996"],
        ["Place of Birth", "CHANGSA, HUNAN, CHINA"],  # 【埋点 D-08】
        ["Gender", "FEMALE"],
        ["Country/Region of Origin (Nationality)", "CHINA"],
        ["Passport Number", "EJ5518347"],
        ["Purpose of Travel", "BUSINESS/CONFERENCE (B1)"],
        ["Location Selected", "GUANGZHOU, CHINA"],
        ["Completed On", "05 DEC 2026"],
        ["Confirmation No", "AA00SAMPLE1B"],
    ],
    "sections": [
        ("Personal Information 1", [
            ["Surnames", "LIN"],
            ["Given Names", "XIAOWEN"],
            ["Full Name in Native Alphabet", "林晓雯"],
            ["Have you ever used other names (i.e., maiden, religious, professional, alias, etc.)?", "NO"],
            ["Sex", "FEMALE"],
            ["Marital Status", "SINGLE"],
            ["Date of Birth", "02 NOVEMBER 1996"],
            ["City of Birth", "CHANGSA"],  # 【埋点 D-08】拼写：应为 CHANGSHA
            ["State/Province of Birth", "HUNAN"],
            ["Country/Region of Birth", "CHINA"],
        ]),
        ("Personal Information 2", [
            ["Country/Region of Origin (Nationality)", "CHINA"],
            ["Do you hold or have you held any nationality other than the one indicated above?", "NO"],
            ["National Identification Number", "DOES NOT APPLY"],  # 【埋点 D-04】漏填身份证号
            ["U.S. Social Security Number", "DOES NOT APPLY"],
        ]),
        ("Travel Information", [
            ["Purpose of Trip to the U.S.", "TEMP. BUSINESS VISITOR (B)"],
            ["Specify", "BUSINESS/CONFERENCE (B1)"],
            ["Intended Date of Arrival", "14 MARCH 2027"],
            ["Intended Length of Stay in U.S.", "22 DAYS"],
            ["Address Where You Will Stay in the U.S.",
             "HARBORVIEW BUSINESS HOTEL, SAN MATEO, CALIFORNIA"],
            ["Person/Entity Paying for Your Trip", "PRESENT EMPLOYER"],
        ]),
        ("Travel Companions Information", [
            ["Are there other persons traveling with you?", "NO"],
        ]),
        ("Previous U.S. Travel Information", [
            ["Have you ever been in the U.S.?", "NO"],
            ["Have you ever been issued a U.S. Visa?", "NO"],
            # 【埋点 D-02】材料写 2024 年 6 月被拒签过，表上答 NO
            ["Have you ever been refused a U.S. Visa, or been refused admission to the United "
             "States, or withdrawn your application for admission at the port of entry?", "NO"],
            ["Has anyone ever filed an immigrant petition on your behalf with the United States "
             "Citizenship and Immigration Services?", "NO"],
        ]),
        ("Address and Phone Information", [
            ["Home Address", "ROOM 807, BLOCK B, YOUTH APARTMENT, NO. 19 CHUANGYE 2ND ROAD, "
                             "XIN'AN SUBDISTRICT, BAO'AN DISTRICT, SHENZHEN, GUANGDONG, CHINA"],
            ["Primary Phone Number", "13955500164"],
            ["Email Address", ""],  # 【埋点 D-05】漏填邮箱
        ]),
        ("Passport Information", [
            ["Passport/Travel Document Type", "REGULAR"],
            ["Passport/Travel Document Number", "EJ5518347"],
            ["Country/Authority that Issued Passport/Travel Document", "CHINA"],
            ["State/Province Where Passport Was Issued", "HUNAN"],
            ["Issuance Date", "21 AUGUST 2017"],
            ["Expiration Date", "20 AUGUST 2028"],  # 【埋点 D-03】护照上是 2027-08-20
            ["Have you ever lost a passport or had one stolen?", "NO"],
        ]),
        ("U.S. Point of Contact Information", CONTACT),
        ("Family Information: Relatives", [
            ["Father's Surnames / Given Names", "LIN, ZHIQIANG"],
            ["Father's Date of Birth", "11 MAY 1968"],
            ["Is your father in the U.S.?", "NO"],
            ["Mother's Surnames / Given Names", "ZHOU, MEILING"],
            ["Mother's Date of Birth", "27 JANUARY 1970"],
            ["Is your mother in the U.S.?", "NO"],
            ["Do you have any immediate relatives, not including parents, in the United States?", "YES"],
            ["Relative's Surnames / Given Names", "LIN, XIAOLAN"],
            ["Relationship to You", "SIBLING"],
            ["Relative's Status", "NONIMMIGRANT (H-1B), LOS ANGELES"],
        ]),
        ("Present Work/Education/Training Information", [
            ["Primary Occupation", "BUSINESS"],
            # 【埋点 D-07】译法：材料里公司的英文名是 Shenzhen Xingyu Interactive Technology Co., Ltd.
            ["Present Employer or School Name", "SHENZHEN STAR ISLAND INTERACTIVE TECHNOLOGY CO., LTD."],
            ["Present Employer or School Address", EMPLOYER_ADDR],
            ["Phone Number", "075555500118"],
            ["Start Date", "17 AUGUST 2025"],  # 【埋点 D-01】材料写 2026-08-17
            ["Monthly Income in Local Currency (if employed)", "15000"],
            ["Briefly Describe Your Duties",
             "BUSINESS DEVELOPMENT SPECIALIST. ASSIST IN LIAISING WITH OVERSEAS PUBLISHERS AND "
             "ORGANIZING COOPERATION MATERIALS."],
        ]),
        ("Previous Work/Education/Training Information", [
            ["Were you previously employed?", "NO"],
            ["Have you attended any educational institutions at a secondary level or above?", "YES"],
            ["Name of Institution", "HUNAN NORMAL UNIVERSITY"],
            ["Course of Study", "ENGLISH"],
            ["Date of Attendance From / To", "01 SEPTEMBER 2014 / 30 JUNE 2018"],
        ]),
        ("Additional Work/Education/Training Information", [
            ["Language Name", "CHINESE; ENGLISH"],
            # 【埋点 D-06】多出：材料写出境记录"无"
            ["Have you traveled to any countries/regions within the last five years?", "YES"],
            ["Country/Region Visited", "THAILAND; JAPAN"],
            ["Have you ever served in the military?", "NO"],
        ]),
        ("Security and Background", SECURITY),
    ],
}  # fmt: skip

# "改好的"一版：把 8 处埋点全部按材料改回来。键是 (分节, 栏目名的开头)。
REFUSED = "Have you ever been refused a U.S. Visa"
B_FIXES = {
    ("Personal Information 1", "City of Birth"): "CHANGSHA",
    ("Personal Information 2", "National Identification Number"): "430102199611020026",
    ("Previous U.S. Travel Information", REFUSED): (
        "YES - REFUSED B1/B2 VISA IN JUNE 2024 AT U.S. CONSULATE GENERAL GUANGZHOU, SECTION 214(B)"
    ),
    ("Address and Phone Information", "Email Address"): "lin.xiaowen@xingyu-interactive.example",
    ("Passport Information", "Expiration Date"): "20 AUGUST 2027",
    ("Present Work/Education/Training Information", "Present Employer or School Name"): EMPLOYER,
    ("Present Work/Education/Training Information", "Start Date"): "17 AUGUST 2026",
    ("Additional Work/Education/Training Information", "Have you traveled"): "NO",
}
B_CONFIRMATION_FIXES = {"Place of Birth": "CHANGSHA, HUNAN, CHINA", "Confirmation No": "AA00SAMPLE2B"}


def corrected_b() -> dict:
    data = copy.deepcopy(B)
    done = set()
    for section, rows in data["sections"]:
        for row in rows:
            for (sec, start), value in B_FIXES.items():
                if sec == section and row[0].startswith(start):
                    row[1] = value
                    done.add((sec, start))
        if section.startswith("Additional"):  # 答了 NO 就没有"去过的国家"这一栏
            rows[:] = [r for r in rows if r[0] != "Country/Region Visited"]
    assert done == set(B_FIXES), f"有没用上的改动：{set(B_FIXES) - done}"
    for row in data["confirmation"]:
        row[1] = B_CONFIRMATION_FIXES.get(row[0], row[1])
    return data


# ---------------------------------------------------------------- 画页面


class FormPage(Page):
    """一页表单：顶部是红色的样本标注，画完后再盖一层斜向水印。"""

    def __init__(self, title: str):
        super().__init__()
        self.d.rectangle([0, 0, self.W, 64], fill=(190, 30, 30))
        note = "SAMPLE / 测试样本  ·  NOT AN OFFICIAL DOCUMENT  ·  虚构数据，仅供软件测试"
        fnt = font(HEI, 24)
        w = self.d.textlength(note, font=fnt)
        self.d.text(((self.W - w) / 2, 18), note, font=fnt, fill="white")
        self.y = 100
        self.text("Online Nonimmigrant Visa Application (DS-160)", TIMES_BOLD, 32, gap=2)
        self.text(title, TIMES_BOLD, 26, color=GREY, gap=6).rule()

    def section(self, name: str, rows: list[list[str]]):
        self.text(name, TIMES_BOLD, 26, gap=4)
        self.table(rows, SONG, 21, col=560)
        return self

    def finish(self) -> Image.Image:
        self.footer_note()
        layer = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        fnt = font(HEI, 96)
        for y in (420, 1020):
            d.text((150, y), "SAMPLE 测试样本", font=fnt, fill=(200, 30, 30, 34))
        layer = layer.rotate(24, resample=Image.BICUBIC)
        return Image.alpha_composite(self.img.convert("RGBA"), layer).convert("RGB")


def _height(name: str, rows: list[list[str]]) -> int:
    probe = FormPage("")
    start = probe.y
    probe.section(name, rows)
    return probe.y - start


def confirmation_page(data: dict) -> Image.Image:
    p = FormPage("Confirmation")
    p.text(
        "This confirms the submission of the Nonimmigrant visa application for:",
        SONG, 23, gap=20,
    )  # fmt: skip
    # 照片位：示意用的剪影，不是任何真人的照片
    box = (p.W - p.M - 230, p.y, p.W - p.M, p.y + 290)
    p.d.rectangle(box, fill=(250, 250, 250), outline=GREY)
    silhouette(p.d, box, shade=data["photo_shade"])
    fnt_l, fnt_v = font(SONG, 21), font(SONG_BOLD, 23)
    for label, value in data["confirmation"]:
        p.d.text((p.M, p.y), label + ":", font=fnt_l, fill=GREY)
        p.d.text((p.M + 430, p.y - 2), value, font=fnt_v, fill=INK)
        p.y += 46
    p.y += 30
    # 真的确认页这里是条形码。样本不画条形码，只留一个说明框。
    p.d.rectangle([p.M, p.y, p.M + 520, p.y + 90], outline=GREY, width=2)
    p.d.text((p.M + 20, p.y + 30), "[ barcode omitted in this sample / 样本不含条形码 ]",
             font=font(SONG, 19), fill=GREY)  # fmt: skip
    p.y += 130
    p.text(
        "NOTE: This is a fictional sample generated for testing an internal document-checking "
        "tool. It is not issued by, and cannot be submitted to, any government agency.",
        SONG, 20, color=RED,
    )  # fmt: skip
    return p.finish()


def application_pages(data: dict) -> list[Image.Image]:
    pages, p = [], FormPage("Application - Page 1")
    for name, rows in data["sections"]:
        if p.y + _height(name, rows) > p.H - 110:
            pages.append(p.finish())
            p = FormPage(f"Application - Page {len(pages) + 1}")
        p.section(name, [[label, value or " "] for label, value in rows])
    pages.append(p.finish())
    return pages


def save_pdf(images: list[Image.Image], path: Path) -> None:
    images[0].save(path, "PDF", resolution=150, save_all=True, append_images=images[1:])


def main():
    OUT.mkdir(exist_ok=True)
    # 个案 A：一个 PDF，确认页在前，后面是申请表各页
    save_pdf([confirmation_page(A), *application_pages(A)], OUT / "case-a-ds160.pdf")
    # 个案 B：确认页是一张截图，申请表是另一个 PDF（用来验证"多个文件"）
    confirmation_page(B).save(OUT / "case-b-ds160-确认页.png")
    save_pdf(application_pages(B), OUT / "case-b-ds160-申请表.pdf")
    # 个案 B "改好的"一版：旅行社按修改清单改过之后重新发来的，一个 PDF
    fixed = corrected_b()
    save_pdf(
        [confirmation_page(fixed), *application_pages(fixed)], OUT / "case-b-ds160-改后.pdf"
    )


if __name__ == "__main__":
    main()
