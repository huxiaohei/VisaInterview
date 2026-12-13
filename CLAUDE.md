# VisaInterview 开发约定

美国 B-1 签证面签准备系统。需求文档（PRD）不随仓库公开，代码注释里提到的"PRD 第 X 章"指的是它；开发规划见
`docs/superpowers/specs/2026-12-07-visainterview-dev-plan-design.md`。

界面文字、报错信息、代码注释一律用中文。

## 1. 启动、测试、检查

都在仓库根目录用 `make`（定义见 `Makefile`）：

| 命令 | 作用 |
|---|---|
| `make install` | 装后端（uv）和前端（npm）依赖 |
| `make migrate` | 起数据库容器并把表结构升到最新 |
| `make dev` | 数据库 + 后端 :8000 + 后台任务进程 + 前端 :5173，浏览器开 http://localhost:5173 |
| `make test` | 后端 pytest + 前端 vitest |
| `make lint` | 后端 ruff，前端 oxlint + tsc |
| `make format` | 后端自动整理格式 |
| `make migration m="<模块>_<英文描述>"` | 根据模型变化生成迁移文件 |
| `make api-types` | 从后端接口定义重新生成 `frontend/src/api/schema.d.ts` |

- 数据库是 docker 里的 PostgreSQL 16，映射到本机 **54321** 端口（不是 5432）。测试用另一个库
  `visainterview_test`，每次测试会话开始时重建。
- 没有模型密钥也能开发：默认 `LLM_PROVIDER=fake`，模型调用走假实现。
- 要用真实模型：`LLM_PROVIDER=anthropic make dev`（Anthropic Messages 格式）或 `LLM_PROVIDER=openai make dev`
  （OpenAI Chat Completions 格式，各家通用；实现在 `backend/app/llm/openai_provider.py`）。地址和密钥从环境变量 `LLM_BASE_URL`（模型服务的站点根地址，
  不带 `/v1`；目前是中转站 aihubmix，走 Claude 原生接口）和 `LLM_KEY` 读取，缺一个就启动报错。
  用哪个模型由 `LLM_DEFAULT_MODEL`、`LLM_STRONG_MODEL`、`LLM_FAST_MODEL` 决定，代码里不写死模型名。
  配置定义在 `backend/app/core/config.py`。
- 密钥只放环境变量或 `backend/.env`（已被 git 忽略），不得写进代码、测试、文档、日志或提交信息。
  自动化测试不调真实模型。
- 提交前必须 `make lint && make test` 全过。pytest 把警告当错误，不要屏蔽警告。
- 先写会失败的测试，再写实现。

## 2. 新增一个功能模块

照着示范模块抄：后端 `backend/app/example/`，前端 `frontend/src/features/example/`。

后端建 `backend/app/<模块>/`：

- `__init__.py`
- `models.py`：表。继承 `app.core.db` 的 `Base`、`IdMixin`、`TimestampMixin`。例：`backend/app/example/models.py`
- `router.py`：导出名为 `router` 的 `APIRouter(prefix="/<模块>")`。例：`backend/app/example/router.py`
- `jobs.py`：后台任务处理函数。例：`backend/app/example/jobs.py`
- 测试放 `backend/tests/<模块>/`。例：`backend/tests/example/test_example.py`

这三个文件按名字被自动发现（`backend/app/modules.py`），**不需要**在 `backend/app/main.py`
登记。三个都不是必须的，没有就不建。

前端建 `frontend/src/features/<模块>/index.ts`，导出名为 `feature` 的 `FeatureDef`
（类型在 `frontend/src/app/features.ts`），里面写路由和导航项。外壳自动汇总，
**不需要**改 `frontend/src/app/`。例：`frontend/src/features/example/index.ts`。

- 系统不分用户、不用登录，导航项对所有人可见。
- 路由里写 `index: true` 的那一条会替换默认首页。全系统只能有一个模块这样写（两个会在启动时报错）。
- 接入文件必须叫 `index.ts`（不是 `index.tsx`），页面组件写在旁边的 `.tsx` 文件里。
- 新建模块目录后要刷新一次浏览器，开发服务器才会收进来。

## 3. 只改自己模块目录里的文件

需要改 `backend/app/core/`、`backend/app/llm/`、`backend/app/main.py`、`frontend/src/app/`、
`frontend/src/api/client.ts`、别的模块的目录时，**停下来报告负责人**，不要自己动手。
`docs/` 下已有的文件也不改。

`frontend/src/api/schema.d.ts` 是生成的，不手改，只通过 `make api-types` 更新。

## 4. 调模型只走网关

唯一入口是 `app.llm.gateway.complete`（`backend/app/llm/gateway.py`）。不得在别处
`import anthropic`，不得自己拼请求。用法例子见 `backend/app/example/jobs.py`。

- `purpose`：`"<模块>.<动作>"`，如 `example.summarize`、`precheck.wording_risk`。用于费用统计和追溯，定了就别改。
- `case_id`：和个案有关的调用必须填。
- `response_model`：要结构化输出时给一个 pydantic 模型，网关负责校验，不符合会重试。
- `sensitive`：`{字段名: 原值}`，如 `{"passport_no": "E12345678"}`。护照号、身份证号、出生日期、
  住址、电话等证件信息都填进去。网关发出前把原值换成 `[[字段名]]`，拿到输出后换回来。
  提示词里直接写原值即可，不用自己替换。
- `allow_raw=True`：**只有**必须让模型看到证件原值的抽取环节才开（例如把证件扫描件发给模型识别）。
  其他情况一律不开。开的地方要在旁边写注释说明原因。
- `model_tier`：三档，对应的模型由 `LLM_DEFAULT_MODEL`、`LLM_STRONG_MODEL`、`LLM_FAST_MODEL` 决定。
  - `"default"`（默认）：一般的分析和生成——预检、材料识别、DS-160 核对、出题、点评等。拿不准就用这一档。
  - `"strong"`：只有明确需要更强模型的环节才用。
  - `"fast"`：只给"对话里有人等着下一句"的调用用（如模拟面签的逐句决定）。网关对这一档换成快档模型并关掉思考
    （模型不让关的，把推理强度调到最低）。快，但判断力比 default 弱，不要因为便宜就拿去做分析；
    用之前先拿真实模型比过质量，并且跑一遍 `evals/`。
- `timeout_seconds`：单次尝试最多等多少秒，默认不设（只受供应商 180 秒的时限约束）。超时算一次失败，
  照常记入 `llm_calls`。需要限时的地方用这个参数，**不要**在外面套 `asyncio.wait_for`（那样被掐断的调用不留记录）。
- `retry=False`：失败（含超时）后不重试，马上抛 `LLMError`。对话场景用：有预备好的兜底话可说，等不起第二次。
- 边出边读用 `app.llm.gateway.stream`（同一个 `LLMRequest`）：`async with stream(db, req) as s: async for 段 in s:`，
  读完后 `s.response` 是完整结果。只给对话里有人等着、要抢在模型写完之前动手的地方用（如模拟面签的逐句决定）。
  脱敏还原（占位符被切成两段也能还原）、行为约束、`llm_calls` 记账、`retry` 都和 `complete` 一样；
  不用结构化输出（字段顺序要由提示词定）：在提示词里规定 JSON 格式和字段顺序；给了 `response_model` 时
  网关在读完后按它校验，结果在 `s.response.parsed`，不合规算一次失败。`timeout_seconds` 管整次调用；
  已经给出文字之后失败不重试，直接抛 `LLMError`；中途不读了（break、被取消）记为一次失败。
  务必用 `async with` 包住。测试里给 `fake_provider.queue(FakeStream([...]))` 预置分段输出。
  后台任务里保持默认（重试 1 次）。
- 网关已经把 PRD 第 8 章的行为约束加在系统提示词前面（`backend/app/llm/constraints.py`），不要重复写，也不要写与之冲突的提示词。
- 脱敏是按原值逐字匹配的：同一个值换了写法（大小写、加空格、全角）就匹配不上。`sensitive` 里的值要和
  提示词里出现的写法一致；不要放一两个字符的短值。
- 失败时网关重试 1 次后抛 `LLMError`（模型拒答或输出被截断时不重试；`retry=False` 时也不重试）。调用方要决定怎么办：在后台任务里通常是把业务记录标为失败，而不是让异常冒出去。
- 每次尝试都会记入 `llm_calls` 表。业务记录里存 `resp.call_id` 以便追溯。

测试用 `fake_provider` 夹具，不调真模型。

## 5. 不分用户，不用登录

这一版**没有**登录、角色和权限：谁能打开页面，谁就能用全部功能、看到全部个案。所以：

- 不要加登录、角色判断、"只能看自己的"之类的逻辑；确实需要时先报告负责人。
- 系统里没有用户表。申请人的姓名、部门、职位直接记在个案上（`backend/app/core/domain_models.py` 的 `Case`）。
- 按 ID 取记录时，不存在就抛 `not_found("……不存在")`。
- 没有操作日志。

## 6. 提醒、后台任务、文件

- 提醒只走 `app.core.notify.notify(db, kind=..., title=..., ...)`。它建一条站内通知，显示在右上角的铃铛里，
  所有人都能看到。`kind` 写 `"<模块>.<事件>"`。这一版不发邮件。
- 后台任务只走 `app.core.jobs`：`@job("<模块>.<动作>")` 登记处理函数，`await enqueue(db, name, payload)` 入队。
  不得用 `asyncio.create_task`、`BackgroundTasks` 或线程。处理函数抛异常会重试，最多 3 次，
  所以必须能安全地重复执行（开头先检查是否已处理过）。`payload` 只放 ID 之类的小东西，要能转成 JSON。
  单次执行超过 9 分钟会被打断并算一次失败。
- 任务对应着业务记录（"处理中"的状态）时，**必须**给 `@job` 传 `on_failed=` 回调，在任务最终失败时把业务记录
  标为失败，否则页面会永远显示处理中。例：`backend/app/example/jobs.py` 的 `mark_failed`。
- 文件只走 `app.core.files`：存用 `save_upload`，取用 `read_file`（不存在时返回 404），删用 `delete_file`。
  不得自己读写存储目录。接受 PDF、图片（JPG、PNG、HEIC、WEBP 等）、Word（.doc/.docx）、Excel（.xls/.xlsx）、
  文本文件（.txt/.rtf），上限 20MB；Word、Excel 按内容认类型，不按扩展名
  （清单见 `backend/app/core/files.py` 的 `ALLOWED_CONTENT_TYPES`）；会核对文件头，测试里要用
  `tests/helpers.py` 的 `PDF_BYTES` / `PNG_BYTES`，随手写的字节会被拒。
- 能直接发给模型的只有 PDF 和 JPEG/PNG 图片（`FilePart`）。其他格式先用 `app.materials.textract.prepare`
  统一转换（其他图片转 JPEG，Word、Excel、文本取文字），否则网关会报 `LLMError`。
- 前端上传走现成的 `POST /api/files`，下载走 `GET /api/files/{id}/content`。

## 7. 数据库

- 建新表、给已有表加列，都在**自己的**迁移文件里做。不改别人已提交的迁移。
- 生成：`make migration m="<模块>_<英文描述>"`，如 `m="example_runs"` 得到
  `backend/migrations/versions/20261207_1801_example_runs.py`。描述只用英文小写和下划线，开头是模块名。
  生成后打开检查一遍再提交。
- 业务主表（个案、材料、事实表等）已经在 `backend/app/core/domain_models.py` 建好。要给它们加列，
  按第 3 条报告负责人。
- 枚举用 `app.core.db.EnumText` 存成文本，取值定义在 `backend/app/core/enums.py`，不用数据库枚举类型。
- 时间一律用 `app.core.db.utcnow()`，不直接调 `datetime.now()`（否则测试里冻结不了时间）。
- 接口里拿数据库会话用 `app.core.db.DbSession`。接口正常返回时自动提交，抛异常自动回滚，
  **不要**在接口或辅助函数里调 `commit()`；需要拿到新记录的 ID 时用 `flush()`。
  后台任务处理函数拿到的 `db` 同理，由执行器提交。
- 数据库报错的原文可能带出数据。要把异常写进日志或表里时用 `app.core.errors` 的
  `describe_exception` / `log_exception`，不要直接 `str(exc)`。

## 8. 接口约定

- 路径前缀 `/api/<模块>`（路由里写 `prefix="/<模块>"`，`/api` 由外壳加）。
- 报错一律抛 `app.core.errors.AppError(状态码, code, 中文信息)`，或用现成的 `not_found()`。
  返回体是 `{code, message}`，`message` 是给用户看的中文。不直接抛 `HTTPException`。
  已有的 code：`not_found`、`validation_error`、
  `conflict`、`file_too_large`、`unsupported_file_type`、`empty_file`、`internal_error`。
- 列表返回 `{items, total}`，用 `app.core.schemas.Page[T]`。
- 改了接口（路径、入参、返回）后跑 `make api-types` 并把 `schema.d.ts` 的变化一起提交。
- 前端请求一律用 `frontend/src/api/client.ts` 的 `api()`，类型从 `schema.d.ts` 取；
  报错显示用 `errorMessage(error)`。不直接用 `fetch`。
- 前端做了会产生通知的操作后，让 `NOTIFICATIONS_QUERY_KEY`（`frontend/src/app/layout/NotificationBell.tsx`）失效，铃铛才会马上更新。

## 9. 测试夹具

后端（`backend/tests/conftest.py`）：

| 夹具 | 用途 |
|---|---|
| `client` | HTTP 客户端，直接调接口 |
| `db` | 数据库会话。自动提交，所以写进去的数据接口立刻看得到；接口改了数据后要 `await db.refresh(obj)` 才能看到新值 |
| `make_case(**字段)` | 建个案 |
| `fake_provider` | 假模型。可以指定返回内容、让它报错，并查看收到的请求 |
| `freeze_time` | 冻结 `utcnow()`，用 `.tick(minutes=...)` 拨动 |
| `tmp_storage` | 文件存到临时目录。自动生效，不用声明 |
| `settings` | 当前配置，可在测试里改 |

`backend/tests/helpers.py` 里有 `PDF_BYTES`、`PNG_BYTES`、`count_jobs`、`latest_job`。
跑后台任务用 `await run_once()`（`app.core.jobs`）。每个测试结束后所有表会清空。

前端（`frontend/src/test/`）：`mockApi({路径: 响应})` 假后端，
`renderPage(<页面 />)` 单独渲染一个页面，`renderApp({features, route})` 连外壳一起渲染。
例：`frontend/src/features/example/__tests__/ExamplePage.test.tsx`。

## 10. AI 输出要有评测用例

凡是产生 AI 输出的功能，都要往 `evals/` 加用例。该目录由 A4 工作包建立；它建好之前，
先在自己的交付说明里列出应加的用例。

## 11. 假材料和个人信息

测试和评测用的假材料放 `evals/fixtures/`。**不得**把真实的个人信息（护照、身份证、真实姓名和
联系方式、真实的公司邀请函等）提交进仓库，测试数据、截图、日志片段里都不行。
本机上传的文件在 `backend/var/`，已被 git 忽略。
