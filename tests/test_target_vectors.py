"""Synthetic geometry targeting and non-destructive preview tests."""
import contextlib
import hashlib
import io
import itertools
import json
import math
import re
import sys
import tempfile
import unittest
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from target_vectors import TargetRefusal, choose_line, main, preview_line
from vector_readback import inspect_pdf


def pixel_box(pixmap, wanted):
    """Bounding box (x0, y0, x1, y1) of the pixels whose (r, g, b) satisfies `wanted`."""
    samples, step, width = pixmap.samples, pixmap.n, pixmap.width
    hits = [i // step for i in range(0, len(samples), step) if wanted(*samples[i:i + 3])]
    if not hits:
        return None
    xs, ys = [h % width for h in hits], [h // width for h in hits]
    return min(xs), min(ys), max(xs), max(ys)


def is_red(r, g, b):
    return r > 200 and g < 80 and b < 80


def is_black(r, g, b):
    return r + g + b < 200


class TargetVectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pdf = Path(self.tmp.name) / "synthetic.pdf"
        self.png = Path(self.tmp.name) / "overlay.png"
        doc = fitz.open()
        page = doc.new_page(width=300, height=180)
        page.draw_line((20, 20), (120, 20))
        page.draw_line((20, 40), (120, 40))  # decoy
        page.insert_text((25, 15), "SYNTHETIC")
        doc.save(self.pdf)
        doc.close()
        self.report = inspect_pdf(self.pdf)

    def sheet(self, draw, name="sheet.pdf", setup=None):
        """Save a one-page synthetic PDF and return its path; geometry is read back from the file."""
        path = Path(self.tmp.name) / name
        doc = fitz.open()
        page = doc.new_page(width=300, height=180)
        draw(page)
        if setup:
            setup(page)
        doc.save(path)
        doc.close()
        return path

    def test_selects_exact_unique_feature_not_nearby_decoy(self):
        sel = choose_line(self.report, (120, 20), (20, 20))
        self.assertEqual(sel["start"], [20., 20.])
        self.assertLessEqual(sel["max_endpoint_deviation_pt"], 1.0)
        self.assertFalse(sel["feature_targeting_verified"])
        self.assertEqual(sel["status"], "AI_PROPOSED")
        self.assertNotEqual(sel["geometry_hash"], "")

    def test_refuses_wrong_feature_and_ambiguous_candidates(self):
        with self.assertRaisesRegex(TargetRefusal, "found 0"):
            choose_line(self.report, (20, 70), (120, 70))
        dupe = dict(self.report)
        dupe["vectors"] = self.report["vectors"] + [self.report["vectors"][0]]
        with self.assertRaisesRegex(TargetRefusal, "found 2"):
            choose_line(dupe, (20, 20), (120, 20))

    def test_bad_coordinate_or_tolerance_fails(self):
        with self.assertRaises(TargetRefusal):
            choose_line(self.report, (20, 20), (20, 20))
        with self.assertRaises(TargetRefusal):
            choose_line(self.report, (20, float("nan")), (120, 20))
        with self.assertRaises(TargetRefusal):
            choose_line(self.report, (20, 20), (120, 20), 25)
        wrong = dict(self.report, coordinate_system="pdf-origin-y-up")
        with self.assertRaises(TargetRefusal):
            choose_line(wrong, (20, 20), (120, 20))

    def test_report_without_vectors_or_visible_area_is_refused(self):
        for key in ("vectors", "visible_rect"):
            for value in (None, "missing"):
                broken = dict(self.report)
                broken.pop(key)
                if value is None:
                    broken[key] = None
                with self.subTest(key=key, value=value), self.assertRaises(TargetRefusal):
                    choose_line(broken, (20, 20), (120, 20))

    def test_short_anchor_cannot_pick_a_perpendicular_tick(self):
        """Both ends of a station tick can lie within 5 pt of a short anchor drawn across it."""
        report = inspect_pdf(self.sheet(lambda page: page.draw_line((102, 97), (102, 103))))
        with self.assertRaisesRegex(TargetRefusal, "tenth of the anchor length"):
            choose_line(report, (100, 100), (104, 100), 5)
        with self.assertRaisesRegex(TargetRefusal, "found 0"):
            choose_line(report, (100, 100), (104, 100), 0.4)
        tick = choose_line(report, (102, 97), (102, 103), 0.5)
        self.assertEqual((tick["start"], tick["end"]), ([102., 97.], [102., 103.]))

    def test_edge_of_a_closed_shape_or_curve_beside_the_line_is_ambiguous(self):
        """A closed rectangle is stored as one item, so its edges never appear as lines."""
        def closed_polyline(page):
            shape = page.new_shape()
            shape.draw_polyline([(20, 20.5), (120, 20.5), (120, 60), (20, 60), (20, 20.5)])
            shape.finish(closePath=True)
            shape.commit()
        neighbours = {
            "rectangle": lambda page: page.draw_rect(fitz.Rect(20, 20.5, 120, 60)),
            "quad": closed_polyline,
            "bezier": lambda page: page.draw_bezier((20, 20.5), (50, 60), (90, 60), (120, 20.5)),
        }
        for kind, draw in neighbours.items():
            with self.subTest(kind=kind):
                def both(page):
                    page.draw_line((20, 20), (120, 20))
                    draw(page)
                report = inspect_pdf(self.sheet(both, f"{kind}.pdf"))
                self.assertIn(kind, [v["type"] for v in report["vectors"]])
                with self.assertRaisesRegex(TargetRefusal, "closed shape or curve"):
                    choose_line(report, (20, 20), (120, 20))
                alone = inspect_pdf(self.sheet(draw, f"{kind}_alone.pdf"))
                with self.assertRaisesRegex(TargetRefusal, "found 0"):
                    choose_line(alone, (20, 20.5), (120, 20.5))

    def test_line_hidden_by_the_crop_box_is_refused(self):
        def draw(page):
            page.draw_line((20, 20), (120, 20))      # above the crop: in the file, never on the sheet
            page.draw_line((20, 100), (120, 100))    # visible
            page.draw_line((150, 20), (150, 100))    # runs out of the visible area
        cropped = self.sheet(draw, setup=lambda page: page.set_cropbox(fitz.Rect(10, 60, 290, 170)))
        report = inspect_pdf(cropped)
        self.assertEqual(report["visible_rect"], [0.0, 0.0, 280.0, 110.0])
        with self.assertRaisesRegex(TargetRefusal, "outside the visible page"):
            choose_line(report, (10, -40), (110, -40))
        with self.assertRaisesRegex(TargetRefusal, "outside the visible page"):
            choose_line(report, (140, -40), (140, 40))
        self.assertEqual(choose_line(report, (10, 40), (110, 40))["start"], [10., 40.])

    def test_preview_renders_png_and_never_saves_pdf(self):
        before = self.pdf.read_bytes()
        sel = choose_line(self.report, (20, 20), (120, 20))
        out = preview_line(self.pdf, sel, self.png)
        self.assertTrue(self.png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertFalse(out["visual_location_checked"])
        self.assertEqual(self.pdf.read_bytes(), before)
        with self.assertRaisesRegex(TargetRefusal, "must be new"):
            preview_line(self.pdf, sel, self.png)

    def test_stale_source_rejects_preview(self):
        sel = choose_line(self.report, (20, 20), (120, 20))
        self.pdf.write_bytes(self.pdf.read_bytes() + b"\n% updated")
        with self.assertRaisesRegex(TargetRefusal, "SHA changed"):
            preview_line(self.pdf, sel, self.png)

    def test_preview_draws_only_the_line_that_was_selected(self):
        """A person approves what the preview shows, so it must not follow edited coordinates."""
        sel = choose_line(self.report, (20, 20), (120, 20))
        edited = {
            "moved to the decoy": dict(sel, start=[20.0, 40.0], end=[120.0, 40.0]),
            "moved to empty paper": dict(sel, start=[20.0, 90.0], end=[120.0, 150.0]),
            "hash dropped": {k: v for k, v in sel.items() if k != "geometry_hash"},
        }
        for name, selection in edited.items():
            with self.subTest(name), self.assertRaises(TargetRefusal):
                preview_line(self.pdf, selection, self.png)
            self.assertFalse(self.png.exists())

    def test_overlay_covers_the_line_on_rotated_cropped_and_offset_pages(self):
        """Compare pixels: the red overlay must sit on the drawn line, not on the decoy."""
        def draw(page):
            page.draw_line((60, 80), (200, 80), width=1)
            page.draw_line((60, 110), (130, 110), width=1, color=(0, 0, 1))  # decoy
        for rotation, cropped, moved in itertools.product((0, 90, 180, 270), (False, True), (False, True)):
            def setup(page):
                if moved:  # MediaBox that does not start at 0,0
                    page.parent.xref_set_key(page.xref, "MediaBox", "[-50 -40 250 140]")
                if cropped:
                    media = page.mediabox
                    page.parent.xref_set_key(page.xref, "CropBox", "[%g %g %g %g]" % (
                        media.x0 + 40, media.y0 + 20, media.x0 + 260, media.y0 + 150))
                page.set_rotation(rotation)
            with self.subTest(rotation=rotation, cropped=cropped, moved=moved):
                name = f"r{rotation}_{cropped}_{moved}"
                path = self.sheet(draw, name + ".pdf", setup)
                report = inspect_pdf(path)
                self.assertEqual(report["rotation_degrees"], rotation)
                target = next(v for v in report["vectors"]
                              if v["type"] == "line" and abs(v["end"][0] - v["start"][0]) == 140)
                png = Path(self.tmp.name) / (name + ".png")
                out = preview_line(path, choose_line(report, target["start"], target["end"]), png, dpi=144)
                self.assertEqual(out["status"], "PREVIEW_ONLY_REVIEW_REQUIRED")
                with fitz.open(path) as doc:
                    drawn = pixel_box(doc[0].get_pixmap(matrix=fitz.Matrix(2, 2)), is_black)
                overlay = pixel_box(fitz.Pixmap(str(png)), is_red)
                self.assertIsNotNone(drawn)
                self.assertIsNotNone(overlay)
                self.assertLessEqual(max(abs(a - b) for a, b in zip(drawn, overlay)), 2, (drawn, overlay))

    def test_line_on_the_repository_sheet_agrees_with_its_printed_scale_and_station(self):
        """The expected length comes from text printed on the saved sheet, not from the generator."""
        report = inspect_pdf(ROOT / "examples" / "synthetic_sheet.pdf")
        printed = " ".join(block["text"] for block in report["text_blocks"])
        scale = int(re.search(r"SCALE 1:(\d+)", printed).group(1))
        first_bend = min(float(km) * 1000 + float(m) for km, m in re.findall(r"BEND STA (\d)\+([\d.]+)", printed))
        self.assertEqual((scale, first_bend), (500, 95.0))
        duct = choose_line(report, (210, 560), (748.6, 560))
        length_pt = math.dist(duct["start"], duct["end"])
        self.assertAlmostEqual(length_pt / 72 * 0.0254 * scale, first_bend, delta=0.01)
        with self.assertRaisesRegex(TargetRefusal, "found 2"):  # midway between the duct and the curb
            choose_line(report, (210, 564.25), (749, 564.25), tolerance_pt=5)

    def test_command_reports_the_choice_and_refuses_with_exit_2(self):
        def run(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main([str(self.pdf), "0", *args])
            return code, out.getvalue()
        code, text = run("20", "20", "120", "20", "--preview-png", str(self.png))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["preview"]["source_sha256"],
                         hashlib.sha256(self.pdf.read_bytes()).hexdigest())
        code, text = run("20", "70", "120", "70")
        self.assertEqual(code, 2)
        self.assertIn("REVIEW REQUIRED", text)


if __name__ == "__main__":
    unittest.main()
