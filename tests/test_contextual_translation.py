"""The full translation flow runs against an in-memory model, never a paid endpoint."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from app.services import translator as tr
from app.services.translation_export import create_translation


def block(bid, text, page=1, kind="paragraph"):
    return {"id": bid, "type": kind, "page": page, "bbox": [.1, .1, .8, .15],
            "content": {"text": text}, "source": {"text": text}}


class Flow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.cache = tr.TranslateCache(self.path / "cache.json")
        self.config = {"llm_model": "offline", "llm_base_url": "http://127.0.0.1:1/v1",
                       "llm_temperature": 1.0}
        self.analysis = '{"summary":"农业研究。","terms":{"visual grounding":"视觉定位","reliability":"可靠性"}}'
        self.translation = "[ID:0] 视觉定位结果为 98%，公式 [[EQ0]] [7]。"
        self.correction = '{"p":"视觉定位结果为 89%，公式 [[EQ0]] [7]。"}'
        self.prompts = []
        self.blocks = [
            block("a", "a b s t r a c t", kind="heading"),
            block("b", "We study visual grounding in agricultural images."),
            block("h", "2. Methods", kind="heading"),
            block("before", "First the encoder extracts the representation."),
            block("p", "The visual grounding score is 89% using $x_i$ [7].", 2),
            block("after", "Following this, we test reliability.", 3),
        ]
        self.write()

    def write(self):
        doc = {"document": {"id": "test", "title": "Farm scenes", "source_pdf": "test.pdf"},
               "blocks": self.blocks}
        (self.path / "document.json").write_text(json.dumps(doc), encoding="utf-8")

    def model(self, url, key, model, messages, *, temperature):
        self.assertEqual(temperature, 1.0)
        prompt = messages[0]["content"]
        self.prompts.append(prompt)
        if prompt.startswith("为一篇"):
            return self.analysis
        if prompt.startswith("校对"):
            return self.correction
        return self.translation

    def translate(self, ids=("p",)):
        return tr.translate_batch(self.path, list(ids), self.config, self.cache, self.model)

    def test_full_flow_partial_selection_and_warm_cache(self):
        result = self.translate()
        self.assertTrue(result["translation_profile"].startswith("context-v2-"))
        self.assertEqual(result["context_corrected_count"], 1)
        self.assertEqual(result["context_review_count"], 0)
        self.assertFalse(result["context_fallback"])
        self.assertEqual(result["results"]["p"]["text"], "视觉定位结果为 89%，公式 $x_i$ [7]。")
        analysis, main, review = self.prompts
        self.assertIn("We study visual grounding", analysis)
        self.assertIn("2. Methods", main)
        self.assertIn("We study visual grounding", main)
        self.assertIn("visual grounding→视觉定位", main)
        self.assertNotIn("可靠性", main)
        self.assertIn("前段末尾：First the encoder", main)
        self.assertIn("后段开头：Following this", main)
        self.assertEqual([i["id"] for i in json.loads(review.split("\n")[-1])], ["p"])
        self.cache = tr.TranslateCache(self.path / "cache.json")
        cached = self.translate()
        self.assertTrue(cached["results"]["p"]["cached"])
        self.assertEqual(cached["results"]["p"]["text"], result["results"]["p"]["text"])
        self.assertEqual(len(self.prompts), 3)
        self.blocks[3]["content"]["text"] = "Changed neighboring paragraph."
        self.write()
        self.assertFalse(self.translate()["results"]["p"]["cached"])
        self.assertIn("Changed neighboring", self.prompts[-2])

    def test_fallback_and_invalid_correction_keep_first_pass(self):
        self.analysis = "bad response"
        self.correction = '{"p":"视觉定位结果为 89% [7]。"}'  # Missing equation.
        result = self.translate()
        self.assertTrue(result["context_fallback"])
        self.assertIn("We study visual grounding", self.prompts[1])
        self.assertEqual(result["context_review_count"], 1)
        self.assertIn("数值或百分比不符", result["results"]["p"]["review"])
        self.assertIn("98%，公式 $x_i$", result["results"]["p"]["text"])
        self.translate()
        self.assertEqual(len(self.prompts), 3)

    def test_basic_retrieves_abstract_but_has_no_auxiliary_calls(self):
        self.translate()
        self.config["llm_context_enabled"] = False
        self.prompts.clear()
        result = self.translate()
        self.assertEqual(len(self.prompts), 1)
        self.assertTrue(result["translation_profile"].startswith("basic-v2-"))
        self.assertNotIn("前段末尾", self.prompts[0])
        self.assertIn("We study visual grounding", self.prompts[0])
        self.assertFalse(result["results"]["p"]["cached"])
        self.assertEqual(result["context_review_count"], 0)
        self.assertTrue(tr.load_settings(self.path)["llm_context_enabled"])
        tr.save_settings(self.path, self.config)
        self.assertFalse(tr.load_settings(self.path)["llm_context_enabled"])
        with self.assertRaises(ValueError):
            tr.save_settings(self.path, {"llm_context_enabled": "false"})

    def test_no_extra_pass_on_clean_output_and_analysis_is_shared(self):
        self.translation = "[ID:0] 视觉定位和可靠性研究。"
        with ThreadPoolExecutor(2) as executor:
            result = list(executor.map(self.translate, [("before",), ("after",)]))
        self.assertTrue(all(r["context_review_count"] == 0 for r in result))
        self.assertEqual(sum(p.startswith("为一篇") for p in self.prompts), 1)
        self.assertEqual(len(self.prompts), 3)
        self.assertEqual(self.translate(["absent"])["total_units"], 0)
        self.assertEqual(len(self.prompts), 3)

    def test_multiple_blocks_repair_and_limit(self):
        self.blocks = [block(f"b{i}", "This subset has 89% accuracy.") for i in range(9)]
        self.write()
        self.translation = "[ID:0] " + "".join(f"[[B{i}]]此子集准确率为 98%。" for i in range(9))
        self.correction = json.dumps({f"b{i}":"此子集准确率为 89%。" for i in range(9)})
        result = self.translate([b["id"] for b in self.blocks])
        self.assertEqual(len(self.prompts), 3)
        self.assertLessEqual(len(self.prompts[2]), 6400)
        self.assertEqual(result["context_corrected_count"], 4)
        self.assertEqual(result["context_review_count"], 5)
        self.assertIn("89%", result["results"]["b0"]["text"])
        self.assertIn("98%", result["results"]["b8"]["text"])

    def test_bad_markers_do_not_poison_cache(self):
        self.blocks = [block("one", "Text before."), block("two", "Text after.")]
        self.write()
        self.translation = "[ID:0] [[B0]]前文[[B0]]后文"
        with patch("time.sleep"):
            self.assertIn("error", self.translate(["one"])["results"]["one"])
        self.translation = "[ID:0] [[B0]]前文[[B1]]后文"
        self.assertEqual(self.translate(["one"])["results"]["two"]["text"], "后文")

    def test_unreachable_service_retries_analysis_after_connection_is_fixed(self):
        with patch("time.sleep"):
            result = tr.translate_batch(self.path, ["p"], self.config, self.cache,
                                        lambda *a, **kw: (_ for _ in ()).throw(TimeoutError()))
        self.assertIn("error", result["results"]["p"])
        self.assertFalse(self.translate()["context_fallback"])
        self.assertEqual(len(self.prompts), 3)

    def test_export_artifact_and_old_cache_are_separate(self):
        self.blocks = [self.blocks[4]]
        self.write()
        self.correction = "{}"
        old_key = tr.cache_key("test", self.blocks[0]["content"]["text"], "offline", "zh",
                               self.config["llm_base_url"], 1.0)
        self.cache.put(old_key, "旧译文 $x_i$。")
        old = create_translation(self.path, self.config, self.cache, cache_only=True)
        self.assertNotIn("translation_profile", old)
        original = tr.translate_batch
        def injected(*args):
            return original(*args, http_post=self.model)
        with patch.object(tr, "translate_batch", side_effect=injected):
            enhanced = create_translation(self.path, self.config, self.cache)
            self.assertTrue(create_translation(self.path, self.config, self.cache)["cached"])
            basic = create_translation(self.path, dict(self.config, llm_context_enabled=False), self.cache)
            revision = "a" * 24
            refreshed = create_translation(self.path, self.config, self.cache, force=True, revision=revision)
            self.assertTrue(create_translation(self.path, self.config, self.cache, force=True, revision=revision)["cached"])
        self.assertEqual(len({x["id"] for x in (old, enhanced, basic, refreshed)}), 4)
        self.assertEqual(enhanced["context_review_count"], 1)
        self.assertTrue(enhanced["needs_review"])
        self.assertFalse(enhanced["context_fallback"])
        self.assertEqual(basic["context_review_count"], 0)
        self.assertEqual(len(self.prompts), 7)
        with zipfile.ZipFile(self.path / "translations" / enhanced["id"] / "bundle.zip") as z:
            metadata = json.loads(z.read("manifest.json"))
            self.assertTrue(metadata["translation_profile"].startswith("context-v2-"))
            self.assertEqual(metadata["context_review_count"], 1)
            self.assertIn("译文待核对", z.read("index.html").decode())
            self.assertNotIn("译文待核对", z.read("original.md").decode())
