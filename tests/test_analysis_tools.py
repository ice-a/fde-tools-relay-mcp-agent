import json
from pathlib import Path
import plistlib
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile

from handoff_mcp.adapters import MockAdapter
from handoff_mcp.development import DevelopmentTools
from handoff_mcp.engine import HandoffEngine
from handoff_mcp.evidence import EvidenceStore, run_command
from handoff_mcp.mobile_analysis import MobileAnalysisTools, dex_index
from handoff_mcp.web_analysis import WebAnalysisTools
from handoff_mcp.android_manifest import parse_manifest


class AnalysisToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.engine = HandoffEngine(MockAdapter(), self.root / "state")
        self.evidence = EvidenceStore(self.engine)
        self.dev = DevelopmentTools(self.evidence)
        self.web = WebAnalysisTools(self.evidence)
        self.mobile = MobileAnalysisTools(self.evidence)

    def test_test_exit_code_logs_and_session_link(self):
        sid = self.engine.start_session("Test", [{"id": "test", "goal": "Test", "input": {"goal": "Test"}}])["session_id"]
        record = self.dev.run_tests([sys.executable, "-c", "print('actual log');raise SystemExit(7)"], str(self.root), session_id=sid, step_id="test")
        self.assertEqual(record["result"]["exit_code"], 7)
        self.assertIn("actual log", self.evidence.read(record["artifact_id"], "stdout.log")["content"])
        self.assertIn(record["artifact"], self.engine.get_step(sid, "test")["analysis_artifacts"])
        (self.evidence.directory / record["artifact_id"] / "stdout.log").write_text("changed")
        with self.assertRaisesRegex(ValueError, "哈希"):
            self.evidence.read(record["artifact_id"])

    def test_timeout(self):
        result = run_command([sys.executable, "-c", "import time;time.sleep(30)"], timeout=1)
        self.assertTrue(result["timed_out"])
        self.assertNotEqual(result["exit_code"], 0)

    def test_child_process_does_not_hold_logs_open_after_parent_exits(self):
        result = run_command([sys.executable, "-c",
            "import subprocess,sys;subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);print('parent finished')"], timeout=3)
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("parent finished", result["stdout"])
        self.assertFalse(result["output_incomplete"])
        self.assertLess(result["elapsed_ms"], 10000)

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_real_git_worktree_diff_and_clean_removal(self):
        repo = self.root / "repo"
        repo.mkdir()
        for args in (["init"], ["config", "user.name", "Test"], ["config", "user.email", "test@example.invalid"]):
            self.dev._git(str(repo), *args)
        (repo / "sample.txt").write_text("before\n")
        self.dev._git(str(repo), "add", ".")
        self.dev._git(str(repo), "commit", "-m", "initial")
        work = self.root / "work"
        result = self.dev.manage_worktree("create", str(repo), str(work))
        self.assertEqual(result["result"]["exit_code"], 0)
        (work / "sample.txt").write_text("after\n")
        diff = self.dev.capture_code_diff(str(work))
        self.assertIn("+after", self.evidence.read(diff["artifact_id"], "changes.patch")["content"])
        with self.assertRaisesRegex(ValueError, "未提交"):
            self.dev.manage_worktree("remove", str(repo), str(work))
        (work / "sample.txt").write_text("before\n")
        self.assertEqual(self.dev.manage_worktree("remove", str(repo), str(work))["result"]["exit_code"], 0)
        self.assertFalse(work.exists())

    def test_har_redaction_and_parser_regression(self):
        har = self.root / "capture.har"
        har.write_text(json.dumps({"log": {"entries": [{"request": {"method": "GET", "url": "https://u:p@example.com/api?token=SECRET&page=1",
            "headers": [{"name": "Authorization", "value": "SECRET"}], "cookies": [{"value": "SECRET"}]},
            "response": {"status": 200, "headers": [{"name": "Set-Cookie", "value": "SECRET"}],
                         "content": {"mimeType": "application/json", "text": '{"access_token":"SECRET","items":[1]}'}}}]}}))
        record = self.web.import_browser_capture(str(har), include_bodies=True)
        body = self.evidence.read(record["artifact_id"], "capture.har")["content"]
        self.assertNotIn("SECRET", body)
        self.assertNotIn("u:p", body)
        parser = self.root / "parser.py"
        parser.write_text("import json,sys\nprint(json.dumps(json.load(open(sys.argv[1]))['items']))\n")
        samples = []
        for i in range(2):
            path = self.root / f"{i}.json"
            path.write_text(json.dumps({"items": [i]}))
            samples.append({"path": str(path), "expected": [i]})
        result = self.web.replay_parser([sys.executable, str(parser), "{sample}"], samples, str(self.root))
        self.assertTrue(result["result"]["passed"])
        samples[1]["expected"] = [5]
        self.assertFalse(self.web.replay_parser([sys.executable, str(parser), "{sample}"], samples, str(self.root))["result"]["passed"])

    def test_mobile_inventory_versions_and_malformed_dex(self):
        data = bytearray(112)
        data[:8] = b"dex\n035\0"
        struct.pack_into("<I", data, 40, 0x12345678)
        self.assertEqual(dex_index(data)["methods"], [])
        old = self.root / "old.apk"
        new = self.root / "new.apk"
        for number, path in enumerate((old, new)):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("AndroidManifest.xml", f'<manifest package="example.app" version="{number}"/>')
                archive.writestr("classes.dex", data)
                archive.writestr("lib/arm64-v8a/libsample.so", b"\x7fELF" + bytes([number]))
        first = self.mobile.inspect_mobile_sample(str(old), build="1")
        second = self.mobile.inspect_mobile_sample(str(new), build="2")
        result = self.mobile.compare_mobile_samples(first["artifact"], second["artifact"])
        self.assertEqual(len(result["result"]["changed_members"]), 2)
        ipa = self.root / "sample.ipa"
        with zipfile.ZipFile(ipa, "w") as archive:
            archive.writestr("Payload/App.app/Info.plist", plistlib.dumps({"CFBundleIdentifier": "example.app"}))
        record = self.mobile.inspect_mobile_sample(str(ipa), platform="ios")
        self.assertEqual(record["result"]["platform"], "ios")
        struct.pack_into("<II", data, 88, 1, 5000)
        with self.assertRaises(ValueError):
            dex_index(data)

    def test_binary_manifest_and_nonempty_dex_index(self):
        names = ["manifest", "package", "example.app"]
        offsets, payload = [], b""
        for name in names:
            offsets.append(len(payload))
            payload += bytes([len(name), len(name)]) + name.encode() + b"\0"
        pool_size = 28 + 4 * len(names) + len(payload)
        pool = struct.pack("<HHIIIIII", 1, 28, pool_size, len(names), 0, 0x100, 28 + 4 * len(names), 0)
        pool += struct.pack("<III", *offsets) + payload
        node = struct.pack("<HHIII", 0x102, 16, 56, 1, 0xFFFFFFFF)
        node += struct.pack("<IIHHHHHH", 0xFFFFFFFF, 0, 20, 20, 1, 0, 0, 0)
        node += struct.pack("<IIIHBBI", 0xFFFFFFFF, 1, 2, 8, 0, 3, 2)
        end = struct.pack("<HHIIIII", 0x103, 16, 24, 1, 0xFFFFFFFF, 0xFFFFFFFF, 0)
        binary = struct.pack("<HHI", 3, 8, 8 + len(pool + node + end)) + pool + node + end
        self.assertEqual(parse_manifest(binary)["package"], "example.app")
        with self.assertRaises(ValueError):
            parse_manifest(binary[:-1])
        # A DEX method with a real prototype and descriptor, not just an empty header.
        dex = bytearray(156)
        dex[:8] = b"dex\n035\0"
        struct.pack_into("<I", dex, 40, 0x12345678)
        struct.pack_into("<II", dex, 56, 3, 112)
        struct.pack_into("<II", dex, 64, 2, 124)
        struct.pack_into("<II", dex, 72, 1, 132)
        struct.pack_into("<II", dex, 88, 1, 144)
        struct.pack_into("<II", dex, 124, 0, 1)
        struct.pack_into("<III", dex, 132, 1, 1, 0)
        struct.pack_into("<HHI", dex, 144, 0, 0, 2)
        for index, value in enumerate(("LExample;", "V", "run")):
            struct.pack_into("<I", dex, 112 + index * 4, len(dex))
            dex.extend(bytes([len(value)]) + value.encode() + b"\0")
        self.assertEqual(dex_index(dex)["methods"], [{"index": 0, "signature": "LExample;->run()V"}])
