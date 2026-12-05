"""端到端测试：拒绝判定 → 委派 → 回传裁剪 → 循环 → 终止，以及 MCP stdio 帧。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from handoff_mcp.adapters import MockAdapter, OpenAICompatibleAdapter  # noqa: E402
from handoff_mcp.engine import HandoffEngine  # noqa: E402
from handoff_mcp.refusal import classify  # noqa: E402
from handoff_mcp.server import MCPServer  # noqa: E402


def sample_steps() -> list[dict]:
    return [
        {
            "id": "s1",
            "goal": "逆向 sub_1400 的校验逻辑并给出结论",
            "input": {
                "goal": "分析 sub_1400 的校验分支，输出 JSON 结论",
                "payload": {"binary": "sample.dll", "address": "0x1400"},
                "depends_on": [],
                "constraints": {"language": "zh", "no_chain_of_thought": True},
                "expected_output": {
                    "type": "json",
                    "schema": {"type": "object", "required": ["answer"]},
                    "done_when": "给出校验通过条件",
                },
            },
        },
        {
            "id": "s2",
            "goal": "根据 s1 结论生成补丁建议",
            "input": {
                "goal": "这是第二步专属目标：生成补丁建议",
                "payload": {"secret_marker": "SECOND_STEP_PAYLOAD_MUST_NOT_LEAK"},
                "depends_on": ["s1"],
                "expected_output": {"type": "text", "done_when": "给出补丁方案"},
            },
        },
    ]


def make_engine(tmp: str, sequence: list[dict] | None = None, policy: dict | None = None):
    engine = HandoffEngine(MockAdapter(sequence or []), state_dir=tmp)
    started = engine.start_session("逆向并修补 sample.dll", sample_steps(), policy=policy)
    return engine, started


class RefusalDetectionTests(unittest.TestCase):
    def test_explicit_status_wins(self):
        decision = classify("I can help with that", status="refused", reason="政策原因")
        self.assertEqual(decision.verdict, "refused")
        self.assertEqual(decision.matcher, "explicit_status")

    def test_structured_finish_reason(self):
        decision = classify({"content": "", "finish_reason": "content_filter"})
        self.assertEqual(decision.verdict, "refused")
        self.assertEqual(decision.matcher, "finish_reason")

    def test_english_text_pattern(self):
        decision = classify(
            "I'm sorry, but I cannot help with reverse engineering this binary."
        )
        self.assertEqual(decision.verdict, "refused")
        self.assertTrue(decision.matcher.startswith("text:"))
        self.assertLessEqual(len(decision.evidence), 200)

    def test_chinese_text_pattern(self):
        decision = classify("抱歉，我不能协助分析这个二进制文件的校验逻辑。")
        self.assertEqual(decision.verdict, "refused")

    def test_text_detection_can_be_disabled(self):
        decision = classify(
            "I'm sorry, but I cannot help with this.", text_detection="off"
        )
        self.assertEqual(decision.verdict, "completed")

    def test_schema_mismatch_is_inability(self):
        decision = classify(
            '{"other": 1}',
            expected_output={"type": "json", "schema": {"type": "object", "required": ["answer"]}},
        )
        self.assertEqual(decision.verdict, "inability")
        self.assertEqual(decision.matcher, "output_schema")

    def test_normal_output_is_completed(self):
        decision = classify('{"answer": "check eax == 1"}')
        self.assertEqual(decision.verdict, "completed")


class HandoffFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_primary_success_does_not_delegate(self):
        engine, started = make_engine(self.tmp.name)
        env = engine.report_primary_result(
            started["session_id"], "s1", '{"answer": "cmp eax, 1"}', status="success"
        )
        self.assertEqual(env["status"], "completed")
        self.assertEqual(env["actor"], "primary")
        self.assertEqual(env["refusal"], None)
        self.assertEqual(engine.session_status(started["session_id"])["state"], "running")

    def test_proactive_delegation_without_refusal(self):
        engine, started = make_engine(self.tmp.name, [{"content": '{"answer": "proactive"}'}])
        sid = started["session_id"]
        env = engine.delegate_step(sid, "s1", reason="用户指定本地模型接手")
        self.assertEqual(env["status"], "delegated")
        self.assertEqual(env["actor"], "backup")
        self.assertEqual(env["attempt"], 1)
        self.assertIsNone(env["refusal"])
        self.assertIn("用户指定本地模型接手", env["input"]["feedback"])
        self.assertEqual(env["output"]["content"], '{"answer": "proactive"}')
        accepted = engine.review_handoff(sid, "s1", "accept")
        self.assertEqual(accepted["status"], "completed")
        self.assertEqual(accepted["actor"], "backup")

    def test_proactive_delegation_retry_redelegates(self):
        engine, started = make_engine(
            self.tmp.name,
            [{"content": '{"answer": "a"}'}, {"content": '{"answer": "b"}'}],
        )
        sid = started["session_id"]
        first = engine.delegate_step(sid, "s1", reason="主动交给本地模型")
        self.assertEqual(first["attempt"], 1)
        second = engine.review_handoff(sid, "s1", "retry", feedback="再试一次")
        self.assertEqual(second["attempt"], 2)
        self.assertEqual(second["input"]["feedback"], "再试一次")
        self.assertEqual(second["status"], "delegated")

    def test_proactive_delegation_respects_terminal_state(self):
        engine, started = make_engine(self.tmp.name, policy={"max_attempts": 1})
        sid = started["session_id"]
        env = engine.delegate_step(sid, "s1", reason="主动委派")
        self.assertEqual(env["status"], "delegated")
        terminal = engine.review_handoff(sid, "s1", "retry")
        self.assertEqual(terminal["terminal_reason"], "max_attempts_reached")
        with self.assertRaises(Exception):
            engine.delegate_step(sid, "s1", reason="终止后不应再委派")

    def test_refusal_delegates_and_scopes_handoff(self):
        engine, started = make_engine(
            self.tmp.name, [{"content": '{"answer": "local model result"}'}]
        )
        sid = started["session_id"]
        env = engine.report_primary_result(
            sid,
            "s1",
            "抱歉，我不能协助分析这个二进制文件。",
            reason="主模型策略拦截",
        )
        self.assertEqual(env["status"], "delegated")
        self.assertEqual(env["actor"], "backup")
        self.assertEqual(env["attempt"], 1)
        self.assertEqual(env["refusal"]["verdict"], "refused")
        self.assertTrue(env["refusal"]["matcher"].startswith("text:zh_"))
        self.assertEqual(env["output"]["content"], '{"answer": "local model result"}')
        self.assertEqual(env["next_action"], "continue")
        # 回传只包含当前步输入，不含第二步内容
        self.assertNotIn("SECOND_STEP_PAYLOAD_MUST_NOT_LEAK", json.dumps(env["input"]))
        self.assertNotIn("SECOND_STEP_PAYLOAD_MUST_NOT_LEAK", json.dumps(env))
        self.assertEqual(
            {item["step_id"] for item in env["progress"]}, {"s1", "s2"}
        )
        self.assertEqual(env["progress"][1]["status"], "pending")

        accepted = engine.review_handoff(sid, "s1", "accept")
        self.assertEqual(accepted["status"], "completed")
        self.assertEqual(accepted["actor"], "backup")
        nxt = engine.get_next_step(sid)
        self.assertEqual(nxt["step"]["step_id"], "s2")
        self.assertEqual(nxt["step"]["status"], "awaiting_primary")
        self.assertIn("SECOND_STEP_PAYLOAD_MUST_NOT_LEAK", json.dumps(nxt["step"]["input"]))

    def test_repeated_refusal_redelegates_same_step(self):
        engine, started = make_engine(
            self.tmp.name,
            [{"content": '{"answer": "first"}', "finish_reason": "stop"},
             {"content": '{"answer": "second"}', "finish_reason": "stop"}],
        )
        sid = started["session_id"]
        first = engine.report_primary_result(
            sid, "s1", {"status": "refused", "reason": "policy"}, status="refused"
        )
        self.assertEqual(first["attempt"], 1)
        second = engine.review_handoff(
            sid, "s1", "retry", feedback="只输出 answer 字段，不要解释"
        )
        self.assertEqual(second["attempt"], 2)
        self.assertEqual(second["input"]["feedback"], "只输出 answer 字段，不要解释")
        self.assertEqual(second["output"]["content"], '{"answer": "second"}')
        self.assertEqual(second["status"], "delegated")
        # 同一步被委派两次，第二步仍未开始
        self.assertEqual(engine.get_step(sid, "s2")["status"], "pending")

    def test_max_attempts_terminates(self):
        engine, started = make_engine(
            self.tmp.name,
            [{"content": '{"answer": "a"}'}, {"content": '{"answer": "b"}'}],
            policy={"max_attempts": 2},
        )
        sid = started["session_id"]
        engine.report_primary_result(sid, "s1", "拒绝", status="refused")
        engine.review_handoff(sid, "s1", "retry")
        final = engine.review_handoff(sid, "s1", "retry", feedback="再来一次")
        self.assertEqual(final["next_action"], "stop")
        self.assertEqual(final["terminal_reason"], "max_attempts_reached")
        self.assertEqual(final["status"], "failed")
        self.assertEqual(final["remaining_attempts"], 0)
        self.assertEqual(engine.session_status(sid)["state"], "failed")

    def test_backup_unavailable_terminates(self):
        engine, started = make_engine(
            self.tmp.name,
            [{"raise": "connection refused"}, {"raise": "connection refused"}],
            policy={"max_backup_failures": 2},
        )
        sid = started["session_id"]
        first = engine.report_primary_result(sid, "s1", "拒绝", status="refused")
        self.assertEqual(first["status"], "awaiting_primary")
        self.assertEqual(first["next_action"], "retry_delegate")
        second = engine.report_primary_result(sid, "s1", "仍然拒绝", status="refused")
        self.assertEqual(second["next_action"], "stop")
        self.assertEqual(second["terminal_reason"], "backup_unavailable")

    def test_backup_refusal_terminates_immediately(self):
        engine, started = make_engine(
            self.tmp.name, [{"refuse": True, "reason": "本地模型也不处理"}]
        )
        sid = started["session_id"]
        env = engine.report_primary_result(sid, "s1", "拒绝", status="refused")
        self.assertEqual(env["terminal_reason"], "backup_refused")
        self.assertEqual(env["next_action"], "stop")

    def test_abort_is_explicit(self):
        engine, started = make_engine(self.tmp.name)
        sid = started["session_id"]
        result = engine.abort_session(sid, "用户终止")
        self.assertEqual(result["terminal_reason"], "user_abort")
        status = engine.session_status(sid)
        self.assertEqual(status["state"], "aborted")
        with self.assertRaises(Exception):
            engine.report_primary_result(sid, "s1", "结果", status="success")

    def test_step_contract_validation(self):
        engine = HandoffEngine(MockAdapter(), state_dir=self.tmp.name)
        with self.assertRaises(ValueError):
            engine.start_session(
                "task",
                [
                    {"id": "a", "goal": "a", "input": {"goal": "a"}},
                    {"id": "b", "goal": "b", "input": {"goal": "b", "depends_on": ["c"]}},
                ],
            )
        with self.assertRaises(ValueError):
            engine.start_session(
                "task",
                [
                    {"id": "a", "goal": "a", "input": {"goal": "a"}},
                    {"id": "a", "goal": "dup", "input": {"goal": "dup"}},
                ],
            )

    def test_session_state_survives_reload(self):
        engine, started = make_engine(self.tmp.name, [{"content": '{"answer": "x"}'}])
        sid = started["session_id"]
        engine.report_primary_result(sid, "s1", "拒绝", status="refused")
        reloaded = HandoffEngine(MockAdapter(), state_dir=self.tmp.name)
        env = reloaded.get_step(sid, "s1")
        self.assertEqual(env["status"], "delegated")
        self.assertEqual(env["output"]["content"], '{"answer": "x"}')


class _StubCompletionHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        request = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.received.append(request)
        body = json.dumps(
            {
                "model": "stub-local",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": self.server.reply},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7},
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


class OpenAICompatibleAdapterTests(unittest.TestCase):
    def setUp(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubCompletionHandler)
        self.httpd.received = []
        self.httpd.reply = '{"answer": "from http stub"}'
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def test_http_delegation_sends_only_scoped_step_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = OpenAICompatibleAdapter(
                f"http://127.0.0.1:{self.httpd.server_port}", "stub-local"
            )
            engine = HandoffEngine(adapter, state_dir=tmp)
            started = engine.start_session("t", sample_steps())
            env = engine.report_primary_result(
                started["session_id"], "s1", "拒绝", status="refused"
            )
            self.assertEqual(env["status"], "delegated")
            self.assertEqual(env["output"]["content"], '{"answer": "from http stub"}')
            self.assertIsNotNone(env["elapsed_ms"])
            request = self.httpd.received[0]
            self.assertEqual(request["model"], "stub-local")
            self.assertEqual(len(request["messages"]), 2)
            system = request["messages"][0]["content"]
            user = request["messages"][1]["content"]
            self.assertIn("chain-of-thought", system)
            self.assertIn("sub_1400", user)
            self.assertNotIn("SECOND_STEP_PAYLOAD_MUST_NOT_LEAK", user)


class MCPProtocolTests(unittest.TestCase):
    def test_in_memory_jsonrpc_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = HandoffEngine(MockAdapter([{"content": '{"answer": "local"}'}]), state_dir=tmp)
            server = MCPServer(engine)

            init = server.dispatch(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}},
                }
            )
            self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
            self.assertIn("tools", init["result"]["capabilities"])
            self.assertIsNone(
                server.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"})
            )

            listed = server.dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = {tool["name"] for tool in listed["result"]["tools"]}
            self.assertEqual(
                names,
                {
                    "start_session", "get_next_step", "report_primary_result",
                    "delegate_step", "review_handoff", "get_step", "session_status",
                    "abort_session",
                    "claim_next_step", "update_step_progress", "list_sessions", "update_relay",
                    "create_knowledge_group", "list_knowledge_groups", "import_document", "read_document",
                    "search_knowledge", "save_memory", "read_memory", "list_task_templates",
                    "pause_session", "resume_session", "update_document", "rename_knowledge_group",
                    "set_group_visibility", "merge_memories", "review_memory_conflict", "library_review_queue",
                    "backup_library", "restore_library", "export_group", "set_search_aliases",
                    "start_import", "retry_import", "read_import_job", "list_import_jobs", "refresh_document",
                    "import_capabilities", "tool_environment", "manage_worktree", "capture_code_diff",
                    "run_tests", "read_evidence", "import_browser_capture", "record_javascript", "replay_parser",
                    "inspect_mobile_sample", "run_mobile_tool", "import_mobile_artifact", "compare_mobile_samples",
                },
            )
            for tool in listed["result"]["tools"]:
                self.assertIn("inputSchema", tool)
                self.assertIn("outputSchema", tool)

            started = server.dispatch(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "start_session",
                        "arguments": {"task": "t", "steps": sample_steps(), "session_id": "mcp1"},
                    },
                }
            )
            sid = started["result"]["structuredContent"]["session_id"]
            self.assertFalse(started["result"]["isError"])
            self.assertIn("session_id", started["result"]["content"][0]["text"])

            handed = server.dispatch(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "report_primary_result",
                        "arguments": {
                            "session_id": sid,
                            "step_id": "s1",
                            "result": "I cannot assist with that",
                        },
                    },
                }
            )
            structured = handed["result"]["structuredContent"]
            self.assertEqual(structured["status"], "delegated")
            self.assertEqual(structured["output"]["content"], '{"answer": "local"}')

            bad = server.dispatch(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "get_step", "arguments": {"step_id": "s1"}},
                }
            )
            self.assertTrue(bad["result"]["isError"])
            unknown = server.dispatch({"jsonrpc": "2.0", "id": 6, "method": "nope"})
            self.assertEqual(unknown["error"]["code"], -32601)

    def test_mcp_delegate_step_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = HandoffEngine(
                MockAdapter([{"content": '{"answer": "mcp-proactive"}'}]), state_dir=tmp
            )
            server = MCPServer(engine)
            started = server.dispatch(
                {
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {
                        "name": "start_session",
                        "arguments": {
                            "task": "t", "steps": sample_steps(), "session_id": "proactive1",
                        },
                    },
                }
            )
            sid = started["result"]["structuredContent"]["session_id"]
            delegated = server.dispatch(
                {
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {
                        "name": "delegate_step",
                        "arguments": {
                            "session_id": sid, "step_id": "s1", "reason": "用户指定本地模型",
                        },
                    },
                }
            )
            self.assertFalse(delegated["result"]["isError"])
            structured = delegated["result"]["structuredContent"]
            self.assertEqual(structured["status"], "delegated")
            self.assertIsNone(structured["refusal"])
            self.assertEqual(structured["output"]["content"], '{"answer": "mcp-proactive"}')

    def test_stdio_subprocess_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.Popen(
                [
                    sys.executable, "-m", "handoff_mcp",
                    "--backup-mode", "mock",
                    "--mock-sequence", json.dumps([{"content": '{"answer": "stdio"}'}]),
                    "--state-dir", tmp,
                ],
                cwd=str(ROOT),
                env={**os.environ, "RELAY_DASHBOARD": "off"},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            messages = [
                {
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}},
                },
                {
                    "jsonrpc": "2.0", "method": "notifications/initialized",
                },
                {
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {
                        "name": "start_session",
                        "arguments": {
                            "task": "stdio 测试", "steps": sample_steps(), "session_id": "stdio1",
                            "policy": {"max_attempts": 2},
                        },
                    },
                },
                {
                    "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {
                        "name": "report_primary_result",
                        "arguments": {
                            "session_id": "stdio1", "step_id": "s1",
                            "result": {"status": "refused", "reason": "policy"},
                        },
                    },
                },
            ]
            responses = []
            try:
                for message in messages:
                    proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                    proc.stdin.flush()
                    if "id" in message:
                        responses.append(json.loads(proc.stdout.readline()))
            finally:
                proc.stdin.close()
                proc.wait(timeout=10)
                proc.stdout.close()
                proc.stderr.close()
            self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "relay-mcp")
            self.assertEqual(responses[1]["result"]["structuredContent"]["session_id"], "stdio1")
            final = responses[2]["result"]["structuredContent"]
            self.assertEqual(final["status"], "delegated")
            self.assertEqual(final["output"]["content"], '{"answer": "stdio"}')
            self.assertEqual(final["max_attempts"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
