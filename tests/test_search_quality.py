"""Small, reproducible retrieval benchmark against literal substring search."""

import tempfile
import unittest

from handoff_mcp.knowledge import KnowledgeStore


class SearchQualityTests(unittest.TestCase):
    def test_chinese_questions_synonyms_aliases_and_project_isolation(self):
        with tempfile.TemporaryDirectory() as root:
            store = KnowledgeStore(root)
            corpus = [
                ("android", "Android 应用反编译", "使用 JADX 提取 Manifest 权限和 DEX 调用。", []),
                ("paging", "分页结束条件", "响应 next_cursor 为空表示结束，保存游标再翻页。", []),
                ("signature", "请求签名定位", "JavaScript signature 入口定位和输入样本。", []),
                ("network", "Android 网络记录", "使用脱敏 HAR 记录请求并比对响应。", []),
                ("tests", "解析器回归", "固定响应样本，运行 Python parser test。", ["解析回归"]),
                ("debug", "JavaScript 调试", "debugger breakpoint 记录调用参数。", []),
                ("time", "超时重试", "timeout 后进行 retry，保留失败原因。", []),
            ]
            ids = {}
            for key, title, body, aliases in corpus:
                entry = store.store_document(project="应用", group="资料", source_key=key, title=title,
                                             markdown=body, aliases=aliases)
                ids[key] = entry["document_id"]
            store.store_document(project="其他", group="资料", source_key="secret", title="Android 抓包",
                                 markdown="不应进入当前项目结果。")
            store.set_search_aliases("应用", {"断点": ["debugger", "breakpoint"]})
            queries = [
                ("安卓应用怎么反编译", "android"),
                ("如何分页", "paging"),
                ("怎么定位js签名", "signature"),
                ("安卓怎么抓包", "network"),
                ("解析回归", "tests"),
                ("js断点", "debug"),
                ("超时怎么重试", "time"),
            ]
            literal_hits = 0
            retrieved_hits = 0
            reciprocal_rank = 0
            for query, expected in queries:
                literal_hits += any(query.casefold() in (title + " " + body).casefold()
                                    for key, title, body, _ in corpus if key == expected)
                result = store.search("应用", ["资料"], query)["results"]
                matches = [hit["document_id"] for hit in result]
                with self.subTest(query=query):
                    self.assertTrue(matches)
                    self.assertEqual(matches[0], ids[expected])
                    self.assertTrue(all(hit["project"] == "应用" for hit in result))
                if ids[expected] in matches:
                    retrieved_hits += 1
                    reciprocal_rank += 1 / (matches.index(ids[expected]) + 1)
            self.assertEqual(retrieved_hits, len(queries))
            self.assertGreater(retrieved_hits, literal_hits)
            self.assertEqual(reciprocal_rank / len(queries), 1.0)
            self.assertEqual(store.search("应用", ["资料"], "完全无关的天文学")["results"], [])


if __name__ == "__main__":
    unittest.main()
