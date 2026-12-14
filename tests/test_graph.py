import json
import os
import shutil
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import evidence
from graph_export import snapshots
from source_map import graph_stats, network


class GraphTests(unittest.TestCase):
    def test_automatic_citations_are_not_discovery_steps(self):
        rows = [
            {"title": "First", "sha256": "a", "url": "https://example.org/page"},
            {"title": "Second", "sha256": "b", "url": "https://example.org/page"},
            {"title": "Third", "sha256": "c", "url": "https://example.org/other"},
            {
                "title": "Fourth",
                "sha256": "d",
                "url": "https://example.org/news",
                "excerpt": "See https://example.org/other. Also https://example.org/page",
            },
        ]
        before = json.dumps(rows)
        graph = network(rows)
        self.assertEqual(json.dumps(rows), before)
        self.assertEqual(len(graph["nodes"]), 5)
        self.assertEqual(graph["nodes"][4]["kind"], "source")
        self.assertEqual(
            {(e["from"], e["to"]) for e in graph["edges"]}, {(4, 0), (4, 1), (3, 2)}
        )
        self.assertEqual(
            graph_stats(graph), {"discovery_links": 0, "other_links": 3, "unlinked": 0}
        )

    def test_no_link_by_domain_name_or_ambiguous_match(self):
        rows = [
            {"title": "Identical", "sha256": "a", "url": "https://example.org/a"},
            {
                "title": "Identical",
                "sha256": "b",
                "url": "https://example.org/b",
                "excerpt": "https://example.org/abc",
            },
            {
                "title": "No source",
                "sha256": "c",
                "legacy": True,
                "citation": "unknown",
            },
            {
                "title": "Same placeholder",
                "sha256": "d",
                "legacy": True,
                "citation": "unknown",
            },
        ]
        self.assertEqual(graph_stats(network(rows))["unlinked"], 4)

    def test_explicit_parent_takes_priority(self):
        graph = network(
            [
                {
                    "title": "A",
                    "sha256": "a",
                    "url": "https://example.org/a",
                    "excerpt": "https://example.org/b",
                },
                {
                    "title": "B",
                    "sha256": "b",
                    "url": "https://example.org/b",
                    "parents": ["a"],
                    "via": "Project link",
                },
            ]
        )
        self.assertEqual(
            graph_stats(graph), {"discovery_links": 1, "other_links": 0, "unlinked": 0}
        )

    def test_images_are_optional(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, OSINT_DATA_DIR=tmp),
        ):
            evidence.record("demo", "https://example.org", "Example", "Test")
            with patch("graph_export.shutil.which", return_value=None):
                result = evidence.report("demo", images=True)
            self.assertIn("Graphviz", result["image_error"])
            self.assertTrue(Path(result["report"]).is_file())
            self.assertNotIn("png", result)

    @unittest.skipUnless(shutil.which("neato"), "Graphviz not installed")
    def test_large_sparse_png(self):
        rows = [
            {
                "title": "Example " + str(i),
                "legacy": True,
                "sha256": str(i),
                "citation": "Release notes" if i < 6 else "",
            }
            for i in range(145)
        ]
        graph = network(rows)
        self.assertEqual(
            graph_stats(graph),
            {"discovery_links": 0, "other_links": 6, "unlinked": 139},
        )
        files = snapshots("demo", graph)
        width, height = struct.unpack(">II", files["png"][16:24])
        self.assertTrue(0.8 < width / height < 2.2)
        self.assertIn(b"Unlinked records", files["svg"])
        self.assertEqual(files["dot"].count(b" -> "), 6)
