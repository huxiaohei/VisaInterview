"""模拟面签测试共用的小工具。人物和公司都是编造的。"""

import json
import uuid

from app.core.db import utcnow
from app.core.domain_models import FactSheet, InterviewSession
from app.core.enums import FactBasis, InterviewMode
from app.core.jobs import run_once
from app.interview import service
from app.llm.providers import ProviderResult

PASSPORT_NO = "EJ5512087"


def fact(key, label, *values, group="出行", kind="exact"):
    """values 的每一项是（值，出自哪类材料）。给了多项就是材料间取值不同。"""
    return {
        "key": key,
        "label": label,
        "group": group,
        "kind": kind,
        "conflict": len(values) > 1,
        "values": [
            {
                "value": value,
                "sources": [
                    {
                        "material_id": str(uuid.uuid4()),
                        "material_type": "info_form",
                        "material_label": source,
                        "material_version": 1,
                        "filename": f"{source}.pdf",
                        "field_key": key,
                        "field_label": label,
                        "value": value,
                        "evidence": "",
                    }
                ],
            }
            for value, source in values
        ],
    }


FACTS = [
    fact("name_zh", "中文姓名", ("赵一宁", "护照信息页"), group="身份"),
    fact("passport_no", "护照号", (PASSPORT_NO, "护照信息页"), group="身份"),
    fact("position", "职位", ("商务拓展专员", "在职证明"), group="在职"),
    fact("stay_days", "停留天数", ("15", "信息采集表"), ("5", "邀请函")),
    fact(
        "trip_purpose", "出行目的", ("拜访合作方，洽谈联合发行合作", "派遣函"), kind="descriptive"
    ),
    fact(
        "visa_refusal_history",
        "拒签史",
        ("2024 年 6 月申请美国 B1/B2 被拒", "信息采集表"),
        group="出行和签证记录",
        kind="descriptive",
    ),
    fact("has_stamp", "是否盖章", ("否", "在职证明"), group="文件形式", kind="per_document"),
]


async def add_fact_sheet(db, case, *, basis=FactBasis.materials, facts=None) -> FactSheet:
    sheet = FactSheet(
        case_id=case.id,
        version=1,
        basis=basis,
        facts={"schema_version": 1, "facts": facts or FACTS, "materials": []},
        confirmed_at=utcnow(),
    )
    db.add(sheet)
    await db.flush()
    return sheet


def reply(data: dict) -> ProviderResult:
    return ProviderResult(
        text=json.dumps(data, ensure_ascii=False), input_tokens=10, output_tokens=10
    )


def judgement(assessment="clear", reply_text="", reason="", verdict="pass") -> ProviderResult:
    """假模型对一句回答的判断（仿真模式）。字段顺序和提示词要求的一致。"""
    return reply(
        {"assessment": assessment, "reply": reply_text, "verdict": verdict, "reason": reason}
    )


def judgement_stream(
    assessment="clear", reply_text="", reason="", verdict="pass", *, pause=0.0, tail=None
):
    """流式的判断：assessment 和 reply 先出来，停 pause 秒，再出 verdict 和 reason
    （tail 给了就换成它：一个异常，或别的文字）。"""
    from app.llm.providers import FakeStream

    head = json.dumps({"assessment": assessment, "reply": reply_text}, ensure_ascii=False)[:-1]
    rest = json.dumps({"verdict": verdict, "reason": reason}, ensure_ascii=False)[1:]
    half = len(head) // 2
    return FakeStream([head[:half], head[half:], ", ", float(pause), tail or rest])


def coach(reply_type="feedback", text="点评内容") -> ProviderResult:
    return reply({"reply_type": reply_type, "text": text})


def planned(source="bank", bank_id="", category="purpose", text="", point_ids=(), **kw) -> dict:
    return {
        "source": source,
        "bank_id": bank_id,
        "category": category,
        "text": text,
        "alt_text": kw.get("alt_text", ""),
        "checkpoints": kw.get("checkpoints", ""),
        "expected": kw.get("expected", ""),
        "point_ids": list(point_ids),
    }


async def new_session(
    db, case, *, mode=InterviewMode.simulation, language="zh", categories=None, started=True
) -> InterviewSession:
    """建一场面试并跑完准备任务（假模型此时排在队首的回复会被当作题单）。"""
    session = await service.create_session(db, case.id, mode, language, categories)
    assert await run_once() is True
    await db.refresh(session)
    if started:
        await service.start_interview(db, session.id)
        await db.refresh(session)
    return session


def user_text(call: dict) -> str:
    return call["messages"][0].parts[0].text
