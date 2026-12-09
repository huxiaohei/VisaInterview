"""模拟面签的接口：文字版页面用的那几个。策略和判断不经接口外泄。"""

from app.core.jobs import run_once
from tests.interview.helpers import add_fact_sheet, coach, judgement


async def _create(client, case, **body):
    r = await client.post(
        "/api/interview/sessions",
        json={"case_id": str(case.id), "mode": "simulation", "language": "zh", **body},
    )
    assert r.status_code == 201, r.text
    return r.json()


async def test_simulation_over_http(db, make_case, client, fake_provider):
    case = await make_case()
    await add_fact_sheet(db, case)
    created = await _create(client, case)
    assert created["status"] == "preparing" and created["messages"] == []
    assert created["based_on_ds160"] is None and created["awaiting"] is None
    sid = created["id"]
    # 还没准备好就开始：409
    r = await client.post(f"/api/interview/sessions/{sid}/start")
    assert r.status_code == 409 and "准备中" in r.json()["message"]
    assert await run_once() is True
    r = await client.get(f"/api/interview/sessions/{sid}")
    assert r.json()["status"] == "ready" and r.json()["based_on_ds160"] is False

    r = await client.post(f"/api/interview/sessions/{sid}/answer", json={"text": "你好"})
    assert r.status_code == 409 and "还没有开始" in r.json()["message"]
    r = await client.post(f"/api/interview/sessions/{sid}/start")
    body = r.json()
    assert body["status"] == "in_progress" and body["awaiting"] == "answer"
    assert body["messages"] == [{"role": "interviewer", "text": "你这次去美国做什么？", "kind": ""}]
    r = await client.post(f"/api/interview/sessions/{sid}/start")
    assert r.status_code == 409

    fake_provider.queue(judgement("vague", "具体做什么？", "内部原因：太笼统", "further_review"))
    r = await client.post(f"/api/interview/sessions/{sid}/answer", json={"text": "出差。"})
    body = r.json()
    assert [m["text"] for m in body["messages"][1:]] == ["出差。", "具体做什么？"]
    # 仿真模式：不透露这句是追问，也不透露判断、原因、考察点、策略
    assert all(m["kind"] == "" for m in body["messages"])
    assert "内部原因" not in r.text and "checkpoints" not in r.text and "strategy" not in r.text
    assert body["question_count"] == 1 and body["verdict"] is None

    r = await client.post(
        f"/api/interview/sessions/{sid}/partial", json={"text": "我想想", "elapsed_seconds": 2}
    )
    assert r.json()["interrupted"] is False
    r = await client.post(
        f"/api/interview/sessions/{sid}/partial", json={"text": "嗯" * 300, "elapsed_seconds": 2}
    )
    assert r.json()["interrupted"] is True
    assert r.json()["session"]["messages"][-1]["text"].startswith("谢谢。")

    for _ in range(12):
        r = await client.post(f"/api/interview/sessions/{sid}/answer", json={"text": "好的。"})
        if r.json()["status"] == "finished":
            break
    body = r.json()
    assert body["verdict"] == "pass" and body["awaiting"] is None
    assert "本次模拟的结论：通过。" in body["messages"][-1]["text"]

    r = await client.get("/api/interview/sessions", params={"case_id": str(case.id)})
    listing = r.json()
    assert listing["total"] == 1 and listing["items"][0]["verdict"] == "pass"
    assert "messages" not in listing["items"][0]
    r = await client.get(
        "/api/interview/sessions", params={"case_id": "00000000-0000-0000-0000-000000000001"}
    )
    assert r.status_code == 404
    r = await client.get("/api/interview/sessions/00000000-0000-0000-0000-000000000001")
    assert r.status_code == 404


async def test_training_over_http(db, make_case, client, fake_provider):
    case = await make_case()
    await add_fact_sheet(db, case)
    r = await client.get("/api/interview/options")
    keys = [c["key"] for c in r.json()["categories"]]
    assert len(keys) == 9 and keys[0] == "purpose" and keys[-1] == "case_followup"
    assert r.json()["categories"][-1]["label"] == "个案追问"

    created = await _create(client, case, mode="training", language="en", categories=["work"])
    assert created["categories"] == ["work"]
    sid = created["id"]
    await run_once()
    r = await client.post(f"/api/interview/sessions/{sid}/start")
    assert r.json()["messages"][0]["text"] == "Where do you work, and what is your position?"
    fake_provider.queue(coach("feedback", "点评：职位要和底稿一致。"))
    r = await client.post(f"/api/interview/sessions/{sid}/answer", json={"text": "I am a manager."})
    body = r.json()
    assert body["awaiting"] == "review"
    assert body["messages"][-1] == {
        "role": "coach",
        "text": "点评：职位要和底稿一致。",
        "kind": "feedback",
    }
    fake_provider.queue(coach("hint", "提示：说出公司名和职位。"))
    r = await client.post(f"/api/interview/sessions/{sid}/command", json={"command": "hint"})
    assert r.json()["messages"][-1]["kind"] == "hint" and r.json()["awaiting"] == "answer"
    r = await client.post(f"/api/interview/sessions/{sid}/command", json={"command": "nope"})
    assert r.status_code == 422
    r = await client.post(f"/api/interview/sessions/{sid}/command", json={"command": "end"})
    assert r.json()["status"] == "finished" and r.json()["verdict"] is None
