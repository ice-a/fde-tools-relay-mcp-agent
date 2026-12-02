#!/usr/bin/env python3
"""Create an explicitly labelled demo through the real engine, in a separate directory."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_mcp.adapters import MockAdapter
from handoff_mcp.dashboard import serve_dashboard
from handoff_mcp.engine import HandoffEngine


def seed(engine: HandoffEngine) -> str:
    steps = []
    specs = [
        ("scope", "确认样本范围与证据索引", "coordinator", []),
        ("static", "还原样本调用链与关键数据结构", "static-analysis", ["scope"]),
        ("dynamic", "记录实验环境中的运行时行为", "dynamic-analysis", ["scope"]),
        ("protocol", "对照证据还原协议与算法", "protocol-analysis", ["static", "dynamic"]),
        ("verify", "独立复核实现与测试向量", "verification", ["protocol"]),
    ]
    for step_id, goal, role, deps in specs:
        steps.append({"id": step_id, "goal": goal, "role": role,
                      "input": {"goal": goal, "depends_on": deps}})
    session = engine.start_session("[演示数据] 本地样本分析 · 跨工具协作", steps, execution_mode="parallel")
    sid = session["session_id"]
    token = engine.claim_next_step(sid, "coordinator-demo", role="coordinator", model="demo-model")["step"]["claim_token"]
    engine.update_step_progress(sid, "scope", "coordinator-demo", progress_percent=99,
                                message="演示：样本范围与交接格式已确认", input_tokens=2400,
                                output_tokens=680, cost=0.012, currency="USD", claim_token=token)
    engine.report_primary_result(sid, "scope", "演示结果", status="success", agent_id="coordinator-demo", claim_token=token)
    token = engine.claim_next_step(sid, "codex-static-demo", role="static-analysis", model="demo-coder")["step"]["claim_token"]
    engine.update_step_progress(sid, "static", "codex-static-demo", progress_percent=68,
                                message="演示：已完成入口定位，正在核对交叉引用", input_tokens=18240,
                                output_tokens=3260, cost=0.084, currency="USD", claim_token=token)
    token = engine.claim_next_step(sid, "claude-dynamic-demo", role="dynamic-analysis", model="demo-analyst")["step"]["claim_token"]
    engine.update_step_progress(sid, "dynamic", "claude-dynamic-demo", progress_percent=35,
                                message="演示：正在对比三组输入的运行轨迹", claim_token=token)
    return sid


def main() -> None:
    parser = argparse.ArgumentParser(description="使用独立目录启动演示任务板，不调用付费模型")
    parser.add_argument("--state-dir", type=Path, required=True, help="必须显式指定演示目录，与实际会话隔离")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    engine = HandoffEngine(MockAdapter(), args.state_dir)
    sid = seed(engine)
    print(f"演示会话（全部数据为合成示例）: {sid}")
    serve_dashboard(engine, args.port)


if __name__ == "__main__":
    main()
