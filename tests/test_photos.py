"""Evidence images: synthetic files only, disposable case directories."""

import base64
import hashlib
import html
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import evidence

URL = "https://example.org/post"


def report_data(path):
    page = Path(path).read_text(encoding="utf-8")
    start = page.index('<div id="data" hidden>') + len('<div id="data" hidden>')
    return json.loads(html.unescape(page[start : page.index("</div>", start)]))


class EvidenceImages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.dict(os.environ, {"OSINT_DATA_DIR": str(self.root / "data")}))
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.image = self.image_file("shot.jpg", "white")

    def image_file(self, name, colour):
        path = self.inputs / name
        meta = Image.Exif()
        meta[270] = "private-note"
        Image.new("RGB", (48, 32), colour).save(path, exif=meta)
        return path

    def test_photo_reaches_report_without_metadata(self):
        receipt = evidence.record("demo", URL, "Post", "text", photos=[str(self.image)])
        digest = hashlib.sha256(self.image.read_bytes()).hexdigest()
        self.assertEqual(receipt["photos"], [digest])
        stored = evidence.case_dir("demo") / "photos" / (digest + ".jpg")
        self.assertEqual(stored.read_bytes(), self.image.read_bytes())

        result = evidence.report("demo")
        self.assertEqual((result["photos"], result["linked_photos"]), (1, 1))
        [photo] = report_data(result["report"])["photos"]
        self.assertEqual((photo["sha256"], photo["name"], photo["nodes"]), (digest, "shot.jpg", [0]))
        with Image.open(io.BytesIO(base64.b64decode(photo["image"]))) as preview:
            self.assertFalse(preview.getexif())
        self.assertIn("img-src data:", Path(result["report"]).read_text())

    def test_bad_inputs_fail_before_any_write(self):
        text = self.inputs / "page.jpg"
        text.write_text("<html>not an image</html>")
        link = self.inputs / "link.jpg"
        link.symlink_to(self.image)
        cases = {
            "not readable image": [str(text)],
            "symlinked file": [str(link)],
            "relative path": ["inputs/shot.jpg"],
            "missing": [str(self.inputs / "absent.jpg")],
            "extension": [str(self.inputs / "notes.txt")],
            "too many": [str(self.image)] * 21,
        }
        for label, paths in cases.items():
            with self.subTest(label), self.assertRaises(ValueError):
                evidence.record("demo", URL, "Post", "text", photos=paths)
        self.assertFalse((self.root / "data" / "demo").exists())

    def test_shared_image_is_one_gallery_entry(self):
        first = evidence.record("demo", URL, "One", "a", photos=[str(self.image), str(self.image)])
        self.assertEqual(len(first["photos"]), 1)
        evidence.record("demo", URL + "/2", "Two", "b", photos=[str(self.image)])
        result = evidence.report("demo")
        [photo] = report_data(result["report"])["photos"]
        self.assertEqual(sorted(photo["nodes"]), [0, 1])

    def test_tampered_photo_is_skipped(self):
        receipt = evidence.record("demo", URL, "Post", "text", photos=[str(self.image)])
        stored = evidence.case_dir("demo") / "photos" / (receipt["photos"][0] + ".jpg")
        stored.write_bytes(b"changed")
        result = evidence.report("demo")
        self.assertEqual(result["photos"], 0)
        self.assertEqual(result["photos_skipped"], {"checksum": 1})
        with self.assertRaises(ValueError):
            evidence.record("demo", URL + "/2", "Again", "text", photos=[str(self.image)])

    def test_invalid_photo_reference_is_rejected(self):
        receipt = evidence.record("demo", URL, "Post", "text")
        path = evidence.case_dir("demo") / "evidence" / (receipt["sha256"] + ".json")
        row = json.loads(path.read_bytes())
        row["photos"] = [{"sha256": "0" * 64, "name": "x.jpg", "file": "../x.jpg"}]
        blob = json.dumps(row, ensure_ascii=False, sort_keys=True).encode()
        path.unlink()
        (path.parent / (hashlib.sha256(blob).hexdigest() + ".json")).write_bytes(blob)
        with self.assertRaises(ValueError):
            evidence.read_sources("demo")

    @unittest.skipUnless(shutil.which("neato"), "Graphviz not installed")
    def test_snapshots_gain_contact_sheet(self):
        evidence.record("plain", URL, "Post", "text")
        evidence.record("demo", URL, "Post", "text", photos=[str(self.image)])
        plain = evidence.report("plain", images=True)
        shown = evidence.report("demo", images=True)
        self.assertNotIn("image_error", shown)
        with Image.open(plain["png"]) as a, Image.open(shown["png"]) as b:
            self.assertGreater(b.height, a.height)
        self.assertIn("data:image/jpeg;base64,", Path(shown["svg"]).read_text())
        self.assertNotIn("data:image/jpeg;base64,", Path(plain["svg"]).read_text())


if __name__ == "__main__":
    unittest.main()
