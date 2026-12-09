"""把 evals/fixtures/ 里的一套假个案灌进正在运行的系统：建个案、上传全部材料、等识别完成、
逐份确认、生成事实底稿。给各工作包做真实模型验收时省掉手工上传。

先在仓库根目录用真实模型把系统跑起来（LLM_PROVIDER=anthropic make dev），然后另开一个终端：

    cd backend && uv run python ../evals/seed_case.py a      # 个案 A（齐全且一致）
    cd backend && uv run python ../evals/seed_case.py b      # 个案 B（埋了问题）
    cd backend && uv run python ../evals/seed_case.py b --precheck   # 灌完接着发起预检并等它完成

确认这一步是"模型抽出什么就确认什么"，没有人工修正；真实使用时这一步是人逐项看过的。
后端不在 http://localhost:8000 时用 --api 指定。
"""

import argparse
import mimetypes
import sys
import time
from pathlib import Path

import httpx

FIXTURES = Path(__file__).parent / "fixtures"

# 建个案时填的内容，见 fixtures/README.md"建个案时填什么"
CASES = {
    "a": {
        "dir": "case-a-complete",
        "case": {
            "applicant_name": "陈明远",
            "applicant_department": "海外市场部",
            "applicant_position": "海外市场经理",
            "purposes": ["exhibition_or_conference", "partner_visit"],
            "planned_start": "2027-03-14",
            "planned_end": "2027-03-21",
            "is_first_time": True,
            "interview_city": "广州",
        },
    },
    "b": {
        "dir": "case-b-problems",
        "case": {
            "applicant_name": "林晓雯",
            "applicant_department": "商务拓展部",
            "applicant_position": "商务拓展专员",
            "purposes": ["partner_visit"],
            "planned_start": "2027-03-14",
            "planned_end": "2027-04-04",
            "is_first_time": False,
            "interview_city": "广州",
        },
    },
}

_EXTRA_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def _check(r: httpx.Response) -> dict:
    if r.status_code >= 400:
        sys.exit(f"接口报错 {r.status_code}：{r.text}")
    return r.json()


def _wait(what: str, poll, done, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        data = poll()
        if done(data):
            return data
        if time.monotonic() > deadline:
            sys.exit(f"等{what}超时（{int(timeout)} 秒）。后台任务进程在跑吗？")
        time.sleep(3)


def seed(api: httpx.Client, key: str) -> str:
    spec = CASES[key]
    case = _check(api.post("/api/cases", json=spec["case"]))
    case_id = case["id"]
    print(f"个案 {case['applicant_name']}：{case_id}")

    files = sorted(p for p in (FIXTURES / spec["dir"]).iterdir() if p.is_file())
    for path in files:
        ctype = _EXTRA_TYPES.get(path.suffix) or mimetypes.guess_type(path.name)[0]
        uploaded = _check(
            api.post(
                "/api/files",
                files={"file": (path.name, path.read_bytes(), ctype)},
                data={"case_id": case_id},
            )
        )
        _check(api.post("/api/materials", json={"case_id": case_id, "file_id": uploaded["id"]}))
        print(f"  已上传 {path.name}")

    print("  等材料识别完成……")
    materials = _wait(
        "材料识别",
        lambda: _check(api.get("/api/materials", params={"case_id": case_id}))["items"],
        lambda items: all(m["status"] != "processing" for m in items),
        timeout=900,
    )
    for m in materials:
        if m["status"] != "ready":
            sys.exit(f"  《{m['file']['filename']}》识别失败：{m.get('error')}")
        _check(api.post(f"/api/materials/{m['id']}/confirm"))
        print(f"  已确认 {m['type_label']}《{m['file']['filename']}》")

    sheet = _check(api.post("/api/facts", json={"case_id": case_id}))
    print(f"  事实底稿第 {sheet['version']} 版，{len(sheet['facts'])} 条事实")
    return case_id


def precheck(api: httpx.Client, case_id: str) -> None:
    report = _check(api.post("/api/precheck/reports", json={"case_id": case_id}))
    print("  预检进行中……")
    report = _wait(
        "预检",
        lambda: _check(api.get(f"/api/precheck/reports/{report['id']}")),
        lambda r: r["status"] != "pending",
        timeout=900,
    )
    print(f"  预检{'完成' if report['status'] == 'done' else '失败：' + str(report['error'])}")
    print(f"  页面：/cases/{case_id}/precheck")


def main() -> None:
    parser = argparse.ArgumentParser(description="把一套假个案灌进正在运行的系统")
    parser.add_argument("case", choices=sorted(CASES), help="a：齐全且一致；b：埋了问题")
    parser.add_argument("--api", default="http://localhost:8000", help="后端地址")
    parser.add_argument("--precheck", action="store_true", help="灌完接着发起预检并等它完成")
    args = parser.parse_args()
    with httpx.Client(base_url=args.api, timeout=60) as api:
        case_id = seed(api, args.case)
        if args.precheck:
            precheck(api, case_id)


if __name__ == "__main__":
    main()
