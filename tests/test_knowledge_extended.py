"""Regression coverage for library management, shared sources and atomic restore."""

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from handoff_mcp.knowledge import KnowledgeStore


class KnowledgeExtendedTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = KnowledgeStore(self.root / "source")

    def doc(self, **changes):
        arguments = dict(project="应用", group="资料", title="游标接口", markdown="# 分页\n读取 next_cursor。",
                         source_key="api")
        return self.store.store_document(**{**arguments, **changes})

    def memory(self, document, **changes):
        arguments = dict(project="应用", group="经验", title="游标复用", markdown="分页时保存游标。",
                         citations=[dict(document_id=document["document_id"], version=document["version"], section="分页")])
        return self.store.save_memory(**{**arguments, **changes})

    def test_public_groups_require_explicit_selection_and_permission(self):
        document = self.doc(project="公共", group="协议")
        selection = [{"project": "公共", "group": "协议"}]
        with self.assertRaises(ValueError):
            self.store.search("应用", ["资料"], public_groups=selection)
        self.store.set_group_visibility("公共", "协议", True)
        self.assertEqual(self.store.search("应用", ["资料"])["results"], [])
        self.assertEqual(self.store.search("应用", ["资料"], public_groups=selection)["results"][0]["document_id"], document["document_id"])
        with self.assertRaises(ValueError):
            self.memory(document)
        memory = self.memory(document, public_groups=selection,
                             applicability={"technologies": ["Python"], "versions": [">=3.10"], "prerequisites": ["游标稳定"]})
        self.assertEqual(memory["applicability"]["versions"], [">=3.10"])
        revised = self.memory(document, memory_id=memory["memory_id"], expected_version=1)
        self.assertEqual(revised["applicability"], memory["applicability"])
        self.store.set_group_visibility("公共", "协议", False)
        revoked = self.store.read_memory(memory["memory_id"])
        self.assertTrue(revoked["source_unavailable"])
        self.assertTrue(revoked["needs_review"])
        self.assertEqual(self.store.search("应用", ["经验"])["results"], [])
        self.assertEqual(self.store.review_queue("应用", ["经验"])["results"][0]["memory_id"], memory["memory_id"])
        with self.assertRaises(ValueError):
            self.store.search("应用", ["资料"], public_groups=selection)
        with self.assertRaises(ValueError):
            self.memory(document, public_groups=selection)
        self.assertEqual(self.store.list_groups(public_only=True)["groups"], [])

    def test_public_source_move_needs_explicit_new_scope_and_preserves_old_snapshot(self):
        document = self.doc(project="公共", group="API")
        self.store.set_group_visibility("公共", "API", True)
        memory = self.memory(document, public_groups=[{"project": "公共", "group": "API"}])
        self.store.rename_group("公共", "API", "接口")
        self.assertTrue(self.store.read_memory(memory["memory_id"])["source_unavailable"])
        fixed = self.memory(document, memory_id=memory["memory_id"], expected_version=1,
                            public_groups=[{"project": "公共", "group": "接口"}])
        self.assertFalse(fixed["needs_review"])
        self.assertEqual(self.store.read_document(**fixed["citations"][0])["group"], "API")
        self.store.update_document(document["document_id"], 2, group="私有")
        with self.assertRaises(ValueError):
            self.memory(document, public_groups=[{"project": "公共", "group": "接口"}])

    def test_move_rename_archive_preserve_old_references_and_rebuild(self):
        first = self.doc()
        memory = self.memory(first)
        moved = self.store.update_document(first["document_id"], 1, group="新组")
        self.assertEqual(moved["version"], 2)
        self.assertEqual(self.store.read_document(first["document_id"], 1)["group"], "资料")
        self.assertFalse(self.store.read_memory(memory["memory_id"])["stale"])
        refresh = self.doc(group="新组", markdown="# 分页\n读取新 cursor。")
        self.assertEqual(refresh["document_id"], first["document_id"])
        self.assertEqual(refresh["version"], 3)
        self.store.rename_group("应用", "新组", "协议")
        current = self.store.read_document(first["document_id"])
        self.assertEqual((current["version"], current["group"]), (4, "协议"))
        self.assertNotIn("新组", [group["group"] for group in self.store.list_groups()["groups"]])
        archived = self.store.update_document(first["document_id"], 4, archived=True)
        self.assertEqual(self.store.search("应用", ["协议"])["results"], [])
        self.assertEqual(self.store.search("应用", ["协议"], include_inactive=True)["results"][0]["version"], 5)
        self.store.index_path.unlink()
        reopened = KnowledgeStore(self.root / "source")
        self.assertEqual(reopened.read_document(first["document_id"], 2)["group"], "新组")
        self.assertEqual(reopened.read_document(first["document_id"])["artifact"], archived["artifact"])
        self.assertEqual(reopened.read_document(**memory["citations"][0])["markdown"], first["markdown"])
        with self.assertRaises(ValueError):
            self.doc(group="新组", source_key="new")
        self.assertTrue(reopened.read_memory(memory["memory_id"])["stale"])

    def test_document_cas_and_idempotent_refresh(self):
        document = self.doc(source_url="https://example.org/guide", aliases=["翻页"])
        same = self.store.update_document(document["document_id"], 1, markdown=document["markdown"],
                                          title=document["title"], source_url=document["source_url"])
        self.assertEqual(same["version"], 1)
        revised = self.store.update_document(document["document_id"], 1, title="更新标题")
        with self.assertRaises(ValueError):
            self.store.update_document(document["document_id"], 1, markdown="旧写入")
        self.assertEqual(self.store.read_document(document["document_id"])["artifact"], revised["artifact"])
        other = self.doc(group="目标", source_key="api")
        with self.assertRaises(ValueError):
            self.store.update_document(document["document_id"], 2, group="目标")
        self.assertEqual(self.store.read_document(other["document_id"])["version"], 1)

    def test_archived_source_hides_same_project_memory_until_restored(self):
        document = self.doc()
        memory = self.memory(document)
        self.store.update_document(document["document_id"], 1, archived=True)
        current = self.store.read_memory(memory["memory_id"])
        self.assertFalse(current["stale"])
        self.assertTrue(current["source_unavailable"])
        self.assertEqual(self.store.search("应用", ["经验"])["results"], [])
        self.assertEqual(self.store.review_queue("应用", ["经验"])["results"][0]["memory_id"], memory["memory_id"])
        self.store.update_document(document["document_id"], 2, archived=False)
        self.assertFalse(self.store.read_memory(memory["memory_id"])["needs_review"])
        self.assertEqual(self.store.search("应用", ["经验"])["results"][0]["memory_id"], memory["memory_id"])

    def test_rename_can_return_to_historical_name_without_breaking_versions(self):
        document = self.doc()
        self.store.rename_group("应用", "资料", "文档")
        self.store.rename_group("应用", "文档", "资料")
        self.store.index_path.unlink()
        self.assertEqual(self.store.read_document(document["document_id"])["group"], "资料")
        self.assertEqual(self.store.read_document(document["document_id"], 2)["group"], "文档")
        self.assertEqual([group["group"] for group in self.store.list_groups()["groups"]], ["资料"])
        restored = KnowledgeStore(self.root / "restored")
        restored.restore_bytes(self.store.backup_bytes(), dry_run=False)
        self.assertEqual(restored.read_document(document["document_id"])["versions"], [1, 2, 3])

    def test_conflict_review_history_and_merge_are_atomic(self):
        document = self.doc()
        left, right = self.memory(document), self.memory(document, title="另一条")
        ids = [left["memory_id"], right["memory_id"]]
        conflict = self.store.review_memory_conflict(ids, [1, 1], "结束条件不一致")
        self.assertTrue(all(entry["needs_review"] for entry in conflict["memories"]))
        self.assertEqual(self.store.search("应用", ["经验"])["results"], [])
        self.assertEqual(len(self.store.review_queue("应用", ["经验"])["results"]), 2)
        with self.assertRaises(ValueError):
            self.store.merge_memories(ids, [2, 2], "合并", "应先复核")
        with self.assertRaises(ValueError):
            self.store.review_memory_conflict(ids, [2, 1], "旧版本", resolved=True)
        self.assertEqual(self.store.read_memory(ids[0])["version"], 2)
        reviewed = self.store.review_memory_conflict(ids, [2, 2], "同一输入已复现", resolved=True)
        self.assertEqual(len(reviewed["memories"][0]["review_history"]), 2)
        self.assertEqual(self.store.review_queue("应用", ["经验"])["results"], [])
        merged = self.store.merge_memories(ids, [3, 3], "合并经验", "复核后的分页方法")
        self.assertEqual(len(merged["citations"]), 1)
        self.assertEqual(len(merged["merged_from"]), 2)
        for item_id in ids:
            archived = self.store.read_memory(item_id)
            self.assertEqual(archived["status"], "archived")
            self.assertEqual(archived["merged_into"], merged["artifact"])
        self.assertEqual(self.store.search("应用", ["经验"])["results"][0]["artifact"], merged["artifact"])

    def test_interrupted_multi_item_rename_rolls_forward_before_read(self):
        one = self.doc()
        two = self.doc(source_key="other", title="第二份")
        original = self.store._replace_file
        writes = 0

        def interrupted(path, content):
            nonlocal writes
            writes += 1
            if writes == 3:
                raise OSError("simulated shutdown")
            return original(path, content)

        with mock.patch.object(self.store, "_replace_file", side_effect=interrupted):
            with self.assertRaises(OSError):
                self.store.rename_group("应用", "资料", "归档资料")
        self.assertTrue(self.store._pending.exists())
        recovered = KnowledgeStore(self.root / "source")
        self.assertEqual(recovered.read_document(one["document_id"])["group"], "归档资料")
        self.assertEqual(recovered.read_document(two["document_id"])["group"], "归档资料")
        self.assertFalse(recovered._pending.exists())
        self.assertEqual(recovered.read_document(one["document_id"], 1)["group"], "资料")

    def test_backup_restore_group_includes_citation_dependencies_and_all_revisions(self):
        document = self.doc()
        memory = self.memory(document)
        self.store.update_document(document["document_id"], 1, group="协议")
        self.store.set_search_aliases("应用", {"断点": ["debugger", "breakpoint"]})
        self.store.create_group("应用", "空组", public=True)
        data = self.store.backup_bytes("应用", ["经验", "空组"])
        target = KnowledgeStore(self.root / "restored")
        preview = target.restore_bytes(data)
        self.assertTrue(preview["valid"])
        self.assertFalse(preview["restored"])
        self.assertEqual(target.list_groups()["groups"], [])
        result = target.restore_bytes(data, dry_run=False)
        self.assertEqual(result["item_count"], 2)
        self.assertEqual(target.read_memory(memory["memory_id"])["citations"], memory["citations"])
        self.assertEqual(target.read_document(document["document_id"])["group"], "协议")
        self.assertEqual(target.read_document(document["document_id"], 1)["group"], "资料")
        self.assertTrue(next(group for group in target.list_groups()["groups"] if group["group"] == "空组")["public"])
        self.assertEqual(target.restore_bytes(data, dry_run=False)["new_file_count"], 0)

    @staticmethod
    def alter_archive(data, transform):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            content = {name: archive.read(name) for name in archive.namelist()}
        transform(content)
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name, value in content.items():
                archive.writestr(name, value)
        return output.getvalue()

    def test_restore_rejects_hash_tampering_traversal_missing_history_and_existing_conflict(self):
        first = self.doc()
        self.store.update_document(first["document_id"], 1, markdown="updated")
        data = self.store.backup_bytes()
        target = KnowledgeStore(self.root / "target")

        def corrupt(files):
            name = next(name for name in files if name.endswith(".md"))
            files[name] += b"tampered"

        def traversal(files):
            files["../outside.md"] = b"invalid"

        def missing_history(files):
            name = next(name for name in files if name.endswith("/1.md"))
            files.pop(name)
            manifest = json.loads(files["manifest.json"])
            manifest["files"].pop(name)
            files["manifest.json"] = json.dumps(manifest).encode()

        for transform in (corrupt, traversal, missing_history):
            with self.subTest(transform=transform.__name__), self.assertRaises(ValueError):
                target.restore_bytes(self.alter_archive(data, transform), dry_run=False)
            self.assertEqual(target.list_groups()["groups"], [])
            self.assertEqual(list(target.directory.rglob("*.md")), [])
        target.restore_bytes(data, dry_run=False)
        target.update_document(first["document_id"], 2, markdown="local version")
        self.store.update_document(first["document_id"], 2, markdown="remote version")
        self.doc(source_key="extra")
        with self.assertRaises(ValueError):
            target.restore_bytes(self.store.backup_bytes(), dry_run=False)
        self.assertEqual(target.read_document(first["document_id"])["markdown"], "local version")
        self.assertEqual(len(target.search("应用", ["资料"])["results"]), 1)

    def test_restore_rejects_cross_file_citation_hash_tampering(self):
        document = self.doc()
        self.memory(document)

        def corrupt_citation(files):
            name = next(name for name in files if "/memory/" in name)
            text = files[name].decode()
            header, _, body = text.partition("\n---\n")
            metadata = json.loads(header[4:])
            metadata["citation_hashes"][0] = "0" * 64
            files[name] = ("---\n" + json.dumps(metadata) + "\n---\n" + body).encode()
            manifest = json.loads(files["manifest.json"])
            manifest["files"][name] = {"sha256": hashlib.sha256(files[name]).hexdigest(), "bytes": len(files[name])}
            files["manifest.json"] = json.dumps(manifest).encode()

        target = KnowledgeStore(self.root / "target")
        with self.assertRaises(ValueError):
            target.restore_bytes(self.alter_archive(self.store.backup_bytes(), corrupt_citation), dry_run=False)
        self.assertEqual(list(target.directory.rglob("*.md")), [])

    def test_interrupted_restore_recovers_complete_validated_batch(self):
        self.memory(self.doc())
        data = self.store.backup_bytes()
        target = KnowledgeStore(self.root / "target")
        replace = target._replace_file
        writes = 0

        def interrupted(path, content):
            nonlocal writes
            writes += 1
            if writes == 3:
                raise OSError("disk temporarily unavailable")
            return replace(path, content)

        with mock.patch.object(target, "_replace_file", side_effect=interrupted):
            with self.assertRaises(OSError):
                target.restore_bytes(data, dry_run=False)
        reopened = KnowledgeStore(self.root / "target")
        results = reopened.search("应用", ["资料", "经验"])["results"]
        self.assertEqual({entry["kind"] for entry in results}, {"document", "memory"})
        self.assertFalse(reopened._pending.exists())
        self.assertEqual(reopened.restore_bytes(data, dry_run=False)["new_file_count"], 0)


if __name__ == "__main__":
    unittest.main()
