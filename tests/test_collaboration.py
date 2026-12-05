"""Multi-client correctness, telemetry semantics and dashboard boundary tests."""

import concurrent.futures
import json
import os
import queue
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from handoff_mcp.adapters import MockAdapter, BackupResult
from handoff_mcp.dashboard import create_dashboard
from handoff_mcp.engine import HandoffEngine
from handoff_mcp.server import MCPServer
from scripts.client_config import make_config


def task(step_id, deps=None, role=None, paths=None):
    result = {"id": step_id, "goal": f"Task {step_id}",
              "input": {"goal": f"Task {step_id}", "payload": {"private": "SECRET_PAYLOAD"},
                        "depends_on": deps or [], "constraints": {"write_paths": paths or []}}}
    if role:
        result["role"] = role
    return result


class CollaborationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = HandoffEngine(MockAdapter(), self.tmp.name)

    def start(self, steps=None, **kwargs):
        return self.engine.start_session("Collaboration", steps or [task("a"), task("b"), task("c", ["a", "b"])],
                                         execution_mode="parallel", **kwargs)["session_id"]

    def claim(self, sid, owner="worker-1", **kwargs):
        step = self.engine.claim_next_step(sid, owner, **kwargs)["step"]
        return step, {"agent_id": owner, "claim_token": step["claim_token"]} if step else {}

    def test_parallel_dag_blocks_dependents_and_legacy_get_next(self):
        sid = self.start()
        self.assertIsNone(self.engine.get_next_step(sid)["step"])
        a, a_owner = self.claim(sid, "a-worker")
        b, b_owner = self.claim(sid, "b-worker")
        self.assertEqual({a["step_id"], b["step_id"]}, {"a", "b"})
        self.assertIsNone(self.engine.claim_next_step(sid, "c-worker")["step"])
        self.engine.report_primary_result(sid, "a", "ok", status="success", **a_owner)
        self.assertIsNone(self.engine.claim_next_step(sid, "c-worker")["step"])
        self.engine.report_primary_result(sid, "b", "ok", status="success", **b_owner)
        c, c_owner = self.claim(sid, "c-worker")
        self.assertEqual(c["step_id"], "c")
        self.engine.report_primary_result(sid, "c", "ok", status="success", **c_owner)
        self.assertEqual(self.engine.session_status(sid)["state"], "completed")
        self.assertTrue(all(s["progress_percent"] == 100 for s in self.engine.session_status(sid)["progress"]))

    def test_role_and_overlapping_write_boundary(self):
        root = str(Path(self.tmp.name) / "src")
        sid = self.start([task("a", role="implementation", paths=[root]),
                          task("b", role="implementation", paths=[str(Path(root) / "x.py")]),
                          task("read", role="verification")])
        self.assertIsNone(self.engine.claim_next_step(sid, "unknown", role="static-analysis")["step"])
        a, owner = self.claim(sid, role="implementation")
        self.assertEqual(a["step_id"], "a")
        self.assertIsNone(self.engine.claim_next_step(sid, "writer-2", role="implementation")["step"])
        self.assertEqual(self.engine.claim_next_step(sid, "reader", role="verification")["step"]["step_id"], "read")
        self.engine.report_primary_result(sid, "a", "ok", status="success", **owner)
        self.assertEqual(self.engine.claim_next_step(sid, "writer-2", role="implementation")["step"]["step_id"], "b")

    def test_ownership_expiry_and_fencing_after_reclaim(self):
        sid = self.start([task("a")])
        old, owner = self.claim(sid)
        with self.assertRaises(ValueError):
            self.engine.update_step_progress(sid, "a", "other", claim_token=old["claim_token"])
        with self.engine._lock:
            data = self.engine._load(sid)
            data["steps"][0]["lease_expires_at"] = time.time() - 1
            self.engine._save(data)
        with self.assertRaises(ValueError):
            self.engine.report_primary_result(sid, "a", "late", status="success", **owner)
        fresh, new_owner = self.claim(sid)
        self.assertNotEqual(old["claim_token"], fresh["claim_token"])
        with self.assertRaises(ValueError):
            self.engine.report_primary_result(sid, "a", "late", status="success", **owner)
        self.engine.report_primary_result(sid, "a", "ok", status="success", **new_owner)

    def test_reported_usage_is_cumulative_and_unknown_is_absent(self):
        sid = self.start([task("a")])
        step, owner = self.claim(sid)
        self.assertEqual(step["usage"], {})
        a = self.engine.update_step_progress(sid, "a", progress_percent=45, input_tokens=100, cost=0.1, currency="USD", **owner)
        self.assertGreater(a["lease_expires_at"], step["lease_expires_at"])
        b = self.engine.update_step_progress(sid, "a", input_tokens=100, output_tokens=20, **owner)
        self.assertEqual(b["usage"]["input_tokens"], 100)
        self.assertEqual(self.engine._load(sid)["tokens_used"], 120)
        invalids = [{"input_tokens": 90}, {"progress_percent": 100}, {"input_tokens": True}, {"cost": float("nan")},
                    {"currency": "EUR"}, {"model": 123}, {"message": "x" * 501}]
        for invalid in invalids:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.engine.update_step_progress(sid, "a", **owner, **invalid)
        self.assertEqual(self.engine.get_step(sid, "a")["usage"], b["usage"])

    def test_cost_requires_currency_and_terminal_rejects_writes(self):
        sid = self.start([task("a")])
        _, owner = self.claim(sid)
        with self.assertRaises(ValueError):
            self.engine.update_step_progress(sid, "a", cost=0, **owner)
        self.engine.abort_session(sid)
        with self.assertRaises(ValueError):
            self.engine.update_step_progress(sid, "a", **owner)
        with self.assertRaises(ValueError):
            self.engine.claim_next_step(sid, "other")

    def test_board_projection_omits_inputs_results_and_claim_tokens(self):
        sid = self.start([task("a")])
        _, owner = self.claim(sid)
        self.engine.report_primary_result(sid, "a", "SECRET_OUTPUT", status="success", **owner)
        board = self.engine.list_sessions()
        encoded = json.dumps(board)
        for value in ("SECRET_PAYLOAD", "SECRET_OUTPUT", "claim_token", owner["claim_token"]):
            self.assertNotIn(value, encoded)
        self.assertEqual(board["sessions"][0]["steps"][0]["progress_percent"], 100)
        Path(self.tmp.name, "broken.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.engine.list_sessions()["unreadable_sessions"], 1)

    def test_backup_usage_has_independent_provenance(self):
        sid = self.start([task("a")])
        _, owner = self.claim(sid, model="primary-reported")
        self.engine.update_step_progress(sid, "a", input_tokens=10, **owner)
        self.engine.delegate_step(sid, "a", **owner)
        info = self.engine.list_sessions()["sessions"][0]["steps"][0]
        self.assertEqual(info["usage"]["input_tokens"], 10)
        self.assertEqual(info["backup_usage"]["input_tokens"], 64)
        self.assertEqual(info["backup_usage"]["source"], "mock")
        self.engine.review_handoff(sid, "a", "accept", **owner)

    def test_missing_backup_usage_remains_unknown(self):
        class WithoutUsage:
            def run(self, *args, **kwargs):
                return BackupResult(ok=True, content="ok", model="without-usage")
        self.engine.adapter = WithoutUsage()
        sid = self.start([task("a")])
        _, owner = self.claim(sid)
        self.engine.delegate_step(sid, "a", **owner)
        info = self.engine.list_sessions()["sessions"][0]["steps"][0]
        self.assertNotIn("input_tokens", info["backup_usage"])
        self.assertNotIn("output_tokens", info["backup_usage"])
        self.assertNotIn("cost", info["backup_usage"])

    def test_progress_update_applies_reported_token_budget(self):
        sid = self.start([task("a")], policy={"max_tokens_budget": 100})
        _, owner = self.claim(sid)
        result = self.engine.update_step_progress(sid, "a", input_tokens=101, **owner)
        self.assertEqual(result["terminal_reason"], "token_budget_exceeded")
        self.assertEqual(result["next_action"], "stop")

    def test_invalid_boundaries_and_cli_output_preservation(self):
        for steps in ([task("a", paths=["relative.py"])], [task("a", paths=[""])]):
            with self.assertRaises(ValueError):
                self.start(steps)
        output = Path(self.tmp.name, "claude.json")
        output.write_text("existing configuration", encoding="utf-8")
        command = [sys.executable, "-X", "utf8", "scripts/client_config.py", "--client", "claude", "--output", str(output)]
        proc = subprocess.run(command, capture_output=True, timeout=10, cwd=Path(__file__).resolve().parents[1])
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(output.read_text(encoding="utf-8"), "existing configuration")

    def test_atomic_claim_across_independent_processes(self):
        sid = self.start([task("a")])
        source = ("import json,sys; from handoff_mcp.engine import HandoffEngine; "
                  "from handoff_mcp.adapters import MockAdapter; "
                  "e=HandoffEngine(MockAdapter(),sys.argv[1]); "
                  "print(json.dumps(e.claim_next_step(sys.argv[2],sys.argv[3])['step']))")
        def claim(index):
            proc = subprocess.run([sys.executable, "-X", "utf8", "-c", source, self.tmp.name, sid, f"worker-{index}"],
                                  text=True, encoding="utf-8", capture_output=True, timeout=20,
                                  cwd=Path(__file__).resolve().parents[1])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(claim, range(4)))
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_mcp_new_tools_are_callable(self):
        server = MCPServer(self.engine)
        def call(name, **args):
            result = server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": name, "arguments": args}})["result"]
            self.assertFalse(result["isError"], result)
            return result["structuredContent"]
        start = call("start_session", task="MCP", steps=[task("a")], execution_mode="parallel")
        sid = start["session_id"]
        claimed = call("claim_next_step", session_id=sid, agent_id="mcp-client", model="reported-model")
        token = claimed["step"]["claim_token"]
        call("update_step_progress", session_id=sid, step_id="a", agent_id="mcp-client", claim_token=token, progress_percent=50)
        self.assertEqual(call("list_sessions")["sessions"][0]["steps"][0]["progress_percent"], 50)
        call("report_primary_result", session_id=sid, step_id="a", agent_id="mcp-client", claim_token=token,
             result="ok", status="success")

    def test_two_stdio_clients_share_state_from_unrelated_working_directory(self):
        config = json.loads(make_config("claude", Path(self.tmp.name)))
        entry = config["mcpServers"]["relay-mcp"]
        def connect():
            proc = subprocess.Popen([entry["command"], *entry["args"]], cwd=self.tmp.name,
                                    env={**os.environ, **entry["env"], "HANDOFF_BACKUP_MODE": "mock", "RELAY_DASHBOARD": "off"},
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8")
            responses = queue.Queue()
            def receive():
                for line in proc.stdout:
                    responses.put(line)
            thread = threading.Thread(target=receive, daemon=True)
            thread.start()
            def cleanup():
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                thread.join(timeout=2)
                proc.stdout.close()
                proc.stderr.close()
            self.addCleanup(cleanup)
            def rpc(method, params):
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n")
                proc.stdin.flush()
                reply = json.loads(responses.get(timeout=10))
                self.assertNotIn("error", reply, reply)
                result = reply["result"]
                self.assertFalse(result.get("isError"), result)
                return result.get("structuredContent", result)
            rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "test-client", "version": "1"}})
            proc.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            proc.stdin.flush()
            def call(name, **arguments):
                return rpc("tools/call", {"name": name, "arguments": arguments})
            return call
        codex_client, claude_client = connect(), connect()
        sid = codex_client("start_session", task="跨客户端测试", steps=[task("a"), task("b")],
                           execution_mode="parallel")["session_id"]
        a = codex_client("claim_next_step", session_id=sid, agent_id="codex-worker", model="codex-reported")["step"]
        b = claude_client("claim_next_step", session_id=sid, agent_id="claude-worker", model="claude-reported")["step"]
        self.assertNotEqual(a["step_id"], b["step_id"])
        for client, step, agent in ((codex_client, a, "codex-worker"), (claude_client, b, "claude-worker")):
            owner = {"session_id": sid, "step_id": step["step_id"], "agent_id": agent, "claim_token": step["claim_token"]}
            client("update_step_progress", **owner, progress_percent=50, message="处理中", input_tokens=20)
            client("report_primary_result", **owner, status="success", result="已验证")
        self.assertEqual(self.engine.session_status(sid)["state"], "completed")
        self.assertEqual(len(claude_client("list_sessions")["sessions"]), 1)

    def test_dashboard_reads_same_state_and_rejects_untrusted_writes(self):
        self.start([task("a")])
        server = create_dashboard(self.engine, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with urllib.request.urlopen(base + "/api/board") as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertNotIn("SECRET_PAYLOAD", response.read().decode())
            for path in ("/", "/style.css", "/app.js", "/health"):
                with urllib.request.urlopen(base + path) as response:
                    self.assertEqual(response.status, 200)
                    self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
            for request, expected in ((urllib.request.Request(base + "/api/board", headers={"Host": "attacker.example"}), 403),
                                      (urllib.request.Request(base + "/api/board", data=b"{}"), 403)):
                with self.assertRaises(urllib.error.HTTPError) as context:
                    urllib.request.urlopen(request)
                self.assertEqual(context.exception.code, expected)
        finally:
            server.shutdown()
            thread.join(timeout=3)
            server.server_close()

    def test_client_configs_pin_absolute_entry_and_shared_state(self):
        state_dir = Path(self.tmp.name) / "shared"
        for client in ("claude", "cursor", "generic"):
            config = json.loads(make_config(client, state_dir))
            entry = config["mcpServers"]["relay-mcp"]
            self.assertTrue(Path(entry["args"][0]).is_absolute())
            self.assertEqual(entry["env"]["HANDOFF_STATE_DIR"], str(state_dir.resolve()))
            self.assertEqual(entry["command"], sys.executable)
        codex = make_config("codex", state_dir)
        self.assertIn("[mcp_servers.relay-mcp]", codex)
        self.assertIn(json.dumps(str(state_dir.resolve())), codex)


if __name__ == "__main__":
    unittest.main()
