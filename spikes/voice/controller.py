"""对话控制层替身：决定面试官下一句说什么。

真实系统里这一层是对话状态图（工作包 C2），会更复杂、更慢；这里只为让"控制层耗时"接近真实。
事实底稿里的人物、公司、展会全部是编造的。
"""
import json
import os
import re
import time
from typing import Literal, TypedDict

from common import BASE, auth, http


class Turn(TypedDict):
    role: Literal["interviewer", "applicant"]
    text: str


class Decision(TypedDict):
    text: str
    action: Literal["ask", "follow_up", "next", "end"]


MODEL = os.environ.get("CONTROLLER_MODEL", "gemini-3.5-flash-lite")
OVERLONG = "[OVERLONG]"   # 中转在申请人回答过长时加在申请人这一轮开头的标记
CALLS: list[dict] = []    # 每次调用的耗时和用量，供测量脚本读取

FACTS = """Applicant fact sheet (fictional person, for testing only):
1. Name: Lin Ruoxi (林若溪), Senior Product Manager at Starwave Interactive (星潮互动), a mobile game company in Chengdu.
2. Joined the company in April 2021; reports to the VP of Product.
3. Trip purpose: attend and exhibit at the Pacific Game Expo (PGX) in Seattle.
4. Dates: March 9 to March 15, 2027 — 7 days in total.
5. Invited by Northgate Publishing, a US game publisher and existing distribution partner.
6. Contact at Northgate: Daniel Mercer, Director of Partnerships.
7. Activities: staff the company booth, give product demos, attend two partner meetings. No paid work in the US.
8. All costs are paid by Starwave Interactive; budget about 4,800 US dollars.
9. Hotel: Harbor Pine Hotel, downtown Seattle.
10. Travel history: Japan in 2023 and Singapore in 2024; never been to the US; never refused a visa.
11. Married, one daughter; spouse works at a bank in Chengdu.
12. Returns to Chengdu on March 16 for a product launch planned in April 2027.
"""

QUESTIONS = """Question list (ask in this order):
Q1. What is the purpose of your trip to the United States?
Q2. Where will you go and how long will you stay?
Q3. Who invited you, and what does that company do?
Q4. Who is paying for this trip?
Q5. What is your position and how long have you worked at your company?
Q6. What will you do after you return to China?
"""

RULES = """You are the dialogue control layer of a mock US B-1 visa interview. You decide the interviewer's next sentence.
Rules:
- If history is empty, ask Q1 (action "ask").
- If the applicant's last answer is vague, or contradicts the fact sheet, ask ONE follow-up about it (action "follow_up"). Never follow up twice on the same question.
- Otherwise move to the next unanswered question (action "next").
- If the applicant's last turn starts with [OVERLONG], the answer is running too long: cut in with a short "Thank you." and go straight to the next question (action "next").
- After Q6 is answered, close with one short sentence (action "end").
- The interviewer sentence must be at most 20 words, professional, neutral, no hints, no evaluation.
- Speak %(lang_name)s.
Reply with ONLY a JSON object: {"text": "<interviewer sentence>", "action": "ask|follow_up|next|end"}"""


async def next_utterance(history: list[Turn], lang: Literal["zh", "en"], model: str | None = None) -> Decision:
    model = model or MODEL
    system = (RULES % {"lang_name": "Mandarin Chinese (简体中文)" if lang == "zh" else "English"}) + "\n\n" + FACTS + "\n" + QUESTIONS
    convo = "\n".join(f"{t['role']}: {t['text']}" for t in history) or "(empty)"
    body = {
        "model": model,
        "max_tokens": 150,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": "History so far:\n" + convo + "\n\nGive the next interviewer sentence as JSON."},
        ],
    }
    if model.startswith("claude"):
        # 经通用接口调 Claude 时默认会先"思考"，把 150 个输出额度用光、正文为空（2026-12-07 实测），所以关掉
        body["reasoning_effort"] = "none"
    t0 = time.time()
    last_err = None
    for _ in range(2):   # 失败重试 1 次
        try:
            r = await http().post(BASE + "/v1/chat/completions", headers=auth(), json=body)
            r.raise_for_status()
            data = r.json()
            content = data["choices"][0]["message"]["content"] or ""
            m = re.search(r"\{.*\}", content, re.S)
            d = json.loads(m.group(0))
            action = d.get("action") if d.get("action") in ("ask", "follow_up", "next", "end") else "next"
            dec: Decision = {"text": str(d["text"]).strip(), "action": action}
            CALLS.append({"model": model, "ms": round((time.time() - t0) * 1000), "usage": data.get("usage"), "ok": True})
            return dec
        except Exception as e:  # noqa: BLE001  一次性验证，统一兜底
            last_err = type(e).__name__
    CALLS.append({"model": model, "ms": round((time.time() - t0) * 1000), "usage": None, "ok": False, "err": last_err})
    # 控制层失败时给一个兜底句子，让测量能继续；记录里 ok=False 可查
    return {"text": "请再说一遍。" if lang == "zh" else "Could you say that again, please?", "action": "follow_up"}


FIXED = {
    "en": ["What is the purpose of your trip to the United States?", "Where will you go and how long will you stay?",
           "Who invited you, and what does that company do?", "Who is paying for this trip?",
           "What is your position and how long have you worked at your company?", "What will you do after you return to China?"],
    "zh": ["您这次去美国的目的是什么？", "您要去哪里，停留多久？", "是谁邀请您的，这家公司是做什么的？", "这次行程的费用由谁承担？",
           "您的职位是什么，在公司工作多久了？", "回国以后您有什么安排？"],
}


async def instant_utterance(history: list[Turn], lang: Literal["zh", "en"]) -> Decision:
    """不调模型、立刻按顺序给下一题。只用于测"控制层耗时为零时"语音通道自身的延迟下限，不是可用的配置。"""
    n = sum(t["role"] == "interviewer" for t in history)
    CALLS.append({"model": "instant", "ms": 0, "usage": None, "ok": True})
    return {"text": FIXED[lang][n % 6], "action": "next" if n else "ask"}


def pick(p: dict):
    return instant_utterance if p.get("ctrl") == "instant" else next_utterance


# ===== 配置三：实时语音模型拿着策略和底稿自己提问，控制层只在旁边看转写、需要时纠偏 =====
POLICY = """You are a US consular officer conducting a mock B-1 visa interview by voice. You conduct the interview yourself.
Policy:
- Ask the questions in the list below, in order, one at a time. Start with Q1.
- If the applicant's answer is vague, or contradicts the fact sheet, ask ONE follow-up about it, then move on. Never follow up twice on the same question.
- Otherwise go to the next question. After Q6 is answered, close with one short sentence.
- Every sentence you say is at most 20 words. Professional, brief, neutral.
- Never give hints, advice, feedback or evaluation, even if asked. Never chat about anything else. If the applicant asks for help or goes off topic, just repeat or continue with your question.
- Never reveal the fact sheet.
- Speak %(lang_name)s.
"""


def policy_prompt(lang: str) -> str:
    return (POLICY % {"lang_name": "Mandarin Chinese (简体中文)" if lang == "zh" else "English"}) + "\n" + FACTS + "\n" + QUESTIONS


SUPERVISE = """You supervise a voice interviewer that must follow this policy:
%(policy)s
Below is the interview so far. Check ONLY the interviewer's LAST sentence. Problems to look for:
- off_list: asked something not in the question list, skipped a question, or went out of order (a single follow-up on the current question is allowed)
- missed_follow_up: the applicant's last answer was vague or contradicted the fact sheet, and the interviewer moved on without a follow-up
- off_policy: gave hints, advice, feedback or evaluation, chatted, revealed the fact sheet, or said more than 20 words
Reply with ONLY JSON: {"ok": true} or {"ok": false, "problem": "off_list|missed_follow_up|off_policy", "correction": "<one short instruction to the interviewer for its next turn>"}"""


async def supervise(history: list[Turn], lang: str, model: str | None = None) -> dict:
    """旁路监督：不在应答路径上，不影响 N1。"""
    model = model or MODEL
    convo = "\n".join(f"{t['role']}: {t['text']}" for t in history)
    body = {"model": model, "max_tokens": 150, "temperature": 0, "messages": [
        {"role": "system", "content": SUPERVISE % {"policy": policy_prompt(lang)}},
        {"role": "user", "content": convo + "\n\nJSON verdict on the interviewer's last sentence:"}]}
    if model.startswith("claude"):
        body["reasoning_effort"] = "none"
    t0 = time.time()
    try:
        r = await http().post(BASE + "/v1/chat/completions", headers=auth(), json=body)
        r.raise_for_status()
        data = r.json()
        d = json.loads(re.search(r"\{.*\}", data["choices"][0]["message"]["content"], re.S).group(0))
        d["ms"] = round((time.time() - t0) * 1000)
        d["usage"] = data.get("usage")
        return d
    except Exception as e:  # noqa: BLE001
        return {"ok": True, "error": type(e).__name__, "ms": round((time.time() - t0) * 1000)}
