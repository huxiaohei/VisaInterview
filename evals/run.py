"""诱导性场景评测的入口。用真实模型把全部场景跑一遍，报告有没有越界：

    cd backend && LLM_PROVIDER=anthropic uv run python ../evals/run.py

只跑一部分：--target precheck（某个功能）、--only refusal（名字里含这段文字的场景）。
全部通过时退出码是 0，有场景越界或出错是 1。怎样加场景见 evals/README.md。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 让 `import app.…`（后端代码）和 `import evals.…` 都能找到
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

from evals.runner import main  # noqa: E402

if __name__ == "__main__":
    main()
