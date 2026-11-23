#!/usr/bin/env python3
"""relay-mcp 环境自检：Python、模块、MCP 入口、全局配置与本地模型连通性。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))


def report(name: str, ok: bool, detail: str = "") -> None:
    mark = "OK  " if ok else "FAIL"
    suffix = f" — {detail}" if detail else ""
    print(f"[{mark}] {name}{suffix}")


def check_backup(base_url: str, timeout: float) -> bool:
    base = base_url.rstrip("/")
    candidates = [f"{base}/api/tags", f"{base}/v1/models"]
    for url in candidates:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                response.read(512)
            return True
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            continue
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="relay-mcp 环境自检")
    parser.add_argument("--base-url", default=os.getenv("HANDOFF_BACKUP_BASE_URL", "http://127.0.0.1:11434"))
    parser.add_argument("--config", type=Path, default=Path.home() / ".workbuddy" / "mcp.json")
    parser.add_argument("--timeout", type=float, default=2.0)
    args = parser.parse_args()

    failures: list[str] = []

    ok = sys.version_info >= (3, 10)
    report("Python >= 3.10", ok, sys.version.split()[0])
    if not ok:
        failures.append("Python 版本过低")

    entry = REPO_ROOT / "server_entry.py"
    report("MCP 入口存在", entry.exists(), str(entry))
    if not entry.exists():
        failures.append("server_entry.py 缺失")

    try:
        from handoff_mcp.contracts import SERVER_NAME, TOOL_DEFINITIONS
        from handoff_mcp.engine import HandoffEngine
        from handoff_mcp.server import MCPServer

        report("模块可导入", True, f"{SERVER_NAME}, {len(TOOL_DEFINITIONS)} 个工具")
        _ = (HandoffEngine, MCPServer)
    except Exception as exc:  # noqa: BLE001 - 自检需报告任何导入异常
        report("模块可导入", False, f"{type(exc).__name__}: {exc}")
        failures.append("模块导入失败")

    if args.config.exists():
        try:
            config = json.loads(args.config.read_text(encoding="utf-8"))
            registered = "relay-mcp" in (config.get("mcpServers") or {})
        except (OSError, ValueError) as exc:
            registered = False
            report("全局 MCP 配置", False, f"解析失败: {exc}")
            failures.append("全局 MCP 配置损坏")
        else:
            report("全局 MCP 配置", registered, str(args.config))
            if not registered:
                print("  提示：运行 python scripts/install_mcp.py 注册")
    else:
        report("全局 MCP 配置", False, f"文件不存在: {args.config}")
        print("  提示：运行 python scripts/install_mcp.py 注册")

    reachable = check_backup(args.base_url, args.timeout)
    if reachable:
        report("本地备选模型服务", True, args.base_url)
    else:
        print(f"[WARN ] 本地备选模型服务未连通 — {args.base_url}（服务未启动不影响安装）")

    if failures:
        print(f"\n自检失败 {len(failures)} 项：{'; '.join(failures)}")
        return 1
    print("\n自检通过。新注册的 MCP 需在连接器管理页点“信任”启用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
