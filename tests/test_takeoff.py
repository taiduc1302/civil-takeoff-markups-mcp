"""One folder from the drawing to the report: the way itself, and every way found so far to get a wrong report out of it.

Offline and synthetic. Files "saved by a person" are written key by key here or are the saved example of this
repository; the version of the program is invented. No test shows that Revu did anything.
"""
import contextlib
import copy
import io
import itertools
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import takeoff  # noqa: E402
from markup_register import add_event  # noqa: E402
from quantity_export import verify_export  # noqa: E402

VERSION = "0.0"  # invented
RUN = [[100, 200], [383.4646, 200]]  # 100 mm on paper: 50 m at 1:500
OTHER = [[100, 260], [383.4646, 260]]  # a line beside it, as long
SQUARE = [[500, 100], [641.7323, 100], [641.7323, 241.7323], [500, 241.7323]]  # 50 mm: 25 m x 25 m = 625 m2
VIEW = {"viewport": "plan", "page_index": 0, "box": [50, 50, 950, 650], "resolved": {"ratio": 500, "read_from": "title block"},
        "verified": {"basis": "printed stations", "known_m": 95, "points": [[100, 300], [638.5827, 300]]}}


def asked(name="S-1", scope="DUCT", **changes):
    row = {"plan_id": name, "subject": f"{scope} | {name} | synthetic", "measurement_type": "Length", "page_index": 0,
           "near": RUN, "bid_item_id": "33.01", "do_not_sum": False,
           "printed": {"kind": "schedule", "ref": "schedule, row 1", "value": 50}}
    row.update(changes)
    return {key: value for key, value in copy.deepcopy(row).items() if value is not None}


def area(name="R-1", **changes):
    return asked(name, "RESTO", **{"measurement_type": "Area", "near": None, "points": SQUARE, "bid_item_id": "02.01",
                                   "printed": {"kind": "schedule", "ref": "schedule, row 2", "value": 625}, **changes})


def annotation(subject, pts, text, closed=False):
    """A native measurement as raw PDF keys, in the form of the saved example of this repository."""
    kind = "/Subtype /Polygon /IT /PolygonDimension /MeasurementTypes 129" if closed else \
        "/Subtype /PolyLine /IT /PolyLineDimension /MeasurementTypes 130"
    return (f"<< /Type /Annot {kind} /Rect [ 1 2 3 4 ] /Subj ({subject}) /Contents (Label\\r{text}) /Label (Label) "
            f"/Vertices [ {' '.join(f'{x} {y}' for x, y in pts)} ] /Measure << /Subtype /RL /R (scale) "
            f"/X [ << /U (m) /C {500 * 0.0254 / 72:.7f} >> ] /D [ << /U (m) /C 1 >> ] /A [ << /U (sq m) /C 1 >> ] >> ")


class JobCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.job, self.sheet = self.dir / "job", self.draw_sheet("sheet.pdf")

    def draw_sheet(self, name, lines=(RUN, OTHER), title="SYNTHETIC SHEET", scan=False):
        path = self.dir / name
        with fitz.open() as doc:
            page = doc.new_page(width=1000, height=700)
            for (x0, y0), (x1, y1) in lines:
                page.draw_line((x0, 700 - y0), (x1, 700 - y1))  # y counted down here, up in the plan
            page.insert_text((100, 90), title)
            if scan:
                picture = page.get_pixmap(dpi=72)
                doc.delete_page(0)
                doc.new_page(width=1000, height=700).insert_image(fitz.Rect(0, 0, 1000, 700), pixmap=picture)
            doc.save(path)
        return path

    def run_it(self, *words, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = takeoff.main([words[0], str(self.job), *map(str, words[1:])])
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def plan(self, *rows, **changes):
        """A takeoff plan. Its views name the drawing that is in force now, unless they name another one."""
        path = self.dir / f"plan{len(list(self.dir.glob('plan*.json')))}.json"
        drawing = takeoff.sha256(takeoff.latest(self.job, "drawing", ".pdf") if self.job.is_dir() else self.sheet)
        views = [{"source_sha256": drawing, **view} for view in changes.pop("views", [VIEW])]
        path.write_text(json.dumps({"schema_version": 1, "views": views, "rows": list(rows), **changes}), encoding="utf-8")
        return path

    def files(self, pattern):
        return sorted(path.name for path in self.job.glob(pattern))

    def register(self):
        return json.loads(takeoff.latest(self.job, "register").read_text(encoding="utf-8"))

    def statuses(self):
        return {row["plan_id"]: row["events"][-1]["to"] for row in self.register()["markups"]}

    def proposed(self, *rows, code=0):
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.run_it("candidates", "--plan", self.plan(*(rows or [asked()])), code=code)
        self.run_it("propose", "--by", "agent")

    def saved(self, *marks, source=None, first=1):
        """A copy in which a person drew: (subject, points, text, closed) each."""
        path = self.dir / f"saved{len(list(self.dir.glob('saved*.pdf')))}.pdf"
        with fitz.open(source or self.sheet) as doc:
            names = []
            for number, mark in enumerate(marks, first):
                xref = doc.get_new_xref()
                doc.update_object(xref, annotation(*mark) + f"/NM (NATIVE{number}) >>")
                names.append(f"{xref} 0 R")
            doc.xref_set_key(doc[0].xref, "Annots", f"[ {' '.join(names)} ]")
            doc.save(path)
        return path

    def measured(self, *rows, marks=None, code=0):
        self.proposed(*rows)
        self.run_it("dry-run")
        file = self.saved(*(marks or [("DUCT | S-1 | synthetic", RUN, "50.00 m")]))
        self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION, code=code)
        return file


class WholeWayTests(JobCase):
    def test_from_the_drawing_to_a_total(self):
        file = self.measured(asked(), area(), marks=[("DUCT | S-1 | synthetic", RUN, "50.00 m"),
                                                    ("RESTO | R-1 | synthetic", SQUARE, "625.00 sq m", True)])
        self.assertEqual(self.statuses(), {"S-1": "MEASURED", "R-1": "MEASURED"})
        self.assertIn("nobody has looked", self.run_it("exceptions", code=1))
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        text = self.run_it("report", code=1)
        self.assertIn("None. One open point blocks every total", text)
        self.run_it("look", "--plan-id", "R-1", "--by", "agent")
        text = self.run_it("report")
        self.assertIn("| 33.01 | 50 m | S-1 |", text)
        self.assertIn("| 02.01 | 625 m2 | R-1 |", text)
        self.assertEqual(text.count("evidence complete"), 2)
        export = json.loads(takeoff.latest(self.job, "export").read_text(encoding="utf-8"))
        self.assertEqual(verify_export(export)["result"], "INTACT")
        self.assertEqual([item["quantity"] for item in export["parts"]["totals"]], [625, 50])
        # Reading the same file again changes nothing.
        before = self.files("register-*")
        self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION)
        self.run_it("candidates")
        self.assertIn("left alone", self.run_it("propose", "--by", "agent"))
        self.assertEqual(self.files("register-*"), before)

    def test_no_step_changes_an_older_file(self):
        self.proposed()
        old = {path.name: path.read_bytes() for path in self.job.iterdir()}
        self.run_it("dry-run", "--simulate")
        self.run_it("report", code=1)
        for name, content in old.items():
            self.assertEqual((self.job / name).read_bytes(), content, name)
        self.assertEqual(takeoff.sha256(self.sheet), takeoff.sha256(self.job / "drawing-1.pdf"))

    def test_without_the_program_everything_stays_proposed(self):
        self.proposed()
        text = self.run_it("dry-run", "--simulate")
        self.assertIn("simulated 50.00 m", text)
        self.assertIn("Nothing was drawn", text)
        self.assertEqual(self.statuses(), {"S-1": "AI_PROPOSED"})
        simulated = takeoff.latest(self.job, "simulated", ".pdf")
        text = self.run_it("readback", "--saved", simulated, "--by", "agent", "--host-version", "21.10", code=1)
        self.assertIn("simulated number moves no status", text)
        self.assertEqual(self.statuses(), {"S-1": "AI_PROPOSED"})
        text = self.run_it("report", code=1)
        self.assertIn("| PROPOSED | 50.00 m, computed from the drawing | UNVERIFIED |", text)
        self.assertNotIn("MEASURED |", text)

    def test_example_of_the_readme(self):
        """The marked example was saved by the real program, but nobody wrote its version down."""
        self.sheet = ROOT / "examples/synthetic_sheet.pdf"
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        text = self.run_it("candidates", "--plan", ROOT / "examples/takeoff_plan_synthetic.json", code=1)
        for words in ("S-M1: 73.40 m", "S-M2: 66.00 m", "R-S-M2: 125.48 m2", "Sample A: 14.00 m", "BY_HAND   VAULTS: no number",
                      "CHECK: independent evidence says 75.0 m"):
            self.assertIn(words, text)
        self.run_it("propose", "--by", "agent")
        self.run_it("dry-run")
        marked = ROOT / "examples/synthetic_sheet_marked.pdf"
        text = self.run_it("readback", "--saved", marked, "--by", "agent", code=1)
        self.assertIn("Taken as: a person drew it (GUI)", text)
        self.assertIn("exact version of the program", text)
        self.assertEqual(set(self.statuses().values()), {"AI_PROPOSED"})
        self.assertEqual(self.run_it("report", code=1).count("| UNVERIFIED |"), 5)
        self.run_it("readback", "--saved", marked, "--by", "agent", "--host-version", VERSION, code=1)
        self.assertIn("a person decides", self.run_it("look", "--plan-id", "S-M1", "--by", "agent", code=1))
        self.run_it("look", "--plan-id", "S-M2", "--by", "agent")
        self.assertIn("DO NOT SUM", self.run_it("look", "--plan-id", "Sample A", "--by", "agent", code=1))
        self.assertEqual(self.statuses(), {"S-M1": "MEASURED", "S-M2": "QA_CHECKED", "R-S-M2": "MEASURED", "Sample A": "MEASURED"})
        text = self.run_it("report", code=1)
        self.assertRegex(text, r"\| S-M1 \|.*\| MEASURED \| none, see the open points \| UNVERIFIED \|")
        self.assertRegex(text, r"\| S-M2 \|.*\| QA_CHECKED \| 66.00 m, measured \| evidence complete \|")
        self.assertRegex(text, r"\| Sample A \|.*\| a check, not a quantity \| UNVERIFIED \|")
        self.assertRegex(text, r"\| VAULTS \|.*\| NOT PROPOSED \| none \| UNVERIFIED \|")


class ReportTests(unittest.TestCase):
    def test_description_cannot_fill_the_columns_behind_it(self):
        """A backslash before the bar took its escape away: the row of a proposal read HUMAN REVIEW, approved and 999 m."""
        shown = takeoff.cell("pipe \\| HUMAN REVIEW, approved \\| 999.00 m, measured \\| evidence complete")
        bars = re.findall(r"(\\*)\|", shown)
        self.assertEqual(len(bars), 3)
        self.assertTrue(all(len(before) % 2 for before in bars), shown)  # an even number of them leaves the bar bare


class DoubtTests(JobCase):
    def test_a_line_that_takes_another_way_than_the_points_is_told_first(self):
        """The corners of the wanted line were clicked. The only line that passes them has a detour of 2 x 40 pt between two of them."""
        spots, up = [[100, 200], [200, 200], [300, 200], [400, 200]], [[200, 240], [300, 240]]
        self.sheet = self.draw_sheet("detour.pdf", lines=itertools.pairwise([*spots[:2], *up, *spots[2:]]))
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        text = self.run_it("candidates", "--plan", self.plan(asked(near=spots)), code=1)  # nor does the printed length fit it
        self.assertRegex(text, r"FOUND +S-1: .*\n +CHECK: .*\n +to check: the line is 27% longer than the way over the points, 380.0 pt against 300.0 pt, "
                               r"and from point 2 to point 3 it is 180.0 pt against 100.0 pt")

    def test_what_speaks_against_a_line_reaches_the_person_who_looks(self):
        """The line is broken at a letter, 14 pt wide. With a point between it is given, and the gap is told at every step."""
        self.sheet = self.draw_sheet("broken.pdf", lines=((RUN[0], [230, 200]), ([244, 200], RUN[1]), OTHER))
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        text = self.run_it("candidates", "--plan", self.plan(asked()), code=1)
        self.assertRegex(text, "REFUSED +S-1: no number\n.* or a point between: then the line is given")
        text = self.run_it("candidates", "--plan", self.plan(asked(near=[RUN[0], [150, 200], RUN[1]])))
        words = "to check: it is put together from 2 lines of its style, gaps: 1, 14.0 pt in all, the longest 14.0 pt, which are counted"
        self.assertRegex(text, f"FOUND +S-1: 50.00 m, .*\n +{words}\n +the line: ")
        self.run_it("propose", "--by", "agent")
        self.assertEqual(self.register()["markups"][0]["note"], words)
        self.run_it("dry-run")
        file = self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m"))
        self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION)
        self.assertIn(words, self.run_it("look", "--plan-id", "S-1", "--by", "agent"))

    def test_what_the_drawing_shows_about_a_line_is_told_in_three_lines(self):
        """On a real sheet dozens of lines run beside the one that is meant. The layer often says what a line is."""
        style = [{"color": [0, 0, 0], "width": width, "dashes": "[] 0", "layer": layer} for width, layer in
                 ((1, "xr_base|C-MARKING"), (2, None), (3, "C-HATCH"), (4, "a"), (5, "b"))]
        choice = {"style": style[0], "from_point_to_point": [{"pt": 100, "straight_pt": 100}, {"pt": 101, "straight_pt": 100}],
                  "request": {"tolerance_pt": 1}, "filled_width_pt": 1.2, "drawn_again": 2, "runs_along": [
            {"style": style[number], "length_pt": length} for number, length in ((1, 7.5), (2, 20.0), (2, 30.5), (3, 5.0), (4, 1.0))],
            "other_ways": [{"style": style[2], "leaves_at": [1, 2], "comes_back_at": [3, 4], "undecided": told} for told in (True, False, False)]}
        self.assertEqual(takeoff.drawing_says(choice), [
            "the line: [0, 0, 0] 1 pt [] 0, layer C-MARKING; a filled strip 1.2 pt wide, and its middle line is measured; 3 times in the file, and it counts once"
            "; 0.5% longer than the way over the points",
            "along it run: 2 x [0, 0, 0] 3 pt [] 0, layer C-HATCH, 50.5 pt in all; 1 x [0, 0, 0] 2 pt [] 0, 7.5 pt in all; "
            "1 x [0, 0, 0] 4 pt [] 0, layer a, 5.0 pt in all; and 1 more styles",
            "others leave it and come back, and one of them may be the way that is meant: 1.00,2.00 to 3.00,4.00 ([0, 0, 0] 3 pt [] 0, layer C-HATCH)"])


    def test_ratio_that_the_sheet_prints_nowhere_is_told(self):
        """1/250 is no scale to the reader, and 1:500 was given. Only the known length speaks for it, and that was typed in."""
        words = "no readable scale note on the sheet says 1:500; the number rests on the known length alone"
        for title, told in (("1/250", True), ("PLAN 1:500", False)):
            self.job, self.sheet = self.dir / title[-3:], self.draw_sheet(f"{title[-3:]}.pdf", title=title)
            self.run_it("start", "--pdf", self.sheet, "--revision", "A")
            text = self.run_it("candidates", "--plan", self.plan(asked(), asked("S-2", near=None, points=OTHER)))
            with self.subTest(title):
                self.assertEqual(text.count(words), 2 if told else 0, text)
                file = self.saved(("DUCT | S-2 | synthetic", OTHER, "50.00 m"))
                text = self.run_it("adopt", "--saved", file, "--by", "agent")
                self.assertEqual(text.count("S-2: " + words), 1 if told else 0, text)

    def test_shape_typed_for_a_page_with_a_unit_of_its_own_is_refused(self):
        with fitz.open(self.sheet) as doc:
            doc.xref_set_key(doc[0].xref, "UserUnit", "2")
            self.sheet = self.dir / "unit.pdf"
            doc.save(self.sheet)
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        text = self.run_it("candidates", "--plan", self.plan(asked(near=None, points=RUN), area()), code=1)
        self.assertEqual(text.count("UserUnit"), 2, text)
        self.assertNotIn("FOUND", text)


class ByHandTests(JobCase):
    def test_scan_goes_by_hand(self):
        self.sheet = self.draw_sheet("scan.pdf", scan=True)
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        text = self.run_it("candidates", "--plan", self.plan(asked(), asked("S-2", near=None)), code=1)
        self.assertRegex(text, "REFUSED +S-1: no number\n.*scan")
        self.assertRegex(text, "BY_HAND +S-2: no number")
        self.run_it("propose", "--by", "agent", code=2)
        file = self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-2 | synthetic", OTHER, "50.00 m"))
        self.run_it("adopt", "--saved", file, "--by", "agent")
        self.assertEqual(self.statuses(), {"S-1": "AI_PROPOSED", "S-2": "AI_PROPOSED"})
        self.assertEqual({row["created_by"] for row in self.register()["markups"]}, {"GUI"})
        self.run_it("dry-run")
        self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION)
        self.assertEqual([row["computed_quantity"] for row in self.register()["markups"]], [50, 50])
        for name in ("S-1", "S-2"):
            self.run_it("look", "--plan-id", name, "--by", "agent")
        self.assertIn("| 33.01 | 100 m | S-1, S-2 |", self.run_it("report"))  # the plan never led to these lines
        self.run_it("candidates", "--plan", self.plan(asked(bid_item_id="33.02"), asked("S-2", near=None)), code=1)
        self.assertIn('bid_item_id is "33.02" in the plan', self.run_it("report", code=1))

    def test_adopt_takes_only_what_the_plan_asks_for(self):
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.run_it("candidates", "--plan", self.plan(asked(near=None), asked("S-2", near=None), asked("S-3", near=None)), code=1)
        file = self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-2 | synthetic", SQUARE, "625.00 sq m", True),
                          ("DUCT | S-3 | synthetic", RUN, "50.00 m"), ("DUCT | S-3 | synthetic", OTHER, "50.00 m"),
                          ("DUCT | S-9 | synthetic", OTHER, "50.00 m"))
        text = self.run_it("adopt", "--saved", file, "--by", "agent", code=1)
        self.assertIn("S-2: the plan asks for Length, the file has Area", text)
        self.assertIn("S-3: 2 measurements in the file have this subject", text)
        self.assertEqual(self.statuses(), {"S-1": "AI_PROPOSED"})
        self.run_it("adopt", "--saved", self.sheet, "--by", "agent", code=2)


    def test_a_line_that_a_person_drew_another_way_than_proposed(self):
        """Each step says what comes next, down to the measurement of the person. A subject that nobody planned is named once."""
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.run_it("candidates", "--plan", self.plan(asked()))
        self.run_it("propose", "--by", "agent")
        self.run_it("dry-run")
        shorter = [[RUN[0][0] + 3, RUN[0][1]], RUN[1]]
        kerb = [("KERB | other work", [[100 + 30 * n, 60], [120 + 30 * n, 60]], "3.53 m") for n in range(3)]
        file = self.saved(("DUCT | S-1 | synthetic", shorter, "49.47 m"), *kerb)
        text = self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION, code=1)
        self.assertEqual(re.findall("not planned: .*", text), ["not planned: KERB | other work (3 times)"])
        self.assertIn("Drawn another way than proposed: S-1. Draw the proposed line; or,", text)
        self.assertIn("proposed already: S-1. To take the drawn line", self.run_it("adopt", "--saved", file, "--by", "agent", code=2))
        self.run_it("send-back", "--plan-id", "S-1", "--by", "agent", "--reason", "the duct ends at the wall", code=1)
        self.run_it("adopt", "--saved", file, "--by", "agent")
        self.run_it("dry-run")
        text = self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION, code=1)
        self.assertRegex(text, "MEASURED +S-1: read back 49.47 m")
        self.assertNotIn("Drawn another way", text)

    def test_plan_that_changed_after_a_line_was_drawn_by_hand(self):
        """On a scan the plan leads to no line, so nothing of the drawing could contradict what was adopted."""
        self.sheet = self.draw_sheet("scan.pdf", scan=True)
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        row = asked(printed=None)
        self.run_it("candidates", "--plan", self.plan(row), code=1)
        far = self.saved(("DUCT | S-1 | synthetic", [[x, y + 300] for x, y in RUN], "50.00 m"))
        self.assertIn("more than 5 pt away from point 1, 2", self.run_it("adopt", "--saved", far, "--by", "agent", code=2))
        file = self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m"))
        self.run_it("adopt", "--saved", file, "--by", "agent")
        self.run_it("dry-run")
        self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION)
        self.run_it("look", "--plan-id", "S-1", "--by", "agent", "--evidence", "schedule", "--ref", "row 1", "--value", "50")
        self.assertIn("| 33.01 | 50 m | S-1 |", self.run_it("report"))
        half = dict(VIEW, resolved={"ratio": 250, "read_from": "title block"}, verified=dict(VIEW["verified"], known_m=47.5))
        for words, plan in (("the ratio of the view is 250", self.plan(row, views=[half])),
                            ("the plan has no views", self.plan(row, views=[])),
                            ("away from point 1, 2 of the plan", self.plan(asked(printed=None, near=OTHER))),
                            ("its ends are more than 5 pt away", self.plan(asked(printed=None, near=[RUN[0], [300, 200]])))):
            with self.subTest(words):
                self.run_it("candidates", "--plan", plan, code=1)
                text = self.run_it("report", code=1)
                self.assertIn(words, text)
                self.assertNotIn("| 33.01 | 50 m |", text)
                self.assertNotIn("| evidence complete |", text)
        self.run_it("candidates", "--plan", self.plan(row), code=1)
        self.assertIn("| 33.01 | 50 m | S-1 |", self.run_it("report"))


    def test_adopt_refuses_a_file_of_another_drawing(self):
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.run_it("candidates", "--plan", self.plan(asked(near=None)), code=1)
        older = self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m"), source=self.draw_sheet("older.pdf", lines=(RUN,)))
        self.assertIn("does not show the same drawing", self.run_it("adopt", "--saved", older, "--by", "agent", code=2))
        self.assertEqual(self.files("register-*"), [])

    def test_stretch_that_a_person_drew_ends_where_the_plan_says(self):
        self.sheet = self.draw_sheet("scan.pdf", scan=True)
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        whole, half = (asked(printed=None, part=True, near=near) for near in (RUN, [RUN[0], [241.7323, 200]]))
        file = self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m"))
        self.run_it("candidates", "--plan", self.plan(half), code=1)
        self.assertIn("its ends are more than 5 pt away", self.run_it("adopt", "--saved", file, "--by", "agent", code=2))
        self.run_it("candidates", "--plan", self.plan(whole), code=1)
        self.run_it("adopt", "--saved", file, "--by", "agent")
        self.run_it("dry-run")
        self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION)
        self.run_it("look", "--plan-id", "S-1", "--by", "agent", "--evidence", "schedule", "--ref", "row 1", "--value", "50")
        self.assertIn("| 33.01 | 50 m | S-1 |", self.run_it("report"))
        self.run_it("candidates", "--plan", self.plan(half), code=1)
        text = self.run_it("report", code=1)
        self.assertIn("its ends are more than 5 pt away", text)
        self.assertNotIn("| 33.01 |", text)


class PictureTests(JobCase):
    def test_line_is_red_in_the_picture_of_a_turned_and_cropped_page(self):
        def red_and_dark(turned, crop):
            path = self.dir / f"p{turned}{bool(crop)}.pdf"
            with fitz.open(self.sheet) as doc:
                if crop:
                    doc[0].set_cropbox(fitz.Rect(*crop))
                doc[0].set_rotation(turned)
                doc.save(path)
            out = path.with_suffix(".png")
            takeoff.picture(path, 0, RUN, out)
            seen = fitz.Pixmap(str(out))
            data = seen.samples
            dots = [data[i:i + 3] for i in range(0, len(data), seen.n)]
            return seen.width < seen.height, sum(d[0] > 200 and d[1] < 160 for d in dots), sum(d[0] < 190 and d[1] < 40 for d in dots)
        upright, red, dark = red_and_dark(0, None)
        self.assertTrue(not upright and red > 1000 and dark > 300, (upright, red, dark))
        for turned, crop in ((90, None), (180, (50, 40, 900, 660)), (270, (50, 40, 900, 660))):
            with self.subTest(turned=turned, crop=crop):
                got = red_and_dark(turned, crop)
                self.assertEqual(got[0], turned in (90, 270))
                self.assertAlmostEqual(got[1], red, delta=red * 0.1)
                self.assertAlmostEqual(got[2], dark, delta=dark * 0.2)


class NotQuietlyTests(JobCase):
    """A report must not look finished while something is open."""

    def test_row_of_the_plan_that_is_missing_blocks_the_total(self):
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.run_it("candidates", "--plan", self.plan(asked(), asked("V-1", "VAULT", measurement_type="Count", near=None)), code=1)
        self.run_it("propose", "--by", "agent")
        self.run_it("dry-run")
        self.run_it("readback", "--saved", self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m")), "--by", "agent",
                    "--host-version", VERSION)
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        text = self.run_it("report", code=1)
        self.assertRegex(text, r"\| V-1 \|.*\| NOT PROPOSED \| none \| UNVERIFIED \|")
        self.assertIn("None. One open point blocks every total", text)
        self.assertIn("No export was written", text)
        self.assertEqual(self.files("export-*"), [])

    def test_measurement_that_nobody_planned_blocks_the_total(self):
        self.measured(marks=[("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-9 | synthetic", OTHER, "50.00 m")], code=1)
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        text = self.run_it("report", code=1)
        self.assertIn("in no plan: DUCT \\| S-9", text)
        self.assertNotIn("| 33.01 |", text)

    def test_plan_that_changed_makes_the_candidates_old(self):
        self.proposed()
        shutil.copy(self.plan(asked(), asked("S-2", near=OTHER)), self.job / "plan-2.json")
        self.assertIn("run candidates again", self.run_it("propose", "--by", "agent", code=2))
        text = self.run_it("exceptions", code=1)
        self.assertIn("the plan was changed", text)
        self.assertIn("S-2: nobody has looked for it", text)

    def test_plan_that_says_something_else_after_the_measurement(self):
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        half = dict(VIEW, resolved={"ratio": 250, "read_from": "title block"}, verified=dict(VIEW["verified"], known_m=47.5))
        cases = {"the printed number is 60": self.plan(asked(printed={"kind": "schedule", "ref": "row 1", "value": 60})),
                 "leads to another line": self.plan(asked(near=OTHER)), "do_not_sum is true":
                 self.plan(asked(subject="REFERENCE | S-1 | synthetic", do_not_sum=True)),
                 "the ratio of the view is 250": self.plan(asked(printed=None), views=[half]),
                 "does not lead to it now": self.plan(asked(), views=[dict(VIEW, verified=None)]),
                 'bid_item_id is "33.02"': self.plan(asked(bid_item_id="33.02"))}
        for words, path in cases.items():
            with self.subTest(words=words):
                with contextlib.redirect_stdout(io.StringIO()):
                    takeoff.main(["candidates", str(self.job), "--plan", str(path)])
                text = self.run_it("report", code=1)
                self.assertIn(words, text)
                self.assertNotIn("| 33.01 | 50 m |", text)
        self.assertIn("corrected   S-1: bid item 33.02", self.run_it("propose", "--by", "agent"))
        text = self.run_it("report")
        self.assertIn("| 33.02 | 50 m | S-1 |", text)
        self.assertIn('without a step that says so: bid_item_id was "33.01", now "33.02"', text)
        self.assertEqual(text.count("without a step"), 1)

    def test_second_round_in_the_same_or_another_file(self):
        """Rows measured in the first round are no surprise in the second one, unless they were changed."""
        self.measured()
        self.run_it("candidates", "--plan", self.plan(asked(), asked("S-2", near=OTHER)))
        self.run_it("propose", "--by", "agent")
        self.assertRegex(self.run_it("dry-run"), "not to draw +NATIVE1")
        one, two = ("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-2 | synthetic", OTHER, "50.00 m")
        moved = ("DUCT | S-1 | synthetic", [RUN[0], [370, 200]], "47.63 m")
        self.run_it("readback", "--saved", self.saved(moved, two), "--by", "agent", "--host-version", VERSION, code=1)
        self.assertIn("it is MEASURED with 50.00 m, but the file that was read last says something else: 47.63 m",
                      self.run_it("report", code=1))
        self.run_it("readback", "--saved", self.saved(one, two), "--by", "agent", "--host-version", VERSION)
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        text = self.run_it("look", "--plan-id", "S-2", "--by", "agent")
        self.assertIn("saved-2-", text)  # the picture of the file that its number came from, not of the last one
        self.assertIn("| 33.01 | 100 m | S-1, S-2 |", self.run_it("report"))

    def second_round(self, *first):
        """S-1 was measured and looked at; S-2 waits to be drawn."""
        self.measured(marks=first, code=int(len(first) > 1))
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        self.run_it("candidates", "--plan", self.plan(asked(), asked("S-2", near=OTHER)))
        self.run_it("propose", "--by", "agent")
        self.run_it("dry-run")

    def read(self, *marks, name=None, code=0, first=1):
        file = self.saved(*marks, first=first)
        if name:
            (self.dir / name).unlink(missing_ok=True)
            file = file.rename(self.dir / name)
        self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION, code=code)

    def test_what_an_earlier_file_said_stays_open(self):
        one, two = ("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-2 | synthetic", OTHER, "50.00 m")
        self.second_round(one)
        self.read(("DUCT | S-1 | synthetic", [RUN[0], [370, 200]], "47.63 m"), code=1)
        self.read(two, name="second.pdf", first=2)  # S-1 is not in it, so nothing speaks for it
        self.run_it("look", "--plan-id", "S-2", "--by", "agent")
        text = self.run_it("report", code=1)
        self.assertIn("S-1: it is QA_CHECKED with 50.00 m, but the file that was read last says something else: 47.63 m", text)
        self.assertNotIn("| 33.01 | 100 m |", text)
        self.read(one, two, name="second.pdf")
        self.assertIn("| 33.01 | 100 m | S-1, S-2 |", self.run_it("report"))

    def test_earlier_markup_that_is_another_one_now(self):
        """Renamed by a person, or turned into a plain line: the id and the path are the same, the measurement is not."""
        one, two = ("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-2 | synthetic", OTHER, "50.00 m")
        self.second_round(one)
        self.read(("WRONG LINE - DO NOT SUM | S-1 | synthetic", RUN, "50.00 m"), two, name="second.pdf", code=1)
        self.run_it("look", "--plan-id", "S-2", "--by", "agent")
        text = self.run_it("report", code=1)
        self.assertIn('the file that was read last says something else: its subject is "WRONG LINE - DO NOT SUM', text)
        self.assertNotIn("| 33.01 |", text)
        self.read(one, two, name="second.pdf")
        self.assertIn("| 33.01 | 100 m | S-1, S-2 |", self.run_it("report"))
        file, plain = self.saved(one, two), self.dir / "plain.pdf"
        with fitz.open(file) as doc:
            xref = next(xref for xref in range(1, doc.xref_length()) if doc.xref_get_key(xref, "NM")[1] == "NATIVE1")
            for key in ("Measure", "IT", "MeasurementTypes"):
                doc.xref_set_key(xref, key, "null")
            doc.save(plain)
        self.run_it("readback", "--saved", plain, "--by", "agent", "--host-version", VERSION, code=1)
        text = self.run_it("report", code=1)
        self.assertIn("S-1: it is QA_CHECKED with 50.00 m, but the file", text)
        self.assertNotIn("| 33.01 |", text)

    def test_earlier_markup_that_is_grouped_now(self):
        """In a group a changed number is a changed number, and the same one is no news."""
        one, two = ("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-2 | synthetic", OTHER, "50.00 m")
        self.second_round(one)
        shorter = ("DUCT | S-1 | synthetic", [RUN[0], [270.0787, 200]], "30.00 m")
        for number, (first, code) in enumerate(((shorter, 1), (one, 0))):
            file, grouped = self.saved(first, two), self.dir / f"grouped-{number}.pdf"
            with fitz.open(file) as doc:
                xref = {doc.xref_get_key(xref, "NM")[1]: xref for xref in range(1, doc.xref_length())}
                doc.xref_set_key(xref["NATIVE1"], "IRT", f"{xref['NATIVE2']} 0 R")
                doc.xref_set_key(xref["NATIVE1"], "RT", "/Group")
                doc.save(grouped)
            with self.subTest(first=first):
                text = self.run_it("readback", "--saved", grouped, "--by", "agent", "--host-version", VERSION, code=code)
                self.assertNotIn("not planned", text)
                if not number:
                    self.run_it("look", "--plan-id", "S-2", "--by", "agent")
                text = self.run_it("report", code=code)
                self.assertEqual("QA_CHECKED with 50.00 m, but the file that was read last says something else: 30.00 m" in text, bool(code))
                self.assertEqual("| 33.01 | 100 m | S-1, S-2 |" in text, not code)

    def test_unplanned_measurement_of_an_earlier_file_stays_open(self):
        one, two = ("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-2 | synthetic", OTHER, "50.00 m")
        self.second_round(one, ("DUCT | S-9 | synthetic", [[100, 400], [440, 400]], "59.97 m"))
        first = json.loads((self.job / "readback-1.json").read_text(encoding="utf-8"))["file"]
        self.read(one, two, name="second.pdf")
        self.run_it("look", "--plan-id", "S-2", "--by", "agent")
        self.assertIn(f"measured in {first}, but in no plan: DUCT | S-9", self.run_it("exceptions", code=1))
        self.read(one, two, name=first)
        self.assertIn("| 33.01 | 100 m | S-1, S-2 |", self.run_it("report"))

    def test_markup_that_is_gone_from_its_file(self):
        """Gone from the file of that name: open. Not in a file of another name: a remark, each round may have its own copy."""
        self.second_round(("DUCT | S-1 | synthetic", RUN, "50.00 m"))
        first = json.loads((self.job / "readback-1.json").read_text(encoding="utf-8"))["file"]
        self.read(("DUCT | S-2 | synthetic", OTHER, "50.00 m"), name="second.pdf", first=2)
        self.assertIn("S-1: note: it is not in the file that was read last", self.run_it("exceptions", code=1))
        self.read(("DUCT | S-2 | synthetic", OTHER, "50.00 m"), name=first, first=2)
        self.assertIn(f"it is gone from {first}", self.run_it("exceptions", code=1))

    def test_file_name_in_other_capitals_is_the_same_file_where_the_system_says_so(self):
        one, two = ("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-2 | synthetic", OTHER, "50.00 m")
        self.second_round(one)
        self.read(one, two, name="marked.pdf")
        self.read(two, name="Marked.pdf", first=2)
        for rule, words in ((str.lower, "it is gone from Marked.pdf"), (str, "note: it is not in the file that was read last")):
            with self.subTest(rule=rule), mock.patch.object(takeoff, "file_key", rule):
                self.assertIn("S-1: ", text := self.run_it("exceptions", code=1))
                self.assertIn(words, text)
        self.assertEqual(takeoff.file_key("Marked.pdf") == "marked.pdf", sys.platform == "win32")

    def test_readback_that_was_deleted_is_missed(self):
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        self.run_it("report")
        (self.job / "readback-1.json").unlink()
        self.assertIn("the readback file that its number comes from is gone", self.run_it("report", code=1))

    def test_readback_that_is_missing_in_the_row_of_numbers(self):
        """No number comes from it, but it said something that was open."""
        one, more = ("DUCT | S-1 | synthetic", RUN, "50.00 m"), ("DUCT | S-9 | synthetic", OTHER, "50.00 m")
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        self.read(one, more, name="second.pdf", code=1)
        path = self.job / "readback-2.json"
        content = path.read_bytes()
        path.unlink()  # the last one: only its pictures are left
        text = self.run_it("report", code=1)
        self.assertIn("readback-2.json is not in the folder", text)
        self.assertNotIn("| 33.01 |", text)
        path.write_bytes(content)
        self.read(one, name="third.pdf")
        path.unlink()  # a gap
        text = self.run_it("report", code=1)
        self.assertIn("readback-2.json is not in the folder", text)
        self.assertNotIn("| 33.01 |", text)
        self.run_it("revise", "--pdf", self.draw_sheet("b.pdf", lines=(OTHER,)), "--revision", "B", code=1)
        self.assertNotIn("readback-2.json", self.run_it("report", code=1))  # it was about the old revision

    def test_plan_that_was_changed_in_the_folder(self):
        self.proposed(asked(), asked("V-1", "VAULT", measurement_type="Count", near=None), code=1)
        path = self.job / "plan-1.json"
        plan = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**plan, "rows": plan["rows"][:1]}), encoding="utf-8")
        self.run_it("candidates")
        text = self.run_it("report", code=1)
        self.assertIn("V-1 was in an earlier takeoff plan and is not in this one", text)
        self.assertIn("plan-1.json was changed or removed in the folder after candidates-1.json", text)

    def test_plan_that_was_refused_is_not_in_force(self):
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        text = self.run_it("candidates", "--plan", self.plan(asked(bid_item_id=3301)), code=2)
        self.assertIn("nothing was written; S-1: ", text)
        self.assertIn("| 33.01 | 50 m | S-1 |", self.run_it("report"))

    def test_row_that_left_the_plan_is_mentioned(self):
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.run_it("candidates", "--plan", self.plan(asked(), asked("V-1", "VAULT", measurement_type="Count", near=None)), code=1)
        self.run_it("candidates", "--plan", self.plan(asked()))
        self.assertIn("V-1 was in an earlier takeoff plan and is not in this one", self.run_it("report", code=1))

    def test_area_around_a_view_of_another_scale(self):
        """No side of the outline crosses the detail, and still it must not be counted at the scale of the plan."""
        detail = {"viewport": "detail", "page_index": 0, "box": [540, 140, 600, 200],
                  "resolved": {"ratio": 50, "read_from": "under the detail"},
                  "verified": {"basis": "printed size", "known_m": 0.882, "points": [[545, 150], [595, 150]]}}
        words, file = "the view detail lies inside this area", self.saved(("RESTO | R-1 | synthetic", SQUARE, "625.00 sq m", True))
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.run_it("candidates", "--plan", self.plan(area(points=None), views=[VIEW, detail]), code=1)
        self.assertIn(words, self.run_it("adopt", "--saved", file, "--by", "agent", code=2))
        self.run_it("candidates", "--plan", self.plan(area()))
        self.run_it("propose", "--by", "agent")
        self.run_it("dry-run")
        self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION)
        self.run_it("look", "--plan-id", "R-1", "--by", "agent")
        self.assertIn("| 02.01 | 625 m2 | R-1 |", self.run_it("report"))
        around = [*SQUARE, [500, 205], [605, 205], [605, 135], [500, 135]]  # past the detail on three sides
        text = self.run_it("candidates", "--plan", self.plan(area(), area("R-2", points=around, printed=None),
                                                             views=[VIEW, detail]), code=1)
        self.assertRegex(text, "NO_SCALE +R-1: no number\n +" + words)
        self.assertRegex(text, "FOUND +R-2")
        text = self.run_it("report", code=1)
        self.assertIn("R-1: the plan does not lead to it now: " + words, text)
        self.assertNotIn("| 02.01 |", text)

    def test_detail_that_was_not_renewed_after_a_revision(self):
        """The area goes around the detail. Its view still has the hash of revision A."""
        detail = {"viewport": "detail", "page_index": 0, "box": [540, 140, 600, 200], "source_sha256": takeoff.sha256(self.sheet),
                  "resolved": {"ratio": 50, "read_from": "under the detail"},
                  "verified": {"basis": "printed size", "known_m": 0.882, "points": [[545, 150], [595, 150]]}}
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.run_it("revise", "--pdf", self.draw_sheet("b.pdf", title="REVISION B"), "--revision", "B", code=1)
        text = self.run_it("candidates", "--plan", self.plan(area(), views=[VIEW, detail]), code=1)
        self.assertRegex(text, "NO_SCALE +R-1: no number\n +the views detail belong to another file")

    def test_plan_that_is_ambiguous_now(self):
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        self.run_it("candidates", "--plan", self.plan(asked(near=[[100, 230], [383.4646, 230]])), code=1)
        self.assertIn("does not lead to it now", self.run_it("report", code=1))

    def test_plan_that_gives_no_points_any_more(self):
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        self.run_it("candidates", "--plan", self.plan(asked(near=None)), code=1)
        text = self.run_it("report", code=1)
        self.assertIn("the plan does not lead to it now: the plan gives no points", text)
        self.assertNotIn("| 33.01 |", text)

    def test_printed_number_that_was_taken_out_of_the_plan_is_a_note(self):
        """The row still rests on it. A row that never had one, and got its evidence with look, is no news."""
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        words = "S-1: note: the plan gives no printed number any more, and the row still rests on 50"
        self.assertNotIn(words, self.run_it("exceptions"))
        self.run_it("candidates", "--plan", self.plan(asked(printed=None)))
        self.assertIn(words, self.run_it("exceptions"))
        self.assertIn("| 33.01 | 50 m | S-1 |", self.run_it("report"))

    def test_small_quantity_does_not_look_like_zero(self):
        self.assertEqual([takeoff.amount(value, "m") for value in (0.004, 0.5, 1, 73.398, None)],
                         ["0.004 m", "0.5 m", "1.00 m", "73.40 m", "no number"])

    def test_markup_changed_after_it_was_measured(self):
        right = self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        shorter = self.saved(("DUCT | S-1 | synthetic", [RUN[0], [370, 200]], "47.63 m"))
        for file, number in ((shorter, "47.63 m"), (self.saved(("DUCT | S-9 | synthetic", RUN, "50.00 m")), "no number")):
            text = self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION, code=1)
            self.assertRegex(text, f"QA_CHECKED +S-1: read back {number}")
            text = self.run_it("report", code=1)
            self.assertIn("it is QA_CHECKED with 50.00 m, but the file that was read last says something else", text)
            self.assertRegex(text, r"\| QA_CHECKED \| none, see the open points \| UNVERIFIED \|")
            self.assertNotIn("| 33.01 |", text)
        self.run_it("readback", "--saved", right, "--by", "agent", "--host-version", VERSION)
        text = self.run_it("report", code=1)  # S-1 agrees again; what nobody planned in the other file is still open
        self.assertIn("| 50.00 m, measured | evidence complete |", text)
        self.assertIn(f"measured in {file.name}, but in no plan: DUCT", text)
        file.unlink()
        self.run_it("readback", "--saved", shutil.copy(right, file), "--by", "agent", "--host-version", VERSION)
        self.assertIn("| 33.01 | 50 m | S-1 |", self.run_it("report"))

    def test_decision_of_a_person_is_shown_as_one_to_confirm(self):
        """A script can write it into the file. So the row itself says that it is to confirm, not only the open points below."""
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        register = self.register()
        at = register["markups"][0]["events"][-1]["at"]
        review = {"reviewer": "Fictional Estimator", "decision_ref": "SYN-1", "decided_on": at[:10]}
        register["markups"][0] = add_event(register["markups"][0], "ESTIMATOR_REVIEWED", "agent", at, review=review)
        number = len(self.files("register-*")) + 1
        (self.job / f"register-{number}.json").write_text(json.dumps(register), encoding="utf-8")
        text = self.run_it("report", code=1)
        self.assertRegex(text, r"\| HUMAN REVIEW to confirm: reviewed \| 50.00 m, measured \|")
        self.assertIn("confirm it with that person", text)
        self.assertIn("| 33.01 | 50 m | S-1 |", text)

    def test_new_revision_ends_the_old_quantities(self):
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        self.assertIn("| 33.01 | 50 m | S-1 |", self.run_it("report"))
        moved = [[100, 200], [241.7323, 200]]  # 50 mm: 25 m
        sheet = self.draw_sheet("b.pdf", lines=(moved, OTHER))
        self.assertRegex(self.run_it("revise", "--pdf", sheet, "--revision", "B", code=1), "STALE +S-1")
        text = self.run_it("report", code=1)
        self.assertIn("S-1 was in the register of revision A", text)
        self.assertNotIn("| 33.01 |", text)
        self.assertNotIn("50.00 m", text)
        self.run_it("propose", "--by", "agent", code=2)
        self.assertRegex(self.run_it("candidates", code=1), "REFUSED +S-1")
        self.run_it("candidates", "--plan", self.plan(asked("S-2", near=OTHER)))
        self.run_it("propose", "--by", "agent")
        self.run_it("dry-run")
        self.run_it("readback", "--saved", self.saved(("DUCT | S-2 | synthetic", OTHER, "50.00 m"), source=sheet), "--by", "agent",
                    "--host-version", VERSION)
        self.run_it("look", "--plan-id", "S-2", "--by", "agent")
        self.assertIn("S-1 was in the register of revision A", self.run_it("report", code=1))
        self.assertIn("| 33.01 | 50 m | S-2 |", self.run_it("report", "--dropped", "S-1"))

    def two_sheets(self, name, second):
        """The usual drawing with a second sheet behind it."""
        path = self.dir / name
        with fitz.open(self.draw_sheet("first-" + name)) as doc:
            doc.new_page(width=1000, height=700).insert_text((100, 90), second)
            doc.save(path)
        return path

    def test_file_of_an_older_revision_that_only_an_earlier_register_names(self):
        """Read on A, then the row was sent back and read from another file. The last register of A does not name the first."""
        self.sheet = self.two_sheets("a.pdf", "SECOND SHEET")
        first = self.measured()
        self.run_it("send-back", "--plan-id", "S-1", "--by", "agent", "--reason", "the other duct", code=1)
        self.run_it("candidates", "--plan", self.plan(asked(near=OTHER)))
        self.run_it("propose", "--by", "agent")
        self.run_it("dry-run")
        self.read(("DUCT | S-1 | synthetic", OTHER, "50.00 m"), first=2)
        sheet = self.two_sheets("b.pdf", "SECOND SHEET, CHANGED")  # the first one is the same, so the old file fits
        self.run_it("revise", "--pdf", sheet, "--revision", "B", code=1)
        self.run_it("candidates", "--plan", self.plan(asked()))
        self.run_it("propose", "--by", "agent")
        self.run_it("dry-run")
        self.run_it("readback", "--saved", first, "--by", "agent", "--host-version", VERSION)
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        text = self.run_it("report", code=1)
        self.assertIn("S-1: read back from a file of an earlier revision; read it again from the current one", text)
        self.assertNotIn("| 33.01 |", text)
        export = json.loads(takeoff.latest(self.job, "export").read_text(encoding="utf-8"))
        self.assertEqual((export["parts"]["statement"]["result"], export["parts"]["totals"]), ("BLOCKED", []))
        (self.job / "register-2.json").unlink()  # what it said is not known any more
        self.assertIn("register-2.json is missing, so it is not known which files were read then", self.run_it("report", code=1))

    def test_register_in_the_folder_that_no_step_knows_is_a_note(self):
        """Somebody put a copy with a step of their own beside the numbered ones."""
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        self.assertNotIn("not attached", self.run_it("report"))  # the numbered steps on the way are known
        register = self.register()
        row = register["markups"][0]
        register["markups"][0] = add_event(row, "REJECTED-REWORK", "somebody", row["events"][-1]["at"], reason="wrong duct")
        (self.job / "register-copy.json").write_text(json.dumps(register), encoding="utf-8")
        words = "register-copy.json is a register that is not attached, and it holds rows or steps that the lineage does not know"
        self.assertIn(f"job: note: {words}", self.run_it("exceptions"))
        text = self.run_it("report")
        self.assertIn(words, text)
        self.assertIn("| 33.01 | 50 m | S-1 |", text)  # the numbered ones are in force

    def test_readback_says_that_a_measured_row_contradicts_its_evidence(self):
        self.proposed(asked(printed={"kind": "schedule", "ref": "schedule, row 1", "value": 80}), code=1)
        self.run_it("dry-run")
        file = self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m"))
        text = self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION, code=1)
        self.assertRegex(text, "MEASURED +S-1: read back 50.00 m")
        self.assertRegex(text, "recorded, and still open: .*independent evidence says 80 m")
        self.assertEqual(self.statuses(), {"S-1": "MEASURED"})

    def test_what_else_is_at_the_line_is_shown(self):
        """Another way in another style, and a stretch that does not show, stop nothing. Somebody has to see them."""
        around, patch = [[150, 200], [150, 320], [350, 320], [350, 200]], fitz.Rect(230, 495, 260, 505)
        with fitz.open() as doc:
            page = doc.new_page(width=1000, height=700)
            page.draw_line((100, 500), (383.4646, 500))
            page.draw_polyline([(x, 700 - y) for x, y in around], width=0.5)
            page.draw_rect(patch, color=None, fill=(1, 1, 1))
            doc.save(self.sheet)
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        text = self.run_it("candidates", "--plan", self.plan(asked()))
        self.assertRegex(text, r"others leave it and come back, .*: 150.00,200.00 to 350.00,200.00 \(\[.*\] 0.5 pt")
        self.assertRegex(text, r"it does not show on the sheet from 1\d\d.\d pt to 1\d\d.\d pt")



class SentBackTests(JobCase):
    def test_another_line_after_a_row_was_sent_back(self):
        self.measured()
        self.run_it("send-back", "--plan-id", "S-1", "--by", "agent", "--reason", "this is the kerb", code=1)
        self.assertIn("SENT BACK", self.run_it("report", code=1))
        self.assertIn("same row again", self.run_it("propose", "--by", "agent", code=1))
        self.assertEqual(self.statuses(), {"S-1": "REJECTED-REWORK"})
        self.run_it("candidates", "--plan", self.plan(asked(near=OTHER)))
        self.run_it("propose", "--by", "agent")
        row = self.register()["markups"][0]
        self.assertEqual([event["to"] for event in row["events"]], ["AI_PROPOSED", "MEASURED", "REJECTED-REWORK", "AI_PROPOSED"])
        self.assertEqual(row["geometry"]["points"][0], [100, 260])
        self.assertNotIn("computed_quantity", row)
        self.run_it("dry-run")
        self.run_it("readback", "--saved", self.saved(("DUCT | S-1 | synthetic", OTHER, "50.00 m")), "--by", "agent",
                    "--host-version", VERSION)
        self.assertEqual(self.statuses(), {"S-1": "MEASURED"})

    def test_a_loop_that_was_sent_back_is_the_same_from_another_corner(self):
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.run_it("candidates", "--plan", self.plan(asked("F-1", near=None, printed={"kind": "schedule", "ref": "row 1", "value": 100})), code=1)
        for start in (0, 1):
            loop = [*SQUARE[start:], *SQUARE[:start], SQUARE[start]]
            file = self.saved(("DUCT | F-1 | synthetic", loop, "100.00 m"))
            text = self.run_it("adopt", "--saved", file, "--by", "agent", code=start)
            self.assertEqual("still open  F-1: the geometry is still the one that was sent back; a person has to confirm it" in text, bool(start), text)
            self.run_it("dry-run")
            self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION, code=start)
            self.run_it("look", "--plan-id", "F-1", "--by", "agent")
            if not start:
                self.run_it("send-back", "--plan-id", "F-1", "--by", "agent", "--reason", "that is the old fence", code=1)
        text = self.run_it("report", code=1)
        self.assertNotIn("| 33.01 | 100 m | F-1 |", text)
        self.assertIn("sent back: that is the old fence; the geometry is still the one that was sent back", text)

    def test_the_same_line_with_a_corrected_printed_number(self):
        """Only the number was misread. The line is the same one and was not drawn in another way."""
        self.measured()
        self.run_it("send-back", "--plan-id", "S-1", "--by", "agent", "--reason", "number misread", code=1)
        self.run_it("candidates", "--plan", self.plan(asked(printed={"kind": "schedule", "ref": "schedule, row 1", "value": 50.2})))
        text = self.run_it("propose", "--by", "agent", code=1)
        self.assertIn("still open  S-1: the geometry is still the one that was sent back; a person has to confirm it", text)

    def test_a_decision_on_another_line_does_not_settle_what_was_sent_back(self):
        """The gas main was sent back on A, a person decided on the right line. The uncorrected plan leads to the main again on B."""
        self.measured()
        self.run_it("send-back", "--plan-id", "S-1", "--by", "agent", "--reason", "that is the gas main", code=1)
        sheet = self.draw_sheet("b.pdf", title="REVISION B")
        for near, source, code in ((OTHER, self.sheet, 1), (RUN, sheet, 1)):
            if source is sheet:
                self.run_it("revise", "--pdf", sheet, "--revision", "B", code=1)
            self.run_it("candidates", "--plan", self.plan(asked(near=near)))
            self.run_it("propose", "--by", "agent")
            self.run_it("dry-run")
            self.run_it("readback", "--saved", self.saved(("DUCT | S-1 | synthetic", near, "50.00 m"), source=source), "--by", "agent",
                        "--host-version", VERSION)
            self.run_it("look", "--plan-id", "S-1", "--by", "agent")
            if source is self.sheet:
                review = {"reviewer": "Fictional Estimator", "decision_ref": "SYN-1", "decided_on": takeoff.now()[:10]}
                job, register = takeoff.Job(self.job), self.register()
                register["markups"][0] = add_event(register["markups"][0], "ESTIMATOR_REVIEWED", "agent", takeoff.now(), review=review)
                job.keep(register)
        text = self.run_it("report", code=code)
        self.assertIn("- S-1: on revision A it was sent back: that is the gas main; this is still that line", text)

    def test_what_was_sent_back_is_not_forgotten_on_the_next_revision(self):
        """The same wrong line is proposed again from the uncorrected plan. Another line only gets a note."""
        self.measured()
        self.run_it("send-back", "--plan-id", "S-1", "--by", "agent", "--reason", "that is the gas main", code=1)
        sheet = self.draw_sheet("b.pdf", title="REVISION B")
        self.assertRegex(self.run_it("revise", "--pdf", sheet, "--revision", "B", code=1),
                         "STALE +S-1: .*it was sent back on revision A: that is the gas main")
        clicked = [RUN[0], [240, 200], RUN[1]]
        for number, (near, drawn, code) in enumerate(((RUN, clicked, 1), (OTHER, OTHER, 0)), 1):
            with self.subTest(near=near):
                self.run_it("candidates", "--plan", self.plan(asked(near=near)))
                self.run_it("propose", "--by", "agent")
                self.run_it("dry-run")
                self.run_it("readback", "--saved", self.saved(("DUCT | S-1 | synthetic", drawn, "50.00 m"), source=sheet, first=number),
                            "--by", "agent", "--host-version", VERSION)
                self.run_it("look", "--plan-id", "S-1", "--by", "agent")
                text = self.run_it("report", code=code)
                self.assertIn(("- " if code else "note: ") + "S-1: on revision A it was sent back: that is the gas main; ", text)
                self.assertEqual("| 33.01 | 50 m | S-1 |" in text, not code)
                export = json.loads(takeoff.latest(self.job, "export").read_text(encoding="utf-8")) if not code else {}
                self.assertNotIn("gas main", json.dumps(export))  # a reason stays in the register
            if code:
                self.run_it("send-back", "--plan-id", "S-1", "--by", "agent", "--reason", "still the gas main", code=1)

    def test_changed_plan_does_not_exchange_a_proposal_quietly(self):
        self.proposed()
        self.run_it("candidates", "--plan", self.plan(asked(near=OTHER)))
        before = self.files("register-*")
        self.assertIn("nothing was written", self.run_it("propose", "--by", "agent", code=2))
        self.assertEqual(self.files("register-*"), before)


class BrokenAndEditedTests(JobCase):
    def test_run_broken_between_register_and_lineage(self):
        self.proposed()
        takeoff.latest(self.job, "lineage").unlink()  # the register was written, the run ended there
        self.assertIn("proposed before", self.run_it("propose", "--by", "agent"))
        self.assertEqual((self.files("register-*"), len(self.files("lineage-*"))), (["register-1.json"], 2))
        self.assertEqual(len(self.register()["markups"]), 1)

    def test_run_broken_at_any_new_file_can_be_repeated(self):
        self.proposed()
        self.run_it("dry-run")
        file, real = self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m")), takeoff.write_new
        for broken_at in ("readback", "register", "lineage"):
            def broken(path, text):
                if Path(path).name.startswith(broken_at):
                    raise OSError("the disk is full")
                real(path, text)
            with self.subTest(broken_at=broken_at), mock.patch.object(takeoff, "write_new", broken):
                self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION, code=2)
        self.run_it("readback", "--saved", file, "--by", "agent", "--host-version", VERSION)
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        self.assertIn("| 33.01 | 50 m | S-1 |", self.run_it("report"))

    def test_revision_that_was_broken_off_is_open(self):
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")
        sheet, real = self.draw_sheet("b.pdf", lines=(OTHER,)), takeoff.write_new

        def broken(path, text):
            if Path(path).name.startswith("lineage"):
                raise OSError("the disk is full")
            real(path, text)
        with mock.patch.object(takeoff, "write_new", broken):
            self.run_it("revise", "--pdf", sheet, "--revision", "B", code=2)
        text = self.run_it("report", code=1)
        self.assertIn("drawing-2.pdf is in the folder, but no revision belongs to it", text)
        self.assertNotIn("| 33.01 |", text)
        self.run_it("revise", "--pdf", sheet, "--revision", "B", code=1)
        self.assertNotIn("drawing-2.pdf", self.run_it("report", code=1))

    def test_changed_files_are_refused(self):
        self.measured()
        for name in ("drawing-1.pdf", "register-1.json"):
            content = (self.job / name).read_bytes()
            (self.job / name).write_bytes(content + b"\n")
            with self.subTest(name=name):
                self.run_it("report", code=2)
            (self.job / name).write_bytes(content)
        register = self.register()
        register["markups"][0]["events"].pop()
        (self.job / "register-3.json").write_text(json.dumps(register), encoding="utf-8")
        self.assertIn("does not follow", self.run_it("report", code=2))
        (self.job / "register-3.json").unlink()
        path = takeoff.latest(self.job, "candidates")
        path.write_text(path.read_text(encoding="utf-8").replace("383.4646", "390"), encoding="utf-8")
        self.assertIn("edited", self.run_it("propose", "--by", "agent", code=2))

    def test_look_needs_the_picture_of_this_markup(self):
        self.proposed()
        self.assertIn("only a MEASURED row", self.run_it("look", "--plan-id", "S-1", "--by", "agent", code=2))
        self.run_it("dry-run")
        self.run_it("readback", "--saved", self.saved(("DUCT | S-1 | synthetic", RUN, "50.00 m")), "--by", "agent",
                    "--host-version", VERSION)
        picture = self.job / self.files("saved-*.png")[0]
        content = picture.read_bytes()
        picture.write_bytes(content[:-1])
        self.assertIn("gone or was changed", self.run_it("look", "--plan-id", "S-1", "--by", "agent", code=2))
        picture.write_bytes(content)
        for words in (["--value", "50"], ["--evidence", "schedule", "--ref", "row 1", "--value", "nan"]):
            self.run_it("look", "--plan-id", "S-1", "--by", "agent", *words, code=2)
        self.run_it("look", "--plan-id", "S-1", "--by", "agent")

    def test_folder_and_plan_are_checked_first(self):
        self.assertIn("no job folder", self.run_it("report", code=2))
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        self.assertIn("not empty", self.run_it("start", "--pdf", self.sheet, "--revision", "A", code=2))
        self.assertIn("--plan", self.run_it("candidates", code=2))
        wrong = {
            "each one once": [asked(), asked()], "with the same plan_id": [asked(subject="DUCT | S-2 | x")],
            "true or false": [asked(do_not_sum="no")], "for a length only": [area(points=None, near=RUN)],
            "not together": [asked(points=RUN)], "measurement_type": [asked(measurement_type="Depth")],
            "counted from zero": [asked(page_index=-1)], "may have": [asked(cutout=5)], "at least one row": [],
            "a list of x, y": [asked(near=None, points=[[1, "2"]])], "added later": [asked(subject="DUCT | S-1 | OP-0123456789AB")]}
        for words, rows in wrong.items():
            with self.subTest(words=words):
                self.assertIn(words, self.run_it("candidates", "--plan", self.plan(*rows), code=2))
        self.assertEqual(self.files("plan-*"), [])
        self.assertIn("has no page_index 7", self.run_it("candidates", "--plan", self.plan(asked(page_index=7)), code=1))

    def test_line_without_a_usable_scale_is_not_proposed(self):
        self.run_it("start", "--pdf", self.sheet, "--revision", "A")
        untested = {key: value for key, value in VIEW.items() if key != "verified"}
        for number, views in enumerate(([untested], [dict(VIEW, box=[50, 220, 950, 650])], None)):
            changes = {"views": views} if views else {}
            path = self.plan(asked(), area(), **changes)
            if not views:
                path.write_text(json.dumps({"schema_version": 1, "rows": [asked(), area()]}), encoding="utf-8")
            with self.subTest(number=number):
                text = self.run_it("candidates", "--plan", path, code=1)
                self.assertRegex(text, "NO_SCALE +S-1: no number")
                self.assertRegex(text, "NO_SCALE +R-1: no number")
                self.run_it("propose", "--by", "agent", code=2)

    def test_report_and_export_hold_no_path_of_this_computer(self):
        self.measured()
        self.run_it("look", "--plan-id", "S-1", "--by", "Somebody Fictional")
        self.run_it("report")
        for path in (takeoff.latest(self.job, "report", ".md"), takeoff.latest(self.job, "export")):
            text = path.read_text(encoding="utf-8")
            for word in (self.dir.name, "Users", ":\\", "Somebody"):
                self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
