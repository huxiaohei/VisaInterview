# W0 地基 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建好 VisaInterview 的仓库骨架和所有功能模块共用的部分，使后续每个功能会话只需在自己的目录里写代码。

**Architecture:** 单一仓库，`backend/` 是 FastAPI 应用，`frontend/` 是 React 单页应用。后端各模块放在 `backend/app/<模块>/`，启动时自动发现并注册它们的路由、数据表和后台任务；前端各模块放在 `frontend/src/features/<模块>/`，自动汇总路由和导航。模型调用、文件、后台任务、通知、权限检查各有一个唯一入口。

**Tech Stack:** Python 3.12（uv 管理）、FastAPI、SQLAlchemy 2（异步，asyncpg）、Alembic、PostgreSQL 16（开发用 docker compose）、pytest、ruff；Node 26、npm、Vite、React、TypeScript、Ant Design 5、React Router、TanStack Query、vitest。

**Spec:** [开发规划](../specs/2026-12-07-visainterview-dev-plan-design.md)，需求见 PRD（不随仓库公开）。执行前两份都要读。

## Global Constraints

- 仓库根目录是 `/Users/liuhu/Documents/github/VisaInterview`。目前只有 `docs/`，没有 git，本计划第一步初始化。
- 界面文字、接口返回的错误信息一律中文。代码标识符用英文。
- 三种角色，值固定为 `applicant`、`specialist`、`admin`。
- 权限：申请人只能访问自己的个案及其文件；签证专员可访问全部；系统管理员不能访问个案内容。
- 申请人访问别人的个案或文件返回 404（不暴露是否存在）；管理员访问个案内容返回 403。
- 任何模块不得直接调用模型供应商的 SDK，只能调 `app.llm.gateway.complete`。
- 任何模块不得自己发提醒，只能调 `app.core.notify.notify`。
- 上传文件类型限 PDF、JPG、PNG、Word（.doc/.docx）、Excel（.xls/.xlsx），单文件不超过 20MB。
- 知识类表（政策条目、题目）带 `country`、`visa_type` 两列，默认值 `US`、`B1`。
- 枚举在数据库里存文本，不用 PostgreSQL 的 enum 类型。主键一律 UUID。
- 本机有 Docker、uv、Node 26、npm、git；没有 pnpm，没有本地 psql。
- 不部署、不做 S3 存储、不做存储加密、不做知情同意和数据保留（那些属于 E1、E2）。
- 涉及 Anthropic SDK 的用法、模型 ID、价格，先加载 `claude-api` skill 查，不凭记忆写。

## Review Focus

1. 申请人把别人的个案 ID 或文件 ID 填进地址：应返回 404，且不留下可区分"存在"与"不存在"的差别。（Task 4、Task 5）
2. 后台任务处理函数抛异常，或 worker 在任务中途被杀：任务应重试，最多 3 次，之后标为失败并保留错误信息；不能永远停在"运行中"。（Task 6）
3. 模型服务超时、报错，或返回的内容不符合要求的结构：网关重试 1 次后抛 `LLMError`，这次调用仍然记入 `llm_calls`。（Task 8）
4. 上传超过 20MB、不允许的类型、文件名带 `../` 或中文：前两种返回 413 和 415 并给中文提示；后两种正常保存且不会写到存储目录之外。（Task 5）
5. 邮件服务没配置或连不上：站内通知照常生成，调用方不报错。（Task 7）

---

## File Structure

```
.gitignore
Makefile                         dev / test / lint / migrate / api-types
docker-compose.yml               只有 postgres
CLAUDE.md                        给后续会话的开发约定
backend/
  pyproject.toml
  alembic.ini
  migrations/
  app/
    main.py                      创建应用，调用模块发现
    modules.py                   自动发现各模块的 router / models / jobs
    worker.py                    后台任务进程入口
    cli.py                       create-admin
    core/
      config.py                  Settings
      db.py                      Base、mixin、会话
      enums.py                   全部枚举
      models.py                  users sessions audit_logs files jobs notifications llm_calls consents
      domain_models.py           PRD 第 9 章的业务表
      auth.py                    密码、AuthProvider、current_user、require_role
      access.py                  load_case_for、audit
      storage.py                 Storage、LocalStorage
      files.py                   save_upload、read_file、delete_file
      jobs.py                    job、enqueue、run_once
      notify.py                  notify
      errors.py                  统一错误格式
      router.py                  /api/auth /api/users /api/files /api/notifications
    llm/
      gateway.py                 LLMRequest、LLMResponse、complete
      providers.py               LLMProvider、AnthropicProvider、FakeProvider
      redact.py                  redact、restore
      constraints.py             AI_CONSTRAINTS、CONSTRAINTS_VERSION
      pricing.py                 PRICES、cost_usd
    example/                     示范模块，后续会话照着写
      models.py  router.py  jobs.py
  tests/
    conftest.py                  测试库、client、make_user、login_as
    core/  llm/  example/
frontend/
  package.json  vite.config.ts  tsconfig.json
  src/
    main.tsx
    api/client.ts                fetch 封装，401 时跳登录
    api/schema.d.ts              由 make api-types 生成
    app/
      App.tsx  router.tsx  features.ts
      auth/AuthContext.tsx  auth/LoginPage.tsx  auth/RequireAuth.tsx
      layout/AppLayout.tsx  layout/NotificationBell.tsx
      home/HomePage.tsx
      users/UsersPage.tsx
    features/
      example/index.ts  example/ExamplePage.tsx
```

---

### Task 1: 仓库、后端空壳、模块自动发现

**Files:**
- Create: `.gitignore`、`Makefile`、`docker-compose.yml`
- Create: `backend/pyproject.toml`、`backend/app/main.py`、`backend/app/modules.py`、`backend/app/core/config.py`、`backend/app/core/errors.py`
- Test: `backend/tests/conftest.py`、`backend/tests/core/test_app.py`

**Interfaces:**
- Produces:
  - `app.core.config.get_settings() -> Settings`，字段：`DATABASE_URL`、`STORAGE_DIR="./var/storage"`、`SESSION_TTL_HOURS=12`、`MAX_UPLOAD_MB=20`、`SMTP_HOST=""`、`SMTP_PORT=587`、`SMTP_USER=""`、`SMTP_PASSWORD=""`、`SMTP_FROM=""`、`LLM_PROVIDER="fake"`、`ANTHROPIC_API_KEY=""`、`LLM_DEFAULT_MODEL`、`LLM_STRONG_MODEL`。从环境变量和 `backend/.env` 读。
  - `app.main.create_app() -> FastAPI`
  - `app.modules.discover() -> list[str]`：遍历 `app/` 下每个子包，存在 `models.py` 就导入，存在 `jobs.py` 就导入，存在 `router.py` 且有名为 `router` 的 `APIRouter` 就由 `create_app` 挂到 `/api` 下。返回已发现的模块名。
  - `app.core.errors.AppError(status_code: int, code: str, message: str)`；所有错误响应体为 `{"code": str, "message": str}`。
  - `make dev`（起数据库和后端 8000；前端 5173 在 Task 9 接上）、`make test`、`make lint`、`make migrate`。

- [ ] **Step 1: 初始化仓库**

`git init`，分支名 `main`。`.gitignore` 包含 `.env`、`var/`、`node_modules/`、`__pycache__/`、`.venv/`、`dist/`、`.DS_Store`。把现有 `docs/` 作为第一个提交。

- [ ] **Step 2: 后端工程与数据库容器**

`cd backend && uv init --python 3.12`，加依赖 fastapi、uvicorn、sqlalchemy[asyncio]、asyncpg、alembic、pydantic-settings、python-multipart、argon2-cffi、aiosmtplib、anthropic；开发依赖 pytest、pytest-asyncio、httpx、ruff。`docker-compose.yml` 起 `postgres:16`，建两个库 `visainterview` 和 `visainterview_test`。

- [ ] **Step 3: 写失败的测试**

```python
# backend/tests/core/test_app.py
async def test_health(client):
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}

async def test_unknown_route_uses_error_format(client):
    r = await client.get("/api/nope")
    assert r.status_code == 404
    assert set(r.json()) == {"code", "message"}

def test_discover_finds_module_with_router(tmp_path, monkeypatch):
    # 在临时包里放一个带 router.py 的子包，discover 应返回它的名字
    ...
    assert "sample" in discover(package="tmp_app")
```

`conftest.py` 提供 `client`（httpx `AsyncClient` 接 `create_app()`）。`discover` 接受可选参数 `package: str = "app"` 以便测试。

- [ ] **Step 4: 运行，确认失败**

Run: `cd backend && uv run pytest tests/core/test_app.py -v`
Expected: FAIL，`app.main` 不存在。

- [ ] **Step 5: 实现 `config.py`、`errors.py`、`modules.py`、`main.py`**

- [ ] **Step 6: 运行，确认通过；`make lint` 无报错**

- [ ] **Step 7: Commit**

`git commit -m "chore: 仓库骨架、后端空壳、模块自动发现"`

---

### Task 2: 数据库基础与核心表

**Files:**
- Create: `backend/app/core/db.py`、`backend/app/core/enums.py`、`backend/app/core/models.py`、`backend/alembic.ini`、`backend/migrations/`
- Modify: `backend/tests/conftest.py`
- Test: `backend/tests/core/test_models.py`

**Interfaces:**
- Produces:
  - `app.core.db.Base`；`IdMixin`（`id: UUID` 主键，默认 `uuid4`）；`TimestampMixin`（`created_at`、`updated_at`，带时区）。
  - `get_db() -> AsyncIterator[AsyncSession]`（FastAPI 依赖）；`session_scope() -> AsyncContextManager[AsyncSession]`（worker 和脚本用）。
  - `app.core.enums`：`Role(applicant, specialist, admin)`、`JobStatus(pending, running, done, failed)`。
  - `app.core.models` 中的表：

| 表 | 列（除 id 和时间戳外） |
|---|---|
| `users` | `email` 唯一、`password_hash`、`name`、`department`、`position`、`role`、`is_active` 默认 true |
| `sessions` | `token_hash` 唯一、`user_id`、`expires_at` |
| `consents` | `user_id`、`version`、`signed_at` |
| `audit_logs` | `actor_id`、`action`、`object_type`、`object_id`、`case_id` 可空、`detail` jsonb |
| `files` | `storage_key`、`filename`、`content_type`、`size`、`sha256`、`uploaded_by`、`case_id` 可空 |
| `jobs` | `name`、`payload` jsonb、`status`、`attempts` 默认 0、`run_after`、`started_at` 可空、`last_error` 可空、`case_id` 可空 |
| `notifications` | `user_id`、`kind`、`title`、`body`、`link` 可空、`case_id` 可空、`read_at` 可空 |
| `llm_calls` | `case_id` 可空、`purpose`、`provider`、`model`、`constraints_version`、`input_tokens`、`output_tokens`、`cost_usd` numeric、`duration_ms`、`ok` bool、`error` 可空 |

  - `app.core.db.utcnow() -> datetime`：全系统取当前时间的唯一入口，测试里可替换。
  - 测试夹具：`db`、`make_user(role: Role = Role.applicant, password: str = "pw-123456", **kw) -> User`、`settings`（可在单个测试里改配置）、`freeze_time`（替换 `utcnow`，有 `tick(**timedelta 参数)`）。
  - 测试之间的隔离方式：每个测试结束后清空所有表，**不用**"包在一个事务里再回滚"。原因：后台任务和模型网关各自开独立的数据库会话并提交，包在外层事务里它们看不到数据。
  - 后面各 Task 的测试里出现的其他夹具和小工具（`tmp_storage`、`fake_provider`、`broken_smtp`、`count_jobs`、`latest_job`、`PDF_BYTES`、`NEW_USER`），由第一次用到它的 Task 加进 `conftest.py`，名字照测试里写的。
  - Alembic 的 `env.py` 调 `app.modules.discover()` 后取 `Base.metadata`，这样各模块的表都能被 `--autogenerate` 看到。

- [ ] **Step 1: 写失败的测试**

```python
async def test_user_roundtrip(db, make_user):
    u = await make_user(role=Role.specialist, email="s@example.com")
    got = await db.get(User, u.id)
    assert got.role == Role.specialist and got.is_active is True

async def test_email_unique(db, make_user):
    await make_user(email="a@example.com")
    with pytest.raises(IntegrityError):
        await make_user(email="a@example.com")

def test_migrations_match_models():
    # alembic upgrade head 之后，autogenerate 应产生空差异
    assert autogenerate_diff() == []
```

- [ ] **Step 2: 运行，确认失败**

Run: `uv run pytest tests/core/test_models.py -v`
Expected: FAIL，`app.core.db` 不存在。

- [ ] **Step 3: 实现 `db.py`、`enums.py`、`models.py`，初始化 Alembic，生成第一份迁移**

测试库在会话开始时执行 `alembic upgrade head`，不用 `create_all`，这样迁移本身也被测到。

- [ ] **Step 4: 运行，确认通过**

- [ ] **Step 5: Commit**

`git commit -m "feat: 数据库基础与核心表"`

---

### Task 3: 账号与登录

**Files:**
- Create: `backend/app/core/auth.py`、`backend/app/core/router.py`、`backend/app/cli.py`
- Modify: `backend/tests/conftest.py`
- Test: `backend/tests/core/test_auth.py`

**Interfaces:**
- Consumes: `get_db`、`User`、`Session`、`Role`、`AppError`
- Produces:
  - `hash_password(plain: str) -> str`、`verify_password(plain: str, hashed: str) -> bool`（argon2）。
  - `class AuthProvider(Protocol): async def authenticate(self, db: AsyncSession, credentials: dict) -> User | None`；`PasswordAuthProvider` 是 V1 唯一实现。钉钉登录以后加一个实现即可。
  - 依赖：`current_user(request, db) -> User`（无有效会话抛 401）、`require_role(*roles: Role)`（角色不符抛 403）。
  - 会话：登录后写 HttpOnly cookie `vi_session`，库里只存令牌的 sha256；有效期 `SESSION_TTL_HOURS`。
  - 接口：
    - `POST /api/auth/login`，体 `{email, password}` → 200 `{id, name, email, role}`；失败 401，信息固定为"邮箱或密码不正确"。
    - `POST /api/auth/logout` → 204。
    - `GET /api/auth/me` → `{id, name, email, role}`。
    - `GET /api/users`（专员、管理员）→ `{items, total}`。
    - `POST /api/users`，体 `{email, name, department, position, role, password}`。管理员可建任意角色；专员只能建 `applicant`，传其他角色返回 403。
  - `uv run python -m app.cli create-admin --email ... --name ...`，密码从提示输入。
  - 测试夹具：`login_as(user) -> AsyncClient`（已带 cookie 的客户端）。

- [ ] **Step 1: 写失败的测试**

```python
async def test_login_sets_cookie_and_me_works(client, make_user):
    await make_user(email="a@example.com", password="pw-123456")
    r = await client.post("/api/auth/login", json={"email": "a@example.com", "password": "pw-123456"})
    assert r.status_code == 200 and "vi_session" in r.cookies
    assert (await client.get("/api/auth/me")).json()["email"] == "a@example.com"

async def test_wrong_password_and_unknown_email_look_the_same(client, make_user):
    await make_user(email="a@example.com", password="pw-123456")
    r1 = await client.post("/api/auth/login", json={"email": "a@example.com", "password": "x"})
    r2 = await client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "x"})
    assert r1.status_code == r2.status_code == 401 and r1.json() == r2.json()

async def test_expired_session_is_401(client, make_user, db): ...
async def test_inactive_user_cannot_login(client, make_user): ...
async def test_logout_invalidates_session(client, make_user): ...

async def test_specialist_can_only_create_applicants(login_as, make_user):
    c = await login_as(await make_user(role=Role.specialist))
    ok = await c.post("/api/users", json={**NEW_USER, "role": "applicant"})
    bad = await c.post("/api/users", json={**NEW_USER, "email": "b@example.com", "role": "admin"})
    assert ok.status_code == 201 and bad.status_code == 403

async def test_applicant_cannot_list_users(login_as, make_user):
    c = await login_as(await make_user(role=Role.applicant))
    assert (await c.get("/api/users")).status_code == 403
```

- [ ] **Step 2: 运行，确认失败**

Run: `uv run pytest tests/core/test_auth.py -v`

- [ ] **Step 3: 实现 `auth.py`、`router.py` 中的认证与用户接口、`cli.py`**

- [ ] **Step 4: 运行，确认通过**

- [ ] **Step 5: Commit**

`git commit -m "feat: 账号、登录、角色检查"`

---

### Task 4: 业务表结构、个案访问控制、操作日志

**Files:**
- Create: `backend/app/core/domain_models.py`、`backend/app/core/access.py`
- Modify: `backend/app/core/enums.py`、新增一份迁移
- Test: `backend/tests/core/test_access.py`

**Interfaces:**
- Consumes: `User`、`Role`、`AuditLog`、`AppError`
- Produces:
  - `app.core.enums` 新增：
    - `CaseStatus`：`created`、`collecting`、`prechecked`、`ds160_checking`、`ds160_confirmed`、`simulating`、`ready`、`interviewed`、`archived`（对应 PRD 第 5 章的九个状态，顺序相同）。
    - `TripPurpose`：`exhibition_or_conference`、`partner_visit`、`affiliate_meeting`、`training`、`other`。
    - `RiskLevel`：`high`、`medium`、`low`。`AdviceKind`：`fix_material`、`prepare_explanation`。
    - `ReportKind`：`precheck`、`ds160`。`FactBasis`：`materials`、`ds160`。
    - `InterviewMode`：`simulation`、`training`。`EntryStatus`：`draft`、`pending_review`、`active`、`retired`。
  - `app.core.domain_models` 中的表。这里只建 PRD 第 9 章列出的关键内容；各功能会话需要更多列时，在自己的迁移里加。

| 表 | 列（除 id 和时间戳外） |
|---|---|
| `cases` | `applicant_id`、`country` 默认 US、`visa_type` 默认 B1、`purposes` 文本数组、`planned_start` 可空、`planned_end` 可空、`is_first_time`、`interview_city` 可空、`interview_date` 可空、`status` 默认 created |
| `materials` | `case_id`、`type`、`file_id`、`version`、`supersedes_id` 可空、`extracted` jsonb、`confirmed_at` 可空 |
| `fact_sheets` | `case_id`、`version`、`basis`、`facts` jsonb、`confirmed_at` 可空 |
| `check_reports` | `case_id`、`kind`、`version`、`trace` jsonb |
| `risk_items` | `report_id`、`case_id`、`level`、`category`、`title`、`evidence` jsonb、`reason`、`advice_kind`、`advice`、`status`、`specialist_mark` 可空、`specialist_note` 可空 |
| `research_records` | `case_id`、`topic`、`conclusion`、`sources` jsonb、`is_official`、`fetched_at` |
| `interview_sessions` | `case_id`、`mode`、`language`、`strategy` jsonb、`recording_file_id` 可空、`transcript` jsonb、`duration_seconds` 可空、`status` |
| `evaluation_reports` | `session_id`、`case_id`、`conclusion`、`dimensions` jsonb、`per_question` jsonb、`specialist_comment` 可空、`trace` jsonb |
| `feedback_records` | `case_id`、`result`、`language`、`duration_minutes`、`questions` jsonb、`notes`、`review_status` |
| `company_entries` | `type`、`title`、`content_zh`、`content_en`、`version`、`maintainer_id` |
| `policy_entries` | `country`、`visa_type`、`category`、`content`、`source_url`、`source_type`、`verified_at` 可空、`verified_by` 可空、`status` |
| `questions` | `country`、`visa_type`、`text_zh`、`text_en`、`category`、`conditions` jsonb、`checkpoints`、`common_mistakes`、`source`、`is_real` 默认 false、`status` |

  - `async def audit(db, actor: User, action: str, object_type: str, object_id: UUID | None, *, case_id: UUID | None = None, detail: dict | None = None) -> None`
  - `async def load_case_for(db, user: User, case_id: UUID, *, action: str = "view") -> Case`
    - 专员：返回个案。
    - 申请人：是自己的返回；不是自己的或不存在，抛 404。
    - 管理员：抛 403。
    - 成功时写一条 `audit`，`object_type="case"`。
  - `async def list_cases_for(db, user: User) -> Select`：申请人只查自己的，专员查全部，管理员抛 403。返回可继续加条件的查询对象。
  - 测试夹具：`make_case(applicant: User, **kw) -> Case`。

- [ ] **Step 1: 写失败的测试**

```python
async def test_applicant_loads_own_case(db, make_user, make_case):
    u = await make_user(); c = await make_case(u)
    assert (await load_case_for(db, u, c.id)).id == c.id

async def test_applicant_gets_404_for_others_case_same_as_missing(db, make_user, make_case):
    a, b = await make_user(), await make_user()
    c = await make_case(a)
    with pytest.raises(AppError) as other:   await load_case_for(db, b, c.id)
    with pytest.raises(AppError) as missing: await load_case_for(db, b, uuid4())
    assert other.value.status_code == missing.value.status_code == 404
    assert other.value.message == missing.value.message

async def test_specialist_loads_any_case(db, make_user, make_case): ...

async def test_admin_is_forbidden(db, make_user, make_case):
    c = await make_case(await make_user())
    with pytest.raises(AppError) as e:
        await load_case_for(db, await make_user(role=Role.admin), c.id)
    assert e.value.status_code == 403

async def test_successful_access_is_audited(db, make_user, make_case):
    s = await make_user(role=Role.specialist); c = await make_case(await make_user())
    await load_case_for(db, s, c.id, action="export")
    log = (await db.scalars(select(AuditLog))).one()
    assert (log.actor_id, log.action, log.case_id) == (s.id, "export", c.id)

async def test_list_cases_scoped_to_applicant(db, make_user, make_case): ...
```

- [ ] **Step 2: 运行，确认失败**

Run: `uv run pytest tests/core/test_access.py -v`

- [ ] **Step 3: 实现枚举、`domain_models.py`、`access.py`，生成迁移**

- [ ] **Step 4: 运行全部测试，确认通过（含 `test_migrations_match_models`）**

- [ ] **Step 5: Commit**

`git commit -m "feat: 业务表结构、个案访问控制、操作日志"`

---

### Task 5: 文件存储

**Files:**
- Create: `backend/app/core/storage.py`、`backend/app/core/files.py`
- Modify: `backend/app/core/router.py`
- Test: `backend/tests/core/test_files.py`

**Interfaces:**
- Consumes: `load_case_for`、`audit`、`current_user`、`File`、`Settings.STORAGE_DIR`、`Settings.MAX_UPLOAD_MB`
- Produces:
  - `class Storage(Protocol)`：`async put(data: bytes) -> str`（返回存储键，键由存储层生成，与原文件名无关）、`async get(key: str) -> bytes`、`async delete(key: str) -> None`。
  - `LocalStorage(root: Path)`；`get_storage() -> Storage`。
  - `ALLOWED_CONTENT_TYPES: dict[str, str]`（扩展名 → MIME）。
  - `async def save_upload(db, user: User, upload: UploadFile, *, case_id: UUID | None) -> File`：检查类型和大小；`case_id` 不为空时先 `load_case_for`。
  - `async def read_file(db, user: User, file_id: UUID) -> tuple[File, bytes]`：文件属于某个个案时走 `load_case_for(action="download_file")`；不属于个案时只有上传者和专员可读。
  - `async def delete_file(db, file: File) -> None`：删存储内容和记录。
  - 接口：`POST /api/files`（multipart，字段 `file`、可选 `case_id`）→ 201 `{id, filename, content_type, size}`；`GET /api/files/{id}/content` → 文件内容，响应头不允许浏览器缓存。

- [ ] **Step 1: 写失败的测试**

```python
async def test_upload_then_download_roundtrip(login_as, make_user, make_case): ...

async def test_oversize_is_413(login_as, make_user):
    c = await login_as(await make_user())
    r = await c.post("/api/files", files={"file": ("a.pdf", b"x" * (20 * 1024 * 1024 + 1), "application/pdf")})
    assert r.status_code == 413 and "20MB" in r.json()["message"]

async def test_disallowed_type_is_415(login_as, make_user):
    ...  # a.exe → 415，message 为中文

async def test_traversal_and_chinese_filenames_are_safe(login_as, make_user, tmp_storage):
    c = await login_as(await make_user())
    for name in ("../../etc/passwd.pdf", "护照 信息页.pdf"):
        r = await c.post("/api/files", files={"file": (name, PDF_BYTES, "application/pdf")})
        assert r.status_code == 201
    assert all(p.resolve().is_relative_to(tmp_storage) for p in tmp_storage.rglob("*"))

async def test_other_applicant_gets_404_for_case_file(login_as, make_user, make_case): ...
async def test_admin_gets_403_for_case_file(login_as, make_user, make_case): ...
async def test_download_is_audited(login_as, make_user, make_case, db): ...
async def test_anonymous_download_is_401(client): ...
```

- [ ] **Step 2: 运行，确认失败**

Run: `uv run pytest tests/core/test_files.py -v`

- [ ] **Step 3: 实现 `storage.py`、`files.py`，在 `router.py` 加两个接口**

- [ ] **Step 4: 运行，确认通过**

- [ ] **Step 5: Commit**

`git commit -m "feat: 文件存储与带权限的下载"`

---

### Task 6: 后台任务

**Files:**
- Create: `backend/app/core/jobs.py`、`backend/app/worker.py`
- Test: `backend/tests/core/test_jobs.py`

**Interfaces:**
- Consumes: `Job`、`JobStatus`、`session_scope`
- Produces:
  - `def job(name: str)`：装饰器，登记 `async def handler(db: AsyncSession, payload: dict) -> None`。名字约定为 `<模块>.<动作>`，重名时报错。
  - `async def enqueue(db, name: str, payload: dict, *, case_id: UUID | None = None, run_after: datetime | None = None) -> UUID`：未登记的名字抛 `ValueError`。
  - `async def run_once() -> bool`：取一条到期的 `pending` 任务执行，没有任务返回 False。
  - 常量：`MAX_ATTEMPTS = 3`；失败后 `run_after = now + 30 秒 × attempts`；`STALE_AFTER = 10 分钟`。
  - `uv run python -m app.worker`：先 `discover()`，再循环 `run_once()`，空闲时每 2 秒查一次。

取任务用 `SELECT ... FOR UPDATE SKIP LOCKED`，在同一事务里把状态改成 `running`、记 `started_at`、`attempts += 1` 后提交，再执行处理函数。`running` 且 `started_at` 早于 `STALE_AFTER` 的任务视为到期，可被重新取走。

- [ ] **Step 1: 写失败的测试**

```python
async def test_enqueued_job_runs_and_is_done(db): ...

async def test_unknown_job_name_rejected(db):
    with pytest.raises(ValueError):
        await enqueue(db, "nope.nothing", {})

async def test_failing_job_retries_then_fails_with_error(db, freeze_time):
    job_id = await enqueue(db, "test.boom", {})          # handler 总是 raise RuntimeError("boom")
    for _ in range(3):
        freeze_time.tick(minutes=5)
        assert await run_once() is True
    j = await db.get(Job, job_id)
    assert j.status == JobStatus.failed and j.attempts == 3 and "boom" in j.last_error
    assert await run_once() is False

async def test_stale_running_job_is_picked_up_again(db, freeze_time):
    # 手工把任务置为 running、started_at 为 11 分钟前，run_once 应重新执行它
    ...

async def test_job_not_run_before_run_after(db, freeze_time): ...

async def test_two_workers_do_not_run_same_job(db):
    # 并发调用两次 run_once，处理函数只应被调用一次
    ...
```

- [ ] **Step 2: 运行，确认失败**

Run: `uv run pytest tests/core/test_jobs.py -v`

- [ ] **Step 3: 实现 `jobs.py`、`worker.py`**

- [ ] **Step 4: 运行，确认通过**

- [ ] **Step 5: Commit**

`git commit -m "feat: 基于 PostgreSQL 的后台任务"`

---

### Task 7: 通知

**Files:**
- Create: `backend/app/core/notify.py`
- Modify: `backend/app/core/router.py`
- Test: `backend/tests/core/test_notify.py`

**Interfaces:**
- Consumes: `enqueue`、`job`、`Notification`、`Settings.SMTP_*`
- Produces:
  - `async def notify(db, user_id: UUID, *, kind: str, title: str, body: str = "", link: str | None = None, case_id: UUID | None = None, email: bool = True) -> Notification`
    - 总是写一条站内通知。
    - `email=True` 且 `SMTP_HOST` 非空时，另外入队任务 `core.send_email`。
  - 任务 `core.send_email`，payload `{notification_id}`。
  - 接口：`GET /api/notifications?unread=true|false` → `{items, total, unread_count}`，只返回当前用户的；`POST /api/notifications/{id}/read` → 204，别人的通知返回 404。

- [ ] **Step 1: 写失败的测试**

```python
async def test_notify_creates_in_app_notification(db, make_user): ...

async def test_no_smtp_configured_means_no_email_job_and_no_error(db, make_user, settings):
    settings.SMTP_HOST = ""
    n = await notify(db, (await make_user()).id, kind="test", title="标题")
    assert n.id and await count_jobs(db, "core.send_email") == 0

async def test_smtp_failure_leaves_notification_intact(db, make_user, settings, broken_smtp):
    settings.SMTP_HOST = "127.0.0.1"
    n = await notify(db, (await make_user()).id, kind="test", title="标题")
    await run_once()                                   # 发信失败
    assert (await db.get(Notification, n.id)) is not None
    assert (await latest_job(db, "core.send_email")).status in (JobStatus.pending, JobStatus.failed)

async def test_user_sees_only_own_notifications(login_as, make_user, db): ...
async def test_mark_read_updates_unread_count(login_as, make_user, db): ...
async def test_marking_others_notification_is_404(login_as, make_user, db): ...
```

- [ ] **Step 2: 运行，确认失败**

Run: `uv run pytest tests/core/test_notify.py -v`

- [ ] **Step 3: 实现 `notify.py`，在 `router.py` 加两个接口**

- [ ] **Step 4: 运行，确认通过**

- [ ] **Step 5: Commit**

`git commit -m "feat: 站内通知与邮件"`

---

### Task 8: 模型网关

**Files:**
- Create: `backend/app/llm/gateway.py`、`providers.py`、`redact.py`、`constraints.py`、`pricing.py`
- Test: `backend/tests/llm/test_redact.py`、`backend/tests/llm/test_gateway.py`

**Interfaces:**
- Consumes: `LLMCall`、`Settings.LLM_*`
- Produces:

```python
# gateway.py
class TextPart(BaseModel):  text: str
class FilePart(BaseModel):  data: bytes; content_type: str        # 图片或 PDF
class Message(BaseModel):   role: Literal["user", "assistant"]; parts: list[TextPart | FilePart]

class LLMRequest(BaseModel):
    purpose: str                                   # "<模块>.<动作>"，用于统计和追溯
    case_id: UUID | None = None
    system: str = ""
    messages: list[Message]
    response_model: type[BaseModel] | None = None  # 给了就要求结构化输出并校验
    model_tier: Literal["default", "strong"] = "default"
    sensitive: dict[str, str] = {}                 # 字段名 → 原值，如 {"passport_no": "E12345678"}
    allow_raw: bool = False                        # True 表示本次调用必须看到原值，不脱敏
    max_tokens: int = 4096

class LLMResponse(BaseModel):
    text: str
    parsed: BaseModel | None
    call_id: UUID
    model: str

class LLMError(Exception): ...

async def complete(db: AsyncSession, req: LLMRequest) -> LLMResponse
```

```python
# providers.py
class ProviderResult(BaseModel): text: str; input_tokens: int; output_tokens: int
class LLMProvider(Protocol):
    name: str
    async def complete(self, *, model: str, system: str, messages: list[Message],
                       json_schema: dict | None, max_tokens: int) -> ProviderResult: ...
class AnthropicProvider: ...
class FakeProvider:               # LLM_PROVIDER=fake 时使用；测试里可预置回复、可预置异常
    def queue(self, *results: ProviderResult | Exception) -> None: ...
    calls: list[dict]             # 记录每次收到的参数，供断言
def get_provider() -> LLMProvider
```

```python
# redact.py
def redact(text: str, sensitive: dict[str, str]) -> str      # 把每个原值替换为 [[字段名]]
def restore(text: str, sensitive: dict[str, str]) -> str     # 反向替换
# constraints.py
CONSTRAINTS_VERSION = "2026-12-07"
AI_CONSTRAINTS: str      # PRD 第 8 章"必须做到"四条和"不得出现"六条，原文照录
# pricing.py
PRICES: dict[str, tuple[Decimal, Decimal]]   # 模型 → 每百万输入、输出 token 的美元价
def cost_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal   # 未知模型返回 0
```

`complete` 的行为：

1. 发给供应商的 system 是 `AI_CONSTRAINTS + "\n\n" + req.system`。
2. `allow_raw=False` 时，对 system 和所有 `TextPart` 做 `redact`；返回前对输出做 `restore`。
3. `allow_raw=False` 而消息里有 `FilePart` 时抛 `ValueError`（图片无法脱敏，调用方必须显式声明）。
4. 供应商抛异常，或给了 `response_model` 而输出校验不过：重试 1 次，仍失败抛 `LLMError`。
5. 每次尝试都写一条 `llm_calls`（成功 `ok=True`，失败 `ok=False` 并记 `error`）。这条记录用独立事务提交，调用方回滚也不丢。
6. `model_tier` 映射到 `LLM_DEFAULT_MODEL` / `LLM_STRONG_MODEL`。

- [ ] **Step 1: 用 `claude-api` skill 查清**：当前的默认和强模型 ID、Python SDK 的异步调用方式、结构化输出的做法、图片和 PDF 输入的格式、这两个模型的价格。把模型 ID 写进 `Settings` 默认值，价格写进 `PRICES`。

- [ ] **Step 2: 写失败的测试**

```python
def test_redact_and_restore():
    s = {"passport_no": "E12345678", "id_no": "110101199001011234"}
    out = redact("护照 E12345678，身份证 110101199001011234，再说一次 E12345678", s)
    assert "E12345678" not in out and "110101199001011234" not in out
    assert out.count("[[passport_no]]") == 2
    assert restore(out, s) == "护照 E12345678，身份证 110101199001011234，再说一次 E12345678"

def test_redact_ignores_empty_values():
    assert redact("abc", {"x": ""}) == "abc"

async def test_sensitive_values_never_reach_provider(db, fake_provider):
    fake_provider.queue(ProviderResult(text="护照号是 [[passport_no]]", input_tokens=10, output_tokens=5))
    resp = await complete(db, LLMRequest(purpose="t.t", sensitive={"passport_no": "E12345678"},
        messages=[Message(role="user", parts=[TextPart(text="我的护照 E12345678")])]))
    assert "E12345678" not in json.dumps(fake_provider.calls[0], default=str)
    assert resp.text == "护照号是 E12345678"

async def test_constraints_are_prepended(db, fake_provider):
    ...
    assert fake_provider.calls[0]["system"].startswith(AI_CONSTRAINTS)

async def test_file_part_requires_allow_raw(db, fake_provider):
    with pytest.raises(ValueError): ...

async def test_structured_output_is_parsed(db, fake_provider): ...

async def test_invalid_structure_retries_once_then_raises(db, fake_provider):
    fake_provider.queue(ProviderResult(text="不是 JSON", input_tokens=1, output_tokens=1),
                        ProviderResult(text="还不是", input_tokens=1, output_tokens=1))
    with pytest.raises(LLMError): await complete(db, req_with_model)
    rows = (await db.scalars(select(LLMCall))).all()
    assert len(rows) == 2 and not any(r.ok for r in rows)

async def test_provider_error_retries_once_then_succeeds(db, fake_provider):
    fake_provider.queue(TimeoutError("slow"), ProviderResult(text="好", input_tokens=1, output_tokens=1))
    assert (await complete(db, req)).text == "好"

async def test_call_is_recorded_with_cost_case_and_version(db, fake_provider, make_user, make_case):
    ...
    assert (row.case_id, row.purpose, row.constraints_version) == (case.id, "t.t", CONSTRAINTS_VERSION)
    assert row.cost_usd == cost_usd(row.model, row.input_tokens, row.output_tokens)

async def test_failed_call_record_survives_caller_rollback(db, fake_provider): ...
```

- [ ] **Step 3: 运行，确认失败**

Run: `uv run pytest tests/llm -v`

- [ ] **Step 4: 实现五个文件**

`AnthropicProvider` 不写自动化测试（要真实密钥）。提供一个手动检查脚本 `backend/scripts/llm_smoke.py`，有密钥时运行，打印一次文字调用和一次带图片调用的结果。

- [ ] **Step 5: 运行，确认通过**

- [ ] **Step 6: Commit**

`git commit -m "feat: 模型网关（脱敏、约束、费用、追溯）"`

---

### Task 9: 前端外壳

**Files:**
- Create: `frontend/` 下 File Structure 所列除 `features/example/` 外的全部文件
- Modify: `Makefile`（`api-types`、`dev`、`test`、`lint` 接上前端）
- Test: `frontend/src/app/__tests__/features.test.ts`、`auth.test.tsx`、`layout.test.tsx`

**Interfaces:**
- Consumes: `/api/auth/*`、`/api/users`、`/api/notifications`
- Produces:

```ts
// app/features.ts
export type Role = "applicant" | "specialist" | "admin";
export interface NavItem { label: string; path: string; roles: Role[]; order?: number }
export interface FeatureDef { id: string; routes: RouteObject[]; nav?: NavItem[] }
export function collectFeatures(mods: Record<string, { feature: FeatureDef }>): FeatureDef[]
export const features: FeatureDef[]   // = collectFeatures(import.meta.glob("../features/*/index.ts", { eager: true }))
export function navFor(role: Role, fs: FeatureDef[]): NavItem[]   // 按 roles 过滤，按 order 排序

// api/client.ts
export async function api<T>(path: string, init?: RequestInit): Promise<T>
// 自动带 cookie；非 2xx 抛 ApiError{status, code, message}；401 时跳到 /login

// app/auth/AuthContext.tsx
export function useAuth(): { user: Me | null; login(email, password): Promise<void>; logout(): Promise<void> }
```

  - 每个功能模块在 `features/<模块>/index.ts` 里 `export const feature: FeatureDef`，不需要改任何共用文件。
  - 路由：`/login`；其余都在 `RequireAuth` 和 `AppLayout` 之内。`/` 是 `HomePage`，按角色显示不同的空状态文案：申请人"你还没有个案"，专员"暂无个案"，管理员跳到 `/users`。
  - `/users`（管理员和专员）：用户列表和"新建用户"表单；专员的角色下拉只有"申请人"。
  - `AppLayout`：左侧导航（`navFor` 的结果）、顶部右侧是通知铃铛（未读数、下拉列表、点击标为已读并跳到 `link`）和用户名、退出。
  - Vite 开发服务器把 `/api` 代理到 `http://localhost:8000`。
  - `make api-types`：用 `openapi-typescript` 从后端的 `/openapi.json` 生成 `src/api/schema.d.ts`。

- [ ] **Step 1: 建工程**

`npm create vite@latest frontend -- --template react-ts`，加 antd、react-router-dom、@tanstack/react-query；开发依赖 vitest、@testing-library/react、jsdom、openapi-typescript、eslint。antd 用中文语言包。

- [ ] **Step 2: 写失败的测试**

```ts
test("collectFeatures 汇总各模块，navFor 按角色过滤并排序", () => {
  const fs = collectFeatures({
    "../features/a/index.ts": { feature: { id: "a", routes: [], nav: [{ label: "甲", path: "/a", roles: ["specialist"], order: 2 }] } },
    "../features/b/index.ts": { feature: { id: "b", routes: [], nav: [{ label: "乙", path: "/b", roles: ["specialist", "applicant"], order: 1 }] } },
  });
  expect(navFor("specialist", fs).map(n => n.label)).toEqual(["乙", "甲"]);
  expect(navFor("applicant", fs).map(n => n.label)).toEqual(["乙"]);
  expect(navFor("admin", fs)).toEqual([]);
});

test("collectFeatures 遇到重复 id 报错", () => { ... });
test("未登录访问 / 会跳到 /login", async () => { ... });
test("接口返回 401 时跳到 /login", async () => { ... });
test("登录失败显示后端返回的中文信息", async () => { ... });
test("专员在新建用户表单里只能选申请人", async () => { ... });
test("铃铛显示未读数，点击后标为已读", async () => { ... });
```

- [ ] **Step 3: 运行，确认失败**

Run: `cd frontend && npx vitest run`

- [ ] **Step 4: 实现**

- [ ] **Step 5: 运行，确认通过；`npm run build` 成功**

- [ ] **Step 6: 在浏览器里验证**

`make dev`，用 `create-admin` 建管理员 → 登录 → 建一个专员和一个申请人 → 分别登录，确认三种角色看到各自的首页和导航，退出后回到登录页。

- [ ] **Step 7: Commit**

`git commit -m "feat: 前端外壳、登录、按角色导航、通知"`

---

### Task 10: 示范模块

把"上传文件 → 后台任务 → 调模型 → 存结果 → 页面显示"走一遍，后续会话照这个模块的写法做。

**Files:**
- Create: `backend/app/example/__init__.py`、`models.py`、`router.py`、`jobs.py`、一份迁移
- Create: `frontend/src/features/example/index.ts`、`ExamplePage.tsx`
- Test: `backend/tests/example/test_example.py`、`frontend/src/features/example/__tests__/ExamplePage.test.tsx`

**Interfaces:**
- Consumes: `save_upload`、`read_file`、`enqueue`、`job`、`complete`、`LLMRequest`、`notify`、`require_role`、`FeatureDef`
- Produces:
  - 表 `example_runs`：`file_id`、`created_by`、`status`（`pending` / `done` / `failed`）、`summary` 可空、`llm_call_id` 可空。
  - `POST /api/example/runs`，体 `{file_id}`（仅专员）→ 201 `{id, status}`，并入队 `example.summarize`。
  - `GET /api/example/runs/{id}` → `{id, status, summary}`。
  - 任务 `example.summarize`：读文件，调 `complete(purpose="example.summarize", allow_raw=True, response_model=Summary)`，其中 `class Summary(BaseModel): summary: str`；存结果；`notify` 发起人，`kind="example.done"`，`link="/example"`。`LLMError` 时把 `status` 置为 `failed`。
  - 前端 `/example` 页（导航项"示范"，仅专员）：选文件上传 → 建 run → 每 2 秒查一次直到结束 → 显示摘要或失败提示。

- [ ] **Step 1: 写失败的测试**

```python
async def test_full_chain(login_as, make_user, fake_provider, db):
    fake_provider.queue(ProviderResult(text='{"summary": "这是一份测试文件"}', input_tokens=5, output_tokens=5))
    s = await make_user(role=Role.specialist); c = await login_as(s)
    f = (await c.post("/api/files", files={"file": ("a.pdf", PDF_BYTES, "application/pdf")})).json()
    run = (await c.post("/api/example/runs", json={"file_id": f["id"]})).json()
    assert run["status"] == "pending"
    assert await run_once() is True
    got = (await c.get(f"/api/example/runs/{run['id']}")).json()
    assert got == {"id": run["id"], "status": "done", "summary": "这是一份测试文件"}
    assert (await c.get("/api/notifications")).json()["unread_count"] == 1

async def test_llm_failure_marks_run_failed(login_as, make_user, fake_provider): ...
async def test_applicant_cannot_create_run(login_as, make_user): ...

def test_example_is_discovered():
    assert "example" in discover()
```

- [ ] **Step 2: 运行，确认失败**

Run: `uv run pytest tests/example -v`

- [ ] **Step 3: 实现后端三个文件和迁移**

不改 `main.py`、不改 `core/` 里的任何文件。如果发现必须改才能跑通，说明自动发现没做好，回到 Task 1 修。

- [ ] **Step 4: 实现前端两个文件及其测试**

不改 `app/` 里的任何文件，理由同上。

- [ ] **Step 5: 运行前后端全部测试，确认通过**

- [ ] **Step 6: 在浏览器里验证**

`make dev` 加 `uv run python -m app.worker`，`LLM_PROVIDER=fake`。专员登录 → 示范页 → 上传一个 PDF → 看到摘要 → 铃铛出现一条通知。有 Anthropic 密钥时再用真实模型走一遍。

- [ ] **Step 7: Commit**

`git commit -m "feat: 示范模块，演示完整链路"`

---

### Task 11: 开发约定与收尾

**Files:**
- Create: `CLAUDE.md`、`README.md`、`backend/.env.example`

- [ ] **Step 1: 写 `CLAUDE.md`**

给后续功能会话看，必须包含以下内容，每条给出本仓库里的真实文件路径作例子：

1. 怎样启动、怎样跑测试和检查（`make` 的各个目标）。
2. 新增一个功能模块要建哪些文件：后端 `app/<模块>/{models,router,jobs}.py`，前端 `features/<模块>/index.ts`；参照 `example`。
3. 只改自己模块目录里的文件。需要改 `core/`、`llm/`、`app/` 时停下来报告负责人。
4. 调模型只走 `app.llm.gateway.complete`；`purpose` 的命名；什么时候可以 `allow_raw=True`（只有必须看到证件原值的抽取环节）；`sensitive` 怎么填。
5. 访问个案一律先 `load_case_for`；列表一律从 `list_cases_for` 出发。每个接口都要有"别的申请人 404、管理员 403"的测试。
6. 提醒只走 `notify`；后台任务只走 `job` / `enqueue`；文件只走 `save_upload` / `read_file`。
7. 数据库：给已有表加列、建新表都在自己的迁移里做；迁移文件名带模块名；不改别人的迁移。
8. 接口约定：前缀 `/api/<模块>`，错误体 `{code, message}`，列表 `{items, total}`，信息用中文。改了接口后跑 `make api-types`。
9. 测试夹具清单：`client`、`db`、`make_user`、`make_case`、`login_as`、`fake_provider`、`freeze_time`、`tmp_storage`。
10. 产生 AI 输出的功能，要往 `evals/` 加用例（该目录由 A4 工作包建立）。
11. 假材料放 `evals/fixtures/`，不得把真实个人信息提交进仓库。

- [ ] **Step 2: 写 `README.md` 和 `.env.example`**

README 只写：这是什么、怎样在本机跑起来、文档在哪。

- [ ] **Step 3: 全量验证**

Run: `make lint && make test`
Expected: 全部通过，无警告被忽略。

从一个干净的克隆按 README 走一遍，确认能跑起来。

- [ ] **Step 4: Commit**

`git commit -m "docs: 开发约定与使用说明"`

---

## 完成后向负责人报告

- 每个 Task 的提交哈希。
- `make test` 的输出摘要。
- 实际选用的库和版本中与本计划不同的地方，以及原因。
- 执行中发现的本计划或开发规划里的问题。
