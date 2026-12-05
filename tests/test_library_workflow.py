"""Exercise installed-style stdio entry points across independent host processes."""

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from handoff_mcp.adapters import MockAdapter
from handoff_mcp.contracts import TOOL_DEFINITIONS
from handoff_mcp.engine import HandoffEngine
from handoff_mcp.server import MCPServer


ROOT = Path(__file__).resolve().parents[1]


def stdio(state, *calls):
    requests = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"method": "notifications/initialized"}]
    for index, (name, arguments) in enumerate(calls, 2):
        requests.append({"id": index, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
    messages = "".join(json.dumps({"jsonrpc": "2.0", **item}) + "\n" for item in requests)
    result = subprocess.run([sys.executable, "-B", str(ROOT / "server_entry.py"), "--state-dir", str(state)],
                            env={**os.environ, "RELAY_DASHBOARD": "off", "HANDOFF_BACKUP_MODE": "mock"},
                            input=messages, capture_output=True, text=True, encoding="utf-8", timeout=30,
                            cwd=state, check=True)
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert [item["id"] for item in replies] == list(range(1, len(calls) + 2)), replies
    return [reply["result"] for reply in replies[1:]]


class LibraryWorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def test_two_hosts_recall_grouped_memory_and_open_historical_evidence(self):
        base = {"project": "商城", "group": "Web 分析", "title": "目录接口",
                "source_key": "catalog-contract", "markdown": "# 目录接口\n\n## 分页\nnext_cursor 为空时结束。\n"}
        other = {**base, "project": "另一项目", "markdown": "# 另一个项目\n其分页规则只对该项目有效。"}
        first, duplicate, isolated = stdio(self.state, ("import_document", base),
                                            ("import_document", base), ("import_document", other))
        for reply in (first, duplicate, isolated):
            self.assertFalse(reply["isError"], reply)
        doc = first["structuredContent"]
        self.assertEqual(doc["version"], duplicate["structuredContent"]["version"])
        self.assertNotEqual(doc["document_id"], isolated["structuredContent"]["document_id"])
        self.assertIn("分页", doc["sections"])
        citation = {"document_id": doc["document_id"], "version": doc["version"], "section": "分页"}
        memory_args = {"project": "商城", "group": "Web 分析", "title": "分页终止条件",
                       "markdown": "next_cursor 为空时结束，可用最后一页样本复核。", "citations": [citation]}
        saved, = stdio(self.state, ("save_memory", memory_args))
        self.assertFalse(saved["isError"], saved)
        memory = saved["structuredContent"]
        query = {"project": "商城", "groups": ["Web 分析"], "query": "分页", "kind": "memory"}
        template = {"task": "核对目录分页", "session_id": "case-web", "template": "web-analysis", "project": "商城"}
        session, matching, unrelated = stdio(self.state, ("start_session", template), ("search_knowledge", query),
                                              ("search_knowledge", {**query, "groups": ["移动端分析"]}))
        self.assertEqual(session["structuredContent"]["next_step"]["knowledge"]["groups"], query["groups"])
        self.assertEqual([item["artifact"] for item in matching["structuredContent"]["results"]], [memory["artifact"]])
        self.assertEqual(unrelated["structuredContent"]["results"], [])
        report = {"session_id": "case-web", "step_id": "recall", "status": "success",
                  "result": {"content": "读取了两份快照", "artifacts": [doc["artifact"], memory["artifact"], "private.log"]}}
        submitted, board = stdio(self.state, ("report_primary_result", report), ("list_sessions", {}))
        self.assertFalse(submitted["isError"], submitted)
        self.assertEqual(board["structuredContent"]["sessions"][0]["steps"][0]["knowledge_artifacts"],
                         [doc["artifact"], memory["artifact"]])
        self.assertNotIn("private.log", str(board))
        updated, hidden, stale, historic = stdio(
            self.state, ("import_document", {**base, "markdown": "# 目录接口\n\n## 分页\n使用 has_more。"}),
            ("search_knowledge", query), ("read_memory", {"memory_id": memory["memory_id"]}),
            ("read_document", citation))
        self.assertEqual(updated["structuredContent"]["version"], doc["version"] + 1)
        self.assertEqual(hidden["structuredContent"]["results"], [])
        self.assertTrue(stale["structuredContent"]["stale"])
        self.assertIn("next_cursor", historic["structuredContent"]["markdown"])

    def test_hosted_url_import_preserves_origin_across_redirection_and_errors(self):
        server = MCPServer(HandoffEngine(MockAdapter([]), self.state))

        def call(arguments):
            return server.dispatch({"id": 1, "method": "tools/call",
                                    "params": {"name": "import_document", "arguments": arguments}})["result"]

        url = "https://example.com/reference"
        form = {"project": "Docs", "group": "API", "url": url}
        first_page = ("Guide", "# Guide\n\n## Setup\nRun checks.", "https://example.com/v1")
        second_page = ("Guide", "# Guide\n\n## Setup\nRun new checks.", "https://example.com/v2")
        with patch("handoff_mcp.server.fetch_document", side_effect=[first_page, ValueError("timed out"), second_page]):
            first = call(form)["structuredContent"]
            self.assertTrue(call(form)["isError"])
            self.assertEqual(server.library.read_document(first["document_id"])["markdown"].strip(), first_page[1])
            second = call(form)["structuredContent"]
        self.assertEqual(first["document_id"], second["document_id"])
        self.assertEqual(second["version"], 2)
        self.assertEqual(second["source_url"], second_page[2])

    def test_template_catalog_context_and_no_automatic_model_call_on_blocker(self):
        repo = str(self.state.resolve())
        cases = [("software-development", {"repository": repo, "worktree": repo, "base_commit": "abc123"}),
                 ("web-analysis", {"samples": ["one.json", "two.json"], "parser": "parse.py"}),
                 ("mobile-analysis", {"platform": "Android", "builds": ["v1", "v2"], "tool_versions": "SDK 35"})]
        catalog, *sessions = stdio(self.state, ("list_task_templates", {}), *[
            ("start_session", {"task": "复核样例", "template": name, "project": "样例",
                               "session_id": name, "context": args}) for name, args in cases])
        self.assertEqual({t["template"] for t in catalog["structuredContent"]["templates"]}, {name for name, _ in cases})
        for (name, inputs), reply in zip(cases, sessions):
            self.assertFalse(reply["isError"], reply)
            session = reply["structuredContent"]
            self.assertEqual([step["step_id"] for step in session["progress"]][0::3], ["recall", "archive"])
            step_name = session["progress"][1]["step_id"]
            stage, blocked = stdio(self.state, ("get_step", {"session_id": name, "step_id": step_name}),
                                   ("report_primary_result", {"session_id": name, "step_id": "recall",
                                                              "status": "inability", "reason": "缺少样本", "result": ""}))
            self.assertEqual(stage["structuredContent"]["input"]["payload"], {"task": "复核样例", **inputs})
            if name == "software-development":
                self.assertEqual(stage["structuredContent"]["input"]["constraints"]["write_paths"], [repo])
            self.assertIsNone(blocked["structuredContent"]["terminal_reason"])
            self.assertEqual(blocked["structuredContent"]["state"], "paused")
            self.assertEqual(blocked["structuredContent"]["attempt"], 0)

    def test_snapshot_metadata_and_group_counts_match_discovery_contract(self):
        form = {"project": "契约", "group": "资料", "title": "接口", "source_key": "api",
                "markdown": "# 接口\n\n## 分页\nnext_cursor\n"}
        first, revised = stdio(self.state, ("import_document", form),
                              ("import_document", {**form, "markdown": form["markdown"] + "结束。\n"}))
        original = first["structuredContent"]
        current = revised["structuredContent"]
        saved, groups, historical = stdio(
            self.state,
            ("save_memory", {"project": "契约", "group": "资料", "title": "待验证", "markdown": "假设",
                             "citations": [], "status": "draft"}),
            ("list_knowledge_groups", {"project": "契约"}),
            ("read_document", {"document_id": current["document_id"], "version": 1, "section": "分页"}))
        definitions = {tool["name"]: tool for tool in TOOL_DEFINITIONS}
        for tool, reply in (("import_document", first), ("import_document", revised),
                            ("save_memory", saved), ("read_document", historical)):
            self.assertFalse(reply["isError"], reply)
            record = reply["structuredContent"]
            self.assertLessEqual(record.keys(), definitions[tool]["outputSchema"]["properties"].keys())
            self.assertIsNotNone(datetime.fromisoformat(record["created_at"]).utcoffset())
        self.assertEqual(original["sha256"], hashlib.sha256(form["markdown"].encode()).hexdigest())
        self.assertEqual(historical["structuredContent"]["sha256"], original["sha256"])
        self.assertEqual(historical["structuredContent"]["created_at"], original["created_at"])
        self.assertNotEqual(current["sha256"], original["sha256"])
        counts = groups["structuredContent"]["groups"][0]
        self.assertEqual(counts, {"project": "契约", "group": "资料", "public": False, "document_count": 1, "memory_count": 1})
        group_schema = definitions["list_knowledge_groups"]["outputSchema"]["properties"]["groups"]["items"]
        self.assertLessEqual(counts.keys(), group_schema["properties"].keys())

    def test_template_and_custom_inputs_reject_mixed_forms_before_creating_sessions(self):
        custom = {"task": "测试参数", "steps": [{"id": "one", "goal": "读取", "input": {"goal": "读取"}}]}
        invalid = [{**custom, "template": "web-analysis"},
                   {**custom, "template": "web-analysis", "project": "商城"},
                   {**custom, "context": {}}, {**custom, "project": "商城"},
                   {**custom, "groups": ["接口"]},
                   {"task": "测试参数", "template": "web-analysis"}]
        replies = stdio(self.state, *[("start_session", form) for form in invalid], ("list_sessions", {}))
        for reply in replies[:-1]:
            self.assertTrue(reply["isError"], reply)
        self.assertEqual(replies[-1]["structuredContent"]["sessions"], [])

    def test_template_deadline_supports_development_work_and_explicit_override(self):
        template = {"task": "开发任务", "template": "software-development", "project": "应用"}
        custom = {"task": "旧版步骤", "steps": [{"id": "one", "goal": "读取", "input": {"goal": "读取"}}]}
        default, explicit, legacy = stdio(
            self.state, ("start_session", template),
            ("start_session", {**template, "policy": {"max_wall_time_ms": 60000}}),
            ("start_session", custom))
        self.assertEqual(default["structuredContent"]["policy"]["max_wall_time_ms"], 14400000)
        self.assertEqual(explicit["structuredContent"]["policy"]["max_wall_time_ms"], 60000)
        self.assertEqual(legacy["structuredContent"]["policy"]["max_wall_time_ms"], 600000)
