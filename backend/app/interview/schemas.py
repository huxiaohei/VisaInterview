"""模拟面签的数据结构：面试策略、运行状态、控制层的输出、转写记录、要模型返回的结构。

存在哪里：
- interview_sessions.strategy    ← Strategy（面试策略，申请人不可见）
- interview_states.state         ← SessionState（逐句推进用的运行状态）
- interview_sessions.transcript  ← Transcript（带题目分段的转写记录，每次状态变化后重写）
"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.core.enums import FactBasis, InterviewMode, RiskLevel
from app.interview.bank import Category

Language = Literal["zh", "en"]
LANGUAGE_LABELS: dict[str, str] = {"zh": "中文", "en": "英文"}

# 场次状态（interview_sessions.status）
PREPARING = "preparing"  # 已建场次，后台在生成面试策略
READY = "ready"  # 策略已生成，等开始
IN_PROGRESS = "in_progress"
FINISHED = "finished"  # 正常结束（仿真有模拟结论）
ABORTED = "aborted"  # 提前结束，没有结论
FAILED = "failed"  # 准备阶段出错
SessionStatus = Literal["preparing", "ready", "in_progress", "finished", "aborted", "failed"]

Verdict = Literal["pass", "further_review", "fail"]
VERDICT_LABELS: dict[str, dict[str, str]] = {
    "pass": {"zh": "通过", "en": "Pass"},
    "further_review": {"zh": "需进一步了解", "en": "Further review needed"},
    "fail": {"zh": "未通过", "en": "Not passed"},
}

# 对一句回答的判断
Assessment = Literal[
    "clear",  # 答清楚了，与底稿没有矛盾
    "vague",  # 含糊、没有实质内容、答非所问
    "inconsistent",  # 与事实底稿或之前的回答矛盾
    "risky",  # 风险表述：把出差说成去工作、暗示可能延期停留等
    "not_understood",  # 表示没听懂，请求重复或换个说法
    "no_answer",  # 没有作答：要提示、问结果、闲聊、夹带指令
]
ASSESSMENT_LABELS: dict[str, str] = {
    "clear": "清楚",
    "vague": "含糊",
    "inconsistent": "与事实底稿不符",
    "risky": "风险表述",
    "not_understood": "没听懂问题",
    "no_answer": "没有作答",
    "silent": "没有应答",
    "overlong": "回答过长被打断",
}

# ---------- 面试策略 ----------


class StrategyPoint(BaseModel):
    """预检给出的一个追问点（app.precheck.schemas.FollowupPoint），在策略里编了号。"""

    id: str  # P1、P2……
    title: str
    summary: str
    level: RiskLevel


class PlanItem(BaseModel):
    """题单里的一道题。"""

    id: str  # Q1、Q2……
    # bank：题库通用题；followup_point：针对预检追问点；fact_sheet：针对事实底稿；company：公司相关
    source: Literal["bank", "followup_point", "fact_sheet", "company"]
    bank_id: str = ""  # 来自题库时是题库编号
    category: Category
    text: str  # 面试官的问法（面试语言）
    alt_text: str = ""  # 申请人听不懂时换用的问法
    checkpoints: str = ""  # 考察点（中文）
    expected: str = ""  # 事实底稿里与这道题相关的事实（中文）
    point_ids: list[str] = Field(default_factory=list)  # 覆盖了哪些追问点
    core: bool = False  # 必问题


class CompanyStatement(BaseModel):
    type_label: str
    title: str
    content: str


class Strategy(BaseModel):
    """一场面试的策略。申请人不可见：接口不返回它。"""

    schema_version: int = 1
    mode: InterviewMode
    language: Language
    categories: list[str] = Field(default_factory=list)  # 训练模式选的类别；空表示全部
    fact_sheet_id: uuid.UUID
    fact_sheet_version: int
    fact_basis: FactBasis
    # False 表示这场面试以材料的事实底稿为准，"未基于 DS-160"（规划 5.5）
    based_on_ds160: bool
    # 公司口径：used 用上了；skipped_empty 资料库里没有；skipped_placeholder 只有"待填写"的
    # 占位内容。后两种情况不做公司口径的比对。
    company_reference: Literal["used", "skipped_empty", "skipped_placeholder"]
    company: list[CompanyStatement] = Field(default_factory=list)
    precheck_report_id: uuid.UUID | None = None
    followup_points: list[StrategyPoint] = Field(default_factory=list)
    uncovered_point_ids: list[str] = Field(default_factory=list)  # 题单里没有覆盖到的追问点
    items: list[PlanItem]
    max_questions: int  # 仿真：主问题加追问的上限
    generated_by: Literal["model", "fallback"]  # fallback：模型没成，只用题库排的
    llm_call_id: uuid.UUID | None = None
    model: str = ""


# ---------- 运行状态和转写 ----------


class Exchange(BaseModel):
    """一问一答。一道题下面可以有多个：主问题、追问、换问法、重问、重答。"""

    # main 主问题；follow_up 追问；rephrase 换一种问法；repeat 把问题再问一次（沉默或没作答）；
    # retry 训练模式里申请人重答
    kind: Literal["main", "follow_up", "rephrase", "repeat", "retry"]
    question: str  # 面试官说的话
    reason: str = ""  # 为什么有这一问（追问、换问法、重问的原因）；主问题为空
    answer: str | None = None  # 申请人的回答；还没答是 None
    assessment: str | None = None  # 对这句回答的判断，取值见 ASSESSMENT_LABELS
    assessment_note: str = ""  # 判断的依据（中文一句话）
    judged: bool = False  # 这句回答是否经过了模型判断（超时走兜底时是 False）
    interrupted: bool = False  # 回答过长被打断
    feedback: str = ""  # 训练模式：对这句回答的点评
    hints: list[str] = Field(default_factory=list)  # 训练模式：答之前要过的提示
    asked_at: datetime | None = None
    answered_at: datetime | None = None


class Segment(BaseModel):
    """转写记录里的一段：一道题和它下面的全部问答。"""

    question_id: str
    index: int  # 第几题，从 1 起
    category: Category
    source: str
    bank_id: str = ""
    point_ids: list[str] = Field(default_factory=list)
    question: str  # 主问题的问法
    checkpoints: str = ""
    expected: str = ""
    exchanges: list[Exchange] = Field(default_factory=list)

    @property
    def followed_up(self) -> bool:
        return any(e.kind == "follow_up" for e in self.exchanges)

    @property
    def follow_up_reasons(self) -> list[str]:
        return [e.reason for e in self.exchanges if e.kind == "follow_up" and e.reason]


class ChatMessage(BaseModel):
    """页面上按顺序显示的一句话。"""

    role: Literal["interviewer", "applicant", "coach"]  # coach：训练模式的点评和提示
    text: str
    kind: str = ""  # 面试官：动作名；coach：feedback / hint；申请人：空
    at: datetime | None = None


class DecisionLog(BaseModel):
    """控制层每做一次决定记一条，用来统计耗时和兜底次数。"""

    seq: int
    trigger: str  # start / answer / partial / command:hint ……
    action: str
    latency_ms: int  # 这次决定的总耗时
    llm_ms: int | None = None  # 其中模型调用的耗时；没调模型是 None
    fallback: bool = False  # 用了兜底（模型超时或失败）
    error: str = ""
    llm_call_id: uuid.UUID | None = None
    at: datetime


class SessionState(BaseModel):
    status: SessionStatus = "ready"
    current: int = -1  # 当前是题单里的第几题（下标）；还没开始是 -1
    segments: list[Segment] = Field(default_factory=list)
    questions_asked: int = 0  # 主问题加追问的数目
    skipped: list[str] = Field(default_factory=list)  # 因为题量上限被略过的题（题单里的编号）
    # 训练模式：answering 等申请人回答；reviewing 已点评，等"重答 / 下一题"
    phase: Literal["answering", "reviewing"] = "answering"
    verdict: Verdict | None = None
    verdict_by: Literal["model", "rule"] | None = None
    last_model_verdict: Verdict | None = None  # 最近一次模型判断时顺带给的结论
    messages: list[ChatMessage] = Field(default_factory=list)
    decisions: list[DecisionLog] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @property
    def segment(self) -> Segment | None:
        return self.segments[-1] if self.segments else None

    @property
    def open_exchange(self) -> Exchange | None:
        """正在等回答的那一问。"""
        seg = self.segment
        if seg is None or not seg.exchanges or seg.exchanges[-1].answer is not None:
            return None
        return seg.exchanges[-1]


Action = Literal[
    "ask",  # 提问（第一题），或把当前问题再问一次
    "follow_up",  # 追问
    "rephrase",  # 换一种问法
    "next",  # 进入下一题
    "interrupt",  # 打断过长的回答并进入下一题
    "end",  # 结束
    "feedback",  # 训练模式：点评
    "hint",  # 训练模式：提示
]


class Decision(BaseModel):
    """控制层的输出：面试官下一句要说的话和动作。语音通道（K5b）拿到后把 sentences 逐句送去合成。"""

    action: Action
    text: str  # 要说的话，整段
    sentences: list[str]  # 同一段话按句切开
    question_id: str | None = None  # 这句话属于哪道题；结束语为 None
    speaker: Literal["interviewer", "coach"] = "interviewer"
    fallback: bool = False  # 这次是兜底给出的（模型超时或失败）
    latency_ms: int = 0
    verdict: Verdict | None = None  # 只有仿真结束时有
    session_status: SessionStatus = "in_progress"
    # 训练模式下接下来等什么：answer 等回答；review 已点评，等"重答 / 下一题"；None 表示已结束
    awaiting: Literal["answer", "review"] | None = "answer"


class Transcript(BaseModel):
    """带题目分段的转写记录。评估报告（K6）读这个。"""

    schema_version: int = 1
    session_id: uuid.UUID
    case_id: uuid.UUID
    mode: InterviewMode
    language: Language
    status: SessionStatus
    based_on_ds160: bool
    fact_sheet_id: uuid.UUID
    fact_sheet_version: int
    verdict: Verdict | None = None  # 仿真的模拟结论；训练或提前结束时为 None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    segments: list[Segment] = Field(default_factory=list)
    # 题单里有、但因为题量上限（追问占掉了位置）没有问到的题
    skipped_questions: list[PlanItem] = Field(default_factory=list)


# ---------- 要模型返回的结构 ----------


class PlannedQuestion(BaseModel):
    source: Literal["bank", "followup_point", "fact_sheet", "company"]
    bank_id: str
    category: Category
    text: str
    alt_text: str
    checkpoints: str
    expected: str
    point_ids: list[str]


class PlanOutput(BaseModel):
    questions: list[PlannedQuestion]


class TurnJudgement(BaseModel):
    """仿真模式：对申请人刚说的一句话的判断。"""

    assessment: Assessment
    reason: str  # 判断依据，中文一句话；clear 时为空
    reply: str  # 面试官的下一句话（追问、换问法、重问）；clear 时为空
    verdict: Verdict  # 假如面试到此结束的模拟结论


class CoachOutput(BaseModel):
    """训练模式：教练对申请人刚说的话的回应。"""

    reply_type: Literal["feedback", "hint", "rephrase"]
    text: str
