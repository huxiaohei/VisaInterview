import sys

from app.modules import discover


async def test_health(client):
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_unknown_route_uses_error_format(client):
    r = await client.get("/api/nope")
    assert r.status_code == 404
    assert set(r.json()) == {"code", "message"}


async def test_validation_error_uses_error_format(client):
    r = await client.post("/api/example/runs", json={})
    assert r.status_code == 422
    assert set(r.json()) == {"code", "message"}


def _make_package(tmp_path, monkeypatch, name="tmp_app"):
    root = tmp_path / name
    for sub, files in {
        "sample": {"router.py": "from fastapi import APIRouter\nrouter = APIRouter()\n"},
        "withjobs": {"jobs.py": "LOADED = True\n"},
        "plain": {"util.py": "x = 1\n"},
        "notrouter": {"router.py": "router = 'not a router'\n"},
    }.items():
        (root / sub).mkdir(parents=True)
        (root / sub / "__init__.py").write_text("")
        for fname, body in files.items():
            (root / sub / fname).write_text(body)
    (root / "__init__.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path))
    return name


def test_discover_finds_module_with_router(tmp_path, monkeypatch):
    # 在临时包里放一个带 router.py 的子包，discover 应返回它的名字
    name = _make_package(tmp_path, monkeypatch)
    found = discover(package=name)
    assert "sample" in found
    assert "withjobs" in found and f"{name}.withjobs.jobs" in sys.modules
    assert "plain" not in found


def test_routers_only_returns_real_api_routers(tmp_path, monkeypatch):
    from app.modules import routers

    name = _make_package(tmp_path, monkeypatch, "tmp_app2")
    assert len(routers(package=name)) == 1


async def test_no_login_is_needed_and_auth_endpoints_are_gone(client):
    assert (await client.get("/api/notifications")).status_code == 200
    for path in ("/api/auth/me", "/api/users"):
        assert (await client.get(path)).status_code == 404
