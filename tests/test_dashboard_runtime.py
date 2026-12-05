"""Exercise the first real MCP call and discovery across independent clients."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.request import urlopen

from handoff_mcp.adapters import MockAdapter
from handoff_mcp.contracts import SERVER_VERSION
from handoff_mcp.dashboard import create_dashboard
from handoff_mcp.dashboard_runtime import DashboardLauncher, instance_at, state_identity
from handoff_mcp.engine import HandoffEngine
from handoff_mcp.server import MCPServer

ROOT = Path(__file__).resolve().parents[1]


def call(name, **arguments):
    return {"id": 3, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


class DashboardLaunchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name).resolve() / "state"
        self.engine = HandoffEngine(MockAdapter(), self.state)

    def test_discovery_failure_and_disabled_mode(self):
        launcher = Mock(side_effect=OSError("cannot bind"))
        server = MCPServer(self.engine, dashboard=launcher)
        server.dispatch({"id": 1, "method": "initialize", "params": {"protocolVersion":"2025-06-18"}})
        server.dispatch({"id": 2, "method": "tools/list"})
        server.dispatch(call("get_step"))
        launcher.assert_not_called()
        result = server.dispatch(call("list_sessions"))["result"]
        self.assertFalse(result["isError"])
        self.assertNotIn("dashboard_url", result["structuredContent"])
        launcher.assert_called_once()
        self.assertIsNone(DashboardLauncher(self.state, mode="off")())
        self.assertFalse((self.state / ".dashboard").exists())

    def test_browser_opens_once_for_shared_instance_and_never_in_server_mode(self):
        server = create_dashboard(self.engine, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch("handoff_mcp.dashboard_runtime.background") as launch, patch.dict(os.environ, {"DISPLAY": ":0"}):
                port = server.server_port
                url = f"http://127.0.0.1:{port}"
                self.assertEqual(DashboardLauncher(self.state, port, "server")(), url)
                launch.assert_not_called()
                for _ in range(2):
                    self.assertEqual(DashboardLauncher(self.state, port)(), url)
                launch.assert_called_once_with([sys.executable, "-m", "webbrowser", "-t", url])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_discovery_rejects_previous_dashboard_version(self):
        with patch("handoff_mcp.dashboard.SERVER_VERSION", "1.3.1", create=True):
            previous = create_dashboard(self.engine, 0)
        current = create_dashboard(self.engine, 0)
        servers = [previous, current]
        threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in servers]
        for thread in threads:
            thread.start()
        try:
            identity = state_identity(self.state)
            self.assertIsNone(instance_at(previous.server_port, identity))
            self.assertIsNotNone(instance_at(current.server_port, identity))
            with urlopen(f"http://127.0.0.1:{current.server_port}/health", timeout=3) as response:
                self.assertEqual(json.load(response)["version"], SERVER_VERSION)
            launcher = DashboardLauncher(self.state, previous.server_port, "server")
            with patch.object(launcher, "start", return_value=(current.server_port, "current")) as start:
                self.assertEqual(launcher(), f"http://127.0.0.1:{current.server_port}")
                start.assert_called_once()
        finally:
            for server, thread in zip(servers, threads):
                server.shutdown()
                server.server_close()
                thread.join()

    def test_concurrent_stdio_clients_share_fallback_port_and_real_board(self):
        # Occupy the preferred port with a dashboard belonging to a different state.
        other = HandoffEngine(MockAdapter(), Path(self.temp.name) / "other")
        occupied = create_dashboard(other, 0)
        thread = threading.Thread(target=occupied.serve_forever, daemon=True)
        thread.start()
        def stdio(*requests):
            process = subprocess.run([sys.executable, str(ROOT / "server_entry.py"), "--port",
                                      str(occupied.server_port), "--state-dir", str(self.state)],
                                     input="".join(json.dumps({"jsonrpc": "2.0", **r}) + "\n" for r in requests),
                                     env={**os.environ, "RELAY_DASHBOARD": "server", "HANDOFF_BACKUP_MODE": "mock"},
                                     capture_output=True, text=True, encoding="utf-8", timeout=18)
            self.assertEqual(process.returncode, 0, process.stderr)
            results = [json.loads(line)["result"] for line in process.stdout.splitlines()]
            for result in results:
                if "structuredContent" in result:
                    self.assertIn("dashboard_url", result["structuredContent"], process.stderr)
            return results
        try:
            stdio({"method":"initialize","id":1,"params":{"protocolVersion":"2025-06-18"}},
                  {"method":"tools/list","id":2})
            self.assertFalse((self.state / ".dashboard").exists())
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                rows = list(pool.map(lambda _: stdio(call("list_sessions"))[0]["structuredContent"], range(6)))
            url = rows[0]["dashboard_url"]
            self.assertEqual({row["dashboard_url"] for row in rows}, {url})
            self.assertNotEqual(url, f"http://127.0.0.1:{occupied.server_port}")
            step = {"id":"one", "goal":"Check the UI", "input":{"goal":"Check the UI"}}
            started = stdio(call("start_session", task="Test board", steps=[step], execution_mode="parallel"))
            sid = started[0]["structuredContent"]["session_id"]
            claim = stdio(call("claim_next_step", session_id=sid, agent_id="test-worker"))[0]["structuredContent"]["step"]
            stdio(call("update_step_progress", session_id=sid, agent_id="test-worker", step_id="one",
                       claim_token=claim["claim_token"], progress_percent=42, message="UI checked"))
            with urlopen(url + "/api/board", timeout=3) as response:
                row = json.load(response)["sessions"][0]["steps"][0]
            self.assertEqual((row["owner"], row["progress_percent"]), ("test-worker", 42))
            self.assertNotIn("claim_token", row)
        finally:
            (self.state / ".dashboard/port").unlink(missing_ok=True)
            occupied.shutdown()
            occupied.server_close()
            thread.join()
