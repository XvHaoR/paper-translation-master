import unittest

from app.models.ir import Block, BlockContent, BlockType, SourceInfo
from app.parsing.front_matter_cells import abstract_body, expand_front_matter_cells
from app.parsing.reading_flow import reconstruct


class LayoutEvidence(unittest.TestCase):
    def test_front_matter_uses_actual_cells_in_either_column_order(self):
        abstract = "The review describes how different datasets and evaluation practices affect comparisons across published studies."
        heading = {"boxclass": "section-header", "y1": 35}
        table = {"boxclass": "table", "y0": 80, "table": {
            "extract": [["A B S T R A C T", "ARTICLE INFO"], [abstract, "Keywords: evaluation"]],
            "cells": [[[42, 80, 360, 95], [360, 80, 540, 95]],
                      [[42, 95, 360, 245], [360, 95, 540, 245]]],
        }}
        self.assertEqual(expand_front_matter_cells([heading, table])[1:],
                         [dict(x0=42, y0=80, x1=360, y1=245, boxclass="abstract"),
                          dict(x0=360, y0=80, x1=540, y1=245, boxclass="text")])
        self.assertEqual(abstract_body("A B S T R A C T " + abstract), abstract)
        self.assertEqual(expand_front_matter_cells([table]), [table])
        table["table"]["extract"][0] = ["Abstract", "Results"]
        self.assertIs(expand_front_matter_cells([heading, table])[1], table)
        table["table"]["extract"][0] = ["Abstract", "Keywords"]
        table["table"]["cells"][0][0] = None
        self.assertIs(expand_front_matter_cells([heading, table])[1], table)

    def test_cross_page_bullet_only_joins_with_textual_and_spatial_evidence(self):
        def block(name, page, kind, bounds, text):
            return Block(id=name, page=page, type=kind, bbox=bounds,
                         content=BlockContent(text=text), source=SourceInfo(text=text))

        for ending, start, join in (
                ("We compare fruit and", "vegetables in this dataset.", True),
                ("Fruit and vegetables", "another independent observation", False),
                ("We compare fruit and", "• Additional controls", False)):
            item = block("item", 1, BlockType.LIST, [.53, .85, .94, .91], "• " + ending)
            table = block("table", 2, BlockType.TABLE, [.07, .1, .94, .46], "")
            tail = block("tail", 2, BlockType.PARAGRAPH, [.08, .48, .47, .52], start)
            blocks = reconstruct([item, table, tail])
            self.assertEqual([b.id for b in blocks],
                             ["item", "table"] if join else ["item", "table", "tail"])
            if join:
                self.assertEqual([r["page"] for r in blocks[0].source.regions], [1, 2])
                self.assertTrue(blocks[0].content.text.endswith(start))
