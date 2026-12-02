"""python -m handoff_mcp 入口：启动 stdio MCP server。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from .adapters import MockAdapter, OpenAICompatibleAdapter, adapter_from_env
from .engine import HandoffEngine
from .server import MCPServer


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="handoff-mcp",
        description="主模型拒绝步骤时委派给本地备选小模型的 MCP server（stdio）",
    )
    parser.add_argument("--state-dir", help="共享状态目录；新安装默认 ~/.agents/relay-mcp/state，兼容已有旧目录")
    parser.add_argument("--dashboard", action="store_true", help="启动只读本地协作界面（单独运行，不占用 MCP stdio）")
    parser.add_argument("--managed-dashboard", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=8765, help="本地界面端口，默认 8765")
    parser.add_argument(
        "--backup-mode",
        choices=["env", "mock", "openai"],
        default="env",
        help="env 按环境变量选择；mock 用于测试；openai 对接 OpenAI-compatible 本地服务",
    )
    parser.add_argument("--mock-sequence", help="mock 模式的结果序列 JSON 数组")
    parser.add_argument("--backup-base-url", help="OpenAI-compatible 服务基址")
    parser.add_argument("--backup-model", help="备选小模型名称")
    parser.add_argument("--backup-api-key", help="可选 API key")
    return parser.parse_args()


def build_adapter(args: argparse.Namespace) -> Any:
    if args.backup_mode == "env":
        return adapter_from_env()
    if args.backup_mode == "mock":
        raw = args.mock_sequence or os.getenv("HANDOFF_MOCK_SEQUENCE", "[]")
        try:
            sequence = json.loads(raw)
        except ValueError as exc:
            raise SystemExit(f"--mock-sequence 不是合法 JSON: {exc}") from exc
        if not isinstance(sequence, list):
            raise SystemExit("--mock-sequence 必须是数组")
        return MockAdapter(sequence)
    base_url = args.backup_base_url or os.getenv(
        "HANDOFF_BACKUP_BASE_URL", "http://127.0.0.1:11434"
    )
    model = args.backup_model or os.getenv("HANDOFF_BACKUP_MODEL", "qwen2.5-coder:7b-instruct")
    return OpenAICompatibleAdapter(
        base_url,
        model,
        api_key=args.backup_api_key or os.getenv("HANDOFF_BACKUP_API_KEY", ""),
    )


def main() -> None:
    args = parse_args()
    adapter = build_adapter(args)
    state_dir = Path(args.state_dir) if args.state_dir else None
    engine = HandoffEngine(adapter, state_dir=state_dir)
    if args.dashboard:
        from .dashboard import serve_dashboard

        serve_dashboard(engine, args.port, managed=args.managed_dashboard)
        return
    from .dashboard_runtime import DashboardLauncher

    mode = os.getenv("RELAY_DASHBOARD", "auto").strip().lower()
    MCPServer(engine, dashboard=DashboardLauncher(engine.state_dir, args.port, mode)).serve()


if __name__ == "__main__":
    main()
