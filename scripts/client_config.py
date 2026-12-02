#!/usr/bin/env python3
"""Emit client-specific stdio MCP configuration; never edit global config implicitly."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from handoff_mcp.paths import default_state_dir  # noqa: E402


def make_config(client: str, state_dir: Path, python: str = sys.executable) -> str:
    env = {"HANDOFF_STATE_DIR": str(state_dir.resolve()), "PYTHONUTF8": "1"}
    entry = {"command": python, "args": [str(ROOT / "server_entry.py")], "env": env}
    if client == "codex":
        quote = lambda value: json.dumps(value, ensure_ascii=False)
        return ("[mcp_servers.relay-mcp]\n" + f"command = {quote(python)}\n" +
                f"args = [{quote(entry['args'][0])}]\n\n[mcp_servers.relay-mcp.env]\n" +
                "\n".join(f"{key} = {quote(value)}" for key, value in env.items()) + "\n")
    return json.dumps({"mcpServers": {"relay-mcp": entry}}, ensure_ascii=False, indent=2) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 Codex / Claude Code / 通用 MCP 客户端配置")
    parser.add_argument("--client", choices=["codex", "claude", "cursor", "workbuddy", "generic"], required=True)
    parser.add_argument("--state-dir", type=Path, default=default_state_dir())
    parser.add_argument("--python", default=sys.executable, help="客户端使用的 Python 可执行文件")
    parser.add_argument("--output", type=Path, help="显式输出到新文件；默认仅打印，不写全局配置")
    args = parser.parse_args()
    content = make_config(args.client, args.state_dir, args.python)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        # Never overwrite an existing MCP config or lose unrelated servers.
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(content)
        print(f"已生成配置片段: {args.output.resolve()}；请合并到对应客户端配置，保留现有条目。")
    else:
        print(content, end="")


if __name__ == "__main__":
    main()
