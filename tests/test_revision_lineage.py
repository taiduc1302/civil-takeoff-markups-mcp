"""Revisions A, B and C of one synthetic set: what they do to the measurements. Offline, no real drawing."""
import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from markup_register import add_event  # noqa: E402
from revision_lineage import (add_revision, attach_register, carry_over, compare_revisions, current, lineage_errors,  # noqa: E402
                              lineage_notes, main, read_sheets)

AT = "2026-12-23T20:00:00Z"
HEIGHT = 400
# Page space of the generator is y down, the register is y up: 200 from the top is 400 - 200 = 200 from the bottom.
MAIN_A = [[100, 200], [383.4646, 200]]  # 100 mm on paper, 50 m at 1:500
MAIN_B = [[100, 200], [411.811, 200]]  # 110 mm, 55 m
DRAIN = [[100, 300], [241.7323, 300]]  # 50 mm, 25 m


def sheet(page, end, title="SCALE 1:500", extra=None):
    page.draw_line((100, 200), (end, 200))
    page.insert_text((100, 380), title)
    page.insert_text((300, 380), "SYNTHETIC SET")
    if extra:
        extra(page)


def build(path, pages, setup=None):
    """pages: (label, function that draws on a page of 800 x 400 points)."""
    doc = fitz.open()
    for _, draw in pages:
        draw(doc.new_page(width=800, height=HEIGHT))
    doc.set_page_labels([{"startpage": number, "prefix": label, "style": "", "firstpagenum": 1}
                         for number, (label, _) in enumerate(pages) if label])
    if setup:
        setup(doc)
    doc.save(path)
    doc.close()
    return path


PLAN_A = ("C-101", lambda page: sheet(page, 383.4646))
PLAN_B = ("C-101", lambda page: sheet(page, 411.811))
DRAINS = ("C-102", lambda page: page.draw_line((100, 100), (241.7323, 100)))
COVER = ("C-100", lambda page: page.insert_text((50, 50), "COVER"))


def row(plan_id, pts, metres, page_index, label, revision, digest):
    """A row with complete evidence. metres: worked out by hand from millimetres on paper times the scale."""
    ident = f"ID-{plan_id}-{revision}"
    item = {"markup_id": ident, "plan_id": plan_id, "subject": f"PIPE | {plan_id} | synthetic", "page_label": label,
            "source_revision": revision, "source_sha256": digest, "page_index": page_index, "measurement_type": "Length",
            "unit": "m", "do_not_sum": False, "bid_item_id": "33.01", "geometry": {"points": pts},
            "scale": {"viewport": "plan", "box": [0, 0, 800, 400], "resolved": {"ratio": 500, "read_from": "title"},
                      "verified": {"basis": "printed 100 m bar", "known_m": 100, "points": [[50, 50], [616.9291, 50]]}},
            "computed_quantity": metres,
            "native_readback": {"saved_pdf_sha256": hashlib.sha256(digest.encode()).hexdigest(),
                                "source_pdf_sha256": digest, "native_markup_id": ident,
                                "measurement_type": "Length", "unit": "m", "quantity": metres, "points": pts},
            "location_check": {"image_sha256": "c" * 64, "on_intended_feature": True, "checked_by": "agent"},
            "independent_evidence": {"kind": "schedule", "ref": "synthetic list", "value": metres}, "events": []}
    for state in ("AI_PROPOSED", "MEASURED", "QA_CHECKED"):
        item = add_event(copy.deepcopy(item), state, "agent", AT)
    return item


def register(*rows):
    return {"schema_version": 2, "markups": list(rows)}


class DigestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.base = self.read("base.pdf", PLAN_A[1])

    def read(self, name, draw, setup=None):
        return read_sheets(build(self.dir / name, [("C-101", draw)], setup))["sheets"][0]

    def test_ids_metadata_and_saved_markups_do_not_matter(self):
        def described(doc):
            doc.set_metadata({"title": "another title"})
            doc[0].add_line_annot((10, 10), (200, 200))
        again = self.read("again.pdf", PLAN_A[1], described)
        self.assertEqual(again["digest"], self.base["digest"])
        self.assertEqual((self.base["markups"]["count"], again["markups"]["count"]), (0, 1))
        with fitz.open(self.dir / "base.pdf") as doc:  # saved again by a program that packs it another way
            doc.save(self.dir / "packed.pdf", garbage=4, deflate=True, clean=True)
        packed = read_sheets(self.dir / "packed.pdf")
        self.assertNotEqual((self.dir / "packed.pdf").read_bytes(), (self.dir / "base.pdf").read_bytes())
        self.assertEqual(packed["sheets"][0]["digest"], self.base["digest"])

    def test_every_change_that_shows_is_noticed_and_named(self):
        def with_extra(extra):
            return lambda page: sheet(page, 383.4646, extra=extra)

        def reordered(page):
            page.insert_text((300, 380), "SYNTHETIC SET")
            page.insert_text((100, 380), "SCALE 1:500")
            page.draw_line((100, 200), (383.4646, 200))

        def picture(page, dot=90):
            grey = fitz.Pixmap(fitz.csGRAY, (0, 0, 900, 900), 0)
            grey.clear_with(90)
            grey.set_pixel(450, 450, (dot,))
            page.insert_image(fitz.Rect(600, 300, 640, 340), pixmap=grey)

        red_line = with_extra(lambda page: page.draw_line((500, 60), (600, 60), color=(1, 0, 0)))
        blue_line = self.read("blue.pdf", with_extra(lambda page: page.draw_line((500, 60), (600, 60), color=(0, 0, 1))))
        cases = {
            "moved by 0.3 mm": (lambda page: sheet(page, 384.3), None, {"linework"}),
            "a line more": (red_line, None, {"linework"}),
            "one letter of text": (lambda page: sheet(page, 383.4646, "SCALE 1:200"), None, {"text"}),
            "picture": (with_extra(picture), None, {"picture"}),
            "crop": (PLAN_A[1], lambda doc: doc[0].set_cropbox(fitz.Rect(0, 0, 800, 390)), {"page"}),
            "rotation": (PLAN_A[1], lambda doc: doc[0].set_rotation(90), {"page"}),
            "unit": (PLAN_A[1], lambda doc: doc.xref_set_key(doc[0].xref, "UserUnit", "2"), {"page"}),
            "size": (PLAN_A[1], lambda doc: doc[0].set_mediabox(fitz.Rect(0, 0, 810, 400)), {"page"}),
            "text in another order": (reordered, None, {"text"}),
        }
        for name, (draw, setup, parts) in cases.items():
            with self.subTest(name=name):
                other = self.read("other.pdf", draw, setup)
                (self.dir / "other.pdf").unlink()
                changed = {part for part in other["parts"] if other["parts"][part] != self.base["parts"][part]}
                self.assertNotEqual(other["digest"], self.base["digest"])
                self.assertLessEqual(parts, changed)
        scan, dot = (self.read(f"scan{dot}.pdf", with_extra(lambda page: picture(page, dot))) for dot in (90, 91))
        self.assertNotEqual(scan["digest"], dot["digest"])  # one of 810,000 dots, one shade darker
        self.assertNotEqual(self.read("red.pdf", red_line)["parts"]["linework"], blue_line["parts"]["linework"])
        self.assertEqual(self.base["scale_notes"], ["SCALE 1:500"])

    def test_files_that_are_no_set_of_sheets_are_refused(self):
        (self.dir / "text.pdf").write_text("no pdf", encoding="utf-8")
        with fitz.open() as doc:
            doc.new_page()
            doc.save(self.dir / "locked.pdf", encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
        (self.dir / "empty.pdf").write_bytes(b"")
        for name in ("text.pdf", "locked.pdf", "none.pdf", "empty.pdf"):
            with self.subTest(name=name), contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual(main(["add", str(self.dir / name), "--revision", "A"]), 2)
                self.assertIn("REFUSED", said.getvalue())
                self.assertNotIn(self.dir.name, said.getvalue())


class ThreeRevisions(unittest.TestCase):
    """A: C-101, C-102. B: a cover before them, and the main of C-101 is 5 m longer. C: C-101 as on A again, no C-102."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.pdf = {name: build(self.dir / f"sheets-{name}.pdf", pages) for name, pages in
                    (("A", [PLAN_A, DRAINS]), ("B", [COVER, PLAN_B, DRAINS]), ("C", [COVER, PLAN_A]))}
        self.sha = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in self.pdf.items()}
        self.registers = {
            "A": register(row("S-M1", MAIN_A, 50, 0, "C-101", "A", self.sha["A"]),
                          row("S-D1", DRAIN, 25, 1, "C-102", "A", self.sha["A"])),
            "B": register(row("S-M1", MAIN_B, 55, 1, "C-101", "B", self.sha["B"]))}
        for name, data in self.registers.items():
            (self.dir / f"register-{name}.json").write_text(json.dumps(data), encoding="utf-8")

    def run_main(self, *argv, code=0):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(main([str(word) for word in argv]), code, said.getvalue())
        text = said.getvalue()
        return text if text.startswith("REFUSED") else json.loads(text)

    def lineage(self, names="ABC", registers="AB"):
        """Build the file with the commands, one step at a time, in a folder of its own; return its path."""
        path, step, folder = None, 0, self.dir / f"{names}-{registers}"
        folder.mkdir()
        for name in registers:
            shutil.copy(self.dir / f"register-{name}.json", folder)
        for name in names:
            out = folder / f"lineage-{step}.json"
            self.run_main("add", self.pdf[name], "--revision", name, "--out", out, *(["--lineage", path] if path else []))
            path, step = out, step + 1
            if name in registers:
                out = folder / f"lineage-{step}.json"
                self.run_main("attach", folder / f"register-{name}.json", "--lineage", path, "--out", out)
                path, step = out, step + 1
        return path


class LineageTests(ThreeRevisions):
    def test_three_revisions_keep_their_whole_history(self):
        path = self.lineage()
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual([(entry["revision"], entry["pdf_sha256"]) for entry in data["revisions"]],
                         [(name, self.sha[name]) for name in "ABC"])
        self.assertEqual([[sheet["label"] for sheet in entry["sheets"]] for entry in data["revisions"]],
                         [["C-101", "C-102"], ["C-100", "C-101", "C-102"], ["C-100", "C-101"]])
        report = self.run_main("check", path, code=1)  # C has no register yet
        self.assertEqual((report["errors"], report["current"]["revision"]), ([], "C"))
        self.assertEqual(report["open"], ["revision C has no register; nothing measured on it is known here"])

    def test_lineage_file_that_another_one_goes_on_from_is_out_of_date(self):
        last = self.lineage("AB")
        self.assertEqual(self.run_main("check", last)["result"], "INTACT")
        older = last.parent / "lineage-1.json"  # A with its register, before B came
        self.assertEqual(self.run_main("check", older, code=1)["open"],
                         ["out of date: it does not contain lineage-2.json", "out of date: it does not contain lineage-3.json"])
        said = self.run_main("add", self.pdf["C"], "--revision", "C", "--lineage", older, code=2)
        self.assertIn("lineage-1.json is out of date", said)
        branch = last.parent / "branch.json"  # B without its register, and then C
        found = add_revision(json.loads((last.parent / "lineage-2.json").read_text(encoding="utf-8")), "C",
                             read_sheets(self.pdf["C"]))
        branch.write_text(json.dumps(found), encoding="utf-8")
        for path in (last, branch):
            self.assertIn("does not contain", self.run_main("compare", path, "--from", "A", code=2))
        said = self.run_main("add", self.pdf["C"], "--revision", "C", "--out", last.parent / "new.json", code=2)
        self.assertIn("a lineage in this folder already", said)

    def test_lineage_file_that_cannot_be_read_stops_every_step(self):
        path = self.lineage("AB")
        broken = path.parent / "lineage-9.json"
        broken.write_text(path.read_text(encoding="utf-8").replace('"C-102"', '"C-103"', 1), encoding="utf-8")  # A, by hand
        self.assertIn("lineage-9.json is a damaged lineage: revisions[1]: does not follow", self.run_main("check", path, code=2))
        broken.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
        for argv in (("check", path), ("compare", path, "--from", "A"),
                     ("add", self.pdf["C"], "--revision", "C", "--lineage", path),
                     ("add", self.pdf["C"], "--revision", "C", "--out", path.parent / "new.json"),
                     ("attach", path.parent / "register-B.json", "--lineage", path)):
            with self.subTest(argv[0]):
                self.assertIn("REFUSED: lineage-9.json", self.run_main(*argv, code=2))

    def test_new_files_end_in_json_and_stay_in_one_folder(self):
        path = self.lineage("AB", "A")
        for argv in (("add", self.pdf["C"], "--revision", "C", "--lineage", path),
                     ("attach", path.parent / "register-A.json", "--lineage", self.lineage("A", "A")),
                     ("carry", path, "--from", "A", "--plan", "S-D1", "--by", "agent")):
            for name in ("next", "next.txt", "next.JSON"):  # the other steps look at *.json only
                with self.subTest(argv[0], name=name):
                    self.assertIn("must end in .json", self.run_main(*argv, "--out", path.parent / name, code=2))
        said = self.run_main("add", self.pdf["C"], "--revision", "C", "--lineage", path, "--out", self.dir / "next.json", code=2)
        self.assertIn("all lineage files in one folder", said)
        self.assertFalse((self.dir / "next.json").exists())

    def test_changed_sheet_makes_its_measurements_stale_and_shows_both(self):
        report = self.run_main("compare", self.lineage("AB"), "--from", "A", "--pdfs", self.pdf["A"], self.pdf["B"], code=1)
        main_run, drain = report["measurements"]
        self.assertEqual((main_run["plan_id"], main_run["result"]), ("S-M1", "STALE"))
        self.assertIn("moved from page 0 to page 1", main_run["reasons"])
        self.assertIn("the sheet changed: linework, picture", main_run["reasons"])
        self.assertEqual((main_run["before"]["quantity"], main_run["now"][0]["quantity"]), (50, 55))
        self.assertEqual(main_run["now"][0]["differences"][:2],
                         ["quantity 50 m, now 55 m (+5.00, +10.0%)", "another geometry"])
        self.assertEqual((drain["result"], drain["now"]), ("REVIEW_REQUIRED", "not in the register of revision B"))
        self.assertEqual((report["new_sheets"], report["relinked"]), (["C-100"], 0))
        details = {item["label"]: item.get("details") for item in report["sheets"]}
        self.assertEqual((details["C-101"]["drawn_items_gone"], details["C-101"]["drawn_items_new"],
                          details["C-101"]["text_gone"]), (1, 1, []))
        self.assertIsNone(details["C-102"])

    def test_text_and_scale_note_that_changed_are_shown(self):
        build(self.dir / "scale.pdf", [("C-101", lambda page: sheet(page, 383.4646, "SCALE 1:200")), DRAINS])
        self.pdf["B"] = self.dir / "scale.pdf"
        report = self.run_main("compare", self.lineage("AB", "A"), "--from", "A", "--pdfs", self.pdf["A"], self.pdf["B"], code=1)
        self.assertIn('scale notes: "SCALE 1:500" gone, "SCALE 1:200" new', report["measurements"][0]["reasons"])
        self.assertEqual(report["sheets"][0]["details"]["text_new"], ["SCALE 1:200"])
        self.assertIn("revision B has no register here; its measurements were not compared", report["open"])

    def test_back_to_the_first_drawing_revives_no_quantity(self):
        path = self.lineage()
        from_a = self.run_main("compare", path, "--from", "A", code=1)
        self.assertEqual((from_a["to"], from_a["in_between"]), ("C", ["B"]))
        main_run, drain = from_a["measurements"]
        self.assertEqual(main_run["result"], "REVIEW_REQUIRED")
        self.assertIn("not the same on revision B in between: moved from page 0 to page 1; "
                      "the sheet changed: linework, picture", main_run["reasons"])
        self.assertEqual((drain["result"], drain["reasons"]), ("STALE", ["no sheet is labelled C-102 any more"]))
        from_b = self.run_main("compare", path, "--from", "B", code=1)
        self.assertEqual([item["result"] for item in from_b["measurements"]], ["STALE"])

    def test_same_file_and_skipped_letter_are_pointed_out(self):
        notes = self.run_main("add", self.pdf["C"], "--revision", "C", "--lineage", self.lineage("A"))["notes"]
        self.assertEqual(notes, ["revision A is followed by C; is one missing, or are they out of order?",
                                 "revision C has no sheet C-102, which revision A had; every revision has to be the whole set, "
                                 "not only the sheets that were replaced"])
        found = read_sheets(self.pdf["A"])
        twice = add_revision(add_revision(None, "1", found), "2", found)
        self.assertEqual(lineage_notes(twice), ["revision 2 is the same file as revision 1"])
        self.assertEqual(lineage_notes(add_revision(add_revision(None, "9", found), "10", dict(found, pdf_sha256="b" * 64))), [])

    def test_a_file_with_only_the_replaced_sheets_is_pointed_out(self):
        issued = build(self.dir / "addendum.pdf", [PLAN_B])
        report = self.run_main("add", issued, "--revision", "B", "--lineage", self.lineage("A", "A"))
        self.assertEqual([note for note in report["notes"] if "C-102" in note], [
            "revision B has no sheet C-102, which revision A had; every revision has to be the whole set, "
            "not only the sheets that were replaced"])
        whole = add_revision(add_revision(None, "A", read_sheets(self.pdf["A"])), "B", read_sheets(self.pdf["B"]))
        self.assertEqual(lineage_notes(whole), [])

    def test_attach_names_every_value_that_is_another_one_now(self):
        path = self.lineage("A", "A")
        changed = copy.deepcopy(self.registers["A"])
        changed["markups"][0]["bid_item_id"] = "99.99"  # after QA_CHECKED, and without an event
        later = path.parent / "register-A2.json"
        later.write_text(json.dumps(changed), encoding="utf-8")
        self.assertEqual(self.run_main("attach", later, "--lineage", path)["notes"],
                         ['markups[0]: bid_item_id was "33.01", now "99.99"'])
        later.write_text(json.dumps(self.registers["A"], indent=1), encoding="utf-8")
        self.assertEqual(self.run_main("attach", later, "--lineage", path)["notes"], [])

    def test_revision_that_is_left_without_a_register_is_pointed_out(self):
        report = self.run_main("add", self.pdf["B"], "--revision", "B", "--lineage", self.lineage("A", ""))
        self.assertIn("revision A has no register and cannot get one after this", report["notes"][0])

    def test_renamed_and_doubled_labels(self):
        cases = {"C-102 any more; the same drawing is on C-202": [PLAN_A, ("C-202", DRAINS[1])],
                 "picture; the same drawing is on C-103": [PLAN_A, ("C-102", PLAN_B[1]), ("C-103", DRAINS[1])],
                 "C-102 is there more than once": [PLAN_A, DRAINS, DRAINS]}
        for words, pages in cases.items():
            with self.subTest(words=words):
                build(self.dir / "new.pdf", pages)
                lineage = add_revision(add_revision(None, "A", read_sheets(self.pdf["A"])), "B",
                                       read_sheets(self.dir / "new.pdf"))
                (self.dir / "new.pdf").unlink()
                report = compare_revisions(lineage, {"A": self.registers["A"]}, "A")
                self.assertEqual([item["result"] for item in report["measurements"]], ["REVIEW_REQUIRED", "STALE"])
                self.assertIn(words, " ".join(report["measurements"][1]["reasons"]))

    def test_gaps_in_other_ways_of_counting(self):
        found = read_sheets(self.pdf["A"])

        def notes(before, name):
            return lineage_notes(add_revision(add_revision(None, before, found), name, dict(found, pdf_sha256="b" * 64)))
        for before, name in (("Rev 1", "Rev 3"), ("R9", "r11"), ("Addendum 2", "ADDENDUM 1"), ("A", "c"), ("1", "3")):
            with self.subTest(before=before, name=name):
                self.assertEqual(notes(before, name),
                                 [f"revision {before} is followed by {name}; is one missing, or are they out of order?"])
        for before, name in (("Rev 1", "Rev 2"), ("R09", "r10"), ("a", "B"), ("IFT", "IFC"), ("Rev 1", "Addendum 5"),
                             ("IFT 2026-01-05", "IFT 2026-01-17")):
            with self.subTest(before=before, name=name):
                self.assertEqual(notes(before, name), [])

    def test_a_mere_proposal_is_not_finished(self):
        only_proposed = copy.deepcopy(self.registers["B"])
        only_proposed["markups"][0]["events"] = only_proposed["markups"][0]["events"][:1]
        for key in ("native_readback", "computed_quantity", "scale", "location_check", "independent_evidence"):
            del only_proposed["markups"][0][key]
        found = add_revision(add_revision(None, "A", read_sheets(self.pdf["A"])), "B", read_sheets(self.pdf["B"]))
        for data, finished in ((only_proposed, False), (self.registers["B"], True)):
            report = compare_revisions(found, {"A": self.registers["A"], "B": data}, "A")
            self.assertEqual(report["measurements"][0]["now"][0]["nothing_open"], finished)
            self.assertTrue(report["measurements"][0]["before"]["nothing_open"])

    def test_page_that_cannot_be_read_is_not_taken_for_a_blank_one(self):
        def damage(change):
            with fitz.open(self.pdf["A"]) as doc:
                change(doc, doc[0].get_contents()[0])
                doc.save(self.dir / "damaged.pdf")
            return self.dir / "damaged.pdf"
        fitz.TOOLS.mupdf_display_errors(False)
        self.addCleanup(fitz.TOOLS.mupdf_display_errors, True)
        for name, change in (("not packed that way", lambda doc, xref: doc.xref_set_key(xref, "Filter", "/FlateDecode")),
                             ("points to nothing", lambda doc, xref: doc.xref_set_key(doc[0].xref, "Contents", "9999 0 R")),
                             ("no drawing commands", lambda doc, xref: doc.update_stream(xref, b"q (abc Tj BT ET Q Q /No Do 1 re f"))):
            with self.subTest(name):
                self.assertIn(r"page 0 (C-101) cannot be read", self.run_main("add", damage(change), "--revision", "X", code=2))
        blank = build(self.dir / "blank.pdf", [("C-101", lambda page: None)])
        self.assertEqual(len(read_sheets(blank)["sheets"]), 1)

    def test_digests_of_two_programs_are_not_compared(self):
        found = read_sheets(self.pdf["A"])
        lineage = add_revision(add_revision(None, "A", found), "B", dict(found, reader="PyMuPDF 9"))
        report = compare_revisions(lineage, {"A": self.registers["A"]}, "A")
        self.assertEqual({item["result"] for item in report["measurements"]}, {"STALE"})
        self.assertIn("cannot be compared", report["measurements"][0]["reasons"][0])

    def test_register_that_was_changed_or_is_gone_is_noticed(self):
        path = self.lineage("AB")
        file = path.parent / "register-A.json"
        kept = file.read_bytes()
        file.write_bytes(kept.replace(b'"quantity": 50', b'"quantity": 51'))
        report = self.run_main("check", path, code=2)
        self.assertEqual(report["errors"], ["revision A: register-A.json is not the file that was attached; it was changed"])
        self.assertIn("REFUSED", self.run_main("compare", path, "--from", "A", code=2))
        file.unlink()
        self.assertEqual(self.run_main("check", path, code=1)["open"], ["revision A: register-A.json is missing"])
        self.assertIn("no register here", self.run_main("compare", path, "--from", "A", code=1)["open"][0])
        file.write_bytes(kept)
        self.assertEqual(self.run_main("check", path)["result"], "INTACT")

    def test_edited_lineage_is_refused(self):
        good = json.loads(self.lineage().read_text(encoding="utf-8"))
        self.assertEqual(lineage_errors(good), [])

        def edit(change):
            data = copy.deepcopy(good)
            change(data["revisions"])
            return lineage_errors(data)
        self.assertRegex(edit(lambda r: r.pop(1))[0], "does not follow")
        self.assertRegex(edit(lambda r: r[0].update(pdf_sha256="f" * 64))[0], "does not follow")
        self.assertRegex(edit(lambda r: r[0]["registers"].clear())[0], "does not follow")
        self.assertRegex(edit(lambda r: r[2]["sheets"][0]["parts"].update(text="f" * 64))[0], "digest does not belong")
        self.assertRegex(edit(lambda r: r[2].update(revision="b"))[0], "each one once")
        self.assertRegex(edit(lambda r: r[2].update(extra=1))[0], "unknown")
        self.assertRegex(edit(lambda r: r[2]["registers"].append({"file": "../x.json", "sha256": "f" * 64}))[0], "file name")
        for broken in (None, {}, {"schema_version": 1, "revisions": []}, {"schema_version": True, "revisions": good}):
            self.assertTrue(lineage_errors(broken))

    def test_only_a_register_of_the_current_revision_is_attached(self):
        path = self.lineage("AB", "A")
        said = self.run_main("attach", path.parent / "register-A.json", "--lineage", path, code=2)
        self.assertIn("the revision asked for is B", said)
        elsewhere = self.dir / "sub"
        elsewhere.mkdir()
        (elsewhere / "register-B.json").write_text(json.dumps(self.registers["B"]), encoding="utf-8")
        self.assertIn("one folder", self.run_main("attach", elsewhere / "register-B.json", "--lineage", path, code=2))

    def test_next_register_has_to_contain_the_one_before(self):
        path = self.lineage("AB")
        lost = path.parent / "register-B2.json"
        lost.write_text(json.dumps(register(row("S-X", DRAIN, 25, 2, "C-102", "B", self.sha["B"]))), encoding="utf-8")
        self.assertIn("gone from this one", self.run_main("attach", lost, "--lineage", path, code=2))
        more = path.parent / "register-B3.json"
        more.write_text(json.dumps(register(*self.registers["B"]["markups"],
                                            row("S-X", DRAIN, 25, 2, "C-102", "B", self.sha["B"]))), encoding="utf-8")
        out = path.parent / "lineage-next.json"
        self.run_main("attach", more, "--lineage", path, "--out", out)
        report = self.run_main("check", out)
        self.assertEqual(report["current"]["register_sha256"], hashlib.sha256(more.read_bytes()).hexdigest())
        self.assertIn("attached already", self.run_main("attach", more, "--lineage", out, code=2))
        with self.assertRaisesRegex(ValueError, "register-B.json is attached already with another content"):
            attach_register(json.loads(out.read_text(encoding="utf-8")), "register-B.json", "7" * 64,
                            json.loads(more.read_text(encoding="utf-8")), self.registers["B"])

    def test_proposal_that_got_its_real_id_is_not_taken_for_removed(self):
        found = add_revision(None, "A", read_sheets(self.pdf["A"]))
        mislabelled = register(row("S-M1", MAIN_A, 50, 0, "C-102", "A", self.sha["A"]))
        with self.assertRaisesRegex(ValueError, "page 0 of revision A is not labelled C-102"):
            attach_register(found, "one.json", "1" * 64, mislabelled)
        before = copy.deepcopy(self.registers["A"])
        before["markups"][0].update(markup_id="PROPOSAL-1", events=before["markups"][0]["events"][:1])
        before["markups"][0]["native_readback"] = before["markups"][0]["computed_quantity"] = None
        lineage = attach_register(found, "one.json", "1" * 64, before)
        after = attach_register(lineage, "two.json", "2" * 64, self.registers["A"], before)
        self.assertEqual(current(after)["register_sha256"], "2" * 64)
        with self.assertRaisesRegex(ValueError, "attached before is needed"):
            attach_register(lineage, "two.json", "2" * 64, self.registers["A"])

    def test_wrong_pdfs_and_wrong_order_are_refused(self):
        path = self.lineage()
        self.assertIn("not the file of revision A", self.run_main("compare", path, "--from", "A", "--pdfs", self.pdf["B"],
                                                                  self.pdf["C"], code=2))
        self.assertIn("does not come after", self.run_main("compare", path, "--from", "B", "--to", "A", code=2))
        self.assertIn("not in the lineage", self.run_main("compare", path, "--from", "Z", code=2))


class CarryTests(ThreeRevisions):
    def test_only_the_geometry_travels_and_it_is_a_proposal_again(self):
        path, out = self.lineage("AB", "A"), self.dir / "register-B-new.json"
        report = self.run_main("carry", path, "--from", "A", "--plan", "S-D1", "--by", "agent", "--out", out)
        self.assertEqual(report["added"], ["S-D1"])
        carried = json.loads(out.read_text(encoding="utf-8"))["markups"][0]
        self.assertEqual([event["to"] for event in carried["events"]], ["AI_PROPOSED"])
        self.assertEqual((carried["geometry"]["points"], carried["page_index"], carried["source_sha256"]),
                         (DRAIN, 2, self.sha["B"]))
        for name in ("computed_quantity", "native_readback", "location_check", "independent_evidence", "scale"):
            self.assertNotIn(name, carried)
        self.assertNotEqual(carried["markup_id"], "ID-S-D1-A")
        self.assertIn("markup ID-S-D1-A", carried["note"])
        self.assertIn(hashlib.sha256((self.dir / "register-A.json").read_bytes()).hexdigest(), carried["note"])
        again = self.run_main("carry", path, "--from", "A", "--plan", "S-D1", "--by", "agent", "--onto", out,
                              "--out", self.dir / "never.json")
        self.assertEqual((again["result"], again["written_to"]), ("NOTHING_TO_ADD", None))

    def test_changed_sheet_is_not_carried(self):
        path = self.lineage("AB", "A")
        said = self.run_main("carry", path, "--from", "A", "--plan", "S-D1", "S-M1", "--by", "agent",
                             "--out", self.dir / "never.json", code=2)
        self.assertIn("S-M1: moved from page 0 to page 1; the sheet changed", said)
        self.assertFalse((self.dir / "never.json").exists())

    def test_refusals(self):
        path = self.lineage("AB", "A")
        for words, argv in (("0 rows on revision A", ("--from", "A", "--plan", "NONE")),
                            ("is the current one", ("--from", "B", "--plan", "S-D1"))):
            self.assertIn(words, self.run_main("carry", path, *argv, "--by", "agent", code=2))
        said = self.run_main("carry", path, "--from", "A", "--plan", "S-D1", "--by", "agent",
                             "--onto", self.dir / "register-A.json", code=2)
        self.assertIn("not one of revision B", said)
        said = self.run_main("carry", self.lineage("AB", "AB"), "--from", "A", "--plan", "S-D1", "--by", "agent", code=2)
        self.assertIn("revision B has a register already", said)

    def test_a_row_sent_back_is_not_carried(self):
        data = copy.deepcopy(self.registers["A"])
        data["markups"][1] = add_event(data["markups"][1], "REJECTED-REWORK", "agent", AT, reason="wrong pipe")
        (self.dir / "register-A.json").write_text(json.dumps(data), encoding="utf-8")
        said = self.run_main("carry", self.lineage("AB", "A"), "--from", "A", "--plan", "S-D1", "--by", "agent", code=2)
        self.assertIn("sent back on revision A: wrong pipe", said)

    def test_a_row_sent_back_in_between_is_not_carried(self):
        found, registers = None, {"A": self.registers["A"]}
        for name in "ABC":  # the same drawing three times; only B says that the drain is wrong
            found = add_revision(found, name, dict(read_sheets(self.pdf["A"]), pdf_sha256=name.lower() * 64))
        registers["A"] = register(row("S-D1", DRAIN, 25, 1, "C-102", "A", "a" * 64))
        sent_back = add_event(row("S-D1", DRAIN, 25, 1, "C-102", "B", "b" * 64), "REJECTED-REWORK", "agent", AT,
                              reason="wrong pipe")
        found["revisions"][0]["registers"] = [{"file": "a.json", "sha256": "1" * 64}]
        carry = lambda: carry_over(found, registers, "A", ["S-D1"], "agent", AT)[1]["result"]  # noqa: E731
        self.assertEqual(carry(), "ADDED")
        registers["B"] = register(sent_back)
        with self.assertRaisesRegex(ValueError, "S-D1: it was sent back on revision B: wrong pipe"):
            carry()
        registers["B"] = register(row("S-D1", DRAIN, 25, 1, "C-102", "B", "b" * 64))
        self.assertEqual(carry(), "ADDED")
        del registers["B"]
        found["revisions"][1]["registers"] = [{"file": "b.json", "sha256": "2" * 64}]
        with self.assertRaisesRegex(ValueError, "register of revision B is missing"):
            carry()

    def three_alike(self, before, between):
        """carry_over() and compare_revisions() from A on, for one drain. The drawing is the same on A, B and C."""
        found = None
        for name in "ABC":
            found = add_revision(found, name, dict(read_sheets(self.pdf["A"]), pdf_sha256=name.lower() * 64))
        found["revisions"][0]["registers"] = [{"file": "a.json", "sha256": "1" * 64}]
        found["revisions"][1]["registers"] = [{"file": "b.json", "sha256": "2" * 64}]
        registers = {"A": register(before), "B": register(between)}
        return (lambda: carry_over(found, registers, "A", ["S-D1"], "agent", AT),
                compare_revisions(found, registers, "A")["measurements"][0])

    @staticmethod
    def corrected(old, new):
        """The row sent back, and then measured again with the values of another one."""
        old = add_event(old, "REJECTED-REWORK", "agent", AT, reason="this is the abandoned pipe")
        for state in ("MEASURED", "QA_CHECKED"):
            old = add_event(dict(copy.deepcopy(new), events=old["events"]), state, "agent", AT)
        return old

    def test_a_row_that_was_corrected_in_between_is_not_carried_from_before(self):
        before, wrong, right = (row("S-D1", pts, metres, 1, "C-102", name, name.lower() * 64) for pts, metres, name in
                                ((DRAIN, 25, "A"), (DRAIN, 25, "B"), (MAIN_A, 50, "B")))
        carry, line = self.three_alike(before, self.corrected(wrong, right))
        with self.assertRaisesRegex(ValueError, "S-D1: it was sent back on revision B: this is the abandoned pipe"):
            carry()
        self.assertIn("it was sent back on revision B: this is the abandoned pipe", line["reasons"])

    def test_other_values_on_a_revision_in_between_are_named(self):
        before = row("S-D1", DRAIN, 25, 1, "C-102", "A", "a" * 64)
        alike = row("S-D1", DRAIN[::-1], 25, 1, "C-102", "B", "b" * 64)
        carry, line = self.three_alike(before, alike)
        self.assertEqual((carry()[1]["notes"], len(line["reasons"])), ([], 1))
        other = dict(row("S-D1", MAIN_A, 50, 1, "C-102", "B", "b" * 64), bid_item_id="33.99")
        carry, line = self.three_alike(before, other)
        words = ('on revision B it has other values: quantity 25 m, now 50 m (+25.00, +100.0%); another geometry; '
                 'bid_item_id was "33.01", now "33.99"')
        carried, report = carry()
        self.assertEqual((report["result"], report["notes"]), ("ADDED", [f"S-D1: {words}; those of revision A were taken"]))
        self.assertIn(words, carried["markups"][0]["note"])
        self.assertIn(words, line["reasons"])

    def test_geometry_that_was_sent_back_and_never_moved_is_not_carried(self):
        before = row("S-D1", DRAIN, 25, 1, "C-102", "A", "a" * 64)
        other_scale = copy.deepcopy(before)
        other_scale["scale"]["verified"]["basis"] = "another printed bar"
        between = row("S-D1", DRAIN, 25, 1, "C-102", "B", "b" * 64)
        with self.assertRaisesRegex(ValueError, "S-D1: it was sent back on revision A: this is the abandoned pipe"):
            self.three_alike(self.corrected(before, other_scale), between)[0]()
        moved = row("S-D1", MAIN_A, 50, 1, "C-102", "A", "a" * 64)
        self.assertEqual(self.three_alike(self.corrected(before, moved), between)[0]()[1]["result"], "ADDED")

    def test_dry_run_and_broken_run_write_nothing(self):
        path = self.lineage("AB", "A")
        before = sorted(os.listdir(path.parent))
        self.run_main("carry", path, "--from", "A", "--plan", "S-D1", "--by", "agent")
        self.run_main("add", self.pdf["C"], "--revision", "C", "--lineage", path)
        with mock.patch("register_proposals.os.link", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_main("add", self.pdf["C"], "--revision", "C", "--lineage", path, "--out", path.parent / "next.json")
        self.assertEqual(sorted(os.listdir(path.parent)), before)


if __name__ == "__main__":
    unittest.main()
