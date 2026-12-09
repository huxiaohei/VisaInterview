"""命令行工具。

uv run python -m app.cli export-openapi var/openapi.json
"""

import argparse
import json
from pathlib import Path


def export_openapi(path: str) -> None:
    """把接口定义写到文件，供 make api-types 生成前端类型（不需要启动服务）。"""
    from app.main import create_app

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(create_app().openapi(), ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    openapi = sub.add_parser("export-openapi", help="导出接口定义（OpenAPI JSON）")
    openapi.add_argument("path")
    args = parser.parse_args()
    if args.command == "export-openapi":
        export_openapi(args.path)


if __name__ == "__main__":
    main()
