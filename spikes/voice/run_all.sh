#!/bin/sh
# 一个时段的全部正式测量，三条队列并行（各用一个端口）。用法：sh run_all.sh <时段说明，如 上午> [日志目录]
# 实时会话默认不让服务端取消应答（--interrupt none），避免触发中转站的 usage_incomplete 关闭和账号封禁。
P=${1:-未注明}; L=${2:-/tmp/voice-spike-logs}; mkdir -p "$L"
B="uv run python run_bench.py --period $P"
(   # 配置二：识别 + 控制层 + 合成
  $B --port 8771 --config pipeline --asr live --lang en
  $B --port 8771 --config pipeline --asr live --lang zh
  $B --port 8771 --config pipeline --asr live --lang en --eager-ms 200 --items latency --tag eager200
  $B --port 8771 --config pipeline --asr whisper-large-v3 --lang en --items latency
  $B --port 8771 --config pipeline --asr live --lang en --items scenario --tag scenario
  $B --port 8771 --config pipeline --asr live --lang en --items barge --barge-mode local --tag bargelocal
  $B --port 8771 --config pipeline --asr live --lang en --items stability --tag stability
) > "$L/lane-pipeline.log" 2>&1 &
(   # 配置一：实时模型 + 逐句工具调用，及其变体
  $B --port 8772 --config realtime --lang en
  $B --port 8772 --config realtime --lang zh --items latency,barge
  $B --port 8772 --config realtime --lang en --speak tts --items latency,barge --tag hybrid
  $B --port 8772 --config realtime --lang en --speak tts --ctrl instant --tts-cache --items latency --tag floor
  $B --port 8772 --config realtime --lang en --items scenario --tag scenario
  $B --port 8772 --config realtime --lang en --items barge --barge-mode local --tag bargelocal
  $B --port 8772 --config realtime --lang en --items stability --tag stability
) > "$L/lane-realtime.log" 2>&1 &
(   # 配置三：实时模型自己提问 + 旁路监督
  $B --port 8773 --config free --lang en
  $B --port 8773 --config free --lang zh --items latency,barge
  $B --port 8773 --config free --lang en --items scenario --tag scenario
  $B --port 8773 --config free --lang en --items stability --tag stability
) > "$L/lane-free.log" 2>&1 &
wait
