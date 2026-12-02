#!/usr/bin/env python3
"""把 relay-mcp 注册到全局 MCP 配置，一次安装，所有项目和技能共享。

默认写入 ~/.workbuddy/mcp.json，只增改 relay-mcp 自己的条目，
保留已有 server 与顶层字段。密钥不写入仓库，也不写明文到命令行历史。

用法：
    python scripts/install_mcp.py --base-url http://127.0.0.1:11434 --model qwen2.5-coder:7b-instruct
    python scripts/install_mcp.py --print-only
    python scripts/install_mcp.py --remove
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = Path.home() / ".workbuddy" / "mcp.json"
DEFAULT_SERVER_NAME = "relay-mcp"
DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen2.5-coder:7b-instruct"


def build_entry(args: argparse.Namespace) -> dict[str, Any]:
    """构造 server 配置条目；入口用绝对路径，不依赖 cwd。"""
    entry_path = REPO_ROOT / "server_entry.py"
    if not entry_path.exists():
        raise SystemExit(f"找不到 MCP 入口: {entry_path}")
    command = sys.executable
    env = {
        "HANDOFF_BACKUP_MODE": "openai",
        "HANDOFF_BACKUP_BASE_URL": args.base_url,
        "HANDOFF_BACKUP_MODEL": args.model,
        "HANDOFF_BACKUP_API_KEY": "",
        "HANDOFF_STATE_DIR": str(Path(os.getenv("HANDOFF_STATE_DIR") or Path.home() / ".workbuddy/relay-mcp/sessions").resolve()),
        "PYTHONUTF8": "1",
    }
    if args.mock:
        env["HANDOFF_BACKUP_MODE"] = "mock"
        env["HANDOFF_MOCK_SEQUENCE"] = args.mock
    return {
        "command": command,
        "args": [str(entry_path)],
        "env": env,
    }


def shutil_which(name: str) -> str | None:
    import shutil

    return shutil.which(name)


def load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"mcpServers": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"无法解析现有配置 {path}: {exc}；未做任何修改") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"配置顶层必须是对象: {path}；未做任何修改")
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
    if not isinstance(servers, dict):
        raise SystemExit(f"mcpServers 必须是对象: {path}；未做任何修改")
    data["mcpServers"] = servers
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="安装 relay-mcp 到全局 MCP 配置")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="配置文件路径")
    parser.add_argument("--name", default=DEFAULT_SERVER_NAME, help="server 条目名")
    parser.add_argument("--base-url", default=os.getenv("HANDOFF_BACKUP_BASE_URL", DEFAULT_BASE_URL))
    parser.add_argument("--model", default=os.getenv("HANDOFF_BACKUP_MODEL", DEFAULT_MODEL))
    parser.add_argument("--mock", help="使用 mock 模式并指定结果序列 JSON，仅调试用")
    parser.add_argument("--print-only", action="store_true", help="只打印条目，不写文件")
    parser.add_argument("--remove", action="store_true", help="从配置中移除该 server")
    args = parser.parse_args()

    config = load_config(args.config)

    if args.remove:
        removed = config["mcpServers"].pop(args.name, None)
        if args.print_only:
            print(json.dumps({"removed": args.name, "found": removed is not None}, ensure_ascii=False, indent=2))
            return 0
        if removed is None:
            print(f"配置中没有 {args.name}，无需移除")
            return 0
        args.config.parent.mkdir(parents=True, exist_ok=True)
        args.config.write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"已从 {args.config} 移除 {args.name}")
        return 0

    entry = build_entry(args)
    if args.print_only:
        print(json.dumps({"mcpServers": {args.name: entry}}, ensure_ascii=False, indent=2))
        return 0

    config["mcpServers"][args.name] = entry
    args.config.parent.mkdir(parents=True, exist_ok=True)
    args.config.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"已写入 {args.config}")
    print(f"  server: {args.name}")
    print(f"  入口:   {entry['args'][0]}")
    print(f"  模型:   {entry['env']['HANDOFF_BACKUP_MODEL']} @ {entry['env']['HANDOFF_BACKUP_BASE_URL']}")
    print("注意：新 MCP 不会自动激活，需在连接器管理页的自定义连接器入口点“信任”启用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
