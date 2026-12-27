import hashlib
import html
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import evidence
import server
from source_map import network
from telegram_audit import audit

ROOT = Path(__file__).resolve().parents[1]


class LocalData(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.dict(os.environ, {"OSINT_DATA_DIR": temp.name}))

    def test_sender_and_redaction(self):
        export = self.root / "result.json"
        messages = [
            {"from_id": "user43", "text": "another@example.org"},
            {"from_id": "user42", "text": ["own", {"text": "@example.org"}]},
            {"from_id": "user42", "text": "token=sample123 +1 202 555 0123"},
            {"from_id": "user42", "forwarded_from": "Other", "text": "password=demo"},
            {"from_id": "user42", "type": "service", "text": "password=demo"},
        ]
        export.write_text(
            json.dumps(
                {
                    "personal_information": {"user_id": 42},
                    "chats": {"list": [{"messages": messages}]},
                }
            )
        )
        result = audit(export)
        self.assertEqual((result["checked"], result["flagged"]), (2, 2))
        self.assertEqual(result["counts"], {"email": 1, "phone": 1, "secret": 1})
        self.assertEqual(result["matches"][0]["message_index"], 2)
        for sensitive in ("example.org", "sample123", "555", "user42"):
            self.assertNotIn(sensitive, json.dumps(result))
        with self.assertRaises(ValueError):
            audit(export, "43")

    def test_single_chat_fails_closed(self):
        export = self.root / "single.json"
        export.write_text(
            json.dumps({"messages": [{"from_id": "user1", "text": "hello"}]})
        )
        for sender in (None, "2", "all"):
            with self.assertRaises(ValueError):
                audit(export, sender)
        self.assertEqual(audit(export, "1")["flagged"], 0)

    def test_case_paths(self):
        for case in ("..", "a/b", "/tmp", ".hidden", "a" * 81):
            with self.assertRaises(ValueError):
                evidence.case_dir(case)
        (self.root / "alias").symlink_to(self.root)
        with self.assertRaises(ValueError):
            evidence.case_dir("alias")
        for url in (
            "javascript:evil()",
            "https://secret@example.org",
            "http://example.org",
        ):
            with self.assertRaises(ValueError):
                evidence.record("case", url, "A", "B")

    def test_render_and_checksum(self):
        receipt = evidence.record(
            "demo", "https://example.org", "A", "<script>bad()</script>"
        )
        self.assertEqual(receipt["tag"], "unverified")
        result = evidence.report("demo")
        page = Path(result["report"]).read_text()
        self.assertIn('<html lang="en">', page)
        self.assertIn('aria-label="Search the graph"', page)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)
        path = self.root / "demo" / "evidence" / (receipt["sha256"] + ".json")
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Checksum"):
            evidence.report("demo")
        path.unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            evidence.report("demo")
        self.assertEqual(Path(result["report"]).read_text(), page)

    def test_duplicate_and_concurrent_writes(self):
        def save(index):
            evidence.record("case", "https://example.org", "Example", str(index % 5))

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(save, range(25)))
        self.assertEqual(evidence.report("case")["sources"], 5)

    def test_discovery_paths_and_legacy_roots(self):
        first = evidence.record("case", "https://example.org", "Overview", "one")
        second = server.save_source(
            "case",
            "https://example.org/notes",
            "Notes",
            "two",
            parents=[first["sha256"]],
            via="README link",
        )
        other = evidence.record("case", "https://example.com", "Archive", "three")
        parents = [second["sha256"], other["sha256"]]
        final = server.save_source(
            "case",
            "https://example.org/item",
            "Item",
            "four",
            parents=parents,
            via="<script>bad()</script>",
        )
        result = evidence.report("case")
        records = json.loads(Path(result["dossier"]).read_text())["sources"]
        saved = {row["sha256"]: row for row in records}
        self.assertNotIn("parents", saved[first["sha256"]])
        self.assertEqual(saved[final["sha256"]]["parents"], parents)
        page = Path(result["report"]).read_text()
        payload = page.split('<div id="data" hidden>', 1)[1].split("</div>", 1)[0]
        graph = json.loads(html.unescape(payload))
        self.assertRegex(page, r'<svg\s+id="map"')
        self.assertEqual(len(graph["nodes"]), 4)
        names = [node["title"] for node in graph["nodes"]]
        self.assertEqual(
            {(names[edge["from"]], names[edge["to"]]) for edge in graph["edges"]},
            {("Overview", "Notes"), ("Notes", "Item"), ("Archive", "Item")},
        )
        self.assertNotIn("<script>bad()", page)

    def test_cross_links_are_distinct_from_provenance(self):
        first = evidence.record("case", "https://example.org", "A", "first")
        server.save_source(
            "case",
            "https://example.org/b",
            "B",
            "second",
            related={first["sha256"]: "cites"},
        )
        graph = network(evidence.read_sources("case"))
        (edge,) = graph["edges"]
        self.assertEqual(graph["nodes"][edge["from"]]["title"], "B")
        self.assertEqual(graph["nodes"][edge["to"]]["title"], "A")
        self.assertEqual((edge["kind"], edge["label"]), ("relation", "cites"))
        with self.assertRaises(ValueError):
            server.save_source(
                "case",
                "https://example.org/c",
                "C",
                "third",
                related={"a" * 64: "cites"},
            )

    def test_legacy_edges_and_unlinked_nodes(self):
        rows = [
            {"title": "A", "sha256": "a", "legacy": True, "related": [("b", "link")]},
            {
                "title": "B",
                "sha256": "b",
                "legacy": True,
                "related": [("a", "Incoming · link")],
            },
            {"title": "C", "sha256": "c", "legacy": True},
        ]
        graph = network(rows)
        self.assertEqual(len(graph["nodes"]), 3)
        self.assertEqual(
            graph["edges"], [{"from": 0, "to": 1, "kind": "relation", "label": "link"}]
        )

    def test_parent_must_exist_in_case(self):
        foreign = evidence.record("other", "https://example.com", "Other", "first")
        seed = evidence.record("demo", "https://example.org", "Project", "one")
        for parent in ("../outside", foreign["sha256"]):
            with self.assertRaises(ValueError):
                evidence.record(
                    "demo", "https://example.org/n", "Notes", "two", parents=[parent]
                )
        self.assertEqual(len(evidence.read_sources("demo")), 1)
        evidence.record(
            "demo", "https://example.org/n", "Notes", "two", parents=[seed["sha256"]]
        )
        (self.root / "demo" / "evidence" / (seed["sha256"] + ".json")).unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            evidence.report("demo")

    def test_legacy_read_only(self):
        folder = self.root / "evidence"
        folder.mkdir()
        (folder / "a").write_bytes(b"test")
        dossier = self.root / "dossier.json"
        digest = hashlib.sha256(b"test").hexdigest()
        dossier.write_text(
            json.dumps({"evidence": [{"file": "evidence/a", "sha256": digest}]})
        )
        original = dossier.read_bytes()
        self.assertTrue(evidence.verify_legacy(self.root)["ok"])
        dossier.write_text(
            json.dumps(
                {
                    "evidence": [
                        {"file": "a", "sha256": digest},
                        {"file": "evidence/a", "sha256": digest},
                    ]
                }
            )
        )
        self.assertEqual(evidence.verify_legacy(self.root)["duplicates"], 1)
        dossier.write_bytes(original)
        (folder / "a").write_bytes(b"changed")
        self.assertEqual(evidence.verify_legacy(self.root)["changed"], 1)
        (folder / "a").rename(folder / "b")
        result = evidence.verify_legacy(self.root)
        self.assertEqual((result["missing"], result["unindexed"]), (1, 1))
        self.assertEqual(dossier.read_bytes(), original)

    @patch("server.httpx.get")
    def test_preview_keeps_unconfirmed_candidates_out_of_case(self, get):
        project = "demo/candidate"
        url = "https://api.github.com/repos/" + project
        get.return_value = httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"full_name": project, "private": False, "description": "Preview"},
        )
        preview = server.github_project("demo", project, preview_only=True)
        self.assertFalse(preview["saved"])
        self.assertEqual(preview["source"], url)
        self.assertEqual(preview["project"]["description"], "Preview")
        self.assertNotIn("sha256", preview)
        self.assertFalse((self.root / "demo").exists())
        get.return_value = httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"full_name": project, "private": False, "description": "Updated"},
        )
        server.github_project("demo", project)
        (saved,) = evidence.read_sources("demo")
        self.assertEqual(json.loads(saved["excerpt"])["description"], "Updated")

    @patch("server.httpx.get")
    def test_api_provenance(self, get):
        project = "demo/project"
        request = httpx.Request("GET", "https://api.github.com/repos/" + project)
        get.return_value = httpx.Response(
            200, request=request, json={"full_name": project, "private": False}
        )
        self.assertEqual(server.github_project("demo", project)["tag"], "observed")
        get.return_value = httpx.Response(403, request=request)
        with self.assertRaises(httpx.HTTPError):
            server.github_project("demo", project)
        self.assertEqual(len(evidence.read_sources("demo")), 1)


class Protocol(unittest.IsolatedAsyncioTestCase):
    async def test_plugin_stdio(self):
        config = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())[
            "mcpServers"
        ]["osint"]
        with tempfile.TemporaryDirectory() as tmp:
            params = StdioServerParameters(
                command=config["command"],
                args=[
                    part.replace("${CLAUDE_PLUGIN_ROOT}", str(ROOT))
                    for part in config["args"]
                ],
                env={"OSINT_DATA_DIR": tmp},
                cwd=tmp,
            )
            async with (
                stdio_client(params) as (reader, writer),
                ClientSession(reader, writer) as session,
            ):
                info = await session.initialize()
                self.assertIn("competing explanations", info.instructions)
                names = {tool.name for tool in (await session.list_tools()).tools}
                self.assertEqual(
                    names,
                    {
                        "save_source",
                        "case_sources",
                        "github_project",
                        "render_report",
                        "telegram_audit",
                    },
                )
                result = await session.call_tool(
                    "save_source",
                    {
                        "case": "demo",
                        "url": "https://example.org",
                        "title": "Demo",
                        "excerpt": "Test",
                    },
                )
                self.assertFalse(result.isError)
                receipt = json.loads(result.content[0].text)
                child = await session.call_tool(
                    "save_source",
                    {
                        "case": "demo",
                        "url": "https://example.org/docs",
                        "title": "Docs",
                        "excerpt": "Sample",
                        "parents": [receipt["sha256"]],
                        "via": "Docs link",
                    },
                )
                self.assertFalse(child.isError)
                self.assertEqual(
                    json.loads(child.content[0].text)["parents"], [receipt["sha256"]]
                )
                report = await session.call_tool("render_report", {"case": "demo"})
                self.assertFalse(report.isError)
                self.assertTrue((Path(tmp) / "demo" / "graph.html").is_file())
                export = Path(tmp) / "input.json"
                export.write_text(
                    '{"messages":[{"from_id":"user7","text":"token=example"}]}'
                )
                result = await session.call_tool(
                    "telegram_audit", {"export": str(export), "sender": "7"}
                )
                self.assertFalse(result.isError)
                self.assertIn("secret", result.content[0].text)
                self.assertNotIn("token=example", result.content[0].text)
