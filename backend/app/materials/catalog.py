"""材料类型和字段清单（PRD 6.2、F2-3）。改清单就是改这个文件。

字段的 key 是跨材料通用的：不同材料里同一个 key 指同一件事，事实底稿按 key 汇总。
中文和英文写法分开记（name_zh / name_en、position / position_en），免得把两种语言的写法
当成取值不同。
"""

from dataclasses import dataclass

# key → (中文名, 分组)
FIELDS: dict[str, tuple[str, str]] = {
    # 身份
    "name_zh": ("中文姓名", "身份"),
    "name_en": ("姓名拼音或英文名", "身份"),
    "gender": ("性别", "身份"),
    "birth_date": ("出生日期", "身份"),
    "birth_place": ("出生地", "身份"),
    "nationality": ("国籍", "身份"),
    "passport_no": ("护照号", "身份"),
    "passport_issue_date": ("护照签发日期", "身份"),
    "passport_expiry_date": ("护照有效期至", "身份"),
    "passport_issue_place": ("护照签发地", "身份"),
    "id_card_no": ("身份证号", "身份"),
    "home_address": ("住址", "身份"),
    "phone": ("电话", "身份"),
    "email": ("邮箱", "身份"),
    "marital_status": ("婚姻状况", "身份"),
    "spouse_name": ("配偶姓名", "身份"),
    "education": ("最高学历", "身份"),
    # 在职
    "employer_name": ("工作单位", "在职"),
    "employer_name_en": ("工作单位（英文）", "在职"),
    "employer_address": ("单位地址", "在职"),
    "department": ("部门", "在职"),
    "position": ("职位", "在职"),
    "position_en": ("职位（英文）", "在职"),
    "hire_date": ("入职日期", "在职"),
    "monthly_income": ("月收入", "在职"),
    "job_duties": ("工作职责", "在职"),
    "contract_term": ("合同期限", "在职"),
    # 出行
    "trip_purpose": ("出行目的", "出行"),
    "trip_start_date": ("出行开始日期", "出行"),
    "trip_end_date": ("出行结束日期", "出行"),
    "stay_days": ("停留天数", "出行"),
    "destination": ("目的地", "出行"),
    "inviter_name": ("邀请方", "出行"),
    "inviter_address": ("邀请方地址", "出行"),
    "inviter_contact": ("邀请方联系人", "出行"),
    "event_name": ("展会或会议名称", "出行"),
    "event_dates": ("展会或会议日期", "出行"),
    "event_venue": ("展会或会议地点", "出行"),
    "expense_bearer": ("费用承担方", "出行"),
    "flights": ("航班", "出行"),
    "accommodation": ("住宿", "出行"),
    # 出行和签证记录
    "travel_history": ("出境记录", "出行和签证记录"),
    "us_visa_history": ("美签记录", "出行和签证记录"),
    "visa_refusal_history": ("拒签史", "出行和签证记录"),
    "us_relatives": ("在美亲属", "出行和签证记录"),
    "visa_country": ("签证国家", "出行和签证记录"),
    "visa_type": ("签证类型", "出行和签证记录"),
    "visa_issue_date": ("签证签发日期", "出行和签证记录"),
    "visa_expiry_date": ("签证有效期至", "出行和签证记录"),
    # 文件本身
    "issuer": ("出具单位", "文件形式"),
    "issue_date": ("出具日期", "文件形式"),
    "has_stamp": ("是否盖章", "文件形式"),
    "has_signature": ("是否签字", "文件形式"),
    "signer": ("签字人", "文件形式"),
    "contact_info": ("落款联系方式", "文件形式"),
    # 公司
    "unified_credit_code": ("统一社会信用代码", "公司"),
    "legal_representative": ("法定代表人", "公司"),
    "established_date": ("成立日期", "公司"),
    # 财务与约束力
    "account_holder": ("户名", "财务与约束力"),
    "statement_period": ("流水期间", "财务与约束力"),
    "balance": ("余额", "财务与约束力"),
    "property_owner": ("产权人", "财务与约束力"),
    "property_address": ("房产地址", "财务与约束力"),
}

# 描述性的字段：同一件事不同材料的措辞本来就会不一样（"公司承担"和"由我公司承担全部费用"）。
# 事实底稿照样把不同的写法全部保留并标出，只是标成"表述不同"，和证件号、日期这类
# 应当逐字相同的字段区分开。
DESCRIPTIVE_KEYS = frozenset(
    "birth_place home_address education employer_address job_duties trip_purpose destination "
    "inviter_address inviter_contact event_dates event_venue expense_bearer flights "
    "accommodation travel_history us_visa_history visa_refusal_history us_relatives "
    "contract_term statement_period".split()
)

# 说的是文件本身、不是申请人的字段（出具日期、是否盖章……）。每份文件各有各的，
# 不同文件之间不一样是正常的，事实底稿里照样逐份列出，但不算取值不同。
PER_DOCUMENT_KEYS = frozenset(k for k, (_, group) in FIELDS.items() if group == "文件形式")

# 证件信息：已确认过的值，再把同一个案的文字材料发给模型时要脱敏
SENSITIVE_KEYS = ("passport_no", "id_card_no", "birth_date", "home_address", "phone", "email")

_PASSPORT = (
    "name_zh name_en gender birth_date birth_place nationality passport_no "
    "passport_issue_date passport_expiry_date passport_issue_place"
)
_FORMAL = "issuer issue_date has_stamp has_signature signer contact_info"


@dataclass(frozen=True)
class MaterialType:
    key: str
    label: str
    category: str
    fields: tuple[str, ...]


def _t(key: str, label: str, category: str, fields: str = "") -> MaterialType:
    keys = tuple(fields.split())
    unknown = [k for k in keys if k not in FIELDS]
    assert not unknown, f"{key} 用了清单里没有的字段：{unknown}"
    return MaterialType(key, label, category, keys)


_TYPES = [
    _t("passport", "护照信息页", "身份", _PASSPORT),
    _t("old_passport", "旧护照", "身份", _PASSPORT),
    _t("id_card", "身份证", "身份", "name_zh gender birth_date id_card_no home_address"),
    _t(
        "household_register",
        "户口本",
        "身份",
        "name_zh birth_date id_card_no home_address marital_status",
    ),
    _t(
        "us_visa",
        "过往美签页",
        "签证记录",
        "name_en passport_no visa_type visa_issue_date visa_expiry_date",
    ),
    _t(
        "other_visa",
        "其他国家签证页",
        "签证记录",
        "name_en passport_no visa_country visa_type visa_issue_date visa_expiry_date",
    ),
    _t("entry_exit_record", "出入境记录", "签证记录", "name_zh travel_history"),
    _t(
        "info_form",
        "信息采集表",
        "个人信息",
        "name_zh name_en gender birth_date birth_place passport_no id_card_no marital_status "
        "spouse_name home_address phone email education employer_name employer_address "
        "department position hire_date monthly_income job_duties trip_purpose trip_start_date "
        "trip_end_date stay_days destination inviter_name expense_bearer travel_history "
        "us_visa_history visa_refusal_history us_relatives",
    ),
    _t(
        "employment_cert",
        "在职证明",
        "在职",
        "name_zh name_en passport_no employer_name employer_name_en department position "
        "position_en hire_date monthly_income trip_purpose trip_start_date trip_end_date "
        "destination expense_bearer " + _FORMAL,
    ),
    _t(
        "dispatch_letter",
        "派遣函",
        "在职",
        "name_zh name_en passport_no employer_name employer_name_en position position_en "
        "trip_purpose trip_start_date trip_end_date stay_days destination inviter_name "
        "event_name expense_bearer " + _FORMAL,
    ),
    _t(
        "business_card",
        "名片",
        "在职",
        "name_zh name_en employer_name employer_name_en department position position_en "
        "phone email",
    ),
    _t(
        "labor_contract",
        "劳动合同首页",
        "在职",
        "name_zh id_card_no employer_name position hire_date contract_term",
    ),
    _t(
        "invitation_letter",
        "邀请函",
        "出行目的",
        "name_en passport_no employer_name_en position_en inviter_name inviter_address "
        "inviter_contact trip_purpose trip_start_date trip_end_date stay_days destination "
        "event_name expense_bearer issue_date has_signature signer",
    ),
    _t(
        "event_registration",
        "会议或展会注册确认",
        "出行目的",
        "name_en employer_name_en event_name event_dates event_venue",
    ),
    _t(
        "itinerary",
        "行程安排",
        "出行目的",
        "name_zh name_en trip_start_date trip_end_date stay_days destination flights "
        "accommodation event_name inviter_name",
    ),
    _t("host_company_info", "对方公司资料", "出行目的", "inviter_name inviter_address"),
    _t(
        "business_license",
        "营业执照",
        "公司",
        "employer_name unified_credit_code legal_representative established_date",
    ),
    _t("company_profile", "公司介绍", "公司", "employer_name employer_name_en"),
    _t(
        "income_cert",
        "收入证明",
        "财务与约束力",
        "name_zh employer_name position monthly_income issuer issue_date has_stamp",
    ),
    _t("bank_statement", "银行流水", "财务与约束力", "account_holder statement_period balance"),
    _t("property_cert", "房产证明", "财务与约束力", "property_owner property_address"),
    _t(
        "family_relation_cert",
        "家庭关系证明",
        "财务与约束力",
        "name_zh spouse_name marital_status",
    ),
    _t("visa_photo", "签证照片", "照片"),
    _t("other", "其他", "其他"),
]

TYPES: dict[str, MaterialType] = {t.key: t for t in _TYPES}

UNCLASSIFIED = "unclassified"  # 刚上传、还没识别出类型
OTHER = "other"

# 应有的材料（PRD 6.2"是否必需"一栏，尚待确认）。只用来提示缺什么，不拦人。
# 每项：(提示文字, 满足它的类型，有其一即可)
REQUIRED: list[tuple[str, tuple[str, ...]]] = [
    ("护照信息页", ("passport",)),
    ("信息采集表", ("info_form",)),
    ("在职证明", ("employment_cert",)),
    (
        "出行目的材料（邀请函、会议或展会注册确认、行程安排、对方公司资料至少一项）",
        ("invitation_letter", "event_registration", "itinerary", "host_company_info"),
    ),
    ("签证照片", ("visa_photo",)),
]


def type_label(key: str) -> str:
    if key == UNCLASSIFIED:
        return "识别中"
    return TYPES[key].label if key in TYPES else key


def type_category(key: str) -> str:
    return TYPES[key].category if key in TYPES else ""


def field_label(key: str) -> str:
    return FIELDS[key][0] if key in FIELDS else key
