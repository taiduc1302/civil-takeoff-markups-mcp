"""Independent saved-PDF vector readback; synthetic data only."""
import contextlib
import hashlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from vector_readback import inspect_pdf, main  # noqa: E402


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
            for index in (1, -1):  # -1 would be the last page
                with self.assertRaises(ValueError):
                    inspect_pdf(path, page_index=index)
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

    def test_markups_saved_in_the_file_are_left_out(self):
        """The marked example is the same sheet with 21 markups and the captions they carry."""
        sheet, marked = (inspect_pdf(ROOT / "examples" / name)
                         for name in ("synthetic_sheet.pdf", "synthetic_sheet_marked.pdf"))
        self.assertEqual((sheet["annotations_left_out"], marked["annotations_left_out"]), (0, 21))
        self.assertGreater(len(sheet["vectors"]), 500)
        for key in ("vectors", "text_blocks"):
            self.assertEqual(marked[key], sheet[key])

    def test_text_that_does_not_show_is_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "text.pdf"
            doc = fitz.open()
            page = doc.new_page(width=400, height=300)
            page.insert_text((40, 40), "SHOWN 1")
            page.insert_text((40, 100), "WHITE 2", color=(1, 1, 1))
            page.insert_text((40, 160), "INVISIBLE 3", render_mode=3)
            page.insert_text((40, 220), "COVERED 4")
            page.draw_rect(fitz.Rect(30, 200, 200, 230), color=None, fill=(1, 1, 1))
            page.insert_text((40, 280), "GREY 5", color=(0.9, 0.9, 0.9))
            doc.save(path)
            doc.close()
            marks = {block["text"]: "hidden" in block for block in inspect_pdf(path)["text_blocks"]}
        self.assertEqual(marks, {"SHOWN 1": False, "WHITE 2": True, "INVISIBLE 3": True, "COVERED 4": True, "GREY 5": False})
        sheet = inspect_pdf(ROOT / "examples" / "synthetic_sheet.pdf")
        self.assertEqual([block for block in sheet["text_blocks"] if "hidden" in block], [])
        self.assertEqual({v["hidden"] for v in sheet["vectors"] if "hidden" in v},
                         {"is the edge of a filled area, not a drawn line"})  # the north arrow; no drawn line is refused

    def test_password_protected_pdf_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "locked.pdf"
            doc = fitz.open()
            doc.new_page()
            doc.save(path, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="synthetic", owner_pw="synthetic-owner")
            doc.close()
            with self.assertRaisesRegex(ValueError, "password"):
                inspect_pdf(path)

    def test_command_prints_any_text_through_a_windows_pipe(self):
        """A pipe or a file gets the system code page there; a letter outside it used to end the output."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "letters.pdf"
            doc = fitz.open()
            doc.new_page().insert_text((50, 50), "\u56fe 1", fontname="china-s")  # "drawing 1"
            doc.save(path)
            doc.close()
            pipe = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
            with contextlib.redirect_stdout(pipe):
                self.assertEqual(main([str(path)]), 0)
            pipe.seek(0)
            self.assertEqual(json.loads(pipe.read())["text_blocks"][0]["text"], "\u56fe 1")

    def test_image_renamed_to_pdf_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            image, fake = Path(tmp) / "sheet.png", Path(tmp) / "sheet.pdf"
            doc = fitz.open()
            doc.new_page(width=40, height=30).get_pixmap().save(image)
            doc.close()
            fake.write_bytes(image.read_bytes())
            with self.assertRaisesRegex(ValueError, "not a PDF"):
                inspect_pdf(fake)


class LayerMarkTests(unittest.TestCase):
    """The marks of layers and the clips of a page close in another order than they were opened, as a CAD export writes them."""

    def read(self, content, layer_on=True, **how):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "marks.pdf"
            doc = fitz.open()
            page = doc.new_page(width=300, height=300)
            layer, stream = doc.add_ocg("LAYER A", on=layer_on), doc.get_new_xref()
            doc.update_object(stream, "<< >>")
            doc.update_stream(stream, content.encode())
            doc.xref_set_key(page.xref, "Resources", f"<< /Properties << /x {layer} 0 R >> >>")
            doc.xref_set_key(page.xref, "Contents", f"{stream} 0 R")
            doc.save(path)
            doc.close()
            return inspect_pdf(path, **how)

    CROSSED = ("q 10 10 280 280 re W n /OC /x BDC 20 30 m 250 30 l S Q q 10 10 280 280 re W n 20 60 m 250 60 l S EMC "
               "20 90 m 250 90 l S Q 20 120 m 250 120 l S")

    def test_no_line_is_lost_where_marks_and_clips_cross(self):
        """MuPDF said so on 61 of 61 real sheets that were looked at, and each of them was refused for it."""
        report = self.read(self.CROSSED)
        self.assertEqual([(line["start"], line["end"], line.get("hidden")) for line in report["vectors"]],
                         [([20, 300 - y], [250, 300 - y], None) for y in (30, 60, 90, 120)])
        self.assertIn("clip nesting", " ".join(report["reader_messages"]))

    def test_only_the_layer_that_is_off_is_left_out(self):
        report = self.read(self.CROSSED, layer_on=False)
        self.assertEqual([line["start"] for line in report["vectors"]], [[20, 210], [20, 180]])
        self.assertEqual(report["layers_off"], ["LAYER A"])

    def test_other_messages_still_stop_the_page(self):
        with self.assertRaisesRegex(ValueError, "could not be read completely"):
            self.read("20 30 m 250 30 l S Q 20 60 m 250 60 l S Q")  # two Q without a q


class SizeLimitTests(unittest.TestCase):
    def test_the_limit_and_the_option_that_the_message_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "three.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=300, height=300)
                for y in (50, 100, 150):
                    page.draw_line((20, y), (200, y))
                doc.save(path)
            with self.assertRaisesRegex(ValueError, "more than 2 lines and shapes; allow more, up to 1000000, with --max-items"):
                inspect_pdf(path, max_items=2)
            for wrong in (0, 1000001, True, 2.0):
                with self.subTest(wrong), self.assertRaisesRegex(ValueError, "max_items must be in 1..1000000"):
                    inspect_pdf(path, max_items=wrong)
            for args, code in (([path], 0), ([path, "0"], 0), ([path, "--max-items", "2"], 2), ([path, "0", "--max-items", "3"], 0), ([path, "7"], 2)):
                with self.subTest(args), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as said:
                    self.assertEqual(main([str(arg) for arg in args]), code)
                    self.assertEqual("--max-items" in said.getvalue(), args[1:] == ["--max-items", "2"])


if __name__ == "__main__":
    unittest.main()
