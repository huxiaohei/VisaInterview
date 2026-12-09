# VisaInterview

美国 B-1 商务签证面签准备系统：收材料、查风险、核对 DS-160、做语音模拟面签并给出评估报告。

面向需要派员工赴美出差的公司，由签证专员和申请人一起使用。所有分析和对话由大语言模型完成。

> **免责声明**：本系统的所有输出由 AI 生成，仅供参考，可能有遗漏或误判，不代表签证结果，不构成法律或移民建议，也不能代替专业人员的判断。涉及政策的内容请以美国国务院、使领馆等官方信息为准。系统只帮助申请人如实、清楚地表达真实情况，不用于编造或美化材料。

## 功能

| 环节 | 做什么 |
|---|---|
| **材料收集** | 上传护照、在职证明、邀请函等材料（PDF、图片、Word、Excel），自动识别类型并抽取信息，人工逐项核对确认 |
| **事实底稿** | 把全部材料汇总成一份申请人情况，标出不同材料之间说法不一致的地方 |
| **材料预检** | 从完整性、一致性、合规性、风险画像、表述风险五个方面检查，按高、中、低风险列出问题和建议 |
| **DS-160 核对** | 把填好的 DS-160 和材料逐项对照，列出差异，生成修改清单 |
| **模拟面签** | 语音对话。仿真模式像真实面签一样一问一答并给出模拟结论；训练模式逐题点评，可提示、重答 |
| **评估报告** | 根据面试转写从七个维度评价，指出和事实底稿不一致的回答、有风险的表述 |
| **资料库** | 维护公司的统一口径，以及带官方来源、需人工核实的政策条目 |

预检、DS-160 核对和评估的报告都可以下载 PDF。

## 快速开始

### 一键启动（试用）

不需要预装 Docker、Node 或 Python，脚本会把运行环境下载到仓库下的 `.runtime/` 目录，不需要管理员权限。

- **Windows**：双击 `start-windows.bat`
- **macOS**：双击 `start-mac.command`，或在终端执行 `./start-mac.command`

第一次运行会询问模型服务的地址和密钥（见下面的[模型服务](#模型服务)），并下载约 400 MB 的运行环境。启动完成后浏览器自动打开 http://localhost:5173 。

界面的操作方法见 [docs/使用说明.md](docs/使用说明.md)。

### 开发环境

需要 Docker、[uv](https://docs.astral.sh/uv/)、Node.js 22.12 以上、make。

```bash
make install   # 装后端和前端依赖
make dev       # 起数据库、建表，起后端 :8000、后台任务进程、前端 :5173
```

然后打开 http://localhost:5173 。默认用假模型（`LLM_PROVIDER=fake`），不需要密钥就能开发和跑测试。

| 命令 | 作用 |
|---|---|
| `make test` | 后端 pytest + 前端 vitest |
| `make lint` | 后端 ruff，前端 oxlint + tsc |
| `make format` | 后端自动整理格式 |
| `make migration m="<模块>_<描述>"` | 根据模型变化生成数据库迁移 |
| `make api-types` | 从后端接口定义重新生成前端的类型文件 |

接口文档在 `make dev` 后的 http://localhost:8000/api/docs 。

## 模型服务

系统支持两种接口格式，用 `LLM_PROVIDER` 选：

| `LLM_PROVIDER` | 接口格式 | 适合谁 |
|---|---|---|
| `openai` | OpenAI Chat Completions，各家通用 | OpenAI 官方、DeepSeek、通义、智谱、Kimi、各种中转服务、本地的 Ollama 等。**拿不准就用这个** |
| `anthropic` | Anthropic Messages | Anthropic 官方，或支持这种格式的中转服务。用 Claude 模型时首选 |
| `fake` | 不联网的假模型（默认） | 开发和跑测试 |

配置写在环境变量或 `backend/.env` 里（该文件不进仓库），可照 `backend/.env.example` 填写：

| 变量 | 说明 |
|---|---|
| `LLM_PROVIDER` | 见上表 |
| `LLM_BASE_URL` | 服务的站点根地址，不带 `/v1`，如 `https://api.openai.com` |
| `LLM_KEY` | 密钥 |
| `LLM_DEFAULT_MODEL` / `LLM_STRONG_MODEL` / `LLM_FAST_MODEL` | 三档模型的名字。一般的分析用默认档，对话里的逐句判断用快档 |
| `INTERVIEW_VOICE_*` | 语音识别和合成的型号、音色、静音判定等，见 `backend/app/interview/voice/config.py` |

### 配置示例

OpenAI 官方：

```bash
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.openai.com
LLM_KEY=<你的 OpenAI 密钥>
LLM_DEFAULT_MODEL=gpt-5.5
LLM_STRONG_MODEL=gpt-5.5
LLM_FAST_MODEL=gpt-5.4-mini
```

DeepSeek（`deepseek-v4-pro` 是它目前价位最高的型号）：

```bash
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.deepseek.com
LLM_KEY=<你的 DeepSeek 密钥>
LLM_DEFAULT_MODEL=deepseek-v4-pro
LLM_STRONG_MODEL=deepseek-v4-pro
LLM_FAST_MODEL=deepseek-flash
```

Claude（Anthropic 官方或中转服务）：

```bash
LLM_PROVIDER=anthropic
LLM_BASE_URL=https://api.anthropic.com
LLM_KEY=<你的密钥>
LLM_DEFAULT_MODEL=claude-opus-5-5
LLM_STRONG_MODEL=claude-fable-5-2
LLM_FAST_MODEL=claude-haiku-5-5
```

写好后启动（也可以把 `LLM_PROVIDER` 放在命令前面临时指定）：

```bash
make dev
```

是否接通可以用 `cd backend && uv run python scripts/llm_smoke.py <某个图片或 PDF>` 检查：依次做一次文字、一次结构化输出、一次带文件的调用（会产生少量费用）。

### 各家模型的差别怎么处理

`openai` 格式各家都支持，但支持的参数不一样。系统的做法是先按最好的方式发请求，对方不认（返回 400）再退一步重发，行得通的方式会按模型记住：

| 用到的能力 | 做法 |
|---|---|
| 结构化输出 | 先用 JSON Schema；不支持就改成"只输出 JSON"并把格式写进提示词；再不支持就只靠提示词。结果都由系统校验，不合规会重试 |
| PDF 输入 | 在本地把 PDF 逐页转成图片再发，不依赖对方能不能读 PDF（最多 20 页） |
| 图片输入 | 直接发。**所选模型必须能看图**，否则图片和 PDF 材料都识别不了 |
| 关闭思考（语音面试的逐句判断） | 先要求不思考，不支持就降为最低强度，再不支持就不带这个参数 |
| 输出长度上限 | 先用新参数名 `max_completion_tokens`，不认就换成 `max_tokens` |

选模型时注意两点：

- **默认档要选能看图的模型**。材料识别和 DS-160 读取都要看图。例如 DeepSeek 的 `deepseek-v4-pro` 按其文档不处理图片，用它做默认档时只有 Word、Excel 材料能识别；`deepseek-flash` 可以看图。
- **快档要选反应快的模型**，它决定语音面试里面试官开口的快慢。

### 语音

语音模拟面签另外需要两个 OpenAI 格式的语音接口：实时转写（`/v1/realtime?intent=transcription`）和语音合成（`/v1/audio/speech`），和文字模型共用 `LLM_BASE_URL`、`LLM_KEY`。

- 地址是 OpenAI 官方或同时转发语音接口的中转服务时，语音可用。
- 地址是只提供文字模型的服务（如 DeepSeek）时，语音不可用，模拟面签请用文字版。

**关于数据**：接真实模型后，上传的材料内容和面试录音会发送给你配置的模型服务处理。使用前请确认这符合你所在组织的数据和隐私要求。证件号码等字段在发给模型前会被替换成占位符，只有识别证件原件的环节例外。

## 技术栈和目录

- **后端**：Python 3.12、FastAPI、SQLAlchemy 2（异步）、Alembic、PostgreSQL 16
- **前端**：React 19、TypeScript、Vite、Ant Design、TanStack Query
- **语音**：浏览器 ↔ 后端 WebSocket ↔ 流式语音识别 → 模型逐句判断 → 流式语音合成

```
backend/app/
  core/          公共部分：配置、数据库、后台任务、文件、通知、PDF
  llm/           模型网关：所有模型调用的唯一入口（脱敏、重试、记账、流式）
  cases/ materials/ facts/   个案、材料识别、事实底稿
  precheck/      材料预检
  ds160/         DS-160 核对
  interview/     模拟面签（voice/ 是语音通道）
  evaluation/    评估报告
  knowledge/     资料库
frontend/src/
  app/           外壳：布局、路由、通知
  features/      各功能模块的页面
evals/           AI 输出的评测场景和假材料
scripts/         一键启动程序
docs/            使用说明、开发规划
```

后端和前端的功能模块都按目录自动发现，新增模块不需要改公共代码。开发约定见 [CLAUDE.md](CLAUDE.md)。

## 测试和评测

```bash
make lint && make test
```

自动化测试不调用真实模型。AI 输出的质量另有一套评测（`evals/`）：用虚构的材料和设定好的场景调用真实模型，再由模型按评分标准判定。用法见 [evals/README.md](evals/README.md)。

仓库里的测试材料全部是虚构的，不含任何真实的个人信息。请不要提交真实的证件、姓名或联系方式。

## 现状和已知限制

这是一个早期版本，适合单机试用，还不适合直接部署成多人使用的线上服务：

- **没有登录和权限**：能打开页面的人可以看到全部个案和录音。请只在本机或受信任的内网里运行。
- **语音延迟**：申请人说完到面试官开口约 3 秒。
- **语音识别会听错字**，偶尔影响意思；口音、外放、嘈杂环境下的效果没有充分测试。
- **语音通道按单进程设计**，没有考虑多实例部署。
- **内置的政策条目没有经过人工核实**，导入后默认是"未核实"状态，核实前不会被当作依据。
- **内置的面试题库没有经过专业人员审阅**。
- 一键启动脚本还没有在各种 Windows 和 macOS 环境下充分验证。

## 文档

- 使用说明：[docs/使用说明.md](docs/使用说明.md)
- 开发约定：[CLAUDE.md](CLAUDE.md)
- 开发规划和进度：[docs/superpowers/specs/2026-12-07-visainterview-dev-plan-design.md](docs/superpowers/specs/2026-12-07-visainterview-dev-plan-design.md)
- 语音方案的实测报告：[spikes/voice/REPORT.md](spikes/voice/REPORT.md)

## 参与贡献

欢迎提 Issue 和 Pull Request。提交前请：

1. 阅读 [CLAUDE.md](CLAUDE.md) 里的开发约定；
2. 先写会失败的测试，再写实现；
3. 确认 `make lint && make test` 全部通过；
4. 涉及 AI 输出的改动，在 `evals/` 里补上评测场景。

## 许可证

[MIT](LICENSE)
