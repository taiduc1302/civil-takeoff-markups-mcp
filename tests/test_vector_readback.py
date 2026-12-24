"""Independent saved-PDF vector readback; synthetic data only."""
import hashlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from vector_readback import inspect_pdf  # noqa: E402


class VectorReadbackTests(unittest.TestCase):
    def test_independently_reopen_saved_pdf_and_extract_vectors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.pdf"
            doc = fitz.open()
            page = doc.new_page(width=500, height=300)
            page.draw_line(fitz.Point(40, 50), fitz.Point(140, 50))
            page.draw_line(fitz.Point(40, 75), fitz.Point(140, 75))  # competing feature
            page.insert_text(fitz.Point(50, 30), "SYNTHETIC DESIGN 100")
            doc.save(path)
            doc.close()

            result = inspect_pdf(path)
            self.assertEqual(result["source_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertFalse(result["feature_targeting_verified"])
            self.assertFalse(result["scale_verified"])
            lines = [x for x in result["vectors"] if x["type"] == "line"]
            self.assertGreaterEqual(len(lines), 2)
            self.assertIn(
                {"type": "line", "start": [40.0, 50.0], "end": [140.0, 50.0],
                 "drawing_index": 0, "item_index": 0}, lines
            )
            self.assertTrue(any("SYNTHETIC DESIGN" in x["text"] for x in result["text_blocks"]))
            self.assertEqual(result["coordinate_system"], "pymupdf-unrotated-page-points-y-down")
            with self.assertRaises(ValueError):
                inspect_pdf(path, page_index=1)
            with self.assertRaises(ValueError):
                inspect_pdf(path, max_items=1)

    def test_rotation_reported_not_auto_transformed_to_mcp(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rotated.pdf"
            doc = fitz.open()
            page = doc.new_page(width=400, height=300)
            page.set_rotation(90)
            doc.save(path)
            doc.close()
            value = inspect_pdf(path)
            self.assertEqual(value["rotation_degrees"], 90)
            self.assertFalse(value["scale_verified"])

    def test_page_boxes_as_stored_and_visible_area_in_vector_coordinates(self):
        """Off-centre crop, MediaBox not at 0,0, rotated and with a user unit of 2."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "boxes.pdf"
            doc = fitz.open()
            page = doc.new_page(width=400, height=300)
            for key, value in (("MediaBox", "[50 70 450 370]"), ("CropBox", "[60 130 410 360]"),
                               ("Rotate", "90"), ("UserUnit", "2")):
                doc.xref_set_key(page.xref, key, value)
            doc.save(path)
            doc.close()
            value = inspect_pdf(path)
            with fitz.open(path) as saved:
                for key in ("MediaBox", "CropBox"):
                    stored = [float(v) for v in re.findall(r"-?[0-9.]+", saved.xref_get_key(saved[0].xref, key)[1])]
                    self.assertEqual(value[key.lower()], stored)
            self.assertEqual(value["page_box_coordinate_system"], "pdf-user-space-y-up")
            self.assertEqual(value["visible_rect"], [0.0, 0.0, 700.0, 460.0])

    def test_image_renamed_to_pdf_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            image, fake = Path(tmp) / "sheet.png", Path(tmp) / "sheet.pdf"
            doc = fitz.open()
            doc.new_page(width=40, height=30).get_pixmap().save(image)
            doc.close()
            fake.write_bytes(image.read_bytes())
            with self.assertRaisesRegex(ValueError, "not a PDF"):
                inspect_pdf(fake)


if __name__ == "__main__":
    unittest.main()
