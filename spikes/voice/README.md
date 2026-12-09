# S1 语音延迟实测：怎样重跑

一次性验证，不进产品，没有自动化测试。结论见 `REPORT.md`。部署位置或网络出口变了以后，照这里重跑一遍。

## 准备

- 机器接在公司办公网络上，装有 uv 和 Google Chrome（测量用无头 Chrome，不另外下载浏览器）。
- 在 shell 里设置环境变量。本目录不读 `.env`，不要把密钥写进任何文件：
  - `LLM_BASE_URL`：中转站的站点根地址，不带 `/v1`
  - `LLM_KEY`：密钥
  - 可选 `CONTROLLER_MODEL`：控制层替身用的文字模型，默认 `gemini-3.5-flash-lite`
- 在本目录执行 `uv sync`。

## 重跑一次完整测量

    uv run python gen_clips.py            # 生成测试音频，已有的不重做（clips/ 已随目录提供）
    uv run python bench_controller.py     # 控制层替身单独耗时 → results/controller.json
    uv run python probe_direct.py         # 浏览器能否直连、实时对话会话是否可用 → results/direct-probe.json
    sh run_all.sh 上午                     # 一个时段的全部正式测量，三条队列并行，约 70 分钟
    uv run python summarize.py            # 汇总 → results/summary.json，REPORT.md 的数字出自这里

`run_all.sh` 的参数是时段说明（上午、下午），会写进每个结果文件。计划要求工作日上午、下午各跑一遍。

单跑一项：

    uv run python run_bench.py --config realtime --lang en                      # 配置一：实时模型 + 逐句工具调用
    uv run python run_bench.py --config pipeline --asr live --lang zh           # 配置二：识别 + 控制层 + 合成
    uv run python run_bench.py --config free --lang en --items scenario         # 配置三：实时模型自己提问 + 旁路监督
    uv run python run_bench.py --config realtime --lang en --items stability --minutes 10

`run_bench.py` 自己启动中转服务（默认端口 8765，`--port` 可改），用无头 Chrome 打开 `web/index.html`，
把 `clips/` 的音频在页面里当作麦克风输入送进采集链路（不经过扬声器和真实麦克风）。
每次运行写一个 `results/<时间>-<配置>-<服务>-<语言>-relay[-标签].json`。

| 参数 | 含义 |
|---|---|
| `--items` | `latency`（30 条回答的 N1 和关键信息识别）、`barge`（20 次打断的 N2）、`overlong`（4 条长回答，面试官打断）、`reconnect`（断线恢复）、`stability`（连续对话）、`scenario`（20 轮剧本，看面试官是否守规矩） |
| `--silence-ms` | 静音多久算说完，默认 500 |
| `--eager-ms` | 仅配置二：静音多久就先开工（识别、控制层、合成提前做，音频等静音满了再放） |
| `--barge-mode` | `server`：由服务端或中转通知浏览器停；`local`：浏览器自己检测到开口就停 |
| `--speak tts` | 配置一的变体：实时模型只负责听，说的部分改用流式合成 |
| `--ctrl instant --tts-cache` | 控制层不调模型、固定问题的音频预先合成。只用来量延迟下限，不是可用的配置 |
| `--interrupt server` | 实时会话里让服务端自动取消被打断的应答。**有风险，见下** |

## 两条必须知道的注意事项

1. **不要随便用 `--interrupt server`，也不要随便跑 `probe_realtime_close.py`。** 实时会话里，应答刚创建（约 0.3 秒内）
   就被取消时，中转站会以 `1008 usage_incomplete` 关闭会话；2026-12-07 连续触发 8 次后，整个账号的实时对话会话被
   临时封禁（403 `realtime_usage_integrity_hold`），约一小时内自动解除。默认的 `--interrupt none` 不取消应答。
2. 合成接口对几百字的长文本会卡住不返回，`gen_clips.py` 因此逐句合成再拼接。

## 手动试用

    uv run uvicorn relay:app --port 8765

浏览器开 http://localhost:8765 ，戴耳机（不戴耳机时面试官的声音会被麦克风收进去，触发打断），选配置后点"开始"。

## 文件

| 文件 | 作用 |
|---|---|
| `controller.py` | 对话控制层替身（逐句决定下一句）、配置三的策略提示词和旁路监督、只用于量下限的即时替身 |
| `relay.py` | 中转服务，三个 WebSocket 端点 `/ws/realtime`、`/ws/pipeline`、`/ws/free` |
| `realtime_adapter.py` | 配置一和配置三（`mode=free`）：接 `gpt-realtime-2.1` |
| `pipeline_adapter.py` | 配置二：流式识别或整段识别 + 控制层 + 流式合成 |
| `web/index.html` | 浏览器端：采音、能量检测、播放、打点；也是手动试用页面 |
| `run_bench.py`、`run_all.sh` | 自动测量 |
| `bench_controller.py`、`probe_direct.py`、`probe_realtime_close.py` | 单项探测 |
| `summarize.py` | 把 `results/` 汇总成表，并按挂牌价估算费用 |
| `gen_clips.py`、`clips/` | 测试音频，全部是合成的、编造的人物和内容 |
| `results/` | 每次运行的原始记录 |

## 指标口径

所有时间点都在浏览器端取得。
- N1 = 浏览器开始播放回应第一帧的时刻 − 浏览器送出的最后一个有声帧的结束时刻（对实际送出的音频做能量检测）。
- N2 = 播放停止的时刻 − 浏览器检测到的第一个有声帧的起点。
- 没有计入声卡输出延迟和真实麦克风、扬声器的声学延迟。
