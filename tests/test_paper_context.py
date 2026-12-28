import json
import unittest

from app.services.paper_context import analysis_prompt, build_context, parse_analysis


def context(*rows, title="A paper"):
    blocks = [
        {"id": str(i), "type": kind, "content": {"text": text}}
        for i, (kind, text) in enumerate(rows)
    ]
    return build_context(blocks, title)


class PaperContextTests(unittest.TestCase):
    def test_spaced_header_and_sidebar(self):
        ctx = context(
            ("document_title", "A paper on remote sensing"),
            ("heading", "A R T I C L E  I N F O    A B S T R A C T"),
            ("paragraph", "Keywords: crops, aerial images"),
            ("paragraph", "Aerial images reveal growth rates."),
            ("paragraph", "We validate estimates on 20 farms."),
            ("heading", "I. INTRODUCTION"),
            ("paragraph", "Body."),
            ("heading", "II. METHODS"),
            ("heading", "A. Observations"),
            ("paragraph", "Details."),
        )
        self.assertEqual(ctx["title"], "A paper on remote sensing")
        self.assertEqual(ctx["abstract"], "Aerial images reveal growth rates. We validate estimates on 20 farms.")
        self.assertEqual(len(ctx["sections"]), 10)
        self.assertEqual(ctx["sections"]["4"], "Abstract")
        self.assertEqual(ctx["sections"]["6"], "I. INTRODUCTION")
        self.assertEqual(ctx["sections"]["9"], "II. METHODS / A. Observations")

    def test_abstract_variants(self):
        cases = [
            ([("abstract", "Background: the problem."), ("paragraph", "Body.")], "Background: the problem."),
            ([("paragraph", "Abstract—An overview. Index Terms—Images.")], "An overview."),
            ([("paragraph", "Abstract: a new method."), ("paragraph", "1. Introduction")], "a new method."),
            ([("heading", "Abstract"), ("paragraph", "Keywords:"), ("heading", "1. Introduction")], ""),
            ([("heading", "Abstract"), ("paragraph", "Results."), ("caption", "Details.")], "Results."),
            ([("heading", "摘 要"), ("paragraph", "这是摘要。"), ("paragraph", "关键词：农业")], "这是摘要。"),
            ([("paragraph", "【摘要】本文介绍相关算法。【关键词】融合")], "本文介绍相关算法。"),
            ([("heading", "Abstract Syntax"), ("paragraph", "Abstract reasoning is important.")], ""),
            ([("heading", "Introduction"), ("paragraph", "A document with no abstract.")], ""),
        ]
        for rows, expected in cases:
            with self.subTest(rows=rows):
                self.assertEqual(context(*rows)["abstract"], expected)

    def test_bounded_representative_material(self):
        rows = [
            ("abstract", "The study " * 700),
            ("heading", "1. Introduction"),
            ("paragraph", "The challenge is robust visual grounding. " + "a" * 2000),
            ("heading", "2. Methods"),
            ("paragraph", "We propose point fusion. " + "b" * 5000),
        ]
        for n in range(80):
            rows.extend([
                ("heading", f"3.{n} Measurements"),
                ("paragraph", f"Result #{n} computed using CNN. " + "c" * 500),
            ])
        rows.extend([
            ("heading", "4. Conclusion"),
            ("paragraph", "A gain of 4% was observed. " + "d" * 4000),
            ("heading", "References"),
            ("paragraph", "SecretReference " * 3000),
        ])
        ctx = context(*rows, title="Paper " * 160)
        prompt = analysis_prompt(ctx, "zh")
        self.assertLessEqual(len(prompt), 6500)
        for marker in ("The study", "The challenge", "point fusion", "#40", "#79", "A gain", "CNN"):
            self.assertIn(marker, prompt)
        self.assertEqual(prompt.count("point fusion"), 1)
        self.assertNotIn("SecretReference", prompt)
        self.assertNotIn("secretreference", ctx["source_index"])

    def test_list_blocks_and_missing_abstract(self):
        ctx = build_context([
            {"id": "a", "type": "heading", "content": "1. Introduction"},
            {"id": "b", "type": "list", "content": {"items": [
                "We present user annotations for crop recognition.",
                "We measure annotation reliability.",
            ]}},
        ], "Crop study")
        prompt = analysis_prompt(ctx, "en")
        self.assertNotIn("【摘要】", prompt)
        self.assertIn("annotation reliability", prompt)

    def test_untagged_title_and_terms_outside_sampled_paragraphs(self):
        rows = [("paragraph", "A Survey of Imaging Systems"), ("heading", "1. Introduction")]
        for n in range(10):
            phrase = "visual grounding" if n in (1, 3, 8) else "detectors"
            rows.append(("paragraph", f"Evaluation {n} measured the precision of {phrase}."))
        ctx = context(*rows, title="upload-012345")
        self.assertEqual(ctx["title"], "A Survey of Imaging Systems")
        self.assertNotIn("visual grounding", ctx["brief"]["引言"])
        self.assertIn("visual grounding", analysis_prompt(ctx, "zh"))

    def test_appendices_after_references_have_independent_headings(self):
        ctx = context(
            ("heading", "7. References"),
            ("paragraph", "BibliographyOnly should never appear in the pre-analysis."),
            ("heading", "A Broader impacts"),
            ("heading", "D Live deployment"),
            ("heading", "D.4 Model comparisons"),
            ("paragraph", "AppendixOnly reports additional deployment measurements."),
            ("heading", "E Licensing"),
            ("heading", "F Compute resources"),
            ("reference", "InvalidReference"),
        )
        self.assertEqual(ctx["sections"]["2"], "A Broader impacts")
        self.assertEqual(ctx["sections"]["5"], "D Live deployment / D.4 Model comparisons")
        self.assertEqual(ctx["sections"]["6"], "E Licensing")
        self.assertEqual(ctx["sections"]["7"], "F Compute resources")
        prompt = analysis_prompt(ctx, "zh")
        self.assertIn("AppendixOnly", prompt)
        self.assertNotIn("BibliographyOnly", prompt)
        self.assertNotIn("invalidreference", ctx["source_index"])
        self.assertIn("appendixonly", ctx["source_index"])

    def test_roman_chapters_and_supplement_numbering(self):
        ctx = context(*[("heading", name) for name in (
            "IV. METHODS", "C. Encoder", "D. Decoder", "V. RESULTS", "References",
            "Supplementary Material", "A. Data", "A.1. Sampling", "B. Evaluation",
            "Appendix C: Details", "C.2 Comparisons", "S3. Metrics", "S3.1 Precision",
        )])
        self.assertEqual(ctx["sections"]["1"], "IV. METHODS / C. Encoder")
        self.assertEqual(ctx["sections"]["2"], "IV. METHODS / D. Decoder")
        self.assertEqual(ctx["sections"]["3"], "V. RESULTS")
        self.assertEqual(ctx["sections"]["6"], "A. Data")
        self.assertEqual(ctx["sections"]["7"], "A. Data / A.1. Sampling")
        self.assertEqual(ctx["sections"]["8"], "B. Evaluation")
        self.assertEqual(ctx["sections"]["10"], "Appendix C: Details / C.2 Comparisons")
        self.assertEqual(ctx["sections"]["12"], "S3. Metrics / S3.1 Precision")

    def test_glossary_validates_sources_boundaries_and_translation(self):
        ctx = context(
            ("abstract", "Visual grounding relies on training. 视觉定位研究。"),
            ("reference", "A paper by Smith."),
        )
        raw = json.dumps({
            "summary": "本文研究视觉定位，\n并讨论训练。",
            "terms": {
                "visual grounding": "视觉定位",
                "Visual Grounding": "图像定位",
                "视觉定位": "Visual grounding",
                "Smith": "史密斯",
                "AI": "人工智能",
                "training": "[[EQ1]]",
                "relies": "a" * 81,
                "Imaginary term": "猜测",
            },
        })
        fence = chr(96) * 3
        result = parse_analysis(f"{fence}json\n{raw}\n{fence}", ctx)
        self.assertEqual(result["summary"], "本文研究视觉定位， 并讨论训练。")
        self.assertEqual(result["terms"], {"visual grounding": "视觉定位", "视觉定位": "Visual grounding"})

    def test_list_glossary_and_caps(self):
        entries = [{"source": f"word{n}", "target": f"术语{n}"} for n in range(60)]
        ctx = context(("paragraph", " ".join(x["source"] for x in entries)))
        data = parse_analysis(json.dumps({"terms": entries, "summary": "正文" * 500}), ctx)
        self.assertEqual(len(data["terms"]), 20)
        self.assertEqual(data["terms"]["word2"], "术语2")
        self.assertLessEqual(len(data["summary"]), 240)

    def test_malformed_and_empty_results(self):
        ctx = context()
        for raw in (None, "not json", "[]", "{}", '{"summary":"..."}', '{"terms":{"missing":"无"}}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_analysis(raw, ctx)
