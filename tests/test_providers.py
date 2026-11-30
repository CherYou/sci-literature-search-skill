import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


FILE = Path(__file__).resolve().parents[1] / ".agents/skills/sci-literature-search/scripts/providers.py"
SPEC = importlib.util.spec_from_file_location("providers", FILE)
providers = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(providers)


class ProviderTests(unittest.TestCase):
    def test_caption_below_table_keeps_cells_and_ignores_earlier_mention(self):
        raw = "As noted in Table 21, see Table 2.\n" + "padding " * 800
        raw += "\nMethod | Value\nMethod A | 0.73\nTable 2: Held-out evaluation\n" + "tail " * 1000
        for anchor in ("Table 2", "ablation: Table [2] held-out evaluation"):
            with self.subTest(anchor=anchor):
                start, method = providers._locate(raw, anchor)
                self.assertEqual(method, "label")
                self.assertIn("Method A | 0.73", raw[start:start + providers.PAGE_CHARS])
                self.assertGreater(start, 0)

    def test_outline_extracts_headings_and_table_theorem_landmarks(self):
        raw = (
            "# 1 Introduction\nIntro text.\n"
            "## 2 Method\nTheorem 1: Exact IO complexity is bounded.\n"
            "## 5.4 Ablation study\n| Setting | Recall | Precision |\n| w/o cite | 28.90 | 67.38 |\n"
            "Table 7: Ablation on citation expansion.\n"
        )
        with patch.dict(os.environ, {"ARXIV_TOKEN": "fixture"}, clear=True), \
                patch.object(providers, "_request", return_value={"raw": raw}):
            providers._fulltext.cache_clear()
            res = providers.read_paper("2501.10120", "")
            self.assertTrue(res["ok"])
            outline = res["paper_outline"]
            headings = [item["heading"] for item in outline["sections"]]
            labels = [item["label"] for item in outline["landmarks"]]
            self.assertIn("## 5.4 Ablation study", headings)
            self.assertIn("Theorem 1", labels)
            self.assertIn("Table 7", labels)
            providers._fulltext.cache_clear()

    def test_nonliteral_terms_find_a_bounded_source_window(self):
        raw = "unrelated text " * 400 + " Precision of the reranker in the ablation. "
        start, method = providers._locate(raw, "reranker ablation precision")
        self.assertEqual(method, "keyword_window")
        self.assertIn("Precision of the reranker", raw[start:start + providers.PAGE_CHARS])

    def test_baidu_supports_legacy_and_modern_paper_urls_while_filtering_authors(self):
        base = "https://xueshu.baidu.com"
        paper = base + "/usercenter/paper/show?paperid=abc123"
        nd_paper = base + "/nd?url=https%3A%2F%2Fkns.cnki.net%2Fkms%2Fdetail%2F11.123"
        slug_paper = base + "/paper/9f8e7d6c5b"
        rows = [
            {"url": base + "/scholarID/CN-author"},
            {"url": base + "/usercenter/data/author?name=A"},
            {"url": "https://xueshu.baidu.com.example.org/offsite"},
            {"url": "https://[malformed"},
            {"title": "中文先例", "url": paper + "&fr=wise", "content": "来源摘要 1997"},
            {"title": "重复条目", "url": paper},
            {"title": "新版nd详情页", "url": nd_paper, "content": "强关系与求职 2021"},
            {"title": "新版paper路径", "url": slug_paper, "content": "社会资本 2023"},
            {"title": "另一篇论文", "url": base + "/usercenter/data/paperhelp?cmd=paper_forward&longsign=xyz456"},
        ]
        with patch.dict(os.environ, {"BAIDU_API_KEY": "fixture"}, clear=True):
            with patch.object(providers, "_request", return_value={"references": rows}) as req:
                result = providers.search_papers("baidu", "弱关系与求职", 3)
        req.assert_called_once()
        self.assertEqual(req.call_args.args[2]["search_filter"]["match"]["site"], ["xueshu.baidu.com"])
        self.assertGreaterEqual(req.call_args.args[2]["resource_type_filter"][0]["top_k"], 12)
        self.assertEqual([i["title"] for i in result["items"]], ["中文先例", "新版nd详情页", "新版paper路径"])
        self.assertEqual(result["items"][0]["url"], paper)
        self.assertEqual(result["items"][0]["evidence_type"], "web_snippet")
        self.assertEqual(result["filtered_nonpaper"], 4)

    def test_baidu_author_pages_only_return_no_papers_with_diagnostic_hint(self):
        rows = [
            {"url": "https://xueshu.baidu.com/scholarID/CN-owner"},
            {"url": "https://xueshu.baidu.com/usercenter/data/author?id=1"},
        ]
        with patch.dict(os.environ, {"BAIDU_API_KEY": "fixture"}, clear=True):
            with patch.object(providers, "_request", return_value={"references": rows}) as req:
                result = providers.search_papers("baidu", "找回强关系 间接关系 求职 边燕杰", 2)
        req.assert_called_once()
        self.assertTrue(result["ok"])
        self.assertEqual(result["items"], [])
        self.assertEqual(result["filtered_nonpaper"], 2)
        self.assertIn("diagnostic_hint", result)

    def test_deepxiv_year_filtering_and_version_deduplication(self):
        rows = [
            {"arxiv_id": "2503.00001v1", "title": "FlashAttention Variant 2025", "publish_at": "2025-03-01", "abstract": "new"},
            {"arxiv_id": "2205.14135v1", "title": "FlashAttention", "publish_at": "2022-05-27", "authors": "Tri Dao, Dan Fu", "abstract": "io aware"},
            {"arxiv_id": "2205.14135v2", "title": "FlashAttention v2rev", "publish_at": "2022-06-10", "abstract": "dup"},
        ]
        with patch.dict(os.environ, {"DEEPXIV_API_KEY": "fixture"}, clear=True):
            with patch.object(providers, "_request", return_value={"result": rows}):
                res = providers.search_papers("deepxiv", "FlashAttention", limit=5, year_from=2022, year_to=2022)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["items"]), 1)
        self.assertEqual(res["items"][0]["id"], "2205.14135v1")
        self.assertEqual(res["items"][0]["year"], 2022)
        self.assertEqual(res["items"][0]["authors"], ["Tri Dao", "Dan Fu"])

    def test_distinguishes_missing_key_empty_search_and_upstream_failure(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(providers.search_papers("deepxiv", "seed")["error"]["code"], "missing_key")
        with patch.dict(os.environ, {"ARXIV_TOKEN": "fixture"}, clear=True):
            with patch.object(providers, "_request", return_value={"result": []}):
                self.assertEqual(providers.search_papers("deepxiv", "seed")["items"], [])
            with patch.object(providers, "_request", return_value={"unexpected": []}):
                self.assertEqual(providers.search_papers("deepxiv", "seed")["error"]["code"], "invalid_response")

    def test_pages_rejoin_without_skipping_text_or_repeating_request(self):
        raw = "An earlier mention of results.\n# Results\n" + "支持证据" * 1200
        p, anchor = "2205.14135v2", "Results"
        with patch.dict(os.environ, {"ARXIV_TOKEN": "fixture"}, clear=True), \
                patch.object(providers, "_request", return_value={"raw": raw}) as req:
            providers._fulltext.cache_clear()
            first = providers.read_paper(p, anchor)
            second = providers.read_paper(p, anchor, first["next_offset"])
            self.assertEqual(first["text"] + second["text"], raw[raw.index("# Results"):])
            self.assertIsNone(second["next_offset"])
            not_found = providers.read_paper(p, "unseen")
            self.assertEqual(not_found["error"]["code"], "anchor_not_found")
            self.assertIn("paper_outline", not_found)
            self.assertEqual(req.call_count, 1)
            providers._fulltext.cache_clear()

    def test_workflow_trace_persists_multi_agent_drafts_and_tool_events(self):
        with TemporaryDirectory() as tmp:
            trace_file = Path(tmp) / "trace.sqlite"
            with patch.dict(os.environ, {"SCI_LIT_TRACE_DB": str(trace_file), "DEEPXIV_API_KEY": "fixture"}, clear=True):
                r1 = providers.record_agent_draft(
                    "协调规划Agent", "plan", "拆解中英文路线", "先查英文全文定理，再查中文先例", reset_trace=True
                )
                self.assertTrue(r1["ok"] and r1["recorded"])
                with patch.object(providers, "_request", return_value={"result": []}):
                    providers.search_papers("deepxiv", "weak ties job", agent_role="英文检索核验Agent", purpose="查英文实验")
                providers.record_agent_draft(
                    "英文检索核验Agent", "section_draft", "英文机制初稿", "弱关系通过结构桥传递非冗余信息。", "原文已证实"
                )
                providers.record_agent_draft(
                    "中文先例检索Agent", "section_draft", "中文先例初稿", "边燕杰提出强关系承载信任与人情义务。", "仅题录摘要线索"
                )
                trace = providers.get_workflow_trace()
                self.assertEqual(trace["draft_count"], 3)
                self.assertEqual(trace["tool_call_count"], 1)
                self.assertIn("英文检索核验Agent", trace["markdown"])
                self.assertIn("中文先例检索Agent", trace["markdown"])


if __name__ == "__main__":
    unittest.main()
