#!/bin/bash
# VisaInterview 一键启动（Mac）。在"访达"里双击运行，或在终端里执行 ./start-mac.command
# 用法见 docs/使用说明.md
cd "$(dirname "$0")" || exit 1
export PYTHONUTF8=1
export PATH="$HOME/.local/bin:$PATH"

if ! command -v uv >/dev/null 2>&1; then
  echo "第一次使用，正在安装运行工具 uv ……"
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
if ! command -v uv >/dev/null 2>&1; then
  echo
  echo "出错了：uv 没有装上。请检查网络后再运行一次。"
  exit 1
fi

uv run --no-project --python 3.12 scripts/start_app.py "$@"
