"""Exercise new tools through independent stdio hosts and their published schema."""

import inspect
import json
from pathlib import Path
import sys
import tempfile
import unittest

from handoff_mcp.adapters import MockAdapter
from handoff_mcp.contracts import TOOL_DEFINITIONS, validate_tool_arguments
from handoff_mcp.engine import HandoffEngine
from handoff_mcp.server import MCPServer
from test_library_workflow import stdio


class ExtendedProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def call(self, name, args):
        reply, = stdio(self.root, (name, args))
        self.assertFalse(reply["isError"], reply)
        output = reply["structuredContent"]
        definition = next(item for item in TOOL_DEFINITIONS if item["name"] == name)
        validate_tool_arguments(output, definition["outputSchema"])
        return output

    def test_all_registered_methods_match_published_parameter_names(self):
        server = MCPServer(HandoffEngine(MockAdapter(), self.root))
        self.assertEqual(set(server.tools), {item["name"] for item in TOOL_DEFINITIONS})
        for definition in TOOL_DEFINITIONS:
            method = server.library_tools.get(definition["name"])
            if method:
                parameters = inspect.signature(method).parameters
                self.assertLessEqual(definition["inputSchema"]["properties"].keys(), parameters.keys(), definition["name"])

    def test_stdio_management_import_backup_and_public_memory(self):
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "guide.md").write_text("# Cursor\nnext_cursor controls pagination.", encoding="utf-8")
        batch = self.call("start_import", {"project": "common", "group": "web", "directory": str(docs)})
        self.assertEqual(batch["counts"]["succeeded"], 1)
        self.call("set_group_visibility", {"project": "common", "group": "web", "public": True})
        result = self.call("search_knowledge", {"project": "app", "groups": ["web"], "query": "pagination",
            "public_groups": [{"project": "common", "group": "web"}]})
        document = result["results"][0]
        base = {"project": "app", "group": "web", "title": "Pagination", "markdown": "Follow cursor.",
                "citations": [{"document_id": document["document_id"], "version": document["version"]}],
                "public_groups": [{"project": "common", "group": "web"}],
                "applicability": {"technologies": ["Python"], "versions": ["3.10+"], "prerequisites": ["cursor endpoint"]}}
        first = self.call("save_memory", base)
        second = self.call("save_memory", {**base, "title": "Continuation"})
        conflicted = self.call("review_memory_conflict", {"memory_ids": [first["memory_id"], second["memory_id"]],
            "expected_versions": [1, 1], "reason": "Review the stopping condition"})
        self.assertEqual(len(conflicted["memories"]), 2)
        queue = self.call("library_review_queue", {"project": "app", "groups": ["web"]})
        self.assertEqual(len(queue["results"]), 2)
        self.call("review_memory_conflict", {"memory_ids": [first["memory_id"], second["memory_id"]],
            "expected_versions": [2, 2], "reason": "Compared cursor examples", "resolved": True})
        merged = self.call("merge_memories", {"memory_ids": [first["memory_id"], second["memory_id"]],
            "expected_versions": [3, 3], "title": "Unified pagination", "markdown": "Stop at empty cursor.",
            "public_groups": base["public_groups"]})
        self.assertEqual(merged["version"], 1)
        self.call("rename_knowledge_group", {"project": "common", "group": "web", "new_group": "protocol"})
        historical = self.call("read_document", {"document_id": document["document_id"], "version": 1})
        self.assertEqual(historical["group"], "web")
        backup = self.root / "backup.zip"
        self.call("backup_library", {"destination": str(backup)})
        check = self.call("restore_library", {"archive_path": str(backup)})
        self.assertTrue(check["valid"])
        self.assertTrue(check["dry_run"])

    def test_stdio_test_evidence_and_invalid_command(self):
        task = self.call("start_session", {"task": "Run", "template": "software-development", "project": "app"})
        record = self.call("run_tests", {"command": [sys.executable, "-c", "print('verified')"], "cwd": str(self.root),
            "session_id": task["session_id"], "step_id": "verify"})
        self.assertEqual(record["result"]["exit_code"], 0)
        read = self.call("read_evidence", {"artifact_id": record["artifact"], "file": "stdout.log"})
        self.assertIn("verified", read["content"])
        bad, = stdio(self.root, ("run_tests", {"command": "python -c print(1)", "cwd": str(self.root)}))
        self.assertTrue(bad["isError"])
        self.call("pause_session", {"session_id": task["session_id"], "reason": "new requirements"})
        resumed = self.call("resume_session", {"session_id": task["session_id"], "inputs": {"implement": {"detail": "updated"}}})
        self.assertEqual(resumed["state"], "running")
