"""The example files: 21 markups in the marked PDF against 17 candidates (#2), and rebuilding the sheet.

This compares files of this repository. It is not a live Revu test and says
nothing about whether a candidate lies on the right feature.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from place_markups import build  # noqa: E402
from validate_candidates import parse_path  # noqa: E402

TOLERANCE = 0.02  # points; the candidates are written with two decimals


class MarkedExampleTests(unittest.TestCase):
    def test_marked_pdf_is_the_17_candidates_plus_4_text_labels(self):
        candidates = build(json.loads((ROOT / "examples/derived_markups.json").read_text(encoding="utf-8")))
        with fitz.open(ROOT / "examples/synthetic_sheet_marked.pdf") as doc:
            self.assertEqual(len(doc), 1)
            height = doc[0].rect.height
            marks = [(a.type[1], a.info["subject"], a.vertices, tuple(a.rect)) for a in doc[0].annots()]

        labels = [subject for kind, subject, _, _ in marks if kind == "FreeText"]
        self.assertEqual((len(marks), len(labels)), (21, 4))
        self.assertTrue(all(subject.startswith("LABEL | ") for subject in labels))

        drawn = {(kind, subject): (vertices, rect) for kind, subject, vertices, rect in marks if kind != "FreeText"}
        wanted = {(c["properties"]["type"], c["properties"]["subject"]): c["shape"] for c in candidates}
        self.assertEqual(len(wanted), 17)
        self.assertEqual(set(drawn), set(wanted))
        for key, shape in wanted.items():
            with self.subTest(markup=key[1]):
                vertices, rect = drawn[key]
                if key[0] == "Circle":
                    x, y, w, h = map(float, shape["rect"].split())
                    expected = [(x + w / 2, height - y - h / 2)]
                    actual = [((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)]
                else:
                    expected = [(x, height - y) for x, y in parse_path(shape["path"], closed=key[0] == "Polygon")]
                    actual = vertices
                self.assertEqual(len(actual), len(expected))
                for a, e in zip(actual, expected):
                    self.assertAlmostEqual(a[0], e[0], delta=TOLERANCE)
                    self.assertAlmostEqual(a[1], e[1], delta=TOLERANCE)


class RebuildTests(unittest.TestCase):
    def test_rebuilding_keeps_the_sheet_that_a_register_names_by_its_hash(self):
        """README, "Try it": the generator wrote other bytes on every run, so a register check after it failed."""
        known = ROOT / "examples/synthetic_sheet.pdf"
        with tempfile.TemporaryDirectory() as tmp:
            tool, sheet = Path(tmp) / "tools/build_synthetic_sheet.py", Path(tmp) / "examples/synthetic_sheet.pdf"
            for folder in (tool.parent, sheet.parent):
                folder.mkdir()
            shutil.copy(ROOT / "tools/build_synthetic_sheet.py", tool)

            def rebuild(content):
                if content is not None:
                    sheet.write_bytes(content)
                subprocess.run([sys.executable, str(tool)], check=True, capture_output=True)
                return sheet.read_bytes()

            self.assertEqual(rebuild(known.read_bytes()), known.read_bytes())
            sheet.unlink()
            for name, content in (("missing", None), ("not a PDF", b"broken"),
                                  ("carries markups", (ROOT / "examples/synthetic_sheet_marked.pdf").read_bytes())):
                with self.subTest(name):
                    rebuild(content)
                    with fitz.open(sheet) as drawn, fitz.open(known) as original:
                        self.assertEqual(drawn[0].read_contents(), original[0].read_contents())
                        self.assertEqual(drawn[0].annot_xrefs(), [])


if __name__ == "__main__":
    unittest.main()
