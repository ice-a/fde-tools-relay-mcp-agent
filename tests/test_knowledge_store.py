"""Regression tests for immutable Markdown, group discovery, and cross-session recall."""

import concurrent.futures
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from handoff_mcp.knowledge import KnowledgeStore


class KnowledgeStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = KnowledgeStore(self.root)

    def doc(self, body="# 分页\n用 next_cursor 读取下一页。\n", **changes):
        values = {"project": "商城", "group": "接口", "title": "协议文档", "source_key": "guide"}
        return self.store.store_document(**{**values, **changes}, markdown=body)

    def memory(self, doc, section="分页", **changes):
        values = {"project": "商城", "group": "经验", "title": "翻页", "markdown": "读取 next_cursor。",
                  "citations": [{"document_id": doc["document_id"], "version": doc["version"], "section": section}]}
        return self.store.save_memory(**{**values, **changes})

    def test_lazy_scope_and_revision_identity(self):
        self.assertFalse(self.store.directory.exists())
        self.assertEqual(self.store.list_groups(), {"groups": []})
        self.store.create_group("商城", "empty")
        self.store.create_group("商城", "empty")
        first = self.doc("one\r\n", source_url="https://example.org/doc")
        repeat = self.doc("one\n", source_url="https://example.org/doc")
        self.assertEqual(first, repeat)
        second = self.doc("two\n", source_url="https://example.org/doc")
        self.assertEqual(first["document_id"], second["document_id"])
        self.assertEqual(second["versions"], [1, 2])
        other = self.doc("one", project="其他")
        self.assertNotEqual(first["document_id"], other["document_id"])
        self.assertNotIn("source_url", other)
        historical = self.store.read_document(second["document_id"], 1)
        self.assertEqual(historical["markdown"], "one\n")
        self.assertEqual(historical["source_url"], "https://example.org/doc")
        self.assertEqual(historical["artifact"], f"relay:document:{second['document_id']}:1")
        groups = self.store.list_groups("商城")["groups"]
        self.assertEqual([(g["group"], g["document_count"]) for g in groups], [("empty", 0), ("接口", 1)])
        reopened = KnowledgeStore(self.root)
        self.assertEqual(reopened.read_document(second["document_id"], 1), historical)

    def test_section_subtrees_duplicate_titles_and_fences(self):
        # Sections include nested headings. Lines inside either CommonMark fence remain literal.
        text = ("概览\n====\n\n## 例子\n文字\n~~~text\n# 代码里的标题\n~~~\n"
                "### 子项\nA\n## 例子\nB\n结尾\n----\nC")
        doc = self.doc(text)
        self.assertEqual(doc["sections"], ["概览", "例子", "子项", "例子 (2)", "结尾"])
        section = self.store.read_document(doc["document_id"], section="例子")
        self.assertTrue(section["markdown"].endswith("### 子项\nA\n"))
        self.assertIn("# 代码里的标题", section["markdown"])
        self.assertEqual(self.store.read_document(doc["document_id"], section="例子 (2)")["markdown"], "## 例子\nB\n")
        with self.assertRaises(ValueError):
            self.store.read_document(doc["document_id"], section="missing")

    def test_section_and_whole_document_freshness_preserve_fixed_sources(self):
        original = "# 分页\n结束条件 A\n# 其他\n备注 A\n"
        doc = self.doc(original)
        memory = self.memory(doc)
        whole = self.memory(doc, section="")
        self.doc(original.replace("备注 A", "备注 B"))
        self.assertFalse(self.store.read_memory(memory["memory_id"])["stale"])
        self.assertTrue(self.store.read_memory(whole["memory_id"])["stale"])
        current = self.doc(original.replace("结束条件 A", "结束条件 B"))
        self.assertTrue(self.store.read_memory(memory["memory_id"])["stale"])
        self.assertEqual(self.store.search("商城", ["经验"])["results"], [])
        hidden = self.store.search("商城", ["经验"], include_inactive=True)["results"]
        self.assertEqual({m["artifact"] for m in hidden}, {memory["artifact"], whole["artifact"]})
        fixed = self.memory(current, memory_id=memory["memory_id"], expected_version=1)
        self.assertFalse(fixed["stale"])
        self.assertTrue(self.store.read_memory(memory["memory_id"], 1)["stale"])
        self.assertIn("结束条件 A", self.store.read_document(**memory["citations"][0])["markdown"])
        self.assertEqual(self.store.search("商城", ["经验"], kind="memory")["results"][0]["artifact"], fixed["artifact"])

    def test_search_is_local_to_selected_project_groups_and_matches_literals(self):
        self.doc("text before keyword\nNEXT_CURSOR + _id 100%。\n分页", title="接口定义")
        self.doc("secret NEXT_CURSOR", project="其他", title="secret")
        self.doc("secret NEXT_CURSOR", group="私有", title="secret")
        for query in ("分页", "NeXt_CurSor", "_id", "%", "接口定义", "商城", "接口 分页"):
            results = self.store.search("商城", ["接口", "移动"], query)["results"]
            self.assertEqual([hit["title"] for hit in results], ["接口定义"])
            self.assertIn("snippet", results[0])
            self.assertNotIn("markdown", results[0])
        self.assertEqual(self.store.search("商城", ["接口"], "' OR 1=1 --")["results"], [])
        self.assertEqual(self.store.search("商城", ["移动"], "分页")["results"], [])
        title_hit = self.doc("其他正文", title="NEXT_CURSOR", source_key="field")
        self.assertEqual(self.store.search("商城", ["接口"], "NEXT_CURSOR", limit=1)["results"][0]["artifact"],
                         title_hit["artifact"])

    def test_memory_status_evidence_revisions_and_project_boundary(self):
        doc = self.doc()
        validated = self.memory(doc, status="verified", evidence=["tests/test_parser.py#test_end"])
        self.assertEqual(validated["evidence"], ["tests/test_parser.py#test_end"])
        with self.assertRaises(ValueError):
            self.memory(doc, project="其他")
        for invalid in ({"status": "verified"}, {"status": "verified", "evidence": [" "]},
                        {"citations": []}, {"citations": [{"document_id": doc["document_id"]}]},
                        {"memory_id": validated["memory_id"]}, {"expected_version": 1}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.memory(doc, **invalid)
        draft = self.memory(doc, citations=[], status="draft")
        withdrawn = self.memory(doc, status="archived", memory_id=validated["memory_id"], expected_version=1)
        self.assertEqual(self.store.read_memory(validated["memory_id"], 1)["status"], "verified")
        self.assertEqual(self.store.search("商城", ["经验"])["results"], [])
        all_hits = self.store.search("商城", ["经验"], include_inactive=True)["results"]
        self.assertCountEqual([m["artifact"] for m in all_hits], [withdrawn["artifact"], draft["artifact"]])
        with self.assertRaises(ValueError):
            self.memory(doc, memory_id=validated["memory_id"], expected_version=1)
        with self.assertRaises(ValueError):
            self.memory(doc, group="别组", memory_id=validated["memory_id"], expected_version=2)

    def test_pagination_reaches_every_document_and_counts_visible_memories(self):
        documents = [self.doc(f"# 条目 {index}", source_key=str(index)) for index in range(105)]
        first = self.store.search("商城", ["接口"], kind="document", limit=100)
        self.assertEqual(len(first["results"]), 100)
        self.assertEqual(first["next_offset"], 100)
        last = self.store.search("商城", ["接口"], kind="document", limit=100, offset=first["next_offset"])
        self.assertEqual(len(last["results"]), 5)
        self.assertIsNone(last["next_offset"])
        self.assertCountEqual([row["artifact"] for row in first["results"] + last["results"]],
                              [doc["artifact"] for doc in documents])
        self.memory(documents[0], section="", status="archived")
        older = self.memory(documents[0], section="", title="旧经验")
        self.memory(documents[0], section="", status="draft")
        newer = self.memory(documents[0], section="", title="新经验")
        stale = self.doc("# 已失效", source_key="obsolete")
        self.memory(stale, section="")
        self.doc("# 已改版", source_key="obsolete")
        first_memory = self.store.search("商城", ["经验"], kind="memory", limit=1)
        last_memory = self.store.search("商城", ["经验"], kind="memory", limit=1, offset=1)
        self.assertEqual(first_memory["results"][0]["artifact"], newer["artifact"])
        self.assertEqual(first_memory["next_offset"], 1)
        self.assertEqual(last_memory["results"][0]["artifact"], older["artifact"])
        self.assertIsNone(last_memory["next_offset"])
        self.assertEqual(self.store.search("商城", ["经验"], offset=20), {"results": [], "next_offset": None})

    def test_memory_combines_multiple_groups_and_removed_sections_require_review(self):
        api = self.doc()
        sample = self.doc("# 观察\n无后续页时游标为空", group="样本", title="响应样本")
        citations = [{"document_id": api["document_id"], "version": 1, "section": "分页"},
                     {"document_id": sample["document_id"], "version": 1, "section": "观察"}]
        memory = self.memory(api, citations=citations, status="verified", evidence=["fixture-1.json"])
        self.assertEqual(self.store.search("商城", ["经验", "样本"], kind="memory")["results"][0]["artifact"],
                         memory["artifact"])
        self.doc("# 改版\n游标读取方式待确认", group="样本", title="响应样本")
        latest = self.store.read_memory(memory["memory_id"])
        self.assertTrue(latest["stale"])
        self.assertIn("无后续页", self.store.read_document(**latest["citations"][1])["markdown"])

    def test_rebuild_from_markdown_restores_all_versions_empty_groups_and_staleness(self):
        self.store.create_group("商城", "待用")
        one = self.doc()
        memory = self.memory(one)
        self.doc("# 分页\n不再使用游标。")
        self.assertTrue(any(p.read_text(encoding="utf-8").endswith(one["markdown"])
                            for p in self.store.directory.rglob("*.md")))
        self.store.index_path.unlink()
        recovered = KnowledgeStore(self.root)
        self.assertEqual(recovered.read_document(one["document_id"], 1)["sha256"], one["sha256"])
        self.assertTrue(recovered.read_memory(memory["memory_id"])["stale"])
        self.assertEqual({g["group"] for g in recovered.list_groups()["groups"]}, {"待用", "接口", "经验"})
        self.assertEqual(recovered.search("商城", ["接口"], "游标")["results"][0]["version"], 2)

    def test_interrupted_index_update_recovers_renamed_snapshot(self):
        old = self.doc("original")
        with mock.patch.object(self.store, "_index", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                self.doc("updated")
        reopened = KnowledgeStore(self.root)
        entry = reopened.read_document(old["document_id"])
        self.assertEqual((entry["version"], entry["markdown"]), (2, "updated"))
        self.assertEqual(reopened.read_document(old["document_id"], 1)["markdown"], "original")
        self.assertEqual(self.doc("updated")["versions"], [1, 2])
        # Unsuccessful publication before the rename leaves the previous revision available.
        with mock.patch("handoff_mcp.knowledge._write_file", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.doc("third")
        self.assertEqual(reopened.read_document(old["document_id"])["versions"], [1, 2])

    def test_concurrent_clients_deduplicate_imports_and_fence_stale_edits(self):
        args = {"project": "商城", "group": "测试", "title": "重复", "source_key": "repeat", "markdown": "same"}
        def import_document(_):
            return KnowledgeStore(self.root).store_document(**args)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            imports = list(pool.map(import_document, range(12)))
        self.assertEqual({doc["version"] for doc in imports}, {1})
        doc = self.doc()
        mem = self.memory(doc)
        edit = dict(project="商城", group="经验", title="竞争", citations=mem["citations"],
                    memory_id=mem["memory_id"], expected_version=1)
        def revise(markdown):
            try:
                return KnowledgeStore(self.root).save_memory(markdown=markdown, **edit)["version"]
            except ValueError:
                return "conflict"
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            edits = list(pool.map(revise, ("a", "b", "c", "d")))
        self.assertCountEqual(edits, [2, "conflict", "conflict", "conflict"])
        self.assertEqual(self.store.read_memory(mem["memory_id"])["versions"], [1, 2])

    def test_path_data_and_bad_arguments(self):
        doc = self.doc(project="../pröj", group="../../移动/Web", source_key="..\\..\\priv", title="<h1>内容</h1>")
        self.assertEqual(self.store.read_document(doc["document_id"])["group"], "../../移动/Web")
        for args in ({"groups": []}, {"groups": "接口"}, {"groups": ["接口", "接口"]},
                     {"limit": True}, {"offset": True}, {"offset": -1}, {"offset": "1"}, {"query": "x" * 513},
                     {"groups": ["接口"] * 33}, {"include_inactive": 1}, {"kind": "private"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.store.search(**{"project": "商城", "groups": ["接口"], **args})
        for bad in ("../abc", "A" * 32, 123, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.store.read_document(bad)
        for bad_version in (True, 0, -1, 2, 2**63, "1"):
            with self.subTest(bad_version=bad_version), self.assertRaises(ValueError):
                self.store.read_document(doc["document_id"], bad_version)
        for invalid_url in ("file:///etc/passwd", "https://test:password@example.org/", "https://"):
            with self.subTest(invalid_url=invalid_url), self.assertRaises(ValueError):
                self.doc(source_url=invalid_url)
        with self.assertRaises(ValueError):
            self.doc(" \t\n")
        with self.assertRaises(ValueError):
            self.doc("界" * 700000)


if __name__ == "__main__":
    unittest.main()
