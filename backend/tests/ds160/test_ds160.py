"""DS-160 核对：上传 → 抽取并比对 → 逐项选择 → 修改清单 → 重新核对 → 要点摘要 → 确认写底稿。"""

from uuid import uuid4

from sqlalchemy import select

from app.core.enums import CaseStatus, FactBasis, JobStatus
from app.core.jobs import MAX_ATTEMPTS, run_once
from app.core.models import LLMCall
from app.ds160.exact import run_exact_checks
from app.ds160.schemas import FormField
from app.ds160.service import get_confirmed_check
from app.facts.service import get_latest_fact_sheet
from app.llm.gateway import FilePart
from tests.ds160.helpers import (
    FORM,
    HIRE_DIFF,
    ID_DIFF,
    PASSPORT_NO,
    STAY_DIFF,
    TRAVEL_DIFF,
    case_with_fact_sheet,
    comparison,
    decide,
    done_check,
    extraction,
    form_field,
    start,
    summary,
)
from tests.helpers import count_jobs, latest_job
from tests.materials.helpers import DOCX, docx_bytes, upload


def user_text(call: dict) -> str:
    return "\n".join(p.text for p in call["messages"][0].parts if hasattr(p, "text"))


async def test_start_validations(client, make_case, fake_provider, db):
    r = await client.post("/api/ds160/checks", json={"case_id": str(uuid4()), "file_ids": []})
    assert r.status_code == 422  # 至少要一个文件
    other = await upload(client, (await make_case()).id)
    r = await client.post(
        "/api/ds160/checks", json={"case_id": str(uuid4()), "file_ids": [other["id"]]}
    )
    assert (r.status_code, r.json()["message"]) == (404, "个案不存在")

    # 没有事实底稿：没有可对照的东西
    bare = await make_case()
    r = await start(client, bare)
    assert (r.status_code, r.json()["code"]) == (409, "conflict")
    assert "事实底稿" in r.json()["message"]

    case = await case_with_fact_sheet(client, make_case, fake_provider)
    # 别的个案的文件、不存在的文件
    r = await client.post(
        "/api/ds160/checks", json={"case_id": str(case.id), "file_ids": [other["id"]]}
    )
    assert (r.status_code, r.json()["message"]) == (404, "文件不存在")
    # Word 不行：DS-160 只收 PDF 或截图
    word = await upload(
        client, case.id, name="ds160.docx", data=docx_bytes(["x"]), content_type=DOCX
    )
    r = await client.post(
        "/api/ds160/checks", json={"case_id": str(case.id), "file_ids": [word["id"]]}
    )
    assert (r.status_code, r.json()["code"]) == (415, "unsupported_file_type")
    assert await count_jobs(db, "ds160.check") == 0

    # 已有一次在进行中
    assert (await start(client, case)).status_code == 201
    r = await start(client, case)
    assert r.status_code == 409 and "进行中" in r.json()["message"]


async def test_check_extracts_then_compares(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(
        client, make_case, fake_provider, status=CaseStatus.prechecked
    )
    r = await start(client, case, names=("确认页.png", "申请表.pdf"), note="请尽快")
    assert r.status_code == 201, r.text
    created = r.json()
    assert (created["status"], created["version"], created["diffs"]) == ("pending", 1, [])
    assert [f["filename"] for f in created["files"]] == ["确认页.png", "申请表.pdf"]
    await db.refresh(case)
    assert case.status == CaseStatus.ds160_checking  # 状态只做提示

    fake_provider.queue(
        extraction(notes="第 2 页右下角有一处看不清。"),
        comparison(
            [HIRE_DIFF, ID_DIFF], markdown="## 概览\n\n护照号 [[passport_no]] 一致。共 2 项差异。"
        ),
    )
    assert await run_once() is True
    got = (await client.get(f"/api/ds160/checks/{created['id']}")).json()
    assert (got["status"], got["error"], got["is_latest"]) == ("done", None, True)
    assert got["fact_sheet_version"] == 1 and got["finished_at"]
    # 报告开头由代码加；脱敏的值换回来了
    assert got["markdown"].startswith("# DS-160 核对报告\n\n> **仅供参考**。")
    assert "- DS-160 文件：确认页.png、申请表.pdf" in got["markdown"]
    assert f"护照号 {PASSPORT_NO} 一致" in got["markdown"]
    # 抽取出的全部栏目都留着
    assert len(got["form"]) == len(FORM) and got["form"][0]["value"] == "LIN XIAOWEN"
    assert got["form_notes"] == "第 2 页右下角有一处看不清。"
    # 差异：带编号，还没有人选
    assert [(d["id"], d["key"], d["kind"], d["decision"]) for d in got["diffs"]] == [
        ("d1", "hire_date", "mismatch", None),
        ("d2", "id_card_no", "missing", None),
    ]
    assert (got["diff_count"], got["undecided_count"], got["to_fix_count"]) == (2, 2, 0)
    assert got["summary_status"] == "none" and got["amendment_text"] == ""

    # 第一次调用：把原件发给模型抽取（必须看到原件，不脱敏）
    extract_call, compare_call = fake_provider.calls
    files = [p for p in extract_call["messages"][0].parts if isinstance(p, FilePart)]
    assert [f.content_type for f in files] == ["image/png", "application/pdf"]
    assert "hire_date（入职日期）" in extract_call["system"]
    assert "确认页.png" in user_text(extract_call)
    # 第二次调用：只有文字，证件信息换成占位符；带着事实底稿、表上的栏目、程序比对结果和留言
    text = user_text(compare_call)
    assert not any(isinstance(p, FilePart) for p in compare_call["messages"][0].parts)
    for secret in (PASSPORT_NO, "430102199611020026", "1996-11-02", "02 NOVEMBER 1996"):
        assert secret not in text + compare_call["system"]
    assert "13955500164" not in text and "139-5550-0164" not in text
    assert "入职日期（hire_date）" in text and "“2026-08-17” ← 在职证明《03-在职证明.png》" in text
    assert "[Work] Start Date（hire_date）：17 AUGUST 2025" in text
    assert "是否盖章" not in text  # 文件自身的属性和 DS-160 无关，不给
    assert "请尽快" in text
    # 证件类字段由程序比对：出生日期写法不同但一致；身份证号表上没填
    assert "出生日期：DS-160 写 [[ds160_birth_date]]，材料写 [[birth_date]] → 一致" in text
    assert "护照号：DS-160 写 [[passport_no]]，材料写 [[passport_no]] → 一致" in text
    assert "电话：DS-160 写 [[ds160_phone]]，材料写 [[phone]] → 一致" in text
    assert "身份证号：DS-160 没有填（表上写的是“DOES NOT APPLY”），材料写 [[id_card_no]]" in text
    assert compare_call["json_schema"]["required"] == ["report_markdown", "diffs"]

    purposes = (await db.scalars(select(LLMCall.purpose).order_by(LLMCall.created_at))).all()
    assert purposes[-2:] == ["ds160.extract", "ds160.compare"]
    note = (await client.get("/api/notifications")).json()["items"][0]
    assert (note["kind"], note["link"]) == ("ds160.done", f"/cases/{case.id}/ds160")
    assert "2 项差异" in note["body"]


def test_exact_checks_compare_identity_fields_in_code():
    from tests.ds160.helpers import form_field as ff

    form = [
        FormField(**f)
        for f in [
            ff("P", "Date of Birth", "02-NOV-1996", "birth_date"),
            ff("P", "Passport Number", "ej 5518347", "passport_no"),
            ff("P", "Phone", "+86 139 5550 0164", "phone"),
            ff("P", "Email", "", "email"),
            ff("P", "Home Address", "Room 807, Youth Apartment, Shenzhen", "home_address"),
        ]
    ]
    facts = {
        "birth_date": ["1996.11.02", "1996 年 11 月 3 日"],
        "passport_no": ["EJ5518347"],
        "phone": ["139-5550-0164"],
        "email": ["lin@xingyu.example"],
        "home_address": ["深圳市宝安区创业二路 19 号"],
    }
    checks = {c.key: c for c in run_exact_checks(form, facts)}
    assert checks["birth_date"].result == "partly"  # 材料自己有两种说法，表上和其中一种一致
    assert checks["passport_no"].result == "same"
    assert checks["phone"].result == "same"  # 国家码、空格、横线不算差别
    assert checks["email"].result == "ds160_blank"
    assert checks["home_address"].result == "unverifiable"  # 英文地址对中文地址，程序比不了
    assert "id_card_no" not in checks  # 两边都没有就不列

    different = run_exact_checks([FormField(**ff("P", "DOB", "02 NOV 1997", "birth_date"))], facts)
    assert {c.key: c.result for c in different}["birth_date"] == "different"
    only_form = run_exact_checks([FormField(**ff("P", "ID", "4301021996", "id_card_no"))], {})
    assert only_form[0].result == "no_material"


async def test_not_a_ds160_or_model_failure_marks_failed(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    first = (await start(client, case)).json()
    fake_provider.queue(extraction([], is_ds160=False))
    assert await run_once() is True
    got = (await client.get(f"/api/ds160/checks/{first['id']}")).json()
    assert got["status"] == "failed" and "不是 DS-160" in got["error"]
    assert len(fake_provider.calls) == 1  # 没有继续比对

    # 模型失败（网关重试 1 次后仍失败）：标为失败并通知，任务本身算完成
    second = (await start(client, case)).json()
    assert second["version"] == 2
    fake_provider.queue(extraction(), TimeoutError("slow"), TimeoutError("slow"))
    assert await run_once() is True
    got = (await client.get(f"/api/ds160/checks/{second['id']}")).json()
    assert got["status"] == "failed" and "重新" in got["error"]
    assert (await latest_job(db, "ds160.check")).status == JobStatus.done
    note = (await client.get("/api/notifications")).json()["items"][0]
    assert note["kind"] == "ds160.failed"


async def test_job_crash_marks_failed_in_the_end(client, make_case, fake_provider, db, monkeypatch):
    from app.ds160 import jobs as jobs_module

    case = await case_with_fact_sheet(client, make_case, fake_provider)
    created = (await start(client, case)).json()

    async def boom(*args, **kwargs):
        raise RuntimeError("意外")

    monkeypatch.setattr(jobs_module, "complete", boom)
    job = await latest_job(db, "ds160.check")
    for _ in range(MAX_ATTEMPTS):
        job.run_after = job.created_at
        await db.flush()
        await run_once()
        await db.refresh(job)
    assert job.status == JobStatus.failed
    got = (await client.get(f"/api/ds160/checks/{created['id']}")).json()
    assert got["status"] == "failed" and got["error"]


async def test_decisions_and_amendment_list(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    check = await done_check(client, case, fake_provider, [HIRE_DIFF, ID_DIFF, TRAVEL_DIFF])

    r = await decide(client, check, "d1", "materials")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["diffs"][0]["decision"] == "materials"
    assert (got["undecided_count"], got["to_fix_count"]) == (2, 1)
    # 修改清单由程序按选择生成：原样列出表上现在填的和应改成的，不经过模型
    assert "林晓雯" in got["amendment_text"]
    assert (
        "1. 入职日期（Present Employer - Start Date）\n"
        "   现在填的：17 AUGUST 2025\n"
        "   请改为：2026-08-17（在职证明）"
    ) in got["amendment_text"]

    # 可以写明应改成什么；漏填的、多出的各有各的说法
    await decide(client, check, "d1", "materials", correct_value="2026-08-17")
    await decide(client, check, "d2", "materials")
    got = (await decide(client, check, "d3", "materials")).json()
    text = got["amendment_text"]
    assert "   请改为：2026-08-17\n" in text
    assert "2. 身份证号（National Identification Number）\n   现在填的：DOES NOT APPLY\n" in text
    assert "   请补填：430102199611020026" in text
    assert "3. 近五年去过的国家（Countries Visited）\n   现在填的：THAILAND; JAPAN\n" in text
    assert "   请删除这项内容（材料里没有这项信息）" in text
    assert (got["undecided_count"], got["to_fix_count"]) == (0, 3)
    # 还有要旅行社改的，不出摘要
    assert got["summary_status"] == "none" and await count_jobs(db, "ds160.summarize") == 0

    # 改主意、清掉选择
    got = (await decide(client, check, "d3", "ds160")).json()
    assert (
        got["diffs"][2]["decision"] == "ds160" and "近五年去过的国家" not in got["amendment_text"]
    )
    got = (await decide(client, check, "d2", None)).json()
    assert got["diffs"][1]["decision"] is None and got["undecided_count"] == 1

    r = await decide(client, check, "d9", "ds160")
    assert (r.status_code, r.json()["message"]) == (404, "这项差异不存在")
    r = await decide(client, check, "d1", "whatever")
    assert r.status_code == 422


async def test_summary_then_confirm_updates_fact_sheet(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    check = await done_check(client, case, fake_provider, [STAY_DIFF, HIRE_DIFF])
    # 没处理完不能确认
    r = await client.post(f"/api/ds160/checks/{check['id']}/confirm")
    assert r.status_code == 409 and "差异" in r.json()["message"]

    await decide(client, check, "d1", "ds160")
    got = (await decide(client, check, "d2", "ds160")).json()
    # 全部以 DS-160 为准：没有未处理的差异了，后台生成要点摘要
    assert got["summary_status"] == "pending"
    assert await count_jobs(db, "ds160.summarize") == 1
    r = await client.post(f"/api/ds160/checks/{check['id']}/confirm")
    assert r.status_code == 409 and "摘要" in r.json()["message"]

    fake_provider.calls.clear()
    fake_provider.queue(summary("## 个人信息\n\n- 护照号：[[ds160_passport_no]]\n- 停留 22 天"))
    assert await run_once() is True
    got = (await client.get(f"/api/ds160/checks/{check['id']}")).json()
    assert got["summary_status"] == "done"
    assert f"护照号：{PASSPORT_NO}" in got["summary_markdown"]
    # 摘要只看表上的内容：不给事实底稿，证件信息照样脱敏
    call = fake_provider.calls[0]
    text = user_text(call)
    assert "[Work] Start Date：17 AUGUST 2025" in text and "2026-08-17" not in text
    assert PASSPORT_NO not in text and "02 NOVEMBER 1996" not in text
    assert "不添加" in call["system"]
    note = (await client.get("/api/notifications")).json()["items"][0]
    assert note["kind"] == "ds160.summary_ready"

    # 确认属实：事实底稿更新为基于 DS-160 的版本
    r = await client.post(f"/api/ds160/checks/{check['id']}/confirm")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["confirmed_at"] and got["confirmed_fact_sheet_version"] == 2
    sheet = await get_latest_fact_sheet(db, case.id)
    assert (sheet.version, sheet.basis) == (2, FactBasis.ds160)
    assert sheet.confirmed_at is not None
    # 表上有的栏目以表上的为准，来源记的是 DS-160
    hire = sheet.get("hire_date")
    assert [v.value for v in hire.values] == ["17 AUGUST 2025"] and hire.conflict is False
    source = hire.values[0].sources[0]
    assert (source.material_type, source.material_label, source.filename) == (
        "ds160", "DS-160", "ds160.pdf",
    )  # fmt: skip
    assert (source.field_label, source.evidence) == ("Start Date", "Work")
    assert (hire.label, hire.group) == ("入职日期", "在职")
    # 表上没有的（职位、拒签史、是否盖章）沿用材料的；表上没填的（身份证号）也沿用材料的
    assert sheet.get("position").values[0].sources[0].material_type == "employment_cert"
    assert sheet.get("visa_refusal_history") is not None and sheet.get("has_stamp") is not None
    assert sheet.get("id_card_no").values[0].value == "430102199611020026"
    assert sheet.get("travel_companions") is None  # 空栏目不进底稿
    # 清单之外的栏目（父亲姓名）也收进来
    father = sheet.get("father_name")
    assert (father.label, father.group, father.kind) == ("父亲", "DS-160 其他栏目", "descriptive")
    assert [m.filename for m in sheet.materials] == [
        "01-护照信息页.png", "03-在职证明.png", "02-信息采集表.png",
    ]  # fmt: skip

    await db.refresh(case)
    assert case.status == CaseStatus.ds160_confirmed
    confirmed = await get_confirmed_check(db, case.id)
    assert str(confirmed.id) == check["id"] and confirmed.summary_markdown
    # 接口也能看到新底稿；确认之后不能再改选择；重复确认不再出新版本
    facts = (await client.get(f"/api/facts?case_id={case.id}")).json()
    assert (facts["sheet"]["basis"], facts["stale"]) == ("ds160", False)
    r = await decide(client, check, "d1", "materials")
    assert r.status_code == 409
    again = await client.post(f"/api/ds160/checks/{check['id']}/confirm")
    assert again.status_code == 200
    assert (await get_latest_fact_sheet(db, case.id)).version == 2


async def test_no_diffs_goes_straight_to_summary(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    check = await done_check(client, case, fake_provider, [])
    assert check["summary_status"] == "pending" and check["diff_count"] == 0
    fake_provider.queue(summary())
    assert await run_once() is True
    r = await client.post(f"/api/ds160/checks/{check['id']}/confirm")
    assert r.status_code == 200


async def test_summary_failure_can_be_retried(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    check = await done_check(client, case, fake_provider, [])
    fake_provider.queue(TimeoutError("slow"), TimeoutError("slow"))
    assert await run_once() is True
    got = (await client.get(f"/api/ds160/checks/{check['id']}")).json()
    assert got["summary_status"] == "failed"
    r = await client.post(f"/api/ds160/checks/{check['id']}/summary")
    assert r.status_code == 200 and r.json()["summary_status"] == "pending"
    fake_provider.queue(summary("## 出行\n\n- 停留 22 天"))
    assert await run_once() is True
    got = (await client.get(f"/api/ds160/checks/{check['id']}")).json()
    assert (got["summary_status"], got["summary_markdown"]) == ("done", "## 出行\n\n- 停留 22 天")


async def test_recheck_keeps_old_records_and_carries_decisions(
    client, make_case, fake_provider, db
):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    first = await done_check(client, case, fake_provider, [STAY_DIFF, HIRE_DIFF, ID_DIFF])
    await decide(client, first, "d1", "ds160")
    await decide(client, first, "d2", "materials", correct_value="2026-08-17")
    await decide(client, first, "d3", "materials")

    # 旅行社改了身份证号，入职日期没改：重新上传
    second = await done_check(
        client, case, fake_provider, [HIRE_DIFF, STAY_DIFF], names=("ds160-改.pdf",)
    )
    assert second["version"] == 2 and second["is_latest"] is True
    # 同一处差异（字段和表上的值都没变）沿用上次的选择，标明是沿用的
    by_key = {d["key"]: d for d in second["diffs"]}
    assert (by_key["stay_days"]["decision"], by_key["stay_days"]["inherited"]) == ("ds160", True)
    assert (by_key["hire_date"]["decision"], by_key["hire_date"]["correct_value"]) == (
        "materials", "2026-08-17",
    )  # fmt: skip
    assert second["to_fix_count"] == 1 and second["summary_status"] == "none"

    # 旧记录保留可查看，但不能再改
    listed = (await client.get(f"/api/ds160/checks?case_id={case.id}")).json()
    assert [c["version"] for c in listed["items"]] == [2, 1] and listed["total"] == 2
    assert listed["items"][1]["to_fix_count"] == 2
    old = (await client.get(f"/api/ds160/checks/{first['id']}")).json()
    assert old["is_latest"] is False and len(old["diffs"]) == 3
    r = await decide(client, first, "d1", "materials")
    assert r.status_code == 409 and "最新" in r.json()["message"]
    r = await client.post(f"/api/ds160/checks/{first['id']}/confirm")
    assert r.status_code == 409

    # 第三次：全改好了，只剩沿用"以 DS-160 为准"的那一项 → 直接出摘要
    third = await done_check(client, case, fake_provider, [STAY_DIFF])
    assert third["diffs"][0]["decision"] == "ds160" and third["summary_status"] == "pending"


async def test_confirm_again_after_recheck_replaces_ds160_facts(
    client, make_case, fake_provider, db
):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    first = await done_check(client, case, fake_provider, [])
    fake_provider.queue(summary())
    await run_once()
    assert (await client.post(f"/api/ds160/checks/{first['id']}/confirm")).status_code == 200

    # 确认之后又传了一份新的：状态回到核对中；新的确认后，表上的事实换成新的，材料的事实不重复
    r = await start(client, case)
    await db.refresh(case)
    assert case.status == CaseStatus.ds160_checking
    fields = [form_field("Work", "Start Date", "17 AUGUST 2026", "hire_date", "入职日期")]
    fake_provider.queue(extraction(fields), comparison([]), summary())
    await run_once()
    await run_once()
    r = await client.post(f"/api/ds160/checks/{r.json()['id']}/confirm")
    assert r.status_code == 200, r.text
    sheet = await get_latest_fact_sheet(db, case.id)
    assert (sheet.version, sheet.basis) == (3, FactBasis.ds160)
    assert [v.value for v in sheet.get("hire_date").values] == ["17 AUGUST 2026"]
    assert sheet.get("father_name") is None  # 上一份 DS-160 的栏目不留
    # 新表上没有的姓名，回到材料的说法
    assert sheet.get("name_en").values[0].sources[0].material_type == "passport"
    assert len([f for f in sheet.facts if f.key == "position"]) == 1


async def test_pdf_download(client, make_case, fake_provider):
    from io import BytesIO

    from pypdf import PdfReader

    case = await case_with_fact_sheet(client, make_case, fake_provider)
    r = await start(client, case)
    pending = await client.get(f"/api/ds160/checks/{r.json()['id']}/pdf")
    assert pending.status_code == 409
    fake_provider.queue(extraction(), comparison([HIRE_DIFF]))
    await run_once()
    await decide(client, r.json(), "d1", "materials")
    pdf = await client.get(f"/api/ds160/checks/{r.json()['id']}/pdf")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert "filename*=UTF-8''" in pdf.headers["content-disposition"]
    text = "".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
    assert "核对报告" in text and "以材料为准" in text and "修改清单" in text

    missing = await client.get(f"/api/ds160/checks/{uuid4()}")
    assert (missing.status_code, missing.json()["message"]) == (404, "核对记录不存在")


def test_inherit_tolerates_model_rewording_but_not_a_changed_value():
    """模型两次抄同一栏，标点或括号里的附注可能不同：仍算同一处差异；值变了就不沿用。"""
    from app.ds160.schemas import Diff, ModelDiff
    from app.ds160.service import number_and_inherit

    def found(key: str, value: str) -> ModelDiff:
        return ModelDiff(
            key=key, field=key, ds160_value=value, material_value="材料", kind="mismatch", note=""
        )

    previous = [
        Diff(**found("position", "BUSINESS DEVELOPMENT SPECIALIST.").model_dump(), id="d1",
             decision="ds160"),
        Diff(**found("stay_days", "22 DAYS").model_dump(), id="d2", decision="ds160"),
    ]  # fmt: skip
    again = number_and_inherit(
        [
            found("position", "Business Development Specialist（职责栏开头）"),
            found("stay_days", "2 DAYS"),
        ],
        previous,
    )
    assert (again[0].decision, again[0].inherited) == ("ds160", True)
    assert (again[1].decision, again[1].inherited) == (None, False)
