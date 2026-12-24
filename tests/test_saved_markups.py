"""Reading markups that are saved in a PDF: the real example, and files written here key by key.

The synthetic files are written as raw PDF objects, not with the tools of this repository. Only the example
was saved by a markup tool; counts and volumes are not in it, which is why their numbers are never trusted.
"""
import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from saved_markups import main, read_saved  # noqa: E402

EXAMPLE = ROOT / "examples/synthetic_sheet_marked.pdf"
MEASURE = "/Measure << /Type /Measure /Subtype /RL /R (1 mm = 0.5 m) /X [ << /U (m) /C .1763889 /D 100 >> ] " \
          "/D [ << /U (m) /C 1 /D 100 >> ] /A [ << /U (sq m) /C 1 /D 100 >> ] >>"
# 283.4646 points are 100 mm on paper, so 50 m at 1:500; the square of 50 m has 2500 m2
LINE = "/Subtype /PolyLine /IT /PolyLineDimension /MeasurementTypes 130 /Vertices [ 100 200 383.4646 200 ] /Label (Duct)"
SQUARE = "/Subtype /Polygon /IT /PolygonDimension /MeasurementTypes 129 " \
         "/Vertices [ 100 200 383.4646 200 383.4646 483.4646 100 483.4646 ] /Label (Patch)"


class SavedCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def file(self, *objects, page_keys=(), name="marked.pdf", **options):
        path = Path(self.tmp.name) / name
        with fitz.open() as doc:
            page = doc.new_page(width=1000, height=700)
            refs = []
            for number, body in enumerate(objects):
                refs.append(doc.get_new_xref())
                name = "" if "/NM" in body else f"/NM (ID{number})"
                doc.update_object(refs[-1], f"<< /Type /Annot /Rect [ 1 2 3 4 ] {name} {body} >>")
            doc.xref_set_key(page.xref, "Annots", "[" + " ".join(f"{ref} 0 R" for ref in refs) + "]")
            for key, value in page_keys:
                doc.xref_set_key(page.xref, key, value)
            doc.save(path, **options)
        return path

    def one(self, body, **options):
        report = read_saved(self.file(body, **options))
        self.assertEqual(len(report["markups"]), 1)
        return report["markups"][0]


class LayerTests(SavedCase):
    def test_markup_on_a_layer_that_is_switched_off(self):
        path = self.file(f"{LINE} {MEASURE} /Contents (50.00 m)")
        for on in (True, False):
            with fitz.open(path) as doc:
                doc.xref_set_key(doc[0].annot_xrefs()[0][0], "OC", f"{doc.add_ocg('Takeoff', on=on)} 0 R")
                other = path.with_name(f"layer-{on}.pdf")
                doc.save(other)
            self.assertEqual(read_saved(other)["markups"][0]["problems"], [] if on else ["it is on a layer that is switched off"])

    def test_markup_that_belongs_to_several_layers(self):
        """A membership dictionary (/OCMD). What each policy shows is written in ISO 32000-1, 8.11.2.2."""
        path = self.file(f"{LINE} {MEASURE} /Contents (50.00 m)")
        cases = (("/OCGs OFF", False), ("/OCGs ON", True), ("/OCGs [ OFF ]", False), ("/OCGs [ ON OFF ]", True), ("", True),
                 ("/OCGs [ ON OFF ] /P /AllOn", False), ("/OCGs [ ON OFF ] /P /AnyOff", True), ("/OCGs ON /P /AnyOff", False),
                 ("/OCGs [ ON OFF ] /P /AllOff", False), ("/OCGs OFF /P /AllOff", True), ("/OCGs [ ] /P /AllOff", True),
                 ("/OCGs ON /VE [ /Not ON ]", None))
        for number, (keys, shown) in enumerate(cases):
            with self.subTest(keys=keys), fitz.open(path) as doc:
                for word, on in (("ON", True), ("OFF", False)):
                    keys = keys.replace(word + " ", f"{doc.add_ocg(word, on=on)} 0 R ") if word + " " in keys else \
                        keys.replace(word, f"{doc.add_ocg(word, on=on)} 0 R") if keys.endswith(word) else keys
                doc.update_object(group := doc.get_new_xref(), f"<< /Type /OCMD {keys} >>")
                doc.xref_set_key(doc[0].annot_xrefs()[0][0], "OC", f"{group} 0 R")
                other = path.with_name(f"group-{number}.pdf")
                doc.save(other)
                self.assertEqual(read_saved(other)["markups"][0]["problems"], [] if shown else [
                    "it is on a layer that is switched off" if shown is False else "whether its layers show it is a rule (/VE) "
                    "that this reader does not know"])


class ExampleTests(unittest.TestCase):
    def test_every_markup_of_the_marked_example_with_its_number(self):
        report = read_saved(EXAMPLE)
        self.assertEqual(report["file_sha256"], hashlib.sha256(EXAMPLE.read_bytes()).hexdigest())
        marks = report["markups"]
        self.assertEqual((len(marks), report["grouped_or_replies"], report["other_annotations"]), (21, [], 0))
        numbers = {m["subject"].split(" | ")[1]: (m["measurement_type"], m["quantity"], m["unit"])
                   for m in marks if m["measurement_type"]}
        self.assertEqual(numbers, {
            "S-M1": ("Length", 73.4, "m"), "S-M2": ("Length", 66.0, "m"), "S-RCE1": ("Length", 14.0, "m"),
            "S-M3": ("Length", 75.0, "m"), "Sample A": ("Length", 14.0, "m"), "R-S-M1": ("Area", 139.57, "m2"),
            "R-S-M2": ("Area", 125.48, "m2"), "R-S-RCE1": ("Area", 26.61, "m2"), "R-S-M3": ("Area", 142.51, "m2")})
        self.assertEqual({m["ratio"] for m in marks if m["measurement_type"]}, {500.0})
        self.assertEqual([m["problems"] for m in marks], [[]] * 21)
        first = next(m for m in marks if m["native_id"] == "MUACCEXIPACWGRDZ")
        self.assertEqual((first["points"], first["page_index"], first["page_label"]),
                         ([[238.35, 1024.0], [654.47, 1024.0]], 0, "1"))

    def test_circles_and_labels_are_no_measurements(self):
        shapes = [m for m in read_saved(EXAMPLE)["markups"] if not m["measurement_type"]]
        self.assertEqual(sorted(m["shape"] for m in shapes), ["Circle"] * 8 + ["FreeText"] * 4)
        self.assertTrue(all(m["quantity"] is None and "not a native measurement" in m["not_measured"] for m in shapes))

    def test_scale_stored_with_the_page(self):
        self.assertEqual(read_saved(EXAMPLE)["pages"], [{"page_index": 0, "page_label": "1", "scales": [
            {"box": [0, 0, 2448, 1584], "scale_text": "1 mm = 0.5 m", "ratio": 500.0, "problem": None}]}])


class NumberTests(SavedCase):
    def test_numbers_that_agree_with_their_points(self):
        for body, wanted in ((f"{LINE} {MEASURE} /Contents (Duct\\r50.00 m)", ("Length", 50.0, "m")),
                             (f"{SQUARE} {MEASURE} /Contents (Patch\\r2,500.00 sq m)", ("Area", 2500.0, "m2")),
                             (f"{LINE} {MEASURE} /Contents (50 m)", ("Length", 50.0, "m")),
                             (f"/Subtype /Line /IT /LineDimension /L [ 100 200 383.4646 200 ] {MEASURE} "
                              "/Contents (50.00 m)", ("Length", 50.0, "m"))):
            with self.subTest(body=body[-30:]):
                mark = self.one(body)
                self.assertEqual((mark["measurement_type"], mark["quantity"], mark["unit"]), wanted)
                self.assertEqual(mark["problems"], [])

    def test_stale_or_foreign_number_is_reported_with_both_values(self):
        for text in ("49.90 m", "50.10 m", "5.00 m", "500.00 m"):
            with self.subTest(text=text):
                problems = self.one(f"{LINE} {MEASURE} /Contents (Duct\\r{text})")["problems"]
                self.assertRegex(" ".join(problems), r"does not follow from its own points and scale \(50.000 m\)")
        self.assertIn("does not follow", " ".join(self.one(f"{SQUARE} {MEASURE} /Contents (2498.00 sq m)")["problems"]))

    def test_number_that_cannot_be_read_is_none_with_a_reason_and_never_zero(self):
        cases = {"no number": "Duct", "zero": "Duct\\r0.00 m", "zero or less": "Duct\\r-5.00 m",
                 "several numbers": "Duct\\r50.00 m\\r12.00 m", "not in m": "Duct\\r164.04 ft",
                 "in 'sq m', not in m": "Duct\\r50.00 sq m", "in None, not in m": "Duct\\r50.00"}
        for words, text in {**cases, "text shows no number": "Duct\\r50,00 m", "shows no number": ""}.items():
            with self.subTest(text=text):
                mark = self.one(f"{LINE} {MEASURE} /Contents ({text})")
                self.assertEqual((mark["quantity"], mark["unit"]), (None, None))
                self.assertIn(words, " ".join(mark["problems"]))

    def test_label_that_looks_like_a_number_is_not_the_number(self):
        mark = self.one(f"{LINE.replace('(Duct)', '(150 m)')} {MEASURE} /Contents (150 m\\r50.00 m)")
        self.assertEqual((mark["quantity"], mark["problems"]), (50.0, []))

    def test_decimal_comma_is_read_only_if_the_file_declares_it(self):
        comma = MEASURE.replace("/D [ << /U (m)", "/D [ << /RD (,) /RT (.) /U (m)")
        self.assertEqual(self.one(f"{LINE} {comma} /Contents (50,00 m)")["quantity"], 50.0)
        self.assertIn("does not follow", " ".join(self.one(f"{LINE} {MEASURE} /Contents (50,000 m)")["problems"]))


class ScaleTests(SavedCase):
    def test_scale_that_is_missing_or_cannot_be_one_ratio(self):
        cases = {"no scale": "", "not one ratio": MEASURE.replace("/D [", "/Y [ << /U (m) /C .3 >> ] /D [", 1),
                 "one metric unit": MEASURE.replace("/U (m)", "/U (ft)"),
                 "no usable factor": MEASURE.replace("/C .1763889", "/C 0"),
                 "contradicts itself": MEASURE.replace("/D [ << /U (m) /C 1", "/D [ << /U (m) /C 2")}
        for words, measure in cases.items():
            with self.subTest(words=words):
                mark = self.one(f"{LINE} {measure} /Contents (Duct\\r50.00 m)")
                self.assertIn(words, " ".join(mark["problems"]))
                self.assertIsNone(mark["ratio"])

    def test_unit_of_the_axis_can_be_another_one(self):
        mm = MEASURE.replace("/X [ << /U (m) /C .1763889", "/X [ << /U (mm) /C 176.3889").replace("/C 1 /D", "/C .001 /D", 1)
        mark = self.one(f"{LINE} {mm} /Contents (Duct\\r50.00 m)")
        self.assertEqual((mark["ratio"], mark["problems"]), (500.0, []))


class KindTests(SavedCase):
    def test_a_shape_without_the_keys_is_no_measurement(self):
        plain = self.one("/Subtype /PolyLine /Vertices [ 100 200 383.4646 200 ] /Contents (50.00 m)")
        self.assertEqual((plain["measurement_type"], plain["quantity"], plain["problems"]), (None, None, []))
        half = self.one(f"/Subtype /PolyLine /Vertices [ 100 200 383.4646 200 ] {MEASURE} /Contents (50.00 m)")
        self.assertIsNone(half["measurement_type"])
        self.assertIn("some keys of a measurement", half["problems"][0])

    def test_unknown_measurement_types_are_not_guessed(self):
        mark = self.one(f"{LINE.replace('130', '134')} {MEASURE} /Contents (Duct\\r50.00 m)")
        self.assertEqual((mark["measurement_type"], mark["quantity"]), (None, None))
        self.assertIn("/MeasurementTypes 134", mark["problems"][0])

    def test_count_and_volume_are_shown_but_never_without_an_objection(self):
        count = self.one("/Subtype /Polygon /IT /PolygonCount /Vertices [ 1 2 3 4 5 6 ] /Label (MH) /Contents (MH\\r3)")
        self.assertEqual((count["measurement_type"], count["quantity"], count["unit"]), ("Count", 3.0, "ea"))
        volume = self.one(f"{SQUARE} {MEASURE} /Contents (Patch\\r5000.00 cu m)")
        self.assertEqual((volume["measurement_type"], volume["quantity"], volume["unit"]), ("Volume", 5000.0, "m3"))
        for mark in (count, volume):
            self.assertIn("a person reads its number", " ".join(mark["problems"]))


class FileTests(SavedCase):
    def test_replies_and_group_members_are_listed_apart(self):
        full = f"{LINE} {MEASURE} /Contents (Duct\\r50.00 m)"
        report = read_saved(self.file(full + " /Subj (A)", full + " /Subj (B) /IRT 5 0 R /RT /Group",
                                      "/Subtype /Popup", "/Subtype /Link"))
        self.assertEqual([m["subject"] for m in report["markups"]], ["A"])
        self.assertEqual([(m["subject"], m["quantity"]) for m in report["grouped_or_replies"]], [("B", 50.0)])
        self.assertEqual(report["other_annotations"], 2)

    def test_one_id_twice_no_id_and_hidden(self):
        full = f"{LINE} {MEASURE} /Contents (Duct\\r50.00 m)"
        twice = read_saved(self.file(full + " /NM (SAME)", full + " /NM (SAME)"))["markups"]
        self.assertTrue(all("another markup has the same id" in m["problems"] for m in twice))
        self.assertIn("no id of its own", " ".join(self.one(full + " /NM ()")["problems"]))
        self.assertIn("hidden", " ".join(self.one(full + " /F 2")["problems"]))

    def test_points_are_read_as_stored_on_a_rotated_cropped_and_offset_page(self):
        keys = (("MediaBox", "[ -50 -20 950 680 ]"), ("CropBox", "[ 0 0 900 600 ]"), ("Rotate", "90"))
        mark = self.one(f"{LINE} {MEASURE} /Contents (Duct\\r50.00 m)", page_keys=keys)
        self.assertEqual((mark["points"], mark["problems"]), ([[100.0, 200.0], [383.4646, 200.0]], []))

    def test_page_with_a_unit_of_its_own_is_reported(self):
        mark = self.one(f"{LINE} {MEASURE} /Contents (Duct\\r50.00 m)", page_keys=[("UserUnit", "2")])
        self.assertIn("/UserUnit", " ".join(mark["problems"]))

    def test_command(self):
        good = self.file(f"{LINE} {MEASURE} /Contents (Duct\\r50.00 m) /Subj (\\320\\237)", name="good.pdf")
        stale = self.file(f"{LINE} {MEASURE} /Contents (Duct\\r51.00 m)", name="stale.pdf")
        grouped = self.file(f"{LINE} {MEASURE} /Contents (Duct\\r50.00 m)", f"{LINE} {MEASURE} /Contents (51.00 m) /IRT 5 0 R",
                            name="grouped.pdf")
        nothing = self.file("/Subtype /FreeText /Contents (50.00 m)", name="nothing.pdf")
        locked = self.file(name="locked.pdf", encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
        text = Path(self.tmp.name) / "text.pdf"
        text.write_text("no pdf", encoding="utf-8")
        for args, code in (([good], 0), ([stale], 1), ([grouped], 1), ([nothing], 1), ([locked], 2), ([text], 2), (["none.pdf"], 2), ([], 2)):
            out = io.StringIO()
            with self.subTest(args=args), contextlib.redirect_stdout(out):
                self.assertEqual(main([str(arg) for arg in args]), code)
            if code < 2:
                self.assertEqual(len(json.loads(out.getvalue())["markups"]), 1)


if __name__ == "__main__":
    unittest.main()
