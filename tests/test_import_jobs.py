import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from handoff_mcp import web_import
from handoff_mcp.import_jobs import ImportJobs
from handoff_mcp.knowledge import KnowledgeStore


class ImportJobTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="relay-import-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = KnowledgeStore(self.root / "state")
        self.imports = ImportJobs(self.store)

    def test_batch_failure_retry_persists_across_instances(self):
        urls = ["https://docs.example/one", "https://docs.example/two"]
        with patch("handoff_mcp.import_jobs.fetch_document", side_effect=[
            ("One", "# One\n\nFirst", urls[0]), ValueError("temporary failure")
        ]):
            job = self.imports.start_import(project="project", group="docs", urls=urls)
        self.assertEqual(job["status"], "partial")
        self.assertEqual(job["counts"]["succeeded"], 1)
        self.assertEqual(job["counts"]["failed"], 1)
        reloaded = ImportJobs(KnowledgeStore(self.root / "state"))
        with patch("handoff_mcp.import_jobs.fetch_document", return_value=("Two", "# Two", urls[1])) as fetch:
            retried = reloaded.retry_import(job["job_id"])
        self.assertEqual(retried["status"], "completed")
        self.assertEqual([item["attempts"] for item in retried["items"]], [1, 2])
        fetch.assert_called_once_with(urls[1], renderer="static")
        self.assertEqual(retried["items"][1]["history"][0]["error"], "temporary failure")
        self.assertEqual(reloaded.list_import_jobs(project="project")["jobs"][0]["job_id"], job["job_id"])

    def test_interrupted_write_is_idempotent_and_recovers_attempt_history(self):
        url = "https://docs.example/one"
        with patch("handoff_mcp.import_jobs.fetch_document", return_value=("One", "# One", url)):
            job = self.imports.start_import(project="project", group="docs", urls=[url])
        document = job["items"][0]["document"]
        job["items"][0].update(status="running")
        job["items"][0]["history"][-1]["status"] = "running"
        job["status"] = "running"
        self.imports._save(job)
        with patch("handoff_mcp.import_jobs.fetch_document", return_value=("One", "# One", url)):
            recovered = self.imports.retry_import(job["job_id"])
        self.assertEqual(recovered["items"][0]["document"]["version"], document["version"])
        self.assertEqual(recovered["items"][0]["history"][0]["status"], "interrupted")

    def test_per_item_retry_validates_ids_and_preserves_successes(self):
        with patch("handoff_mcp.import_jobs.fetch_document", side_effect=ValueError("offline")):
            job = self.imports.start_import(project="p", group="g", urls=[
                "https://docs.example/one", "https://docs.example/two"])
        with self.assertRaises(ValueError):
            self.imports.retry_import(job["job_id"], ["a" * 32])
        with patch("handoff_mcp.import_jobs.fetch_document", return_value=("One", "# One", "https://docs.example/one")):
            result = self.imports.retry_import(job["job_id"], [job["items"][0]["item_id"]])
        self.assertEqual([item["status"] for item in result["items"]], ["succeeded", "failed"])
        self.assertEqual([item["attempts"] for item in result["items"]], [2, 1])

    def test_invalid_url_does_not_prevent_other_items(self):
        with patch("handoff_mcp.import_jobs.fetch_document", return_value=("Good", "# Good", "https://docs.example/good")) as fetch:
            job = self.imports.start_import(project="p", group="g", urls=[
                "http://127.0.0.1/private", "https://docs.example/good"])
        self.assertEqual(job["status"], "partial")
        self.assertEqual(job["items"][0]["status"], "failed")
        self.assertEqual(fetch.call_count, 1)

    def test_directory_import_refresh_and_nested_content(self):
        source = self.root / "source"
        source.mkdir()
        (source / "one.md").write_text("# 第一份\n\n正文", encoding="utf-8")
        (source / "nested").mkdir()
        (source / "nested" / "two.html").write_text("<title>导出</title><main><p>本地正文</p></main>", encoding="utf-8")
        (source / "ignored.bin").write_bytes(b"not a document")
        job = self.imports.start_import(project="p", group="g", directory=str(source))
        self.assertEqual(job["counts"], {"total": 2, "pending": 0, "running": 0, "succeeded": 2, "failed": 0})
        one = next(item for item in job["items"] if item["source"].endswith("one.md"))
        (source / "one.md").write_text("# 第一份\n\n已更新", encoding="utf-8")
        refreshed = self.imports.refresh_document(one["document"]["document_id"], 1)
        self.assertEqual(refreshed["version"], 2)
        self.assertIn("已更新", refreshed["markdown"])
        self.assertEqual(self.store.read_document(refreshed["document_id"], 1)["markdown"], "# 第一份\n\n正文")
        shallow = self.imports.start_import(project="p", group="shallow", directory=str(source), recursive=False)
        self.assertEqual(shallow["counts"]["total"], 1)

    def test_directory_failure_retry_without_reimporting_success(self):
        source = self.root / "source"
        source.mkdir()
        (source / "one.md").write_text("# One", encoding="utf-8")
        (source / "two.md").write_bytes(b"\x00broken")
        job = self.imports.start_import(project="p", group="g", directory=str(source))
        self.assertEqual(job["status"], "partial")
        (source / "two.md").write_text("# Two", encoding="utf-8")
        retried = self.imports.retry_import(job["job_id"])
        self.assertEqual(retried["status"], "completed")
        self.assertEqual([item["attempts"] for item in retried["items"]], [1, 2])

    def test_directory_rebound_outside_root_is_rejected(self):
        source = self.root / "source"
        source.mkdir()
        file = source / "one.md"
        file.write_text("# One", encoding="utf-8")
        job = self.imports.start_import(project="p", group="g", directory=str(source))
        imported_file = Path(job["items"][0]["source"])
        outside = self.root / "outside.md"
        outside.write_text("# Secret", encoding="utf-8")
        real_resolve = Path.resolve

        def rebound(path, *args, **kwargs):
            return outside if path == imported_file else real_resolve(path, *args, **kwargs)

        with patch.object(Path, "resolve", rebound), self.assertRaisesRegex(ValueError, "之外"):
            self.imports.refresh_document(job["items"][0]["document"]["document_id"], 1)

    def test_url_refresh_checks_expected_version_before_and_after_download(self):
        doc = self.store.store_document(project="p", group="g", title="One", markdown="# One",
                                        source_key="https://docs.example/one", source_url="https://docs.example/one")
        with patch("handoff_mcp.import_jobs.fetch_document") as fetch, self.assertRaisesRegex(ValueError, "冲突"):
            self.imports.refresh_document(doc["document_id"], 4)
        fetch.assert_not_called()

        def concurrent_edit(*args, **kwargs):
            self.store.update_document(doc["document_id"], 1, markdown="# User edit")
            return "One", "# Download", "https://docs.example/one"

        with patch("handoff_mcp.import_jobs.fetch_document", side_effect=concurrent_edit), self.assertRaisesRegex(ValueError, "冲突"):
            self.imports.refresh_document(doc["document_id"], 1)
        self.assertEqual(self.store.read_document(doc["document_id"])["markdown"], "# User edit")

    def test_refresh_does_not_read_arbitrary_source_key(self):
        doc = self.store.store_document(project="p", group="g", title="One", markdown="# One",
                                        source_key="file:" + str(self.root / "secret.md"))
        with self.assertRaisesRegex(ValueError, "导入记录"):
            self.imports.refresh_document(doc["document_id"], 1)

    def test_job_status_can_be_read_while_import_is_running(self):
        entered, release = threading.Event(), threading.Event()
        result = []

        def fetch(*args, **kwargs):
            entered.set()
            release.wait(5)
            return "One", "# One", "https://docs.example/one"

        with patch("handoff_mcp.import_jobs.fetch_document", side_effect=fetch):
            thread = threading.Thread(target=lambda: result.append(self.imports.start_import(
                project="p", group="g", urls=["https://docs.example/one"])))
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                summary = ImportJobs(self.store).list_import_jobs()["jobs"][0]
                current = self.imports.read_import_job(summary["job_id"])
                self.assertEqual(current["counts"]["running"], 1)
            finally:
                release.set()
                thread.join(5)
        self.assertEqual(result[0]["status"], "completed")

    def test_validation(self):
        for arguments in ({}, {"urls": []}, {"urls": ["https://docs.example"], "directory": "."},
                          {"directory": "missing"}, {"urls": ["https://docs.example"], "renderer": "bad"},
                          {"urls": ["https://docs.example"], "recursive": 1}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.imports.start_import(project="p", group="g", **arguments)
        with self.assertRaises(ValueError):
            self.imports.read_import_job("../other")


class OptionalExtractorTests(unittest.TestCase):
    def test_environment_check_returns_explicit_adapters(self):
        with patch.object(web_import.importlib.util, "find_spec", return_value=None), patch.object(
                web_import.shutil, "which", return_value=None):
            result = web_import.import_capabilities()
            self.assertFalse(result["pdf"]["available"])
            self.assertFalse(result["dynamic"]["available"])
            self.assertTrue(result["static"]["available"])
            with self.assertRaisesRegex(ValueError, "pypdf"):
                web_import.extract_pdf(b"%PDF-1.4\n", "https://docs.example/file.pdf")

    def test_pdf_adapter_uses_subprocess_and_local_result(self):
        def execute(command, **kwargs):
            self.assertEqual(command[1:3], ["-enc", "UTF-8"])
            self.assertEqual(kwargs["timeout"], 30)
            Path(command[-1]).write_text("First page\x0cSecond page", encoding="utf-8")
            return Mock(returncode=0)

        with patch.object(web_import.importlib.util, "find_spec", return_value=None), patch.object(
                web_import.shutil, "which", return_value="pdftotext"), patch.object(
                web_import.subprocess, "run", side_effect=execute):
            title, body = web_import.extract_pdf(b"%PDF-1.4\n", "https://docs.example/manual.pdf")
        self.assertEqual(title, "manual")
        self.assertEqual(body, "First page\n\nSecond page")

    def test_pdf_and_dynamic_fetch_use_public_transport(self):
        from email.message import Message

        headers = Message()
        headers["Content-Type"] = "application/pdf"
        with patch.object(web_import, "_request", return_value=(200, headers, b"%PDF-1.4")), patch.object(
                web_import, "extract_pdf", return_value=("Manual", "Text")) as extract:
            self.assertEqual(web_import.fetch_document("https://docs.example/manual.pdf"),
                             ("Manual", "Text", "https://docs.example/manual.pdf"))
        extract.assert_called_once_with(b"%PDF-1.4", "https://docs.example/manual.pdf")
        headers.replace_header("Content-Type", "text/html; charset=gbk")
        html = "<p>中文</p>"
        with patch.object(web_import, "_request", return_value=(200, headers, html.encode("gbk"))), patch.object(
                web_import, "render_document", return_value=("中文", "中文")) as render:
            result = web_import.fetch_document("https://docs.example/page", renderer="dynamic")
        render.assert_called_once_with("https://docs.example/page", html.encode("utf-8"))
        self.assertEqual(result[1], "中文")
        with patch.object(web_import, "_request") as request, self.assertRaises(ValueError):
            web_import.fetch_document("http://127.0.0.1/page", renderer="dynamic")
        request.assert_not_called()

    def test_local_html_without_heading_has_filename_title(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "export.html"
            path.write_text("<main><p>Content</p></main>", encoding="utf-8")
            self.assertEqual(web_import.extract_local_document(path), ("export", "Content"))

    @unittest.skipUnless(os.environ.get("RELAY_BROWSER_TESTS") == "1", "optional browser adapter test")
    def test_real_dynamic_render_uses_pinned_transport_and_blocks_private_requests(self):
        from email.message import Message

        if not web_import.import_capabilities()["dynamic"]["available"]:
            self.skipTest("Playwright Chromium is not installed")
        html = b"""<html><body><main>Loading</main><script>
            fetch('https://docs.example/data.json').then(r => r.json()).then(data => {
                document.querySelector('main').innerHTML = '<h1>Rendered</h1><p>' + data.value + '</p>';
            });
            fetch('http://127.0.0.1/private').catch(() => {});
            </script></body></html>"""
        headers = Message()
        headers["Content-Type"] = "application/json"
        with patch.object(web_import, "_request", return_value=(200, headers, b'{"value":"dynamic content"}')) as request:
            title, markdown = web_import.render_document("https://docs.example/page", html)
        self.assertEqual(title, "Rendered")
        self.assertIn("dynamic content", markdown)
        self.assertTrue(request.called)
        self.assertTrue(all(call.args[0].startswith("https://docs.example/") for call in request.call_args_list))

    @unittest.skipUnless(os.environ.get("RELAY_BROWSER_TESTS") == "1", "optional PDF adapter test")
    def test_real_pdf_extraction(self):
        if not web_import.import_capabilities()["pdf"]["available"]:
            self.skipTest("No PDF extraction adapter is installed")
        stream = b"BT /F1 12 Tf 72 720 Td (Relay PDF verification) Tj ET"
        objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
                   b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                   b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                   b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                   b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"]
        data = b"%PDF-1.4\n"
        offsets = []
        for index, content in enumerate(objects, 1):
            offsets.append(len(data))
            data += f"{index} 0 obj\n".encode() + content + b"\nendobj\n"
        xref = len(data)
        data += b"xref\n0 6\n0000000000 65535 f \n"
        data += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
        data += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        title, body = web_import.extract_pdf(data, "https://docs.example/verification.pdf")
        self.assertEqual(title, "verification")
        self.assertIn("Relay PDF verification", body)


if __name__ == "__main__":
    unittest.main()
