"""HTTP projection and opt-in real browser regression for the local library."""

import json
import base64
import os
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from unittest.mock import patch

from handoff_mcp.adapters import MockAdapter
from handoff_mcp.dashboard import _comparison, create_dashboard
from handoff_mcp.engine import HandoffEngine
from handoff_mcp.evidence import EvidenceStore
from handoff_mcp.knowledge import KnowledgeStore


class LibraryBoardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        state = Path(temporary.name)
        engine = HandoffEngine(MockAdapter(), state)
        self.engine = engine
        store = KnowledgeStore(state)
        self.store = store
        self.doc_options = {"project": "商城", "group": "接口", "title": "分页约定", "source_key": "api"}
        self.original = store.store_document(**self.doc_options, markdown="# 分页\n正文 v1\n\n## 下一页\nFIRST_ONLY")
        self.memory = store.save_memory(project="商城", group="接口", title="分页经验",
                                        markdown="读取定义的尾页字段", citations=[{
                                            "document_id": self.original["document_id"], "version": 1,
                                            "section": "下一页"}])
        self.current = store.store_document(**self.doc_options, markdown="# 分页\n正文 v2\n\n## 下一页\nSECOND_ONLY")
        store.store_document(project="另一个项目", group="接口", title="分页约定",
                             markdown="# 其他项目\nPRIVATE_OTHER_PROJECT", source_key="api")
        self.sid = engine.start_session("验证旧版约定", [
            {"id": "review", "goal": "检查分页", "input": {"goal": "检查分页", "payload": {"hidden": "PRIVATE_INPUT"}}}
        ])["session_id"]
        engine.report_primary_result(self.sid, "review", {"content": "PRIVATE_RESULT", "artifacts": [
            self.original["artifact"], self.memory["artifact"], "PRIVATE_LOCAL_PATH"
        ]}, status="success")
        server = create_dashboard(engine, 0)
        self.base = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def get(self, route, **params):
        with urlopen(self.base + route + "?" + urlencode(params, doseq=True), timeout=5) as response:
            return json.load(response)

    def post(self, action, arguments, *, path="/api/library/action", headers=None):
        token = self.get("/api/security")["csrf_token"]
        request_headers = {"Content-Type": "application/json", "Origin": self.base, "X-Relay-CSRF": token}
        if headers:
            request_headers.update(headers)
        data = json.dumps({"action": action, "arguments": arguments}).encode("utf-8")
        with urlopen(Request(self.base + path, data=data, headers=request_headers), timeout=10) as response:
            return json.load(response)

    def test_management_requires_csrf_and_rejects_path_and_command_arguments(self):
        for headers in ({"X-Relay-CSRF": "wrong"}, {"Origin": "https://other.test"}):
            with self.subTest(headers=headers), self.assertRaises(HTTPError) as caught:
                self.post("create_group", {"project": "商城", "group": "new"}, headers=headers)
            self.assertEqual(caught.exception.code, 403)
        for name, args in (("update_relay", {"mode": "apply"}),
                           ("start_import", {"project": "商城", "group": "x", "directory": "C:/private"}),
                           ("restore_library", {"archive_path": "C:/private"}),
                           ("export_group", {"project": "商城", "group": "接口", "destination": "C:/private"})):
            with self.subTest(action=name), self.assertRaises(HTTPError) as caught:
                self.post(name, args)
            self.assertEqual(caught.exception.code, 400)

    def test_evidence_reads_only_manifest_files_and_verifies_hashes(self):
        binary = b"\x00\xffbinary\x80"
        record = EvidenceStore(self.engine).save("test", "检查结果", {"exit_code": 0}, files={"stdout.log": "test passed", "sample.bin": binary},
                                                 session_id=self.sid, step_id="review")
        artifact = record["artifact"]
        self.assertEqual(self.get("/api/evidence", artifact=artifact, file="stdout.log")["content"], "test passed")
        encoded = self.get("/api/evidence", artifact=artifact, file="sample.bin")
        self.assertEqual(encoded["content_encoding"], "base64")
        self.assertEqual(base64.b64decode(encoded["content"]), binary)
        self.assertEqual(self.get("/api/board")["sessions"][0]["steps"][0]["analysis_artifacts"], [artifact])
        for params in ({"artifact": artifact, "file": "../record.json"}, {"artifact": "../../private"},
                       {"artifact": artifact, "path": "C:/private"}):
            with self.subTest(params=params), self.assertRaises(HTTPError) as caught:
                self.get("/api/evidence", **params)
            self.assertEqual(caught.exception.code, 400)
        (self.engine.state_dir / "evidence" / record["artifact_id"] / "stdout.log").write_text("tampered", encoding="utf-8")
        with self.assertRaises(HTTPError) as caught:
            self.get("/api/evidence", artifact=artifact)
        self.assertEqual(caught.exception.code, 400)

    def test_management_edits_moves_exports_and_restores_with_stable_references(self):
        updated = self.post("update_document", {"document_id": self.current["document_id"], "expected_version": 2,
                                                "title": "新版分页约定", "markdown": "# 更新\n可验证内容\n", "group": "开发"})
        self.assertEqual(updated["version"], 3)
        old = self.get("/api/library/item", artifact=self.original["artifact"])
        self.assertIn("FIRST_ONLY", old["markdown"])
        self.post("rename_group", {"project": "商城", "group": "开发", "new_group": "工程"})
        self.post("set_group_visibility", {"project": "商城", "group": "工程", "public": True})
        self.assertTrue(any(row.get("public") for row in self.get("/api/library/groups")["groups"]))
        exported = self.post("export_group", {"project": "商城", "group": "工程"})
        self.assertTrue(base64.b64decode(exported["content"]).startswith(b"PK"))
        preview = self.post("restore_library", {"content": exported["content"], "dry_run": True})
        self.assertTrue(preview["valid"])
        self.assertFalse(preview["restored"])
        restored = self.post("restore_library", {"content": exported["content"], "dry_run": False})
        self.assertTrue(restored["restored"])
        with self.assertRaises(HTTPError):
            self.post("update_document", {"document_id": self.current["document_id"], "expected_version": 2,
                                           "markdown": "stale overwrite"})

    def test_browser_action_batch_retry_and_no_session_payload_disclosure(self):
        with patch("handoff_mcp.import_jobs.fetch_document", side_effect=ValueError("temporary failure")):
            job = self.post("start_import", {"project": "商城", "group": "批量", "urls": ["https://example.com/a"]})
        self.assertEqual(job["counts"]["failed"], 1)
        with patch("handoff_mcp.import_jobs.fetch_document", return_value=("文档", "# 内容\n正文", "https://example.com/a")):
            retried = self.post("retry_import", {"job_id": job["job_id"]})
        self.assertEqual(retried["counts"]["succeeded"], 1)
        session = self.engine.start_session("恢复检查", [{"id": "work", "goal": "执行", "input": {"goal": "执行"}}])
        sid = session["session_id"]
        self.post("pause_session", {"session_id": sid}, path="/api/session/action")
        resumed = self.post("resume_session", {"session_id": sid, "inputs": {"work": {"private": "SECRET"}}}, path="/api/session/action")
        self.assertEqual(resumed, {"session_id": sid, "updated": True})
        self.assertNotIn("SECRET", json.dumps(self.get("/api/board")))

    def test_browser_cannot_retry_or_refresh_local_directory_sources(self):
        from handoff_mcp.import_jobs import ImportJobs

        source = self.engine.state_dir / "selected-source"
        source.mkdir()
        (source / "notes.md").write_text("# 本机文档\n仅通过 MCP 刷新", encoding="utf-8")
        job = ImportJobs(self.store).start_import(project="商城", group="本机", directory=str(source))
        document_id = job["items"][0]["document"]["document_id"]
        for name, args in (("retry_import", {"job_id": job["job_id"]}),
                           ("refresh_document", {"document_id": document_id, "expected_version": 1})):
            with self.subTest(name=name), self.assertRaises(HTTPError) as caught:
                self.post(name, args)
            self.assertEqual(caught.exception.code, 400)

    def test_review_projection_distinguishes_unavailable_sources(self):
        memory = self.store.save_memory(project="商城", group="接口", title="来源状态", markdown="来源检查",
                                       citations=[{"document_id": self.current["document_id"], "version": 2}])
        self.store.update_document(self.current["document_id"], 2, archived=True)
        item = self.get("/api/library/item", artifact=memory["artifact"])
        self.assertTrue(item["source_unavailable"])
        self.assertTrue(item["needs_review"])
        rows = self.get("/api/library/search", project="商城", group="接口", include_inactive="true")["results"]
        projected = next(row for row in rows if row.get("memory_id") == memory["memory_id"])
        self.assertTrue(projected["source_unavailable"])
        self.assertTrue(projected["needs_review"])

    def test_scoped_search_summary_and_version_pinned_backlinks(self):
        groups = self.get("/api/library/groups", project="商城")
        self.assertEqual(groups, {"groups": [{"project": "商城", "group": "接口"}]})
        hits = self.get("/api/library/search", project="商城", group="接口", q="分页")["results"]
        self.assertEqual([row["artifact"] for row in hits], [self.current["artifact"]])
        self.assertNotIn("markdown", hits[0])
        board = self.get("/api/board")
        serialized = json.dumps(board)
        for private in ("FIRST_ONLY", "SECOND_ONLY", "PRIVATE_RESULT", "PRIVATE_INPUT", "PRIVATE_LOCAL_PATH"):
            self.assertNotIn(private, serialized)
        refs = board["sessions"][0]["steps"][0]["knowledge_artifacts"]
        self.assertEqual(refs, [self.original["artifact"], self.memory["artifact"]])
        old = self.get("/api/library/item", artifact=refs[0], section="下一页")
        self.assertIn("FIRST_ONLY", old["markdown"])
        self.assertNotIn("正文 v1", old["markdown"])
        self.assertEqual(old["linked_steps"], [{"session_id": self.sid, "task": "验证旧版约定",
                                               "step_id": "review", "goal": "检查分页"}])
        current = self.get("/api/library/item", artifact=self.current["artifact"], base=1)
        self.assertEqual(current["linked_steps"], [])
        self.assertIn("-FIRST_ONLY", current["comparison"]["diff"])
        self.assertIn("+SECOND_ONLY", current["comparison"]["diff"])
        self.assertCountEqual(current["versions"], [1, 2])
        mem = self.get("/api/library/item", artifact=self.memory["artifact"])
        self.assertTrue(mem["stale"])
        self.assertEqual(mem["citations"][0]["version"], 1)
        self.assertEqual(mem["linked_steps"], old["linked_steps"])

    def test_origin_fetch_metadata_and_request_validation(self):
        for path in ("/library", "/library.js", "/library.css"):
            with urlopen(self.base + path, timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        for headers in ({"Origin": "null"}, {"Origin": "https://other.test"}, {"Sec-Fetch-Site": "cross-site"},
                        {"Sec-Fetch-Site": "same-site"}, {"Host": "other.test"}):
            with self.subTest(headers=headers), self.assertRaises(HTTPError) as caught:
                urlopen(Request(self.base + "/api/library/groups", headers=headers), timeout=5)
            self.assertEqual(caught.exception.code, 403)
        with urlopen(Request(self.base + "/api/library/groups", headers={"Origin": self.base,
                     "Sec-Fetch-Site": "same-origin"}), timeout=5) as response:
            self.assertEqual(response.status, 200)
        for path in ("search?project=test", "search?project=test&group=one&limit=101",
                     "search?project=test&group=one&offset=-1",
                     "item?artifact=..%2Fsecret", "item?path=test", "groups?project=a&project=b"):
            with self.subTest(path=path), self.assertRaises(HTTPError) as caught:
                urlopen(self.base + "/api/library/" + path, timeout=5)
            self.assertEqual(caught.exception.code, 400)

    def test_large_snapshot_comparison_and_metadata_only_change(self):
        before = {"version": 1, "title": "A", "markdown": "line\n" * 2100}
        after = {"version": 2, "title": "B", "markdown": "another\n" * 2100}
        diff = _comparison(before, after)
        self.assertEqual(diff["format"], "side_by_side")
        self.assertEqual(diff["before"], before["markdown"])
        diff = _comparison(before, {**after, "markdown": before["markdown"]})
        self.assertEqual(diff["metadata_changes"], [{"field": "title", "before": "A", "after": "B"}])
        self.assertEqual(diff["diff"], "")

    @unittest.skipUnless(os.environ.get("RELAY_BROWSER_TESTS") == "1", "optional Playwright browser run")
    def test_browser_public_groups_memory_review_merge_restore_and_evidence(self):
        from playwright.sync_api import expect, sync_playwright

        public = self.store.store_document(project="公共经验", group="Web", title="公共签名约定", source_key="shared",
                                           markdown="# 公共约定\n复核签名参数")
        self.store.set_group_visibility("公共经验", "Web", True)
        citations = [{"document_id": self.current["document_id"], "version": 2}]
        first = self.store.save_memory(project="商城", group="接口", title="第一条经验", markdown="第一条", citations=citations)
        second = self.store.save_memory(project="商城", group="接口", title="第二条经验", markdown="第二条", citations=citations)
        evidence = EvidenceStore(self.engine).save("test", "解析测试", {"exit_code": 0}, files={"stdout.log": "2 tests passed", "sample.bin": b"\x00\xffbinary"},
                                                   session_id=self.sid, step_id="review")
        self.store.save_memory(project="商城", group="接口", title="验证经验", markdown="已验证", citations=citations,
                               status="verified", evidence=[evidence["artifact"]])
        with sync_playwright() as driver:
            channel = None if Path(driver.chromium.executable_path).is_file() else "chrome"
            browser = driver.chromium.launch(channel=channel)
            try:
                page = browser.new_page()
                page.goto(self.base + "/library?" + urlencode({"project": "商城", "group": "接口"}))
                expect(page.locator("#results")).not_to_contain_text("公共签名约定")
                page.locator("#public-groups input").check()
                expect(page.locator("#results")).to_contain_text("公共签名约定")
                page.locator('[data-manage="review"]').click()
                expect(page.locator("#manage-result")).to_contain_text("分页经验")
                page.locator("#close-dialog").click()
                page.goto(self.base + "/library?" + urlencode({"artifact": first["artifact"]}))
                page.locator('[data-manage="conflict"]').click()
                page.locator("#manage-references").fill(first["artifact"] + "\n" + second["artifact"])
                page.locator("#manage-reason").fill("两份经验结论需要复核")
                page.locator("#manage-submit").click()
                expect(page.locator("#version")).to_have_value("2")
                page.locator('[data-manage="conflict"]').click()
                page.locator("#manage-references").fill(first["artifact"].rsplit(":", 1)[0] + ":2\n" + second["artifact"].rsplit(":", 1)[0] + ":2")
                page.locator("#manage-reason").fill("已对照原文确认一致")
                page.locator("#manage-resolved").check()
                page.locator("#manage-submit").click()
                expect(page.locator("#version")).to_have_value("3")
                page.locator('[data-manage="merge"]').click()
                page.locator("#manage-references").fill(first["artifact"].rsplit(":", 1)[0] + ":3\n" + second["artifact"].rsplit(":", 1)[0] + ":3")
                page.locator("#manage-title").fill("合并后的经验")
                page.locator("#manage-markdown").fill("合并完整结论")
                page.locator("#manage-submit").click()
                expect(page.locator("#record-title")).to_have_text("合并后的经验")
                page.locator('[data-manage="backup"]').click()
                page.locator("#manage-operation").select_option("restore_library")
                page.locator("#manage-file").set_input_files({"name": "backup.zip", "mimeType": "application/zip", "buffer": self.store.backup_bytes()})
                page.locator("#manage-submit").click()
                expect(page.locator("#manage-result")).to_contain_text("校验通过")
                page.get_by_role("button", name="按此校验结果恢复").click()
                expect(page.locator("#manage-result")).to_contain_text("已保存")
                page.goto(self.base + "/?" + urlencode({"session": self.sid}))
                page.locator(".analysis-items a").click()
                expect(page.locator("#evidence-title")).to_have_text("解析测试")
                page.locator("#evidence-files").select_option("stdout.log")
                expect(page.locator("#evidence-content")).to_have_text("2 tests passed")
                with page.expect_download() as text_download:
                    page.locator("#evidence-download").click()
                self.assertEqual(Path(text_download.value.path()).read_bytes(), b"2 tests passed")
                page.locator("#evidence-files").select_option("sample.bin")
                expect(page.locator("#evidence-content")).to_be_hidden()
                expect(page.locator("#evidence-binary")).to_contain_text("sample.bin")
                with page.expect_download() as binary_download:
                    page.locator("#evidence-download").click()
                self.assertEqual(Path(binary_download.value.path()).read_bytes(), b"\x00\xffbinary")
                page.locator("#evidence-task").click()
                expect(page.locator(".step")).to_be_focused()
            finally:
                browser.close()

    @unittest.skipUnless(os.environ.get("RELAY_BROWSER_TESTS") == "1", "optional Playwright browser run")
    def test_browser_management_import_edit_move_archive_and_safe_markdown(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as driver:
            channel = None if Path(driver.chromium.executable_path).is_file() else "chrome"
            browser = driver.chromium.launch(channel=channel)
            try:
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(self.base + "/library?" + urlencode({"project": "商城", "group": "接口"}))
                page.locator('[data-manage="import"]').click()
                page.locator("#manage-project").fill("商城")
                page.locator("#manage-group").fill("管理测试")
                page.locator("#manage-title").first.wait_for()
                page.locator('input[name="title"]').fill("管理测试文档")
                page.locator("#manage-markdown").fill(
                    '# 可读标题\n\n**重点**\n\n<script>window.leaked=1</script>\n'
                    '<img src=x onerror="window.leaked=2">\n\n[坏链接](javascript:alert(1))\n\n'
                    '```js\nconst value = 1;\n```\n')
                page.locator("#manage-submit").click()
                expect(page.locator("#record-title")).to_have_text("管理测试文档")
                expect(page.locator("#record-text h1")).to_have_text("可读标题")
                expect(page.locator("#record-text strong")).to_have_text("重点")
                expect(page.locator("#record-text script, #record-text img, #record-text a")).to_have_count(0)
                self.assertIsNone(page.evaluate("window.leaked"))
                original_url = page.url
                page.locator('[data-manage="edit"]').click()
                page.locator("#manage-markdown").fill("# 修订\n已编辑\n")
                page.locator("#manage-submit").click()
                expect(page.locator("#record-text")).to_contain_text("已编辑")
                expect(page.locator("#version")).to_have_value("2")
                page.locator('[data-manage="move"]').click()
                page.locator("#manage-group").fill("目标组")
                page.locator("#manage-submit").click()
                expect(page.locator("#record-scope")).to_contain_text("目标组")
                page.locator('[data-manage="archive"]').click()
                page.locator("#manage-submit").click()
                expect(page.locator("#record-scope")).to_contain_text("已归档")
                page.goto(original_url)
                expect(page.locator("#record-text h1")).to_have_text("可读标题")
                expect(page.locator("#version")).to_have_value("1")
                page.locator('[data-manage="backup"]').click()
                with page.expect_download() as download_info:
                    page.locator("#manage-submit").click()
                self.assertEqual(download_info.value.suggested_filename, "relay-library.zip")
                for width in (1280, 390):
                    page.set_viewport_size({"width": width, "height": 800})
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                self.assertEqual(errors, [])
            finally:
                browser.close()

    @unittest.skipUnless(os.environ.get("RELAY_BROWSER_TESTS") == "1", "optional Playwright browser run")
    def test_browser_pause_resume_and_batch_failure_retry(self):
        from playwright.sync_api import expect, sync_playwright

        sid = self.engine.start_session("页面恢复", [{"id": "work", "goal": "待输入", "input": {"goal": "待输入"}}])["session_id"]
        with sync_playwright() as driver:
            channel = None if Path(driver.chromium.executable_path).is_file() else "chrome"
            browser = driver.chromium.launch(channel=channel)
            try:
                page = browser.new_page()
                page.goto(self.base + "/?" + urlencode({"session": sid}))
                page.locator("#pause-session").click()
                page.locator("#pause-reason").fill("补充条件")
                page.locator("#session-dialog-submit").click()
                expect(page.locator("#resume-session")).to_be_visible()
                page.locator("#resume-session").click()
                page.locator("#resume-inputs").fill('{"work":{"format":"JSON"}}')
                page.locator("#session-dialog-submit").click()
                expect(page.locator("#pause-session")).to_be_visible()
                page.goto(self.base + "/library?" + urlencode({"project": "商城", "group": "接口"}))
                page.locator('[data-manage="import"]').click()
                page.locator("#manage-urls").fill("https://example.com/document")
                with patch("handoff_mcp.import_jobs.fetch_document", side_effect=ValueError("浏览器回归暂时失败")):
                    page.locator("#manage-submit").click()
                    expect(page.locator("#manage-result")).to_contain_text("浏览器回归暂时失败")
                with patch("handoff_mcp.import_jobs.fetch_document", return_value=("重试文档", "# 已恢复\n内容", "https://example.com/document")):
                    page.get_by_role("button", name="重试失败条目").click()
                    expect(page.locator("#manage-result")).to_contain_text("成功 1")
                page.locator("#manage-result a").click()
                expect(page.locator("#record-text h1")).to_have_text("已恢复")
            finally:
                browser.close()

    @unittest.skipUnless(os.environ.get("RELAY_BROWSER_TESTS") == "1", "optional Playwright browser run")
    def test_browser_paginates_beyond_one_hundred_and_returns_to_the_same_page(self):
        from playwright.sync_api import expect, sync_playwright

        for index in range(105):
            self.store.store_document(project="商城", group="批量", title=f"资料 {index}",
                                      source_key=str(index), markdown=f"# 资料 {index}\n正文")
        params = urlencode({"project": "商城", "group": "批量", "limit": 100})
        first = self.get("/api/library/search", project="商城", group="批量", limit=100)
        self.assertEqual(first["next_offset"], 100)
        with sync_playwright() as driver:
            channel = None if Path(driver.chromium.executable_path).is_file() else "chrome"
            browser = driver.chromium.launch(channel=channel)
            try:
                page = browser.new_page()
                page.goto(self.base + "/library?" + params)
                expect(page.locator("#results li")).to_have_count(100)
                expect(page.locator("#previous")).to_be_hidden()
                page.locator("#more").click()
                expect(page.locator("#results li")).to_have_count(5)
                expect(page.locator("#more")).to_be_hidden()
                expect(page.locator("#result-status")).to_contain_text("101–105")
                page.locator("#results a").first.click()
                expect(page.locator("#record-text")).to_contain_text("正文")
                page.locator("#back-to-results").click()
                expect(page.locator("#results li")).to_have_count(5)
                page.locator("#previous").click()
                expect(page.locator("#results li")).to_have_count(100)
                page.locator("#query").fill("资料 104")
                page.locator("#query").press("Enter")
                expect(page.locator("#results li")).to_have_count(1)
                expect(page.locator("#previous")).to_be_hidden()
            finally:
                browser.close()

    @unittest.skipUnless(os.environ.get("RELAY_BROWSER_TESTS") == "1", "optional Playwright browser run")
    def test_browser_links_search_versions_sections_and_return_to_matching_step(self):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as driver:
            channel = None if Path(driver.chromium.executable_path).is_file() else "chrome"
            browser = driver.chromium.launch(channel=channel)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(self.base)
                page.locator(".workspace-nav").get_by_text("文档库").click()
                page.locator("#project").select_option("商城")
                page.locator("#query").fill("分页")
                page.locator("#query").press("Enter")
                expect(page.locator("#results li")).to_have_count(1)
                page.locator("#results a").click()
                expect(page.locator("#record-text")).to_contain_text("SECOND_ONLY")
                page.locator("#base").select_option("1")
                expect(page.locator("#record-text")).to_contain_text("-FIRST_ONLY")
                expect(page.locator("#record-text")).to_contain_text("+SECOND_ONLY")
                page.locator("#version").select_option("1")
                page.locator("#section").select_option("下一页")
                expect(page.locator("#record-text")).to_contain_text("FIRST_ONLY")
                expect(page.locator("#record-text")).not_to_contain_text("正文 v1")
                page.locator('[data-manage="edit"]').click()
                expect(page.locator("#manage-markdown")).to_have_value("# 分页\n正文 v1\n\n## 下一页\nFIRST_ONLY")
                page.locator("#close-dialog").click()
                page.locator("#linked-steps a").click()
                expect(page.locator(".step")).to_be_focused()
                page.locator(".pinned-items a").filter(has_text="记忆").click()
                expect(page.locator("#record-scope")).to_contain_text("待复核")
                page.locator("#citations a").click()
                expect(page.locator("#record-text")).to_contain_text("FIRST_ONLY")
                for width in (1280, 390):
                    page.set_viewport_size({"width": width, "height": 800})
                    self.assertTrue(page.locator(".workspace-nav").is_visible())
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                self.assertEqual(errors, [])
            finally:
                browser.close()
