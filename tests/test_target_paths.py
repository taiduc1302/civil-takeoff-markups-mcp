"""Choosing a whole line of a saved sheet: several segments, curves, neighbours, frames and views.

Every drawing is written as PDF operators in PDF user space (y up) and saved; the tool sees only the
file. The expected points and lengths are the numbers in those operators, or arithmetic done here.
"""
import contextlib
import functools
import io
import itertools
import json
import math
import random
import re
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import target_paths  # noqa: E402
from markup_register import add_event, check, proposal_key, row_errors  # noqa: E402
from target_paths import (GAP, JOIN, Near, Sheet, TargetRefusal, _nearest, choose_path, list_lines, main, nearby_text, preview_length, preview_path,  # noqa: E402
                          printed_ratios, proposed_row, scale_notes, to_reader, to_user_space, whole_lines)
from vector_readback import flat_curve, inspect_pdf  # noqa: E402

SHEET = ROOT / "examples" / "synthetic_sheet.pdf"
M = 72 / 25.4  # points per millimetre on paper


def text(x, y, words, size=8):
    return f" BT /F0 {size} Tf {x} {y} Td ({words}) Tj ET "


def way(*points):
    """Operators that draw one line over these points."""
    return " " + " ".join(f"{x} {y} {'l' if n else 'm'}" for n, (x, y) in enumerate(points)) + " S "


def pairs(*points):
    """The same line as pairs of m and l without the S: the pen is lifted after every segment, inside one drawing object."""
    return " " + " ".join(f"{a} {b} m {c} {d} l" for (a, b), (c, d) in zip(points, points[1:])) + " "


def ring(start, end, r=16, ends=None):
    """Operators of one stroke: from start to end, there once around a circle that lies behind the end, and on to a third point."""
    (x, y), k = end, 0.5523 * r
    corners = [(0, 0), (r, r), (2 * r, 0), (r, -r), (0, 0)]
    pulls = [(0, k), (k, 0), (0, -k), (-k, 0), (0, k)]
    arcs = " ".join(f"{x + p + u} {y + q + v} {x + s - w} {y + t - z} {x + s} {y + t} c"
                    for (p, q), (s, t), (u, v), (w, z) in zip(corners, corners[1:], pulls, pulls[1:]))
    return f" {start[0]} {start[1]} m {x} {y} l {arcs} " + (f"{ends[0]} {ends[1]} l S " if ends else "S ")


def length(points):
    return sum(math.hypot(u - x, v - y) for (x, y), (u, v) in zip(points, points[1:]))


@functools.lru_cache(maxsize=None)
def repository_sheet():
    return inspect_pdf(SHEET)


class PathCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def save(self, content, name="sheet.pdf", keys=(), size=(600, 400), image=None, more_pages=()):
        """more_pages: the keys of further pages that show the same content."""
        path = Path(self.tmp.name) / name
        doc = fitz.open()
        page = doc.new_page(width=size[0], height=size[1])
        if image:
            pixels = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 60, 40))
            pixels.clear_with(200)
            page.insert_image(fitz.Rect(image), pixmap=pixels)
            before = b"".join(doc.xref_stream(x) for x in page.get_contents())
        else:
            before = b""
        stream = doc.get_new_xref()
        doc.update_object(stream, "<<>>")
        doc.update_stream(stream, before + b"\n" + content.encode())
        if not image:
            doc.xref_set_key(page.xref, "Resources", "<</Font<</F0<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>>>"
                                                     "/ExtGState<</CLEAR<</CA 0>>/PALE<</CA 0.35>>>>>>")
        resources = doc.xref_get_key(page.xref, "Resources")[1]
        for page_keys in (keys, *more_pages):
            page = page if page_keys is keys else doc.new_page(width=size[0], height=size[1])
            page.set_contents(stream)
            for key, value in (("Resources", resources), *page_keys):
                doc.xref_set_key(page.xref, key, value)
        doc.save(path)
        doc.close()
        return path

    SEEN = {}  # what was read from a drawing, so that several tests can use one saved file

    def report(self, content, name="sheet.pdf", **how):
        key = content, repr(how)
        if key not in self.SEEN:
            self.SEEN[key] = inspect_pdf(self.save(content, name, **how))
        return self.SEEN[key]

    def refused(self, words, report, near, **how):
        with self.assertRaisesRegex(TargetRefusal, words) as caught:
            choose_path(report, near, **how)
        return caught.exception

    def assertPoints(self, found, expected, within=0.001):
        self.assertEqual(len(found), len(expected), found)
        for p, q in zip(found, expected):
            self.assertLessEqual(math.dist(p, q), within, (found, expected))


BEND = [(50, 50), (200, 50), (260, 130), (260, 300)]  # 150 + 100 + 170 = 420 pt


class JoinTests(PathCase):
    def test_line_of_several_segments_drawn_at_once_or_piece_by_piece(self):
        at_once = way(*BEND)
        pieces = "".join(way(*ends) for ends in zip(BEND, BEND[1:]))
        mixed = way(BEND[2], BEND[1], BEND[0]) + way(BEND[3], BEND[2])  # the ends meet, the directions do not
        other = way((50, 60), (200, 60), (250, 130), (250, 300))
        for name, content in (("at once", at_once), ("pieces", pieces), ("mixed", mixed),
                              ("point repeated", way(BEND[0], BEND[1], BEND[1], *BEND[2:]))):
            for near in ([BEND[0], BEND[-1]], [BEND[-1], BEND[0]]):
                with self.subTest(name, near=near):
                    found = choose_path(self.report(content + other), near)
                    self.assertAlmostEqual(found["length_pt"], 420, places=3)
                    self.assertPoints(found["points"], BEND if near[0] == BEND[0] else BEND[::-1])
                    self.assertEqual((found["status"], found["part_of_a_longer_line"]), ("AI_PROPOSED", False))

    def test_one_line_has_one_hash_from_either_end(self):
        report = self.report(way(*BEND) + way((50, 60), (200, 60)))
        hashes = {choose_path(report, near)["geometry_hash"] for near in (BEND, BEND[::-1], [BEND[0], BEND[-1]])}
        self.assertEqual(len(hashes), 1)
        self.assertNotIn(choose_path(report, [(50, 60), (200, 60)])["geometry_hash"], hashes)

    def test_at_a_branch_nobody_guesses(self):
        """Three lines of one style meet. No way over the branch is offered, whichever two ends are asked for."""
        ends = [(50, 200), (400, 200), (225, 350)]
        report = self.report("".join(way(end, (225, 200)) for end in ends))
        for pair, words in zip(itertools.combinations(ends, 2), ("places where more of them meet: 1", "0 fit", "0 fit")):
            with self.subTest(pair=pair):
                self.refused(words, report, pair)
        self.assertAlmostEqual(choose_path(report, [ends[0], (225, 200)])["length_pt"], 175, places=3)

    def test_two_lines_that_meet_on_a_third_one_are_not_joined(self):
        """A third line of the same style runs through the joint, so there are three ways on."""
        two = way((50, 200), (225, 200)) + way((225, 200), (400, 260))
        third = self.report(two + way((225, 100), (225, 300)))
        self.refused("places where more of them meet: 1, the sharpest turn there 19 degrees", third, [(50, 200), (400, 260)])
        self.refused("0 fit. On the way to point 2 a line ends at 400.00,260.00", third, [(50, 200), (225, 300)])  # a turn of 90 degrees
        other_style = " q 0.3 w " + way((225, 100), (225, 300)) + " Q "
        found = choose_path(self.report(two + other_style), [(50, 200), (400, 260)])
        self.assertAlmostEqual(found["length_pt"], 175 + math.hypot(175, 60), places=3)

    def test_a_line_that_runs_straight_through_a_crossing_goes_on(self):
        report = self.report(way((50, 200), (400, 200)) + way((225, 100), (225, 300)))
        self.assertAlmostEqual(choose_path(report, [(50, 200), (400, 200)])["length_pt"], 350, places=3)
        self.refused("0 fit", report, [(50, 200), (225, 300)])

    def test_the_order_in_the_file_does_not_decide_at_a_branch(self):
        """Two ways lead from one end to the other: straight on, 400 pt, and around, 640 pt. All of it is one drawing object."""
        a, j, up, down, k, b = (50, 200), (150, 200), (150, 320), (350, 320), (350, 200), (450, 200)
        around, straight = pairs(j, up, down, k), pairs(j, k)
        for order in ((around, straight, pairs(k, b)), (straight, around, pairs(k, b)), (around, pairs(k, b), straight),
                      (straight, pairs(k, b), around)):
            with self.subTest(order=order):
                report = self.report(pairs(a, j) + "".join(order) + "S")
                self.refused("places where more of them meet: 2", report, [a, b])
                self.assertEqual([choose_path(report, near)["length_pt"] for near in ([a, (250, 200), b], [a, j, (250, 320), k, b])], [400, 640])
                found = choose_path(report, [a, j, k, b])  # nobody who means the long way around leaves out its corners
                self.assertEqual((found["length_pt"], [doubt[:27] for doubt in found["doubts"]]),
                                 (400, ["it is put together from 3 l", "it is not the only way: oth"]))
        near_by = pairs(a, j) + pairs(j, (150, 240), (350, 240), k) + pairs(j, k) + pairs(k, b) + "S"
        self.refused("0 fit. 2 ways lead from point to point over nodes and gaps, 400.0, 480.0 pt long", self.report(near_by), [a, j, k, b])
        tee = pairs((50, 200), (225, 200)) + pairs((225, 200), (225, 350)) + pairs((225, 200), (400, 200)) + "S"
        self.refused("0 fit", self.report(tee), [(50, 200), (225, 350)])

    def test_a_lifted_pen_without_a_branch_does_not_end_the_line(self):
        content = pairs(*BEND) + "S"
        found = choose_path(self.report(content), [BEND[0], BEND[-1]])
        self.assertAlmostEqual(found["length_pt"], 420, places=3)
        self.assertEqual(found["drawing_objects"], [0])
        turned = "q 0.5 0 0 0.5 0 0 cm" + pairs(*[(2 * x, 2 * y) for x, y in BEND]) + "S Q"
        self.assertAlmostEqual(choose_path(self.report(turned), [BEND[0], BEND[-1]])["length_pt"], 420, places=3)

    def test_another_way_between_two_points_of_the_line_is_named(self):
        a, j, up, down, k, b = (50, 200), (150, 200), (150, 320), (350, 320), (350, 200), (450, 200)
        report = self.report(way(a, j) + way(j, up, down, k) + way(k, b) + " 0.7 w" + way(j, k) + way((250, 320), (250, 380)))
        found = choose_path(report, [a, b])
        self.assertAlmostEqual(found["length_pt"], 640, places=3)
        self.assertEqual([(line["style"]["width"], line["length_pt"]) for line in found["other_ways"]], [(0.7, 200)])

    def test_how_the_strokes_were_written_does_not_decide_at_a_branch(self):
        """The same lines on the sheet, 400 pt straight on or 640 pt around, one of them in one stroke with both ends."""
        a, j, up, down, k, b = (50, 200), (150, 200), (150, 320), (350, 320), (350, 200), (450, 200)
        m, lateral = (250, 200), way((250, 200), (250, 100))
        straight, around = way(a, j, k, b), way(a, j, up, down, k, b)
        cases = {
            "straight in one stroke": straight + way(j, up, down, k),
            "straight in one stroke without a corner at the branches": way(a, b) + way(j, up, down, k),
            "around in one stroke": around + way(j, k),
            "around in one stroke, the other way in two": around + way(j, m) + way(m, k) + lateral,
            "around in one stroke, the other way over a corner of another line": around + way(j, m, (250, 100)) + way(m, k),
            "around in one stroke, the other way is an outline": around + " 150 150 200 50 re S",
        }
        for name, content in cases.items():
            with self.subTest(name):
                self.refused("not the only way: .* from 150.00,200.00 to (350|150).00,200.00", self.report(content), [a, b])
        with self.subTest("a loop in one stroke that meets itself"):
            self.refused("comes back to 150.00,200.00 after a loop of", self.report(way(a, j, up, (100, 320), j, b)), [a, b])
        for name, between, expected in (("straight in one stroke", (250, 200), 400), ("around in one stroke", (250, 320), 640),
                                        ("around in one stroke, the other way in two", (250, 320), 640)):
            with self.subTest(name, between=between):
                found = choose_path(self.report(cases[name]), [a, between, b])
                self.assertAlmostEqual(found["length_pt"], expected, places=3)
                self.assertEqual([(line["leaves_at"], line["comes_back_at"]) for line in found["other_ways"]], [([150, 200], [350, 200])])
        with self.subTest("a point where the two ways meet decides nothing"):
            found = choose_path(self.report(cases["straight in one stroke"]), [a, j, b])
            self.assertEqual(found["length_pt"], 400)
            self.assertRegex(found["doubts"][0], "^it is not the only way: .* from 150.00,200.00 to 350.00,200.00")
        with self.subTest("a part: straight on from (250, 320), or back and over the short way"):
            self.refused("not the only way", self.report(cases["around in one stroke"]), [(250, 320), b], part=True)

    def test_another_way_that_changes_its_width_at_a_lateral(self):
        """400 pt straight on with two widths, or 640 pt around in one stroke. The lateral ends where the width changes."""
        a, j, m, k, b = (50, 200), (150, 200), (250, 200), (350, 200), (450, 200)
        around = way(a, j, (150, 320), (450, 320), b)
        for name, content, back in (("at the end", around + way(j, m) + " 1.5 w" + way(m, b), "450"),
                                    ("only the second piece has its style", way(a, j, (150, 320), (350, 320), k, b)
                                     + way(m, k) + " 1.5 w" + way(j, m), "350"),
                                    ("a detour that comes back before the end", way(a, j, (150, 320), (350, 320), k, b)
                                     + way(j, m) + " 1.5 w" + way(m, k) + way(m, (250, 100)), "350")):
            with self.subTest(name):
                self.refused(f"not the only way: .* from 150.00,200.00 to {back}.00,200.00", self.report(content), [a, b])
        found = choose_path(self.report(around + " 1.5 w" + way(j, m) + " 2 w" + way(m, b)), [a, b])
        self.assertEqual([(line["leaves_at"], line["comes_back_at"], line["style"]["width"], line["other_widths"])
                          for line in found["other_ways"]], [([150, 200], [450, 200], 1.5, [2])])

    def test_another_way_whose_pieces_do_not_meet_end_to_end(self):
        """400 pt straight on with two widths, or 640 pt around in one stroke. The end of one piece lies in the middle of the other."""
        a, j, b = (50, 200), (150, 200), (450, 200)
        around, thick = way(a, j, (150, 320), (450, 320), b), " 1.5 w"
        for name, content in (("2 pt over each other", way(j, (251, 200)) + thick + way((249, 200), b)),
                              ("0.2 pt over each other", way(j, (250.1, 200)) + thick + way((249.9, 200), b)),
                              ("the main begins long before", way(j, (250, 200)) + thick + way((180, 200), b)),
                              ("from the side", way(j, (250, 120)) + thick + way((250, 60), (250, 160), b)),
                              ("a corner in the middle", way(j, (250, 120), (260, 60)) + thick + way((230, 120), (270, 120), b))):
            with self.subTest(name):
                self.refused("not the only way: .* from 150.00,200.00 to 450.00,200.00", self.report(around + content), [a, b])
        with self.subTest("between the same two ends"):
            content = way(a, (50, 320), (450, 320), b) + " 0.7 w" + way(a, (251, 200)) + thick + way((249, 200), b)
            self.refused("others that meet end to end come past all points", self.report(content), [a, b])
        with self.subTest("laterals that end on a property line are no way"):
            content = way(a, b) + way(j, (150, 320)) + way((350, 200), (350, 320)) + " 0.3 w" + way((60, 320), (440, 320))
            self.assertEqual(choose_path(self.report(content), [a, b])["length_pt"], 400)

    def test_another_way_that_starts_within_the_tolerance_of_a_point(self):
        """Both ways fit what was asked for: 640 pt around in one stroke, 400 pt straight on from a little beside the start."""
        a, k, b = (50, 200), (350, 200), (450, 200)
        around = way(a, (50, 320), (350, 320), k, b)
        for beside in (50.1, 50.5, 50.9):
            for points in ([a, b], [b, a]):
                with self.subTest(beside=beside, points=points):
                    self.refused("not the only way: .* 50.00,200.00", self.report(around + way((beside, 200), k)), points)
        found = choose_path(self.report(around + " 2 w" + way((50.5, 200), k)), [a, b])  # another style is named, as elsewhere
        self.assertEqual([(line["leaves_at"], line["comes_back_at"]) for line in found["other_ways"]], [([50, 200], [350, 200])])
        for name, content in (("1.2 pt beside it", way((51.2, 200), k)), ("a tick at the start", way((40, 200.5), (50, 200.5)))):
            with self.subTest(name):
                self.assertEqual(choose_path(self.report(around + content), [a, b])["length_pt"], 640)

    def test_another_way_that_the_chosen_one_crosses(self):
        """The detour goes up, down over the straight way and up again, 800 pt; the straight way has 400 pt."""
        a, j, k, b = (50, 200), (150, 200), (350, 200), (450, 200)
        for x in (250, 240, 200, 300):  # 250 is the middle of the straight way
            with self.subTest(x=x):
                content = way(a, j, (150, 300), (x, 300), (x, 100), (350, 100), k, b) + way(j, k)
                self.refused("not the only way: .* from 150.00,200.00 to 350.00,200.00", self.report(content), [a, b])

    def test_small_symbols_on_the_line_are_no_other_way(self):
        """Diamonds whose corners lie on the line, as for a valve. A larger outline, or one that something hangs on, still counts."""
        def diamond(x, half=6):
            return f" {x - half} 200 m {x} {200 + half} l {x + half} 200 l {x} {200 - half} l h S "
        a, b = (50, 200), (450, 200)
        for name, content in (("its style", "".join(map(diamond, (120, 200, 280, 360)))),
                              ("thinner", " 0.3 w" + "".join(diamond(x) for x in range(70, 430, 20)))):
            with self.subTest(name):
                found = choose_path(self.report(way(a, b) + content), [a, b])
                self.assertEqual((found["length_pt"], found["other_ways"]), (400, []))
        for name, content in (("one side on the line", " 194 200 12 8 re S 294 200 m 306 200 l 300 210 l h S"),
                              ("two that touch", diamond(194) + diamond(206))):
            with self.subTest(name):
                found = choose_path(self.report(way(a, b) + content), [a, b])
                self.assertEqual((found["length_pt"], found["other_ways"]), (400, []))
        for name, content in (("larger, one side on the line", " 194 200 21 8 re S"), ("larger", diamond(200, 11)), ("a way over the symbol", diamond(200) + way((200, 206), (200, 300), (350, 300), (350, 200)))):
            with self.subTest(name):
                self.refused("not the only way", self.report(way(a, b) + content), [a, b])

    def test_symbols_where_the_main_runs_on_or_a_lead_joins_are_no_other_way(self):
        """A main from manhole to manhole, or valve to valve. Between two places at one symbol there is no way of its own."""
        def circle(x, y=200, r=5):
            k, corners = 0.5523 * r, [(1, 0), (0, 1), (-1, 0), (0, -1), (1, 0)]
            arcs = (f"{x + r * a - k * b} {y + r * b + k * a} {x + r * c + k * d} {y + r * d - k * c} {x + r * c} {y + r * d} c"
                    for (a, b), (c, d) in zip(corners, corners[1:]))
            return f" {x + r} {y} m " + " ".join(arcs) + " S "

        def diamond(x, y=200):
            return way((x + 4, y), (x, y + 4), (x - 4, y), (x, y - 4), (x + 4, y))
        a, b, c, d = (50, 200), (200, 200), (400, 200), (550, 200)
        main, leads = way(a, b, c, d), way(b, (200, 140)) + way(c, (400, 140))
        for symbol in (circle, diamond):
            for style in (" 0.5 w", ""):  # also in the style of the main
                symbols = style + "".join(symbol(x) for x in (50, 200, 400, 550))
                for name, content, ends, part in (("a part", main, (b, c), True), ("a part up to the end", main, (c, d), True),
                                                  ("runs", way(a, b) + way(b, c) + way(c, d) + leads, (b, c), False),
                                                  ("a lead", main + leads, (a, d), False)):
                    with self.subTest(name, symbol=symbol.__name__, style=style):
                        found = choose_path(self.report("1.2 w" + content + symbols), ends, part=part)
                        self.assertEqual((found["length_pt"], found["other_ways"]), (ends[1][0] - ends[0][0], []))
        with self.subTest("a detour from symbol to symbol"):
            self.refused("not the only way", self.report("1.2 w" + main + way(b, (200, 300), (400, 300), c) + " 0.5 w" + circle(200)
                                                         + circle(400)), [a, d])
        with self.subTest("a loop that comes back to the symbol"):
            loop = way(a, b, (200, 300), (150, 300), b, d)
            self.refused("comes back to 200.00,200.00 after a loop of", self.report("1.2 w" + loop + " 0.5 w" + circle(200)), [a, d])

    def test_a_lateral_beside_others_that_end_on_the_same_line(self):
        """From the main to the property line, 120 pt; back over the main, the next lateral and the property line it is 320 pt."""
        a, b, laterals = (50, 200), (550, 200), [way((x, 200), (x, 320)) for x in (100, 200, 300)]
        line = " 0.35 w" + way((20, 320), (580, 320))
        for name, content in (("the main in one piece", way(a, b)), ("in pieces", "".join(way((x, 200), (y, 200)) for x, y in
                                                                                        ((50, 100), (100, 200), (200, 300), (300, 550)))),
                              ("the main ends there, with a second lead", way((200, 200), b) + way((200, 200), (180, 140))), ("a bend at the lateral", way((50, 150), (200, 200), b))):
            for end in (320, 320.4):  # a little too long
                with self.subTest(name, end=end):
                    content_ = content + "".join([laterals[0], way((200, 200), (200, end)), laterals[2]]) + line
                    found = choose_path(self.report("1.2 w" + content_), [(200, 200), (200, end)])
                    self.assertAlmostEqual(found["length_pt"], end - 200, places=3)
                    self.assertLessEqual(len(found["other_ways"]), 1)
        with self.subTest("another way over two lines that run on beyond the points is named"):
            content = way((20, 200), (300, 200)) + " 1.5 w" + way((300, 100), (300, 380)) + " 0.7 w" + way((100, 200), (100, 320), (300, 320))
            found = choose_path(self.report("1.2 w" + content), [(100, 200), (300, 320)])
            self.assertEqual([(line["leaves_at"], line["comes_back_at"]) for line in found["other_ways"]], [([100, 200], [300, 320])])

    def test_hatching_at_the_line_is_no_other_way(self):
        """An edge along a patch with 45 degree hatch, whole or in part; the lines at the end of the patch in several styles."""
        def hatch(step, x0=200, x1=400, y0=200, y1=260, first=None):
            found = ""
            for c in range(x0 - (y1 - y0) + (step // 2 if first is None else first), x1, step):  # x = c + (y - y0)
                low, high = max(c, x0), min(c + y1 - y0, x1)
                found += way((low, y0 + low - c), (high, y0 + high - c))
            return " 0.18 w" + found
        edges, cuts = way((50, 200), (550, 200)) + way((50, 260), (550, 260)), way((200, 200), (200, 260)) + way((400, 200), (400, 260))
        for step in (4, 12, 20):
            for name, content, ends in (
                    ("a part of the edge", edges + " 0.5 w" + cuts, [(200, 200), (400, 200)]),
                    ("the whole edge", edges + " 0.5 w" + cuts, [(50, 200), (550, 200)]),
                    ("the end of the patch", edges + " 0.5 w" + cuts, [(400, 200), (400, 260)]),
                    ("match lines", way((200, 200), (400, 200)) + way((200, 260), (400, 260)) + " 1 w" + way((200, 150), (200, 320))
                     + way((400, 150), (400, 320)), [(200, 200), (400, 200)]),
                    ("the outline in one stroke, one side", way((200, 260), (200, 200), (400, 200), (400, 260)), [(200, 200), (400, 200)]),
                    ("the edge of a side street", way((50, 200), (550, 200)) + way((400, 200), (400, 260)), [(50, 200), (550, 200)])):
                with self.subTest(name, step=step):
                    found = choose_path(self.report(" 0.7 w" + content + hatch(step)), ends, part=True)
                    self.assertAlmostEqual(found["length_pt"], length(ends), places=3)
                    self.assertEqual(found["other_ways"], [])
        for step in (4, 20):
            with self.subTest("one of the lines ends in the corner of the patch", step=step):
                found = choose_path(self.report(" 0.7 w" + edges + " 0.5 w" + cuts + hatch(step, first=0)), [(200, 200), (400, 200)], part=True)
                self.assertEqual([(line["leaves_at"], line["comes_back_at"]) for line in found["other_ways"]], [([340, 200], [400, 200])])
                content = way((200, 200), (400, 200)) + way((200, 260), (400, 260)) + " 1 w" + way((200, 150), (200, 320)) + way((400, 150), (400, 320))
                found = choose_path(self.report(" 0.7 w" + content + hatch(step, first=0)), [(200, 200), (400, 200)])
                self.assertEqual(found["other_ways"], [])
        with self.subTest("one line at the corner of the patch is named, and stops nothing"):
            found = choose_path(self.report(" 0.7 w" + edges + " 0.5 w" + cuts + " 0.18 w" + way((380, 200), (400, 220))),
                                [(200, 200), (400, 200)], part=True)
            self.assertEqual([(line["leaves_at"], line["comes_back_at"]) for line in found["other_ways"]], [([380, 200], [400, 200])])

    def test_what_leads_nowhere_else_is_no_other_way(self):
        """Laterals, a crossing, a line drawn over a part of the chosen one, and a second duct in the same trench."""
        a, b, j, k = (50, 200), (450, 200), (150, 200), (320, 200)
        for name, content in (("laterals", way(j, (150, 320)) + way(k, (320, 320)) + way((320, 100), k)),
                              ("crossings", way((100, 100), (100, 320), (300, 320), (300, 100))),
                              ("drawn twice", way(j, k)), ("the same trench", way((150, 320), j, k, (320, 320)))):
            with self.subTest(name):
                found = choose_path(self.report(way(a, b) + content), [a, b])
                self.assertEqual((found["length_pt"], found["other_ways"]), (400, []))

    def test_another_style_is_not_joined(self):
        for style in ("1 0 0 RG", "0.5 w", "[5 3] 0 d", "/PALE gs"):
            with self.subTest(style=style):
                report = self.report(way((50, 200), (225, 200)) + f" q {style} " + way((225, 200), (400, 200)) + " Q ")
                self.refused("0 fit", report, [(50, 200), (400, 200)])

    def test_a_line_in_a_pale_group_is_not_joined(self):
        """The second half is drawn in a form under CA 0.35. As a transparency group its own strokes still say opacity 1."""
        for name, inner, group, expected in (("a group", "", "/Group<</S/Transparency>>", 0.35), ("no group", "", "", 0.35),
                                             ("a pale line in a pale group", "/PALE gs ", "/Group<</S/Transparency>>", 0.122)):
            with self.subTest(name), fitz.open() as doc:
                page = doc.new_page(width=600, height=400)
                form, content = doc.get_new_xref(), doc.get_new_xref()
                states = "/ExtGState<</PALE<</CA 0.35/ca 0.35>>>>"
                doc.update_object(form, f"<</Type/XObject/Subtype/Form/BBox[0 0 600 400]{group}/Resources<<{states}>>>>")
                doc.update_stream(form, (inner + way((225, 200), (400, 200))).encode())
                doc.update_object(content, "<<>>")
                doc.update_stream(content, (way((50, 200), (225, 200)) + "q /PALE gs /F1 Do Q" + way((50, 300), (400, 300))).encode())
                doc.xref_set_key(page.xref, "Resources", f"<<{states}/XObject<</F1 {form} 0 R>>>>")
                page.set_contents(content)
                path = Path(self.tmp.name) / f"{name}.pdf"
                doc.save(path)
                report = inspect_pdf(path)
                self.assertEqual([style["opacity"] for style in report["drawing_styles"]], [1, expected, 1])
                self.refused("0 fit", report, [(50, 200), (400, 200)])

    def test_a_gap_ends_the_line(self):
        report = self.report(way((50, 200), (225, 200)) + way((225.3, 200), (400, 200)))
        self.refused("put together from 2 lines of its style, gaps: 1, 0.3 pt in all", report, [(50, 200), (400, 200)])
        rounded = self.report(way((50, 200), (225, 200)) + way((225.02, 200), (400, 200)))
        self.assertAlmostEqual(choose_path(rounded, [(50, 200), (400, 200)])["length_pt"], 350, places=3)

    def test_ring_and_line_that_passes_a_point_twice_are_refused(self):
        square = [(100, 100), (200, 100), (200, 200), (100, 200)]
        for name, content in (("rectangle", " 100 100 100 100 re S "), ("closed", way(*square, square[0])),
                              ("four lines", "".join(way(*ends) for ends in zip(square, square[1:] + square[:1]))),
                              ("ring of five", way((100, 100), (200, 100), (200, 200), (150, 250), (100, 200), (100, 100)))):
            with self.subTest(name):
                self.refused("two ways between two points", self.report(content), [(100, 100), (200, 200)], part=True)
        tail = way((100, 100), (200, 100), (200, 200), (150, 250), (100, 200), (100, 100), (40, 40))
        # Length of ring and tail: over 500 pt. The tail that was asked for: 85 pt.
        self.refused("comes past point 1 more than once", self.report(tail), [(100, 100), (40, 40)])


class CurveTests(PathCase):
    ARC = (300, 100), (300, 100 + 55.2284749831), (200 + 55.2284749831, 200), (200, 200)  # a quarter of a circle, r = 100

    @staticmethod
    def on_curve(p, t):
        return tuple((1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t * t * c + t ** 3 * d for a, b, c, d in zip(*p))

    @classmethod
    def true_length(cls, p, steps=1000):
        """Simpson's rule on the speed of the curve; nothing is taken from the tool."""
        def speed(t):
            return math.hypot(*(3 * (1 - t) ** 2 * (b - a) + 6 * (1 - t) * t * (c - b) + 3 * t * t * (d - c)
                                for a, b, c, d in zip(*p)))
        return sum((1 if n in (0, steps) else 4 if n % 2 else 2) * speed(n / steps) for n in range(steps + 1)) / steps / 3

    def test_curve_between_two_lines(self):
        (a, b, c, d) = self.ARC
        content = f" 300 20 m 300 100 l {b[0]} {b[1]} {c[0]} {c[1]} {d[0]} {d[1]} c 80 200 l S "
        for near in ([(300, 20), (80, 200)], [(80, 200), (300, 20)]):
            found = choose_path(self.report(content), near)
            expected, lost = 80 + self.true_length(self.ARC) + 120, found["curves_shorten_by_at_most_pt"]
            self.assertAlmostEqual(expected, 200 + 50 * math.pi, delta=0.05)  # the textbook curve is 0.03 percent off
            self.assertLessEqual(found["length_pt"], expected + 0.001)
            self.assertGreaterEqual(found["length_pt"] + lost, expected - 0.001)
            self.assertLess(lost, 0.1)

    def test_short_lines_stay_close_to_any_curve_and_say_how_much_they_lose(self):
        chance = random.Random(4)
        curves = [[(chance.uniform(0, 500), chance.uniform(0, 500)) for _ in range(4)] for _ in range(25)]
        curves += [[(0, 0), (300, 0), (-200, 0), (100, 0)],  # runs back over itself on one straight line
                   [(0, 0), (100, 100), (0, 100), (100, 0)], [(0, 0), (0, 0), (100, 0), (100, 0)], [(5, 5)] * 3 + [(80, 9)]]
        for curve in curves:
            with self.subTest(curve=curve):
                flat, lost = flat_curve([list(p) for p in curve])
                exact, short = self.true_length(curve, 1000), length(flat)
                self.assertLessEqual(short, exact + 0.01)
                self.assertGreaterEqual(short + lost, exact - 0.01)
                self.assertLess(lost, 0.003 * exact + 0.5)
                for n in range(31):
                    x, y = self.on_curve(curve, n / 30)
                    self.assertLessEqual(min(target_paths._nearest((x, y), a, b)[0] for a, b in zip(flat, flat[1:])), 0.021)

    def test_curve_and_its_chord_need_a_point_between(self):
        a, b, c, d = self.ARC
        curve = f" 300 100 m {b[0]} {b[1]} {c[0]} {c[1]} 200 200 c S "
        report = self.report(curve + " 0.4 w" + way(a, d))
        error = self.refused("2 fit", report, [a, d])
        self.assertEqual({round(line["length_pt"]) for line in error.nearby}, {157, 141})
        middle = self.on_curve(self.ARC, 0.5)
        self.assertGreater(choose_path(report, [a, middle, d])["length_pt"], 157)
        self.assertAlmostEqual(choose_path(report, [a, (250, 150), d])["length_pt"], 100 * math.sqrt(2), places=3)

    def test_curve_that_does_not_show_is_refused(self):
        a, b, c, d = self.ARC
        curve = f" 300 100 m {b[0]} {b[1]} {c[0]} {c[1]} 200 200 c S "
        for reason, content in (("cut off by a clip", "q 0 0 280 400 re W n" + curve + " Q"),
                                ("transparent", "q /CLEAR gs" + curve + "Q"),
                                ("does not show", curve + "1 g 180 90 140 140 re f"),
                                ("near both of its ends", curve + "1 g 180 170 90 60 re f")):
            with self.subTest(reason):
                self.refused(reason, self.report(content), [a, d])


def strip(*points, width=1.2):
    """A line with a width of its own as CAD programs write it: filled triangles, cut across at the corners. points: its middle line."""
    sides = []
    for number, (x, y) in enumerate(points):
        before = points[max(number - 1, 0)], points[max(number, 1)]
        behind = points[min(number, len(points) - 2)], points[min(number + 1, len(points) - 1)]
        (a, b), (c, d) = ([(q[i] - p[i]) / math.dist(p, q) for i in (0, 1)] for p, q in (before, behind))
        far = width / (1 + a * c + b * d)  # half the width along the bisector: (n1 + n2) / (1 + cos)
        sides += [(x + side * far * -(b + d) / 2, y + side * far * (a + c) / 2) for side in (1, -1)]
    return "".join("{0:.5f} {1:.5f} m {2:.5f} {3:.5f} l {4:.5f} {5:.5f} l {0:.5f} {1:.5f} l ".format(*p, *q, *r)
                   for p, q, r in zip(sides, sides[1:], sides[2:])) + "B"


class StripTests(PathCase):
    """Pavement markings, and other lines with a width: 19 of 42 lines that people had measured on real sheets."""

    BLACK = " 0 w 0 g 0 G "

    def test_the_middle_line_of_a_filled_strip(self):
        report = self.report(self.BLACK + strip(*BEND))
        found = choose_path(report, [BEND[0], BEND[-1]])
        self.assertPoints(found["points"], BEND)
        self.assertAlmostEqual(found["length_pt"], 420, places=2)
        self.assertEqual((found["filled_width_pt"], found["covered"], found["other_ways"]), (1.2, [], []))
        self.assertEqual(choose_path(report, [(120, 50), (260, 200)], part=True)["length_pt"], 80 + 100 + 70)

    def test_strips_that_meet_are_joined_and_dashes_are_not(self):
        curve = [(300 + 200 * math.sin(t / 10), 300 - 200 * math.cos(t / 10)) for t in range(11)]
        pieces = "".join(" " + strip(p, q) for p, q in zip(curve, curve[1:]))
        for content in (strip(*curve), pieces, pieces * 2):
            found = choose_path(self.report(self.BLACK + content), [curve[0], curve[4], curve[-1]])
            self.assertAlmostEqual(found["length_pt"], sum(math.dist(p, q) for p, q in zip(curve, curve[1:])), places=2)
        dashes = "".join(" " + strip((50 + 20 * n, 200), (60 + 20 * n, 200)) for n in range(10))
        self.refused("put together from 10 lines of its style, gaps: 9, 90.0 pt in all", self.report(self.BLACK + dashes), [(50, 200), (240, 200)])
        wide = " " + strip((50, 200), (200, 200)) + " " + strip((200, 200), (400, 200), width=4)
        self.refused("0 fit", self.report(self.BLACK + wide), [(50, 200), (400, 200)])  # it gets wider: another line

    def test_a_strip_that_is_covered_or_white_does_not_count(self):
        near = [(50, 200), (400, 200)]
        self.refused("does not show", self.report(self.BLACK + strip(*near) + " 1 g 1 G 150 190 200 20 re B"), near)
        self.refused("does not show|white", self.report(" 0 w 1 g 1 G " + strip(*near)), near)
        found = choose_path(self.report(self.BLACK + strip(*near) + " 1 g 1 G 200 190 40 20 re B"), near)
        self.assertEqual([[round(end) for end in stretch] for stretch in found["covered"]], [[150, 190]])

    def test_what_is_no_strip(self):
        for name, content in {
            "a triangle, such as an arrowhead": "50 200 m 60 203 l 60 197 l 50 200 l B",
            "a wide patch": strip((50, 200), (400, 200), width=12),
            "a short one": strip((50, 200), (53, 200), width=1.2),
            "it gets narrow": "50 200 m 50 204 l 400 200 l 50 200 l 50 204 m 400 200 l 400 201 l 50 204 l B",
        }.items():
            with self.subTest(name):
                lines = whole_lines(self.report(self.BLACK + content))
                self.assertTrue(lines and all(line["kind"] == "line" and line["closed"] for line in lines))

    def test_a_double_line_on_a_black_border(self):
        """Two yellow lines 2.4 pt apart on a black strip of 6 pt, as on a taxiway. Each is found by points on it."""
        ends = (50, 200), (500, 200)
        content = self.BLACK + strip(*ends, width=6) + " 1 0.8 0 rg 1 0.8 0 RG " + "".join(
            " " + strip((50, 200 + side), (500, 200 + side)) for side in (1.2, -1.2))
        for side, color, width in ((1.2, [1, 0.8, 0], 1.2), (-1.2, [1, 0.8, 0], 1.2), (0, [0, 0, 0], 6)):
            with self.subTest(side):
                found = choose_path(self.report(content), [(x, y + side) for x, y in ends])
                self.assertEqual((found["length_pt"], found["style"]["color"], found["filled_width_pt"]), (450, color, width))
        self.refused("2 fit|nearer|run along", self.report(content), [(x, y + 0.6) for x, y in ends])


class DoubtTests(PathCase):
    """With a point between, a line is given although something speaks against it, and what that is stands under doubts."""

    def test_points_that_were_taken_from_the_drawing_decide(self):
        """A grey line in pieces, 350 pt, and 0.8 pt beside it a black one in one piece, 351 pt. A PDF tool that snaps gives points on one of them."""
        node = (200, 200)
        report = self.report(way((49.5, 200.8), (400.5, 200.8)) + " 0.5 G" + way((50, 200), node) + way(node, (400, 200)) + way(node, (200, 300)))
        for y, length, color in ((200, 350, 0.5), (200.1, 350, 0.5), (200.8, 351, 0), (200.45, 351, 0)):
            with self.subTest(y):
                found = choose_path(report, [(50, y), (120, y), (400, y)])
                self.assertEqual((found["length_pt"], found["style"]["color"]), (length, [color] * 3))
        self.assertIn("run along it", found["doubts"][-1])  # from between the two: the nearer one, and the other as a doubt
        found = choose_path(report, [(50, 200), (120, 200), (400, 200)])
        self.assertEqual(found["doubts"][-1], "it lies within 0.2 pt of every point, so it was taken; within 1 pt: 351.0 pt fit as well")
        self.assertEqual(found["request"]["tolerance_pt"], 1)
        self.refused("a line fits, but another one lies nearer", report, [(50, 200), (400, 200)])  # no point between: not given
        # 0.7 pt before the end of a line with another one beside it: the point stays where it is
        double = self.report(way((50, 200), (400, 200)) + " 0.5 G" + way((50, 200.6), (400, 200.6)))
        for start, length in ((50.7, 349.3), (50, 350)):
            self.assertEqual(choose_path(double, [(start, 200), (120, 200), (400, 200)], part=True)["length_pt"], length)

    def test_a_line_goes_straight_on_over_a_node_and_turns_only_at_a_point(self):
        """Three lines of one style meet: straight on, 350 pt; around the corner, 325 pt."""
        a, node, b, c = (50, 200), (225, 200), (400, 200), (225, 350)
        report = self.report(way(a, node) + way(node, b) + way(node, c))
        found = choose_path(report, [a, (100, 200), b])
        self.assertEqual((found["length_pt"], found["drawing_objects"]), (350, [0, 1]))
        self.assertEqual(found["doubts"], ["it is put together from 2 lines of its style, places where more of them meet: 1"])
        self.refused("0 fit. On the way to point 3 a line ends at 400.00,200.00, 230.5 pt before it: nothing in its style goes straight on",
                     report, [a, (100, 200), c])
        self.assertEqual(choose_path(report, [a, node, c])["length_pt"], 325)
        for points in ([(100, 200), node, c], [a, node, (225, 300)]):
            self.refused("0 fit. A line over nodes and gaps fits, but it goes on beyond the points; ask for a part of it", report, points)
        found = choose_path(report, [(100, 200), node, (225, 300)], part=True)
        self.assertEqual((found["length_pt"], found["part_of_a_longer_line"], {place["is"] for place in found["at_the_points"]}),
                         (225, True, {"on the line"}))

    def test_ends_that_nobody_sees_apart_touch(self):
        """A line ends 0.2 pt beside another one that began before it, as slab joints do on a real sheet."""
        report = self.report(way((50, 200), (150, 200)) + way((100, 200.2), (400, 200.2)))
        found = choose_path(report, [(50, 200), (75, 200), (400, 200.2)])
        self.assertAlmostEqual(found["length_pt"], 350, delta=0.3)
        self.assertEqual(found["doubts"][0], "it is put together from 2 lines of its style, places where more of them meet: 1")
        self.refused("0 fit", self.report(way((50, 200), (150, 200)) + way((100, 200.5), (400, 200.5))), [(50, 200), (75, 200), (400, 200.5)])

    def test_a_long_way_around_is_not_taken(self):
        """From the node the short way to the end has a gap of 40 pt; another way of the same style leads there around the block."""
        around = pairs((200, 200), (240, 160), (380, 160), (420, 200), (400, 260), (300, 200)) + "S"
        content = way((50, 200), (200, 200)) + way((200, 200), (220, 240)) + way((260, 200), (300, 200)) + " " + around
        self.refused("a line ends at 300.00,200.00, 0.0 pt before it: a way leads there, but a long way around", self.report(content),
                     [(50, 200), (200, 200), (300, 200)])
        found = choose_path(self.report(content), [(50, 200), (200, 200), (380, 160), (420, 200), (400, 260), (300, 200)], part=True)
        self.assertAlmostEqual(found["length_pt"], 150 + sum(math.dist(p, q) for p, q in itertools.pairwise(
            [(200, 200), (240, 160), (380, 160), (420, 200), (400, 260), (300, 200)])), places=3)

    def test_a_curve_of_chords_goes_on_over_a_node(self):
        """At the node the chords turn by 12 degrees, and a line of the same style leaves at a right angle."""
        curve = [(300 + 200 * math.sin(math.radians(12 * n)), 300 - 200 * math.cos(math.radians(12 * n))) for n in range(8)]
        lateral = way(curve[4], (curve[4][0] + 80 * math.sin(math.radians(48)), curve[4][1] - 80 * math.cos(math.radians(48))))
        report = self.report("".join(way(p, q) for p, q in zip(curve, curve[1:])) + lateral)
        found = choose_path(report, [curve[0], curve[2], curve[-1]])
        self.assertAlmostEqual(found["length_pt"], sum(math.dist(p, q) for p, q in zip(curve, curve[1:])), places=2)
        self.assertEqual(found["doubts"], ["it is put together from 2 lines of its style, places where more of them meet: 1, "
                                           "the sharpest turn there 12 degrees"])

    def test_dashes_and_letters_in_a_line_are_gaps_that_count(self):
        dashes = "".join(way((50 + 20 * n, 200), (60 + 20 * n, 200)) for n in range(10))
        for between in ((110, 200), (125, 200), (120, 200.5)):  # on a dash, in a gap, at the end of a dash
            found = choose_path(self.report(dashes), [(50, 200), between, (240, 200)])
            self.assertEqual((found["length_pt"], len(found["drawing_objects"])), (190, 10))
            self.assertEqual(found["doubts"], ["it is put together from 10 lines of its style, gaps: 9, 90.0 pt in all, "
                                               "the longest 10.0 pt, which are counted"])
        wide = way((50, 200), (150, 200)) + way((150 + GAP + 1, 200), (300, 200))
        self.refused("On the way to point 3 a line ends at 150.00,200.00, 150.0 pt before it: nothing in its style goes straight on within 25 pt",
                     self.report(wide), [(50, 200), (100, 200), (300, 200)])
        aside = way((50, 200), (150, 200)) + way((160, 202), (300, 202))
        self.refused("On the way to point 3", self.report(aside), [(50, 200), (100, 200), (300, 202)])
        other = way((50, 200), (150, 200)) + " q 3 w" + way((160, 200), (300, 200)) + " Q"
        self.refused("On the way to point 3", self.report(other), [(50, 200), (100, 200), (300, 200)])

    def test_a_point_between_two_items_of_one_stroke(self):
        """A place that lies on a corner but for the rounding of the lengths before it is cut there once."""
        a, node, lateral = (100, 200), (250, 200), way((250, 200), (250, 260))
        report = self.report(way(a, node) + lateral + ring(node, (400, 200)))
        found = choose_path(report, [a, (175, 200), (416, 216), (432, 200)], part=True)
        self.assertAlmostEqual(found["length_pt"], 300 + 16 * math.pi, delta=0.05)
        self.assertTrue(all(p != q for p, q in itertools.pairwise(found["points"])))

    def test_a_loop_at_the_end_of_a_stroke_does_not_count(self):
        """A main that is cut at a lateral ends at a manhole, 300 pt; its circle, 101 pt around, was drawn in the same stroke."""
        a, node, end, between = (100, 200), (250, 200), (400, 200), (175, 200)
        lateral = way(node, (250, 260))
        for name, first in (("cut at a lateral", way(a, node) + lateral), ("cut by a letter", way(a, (240, 200)))):
            report = self.report(first + ring(node, end))
            for points in ([a, between, end], [end, between, a], [(100.3, 200.5), (175, 200.4), (399.6, 200.5)]):
                with self.subTest(name, points=points):
                    self.assertAlmostEqual(choose_path(report, points, part=True)["length_pt"], 300, delta=0.5)
                    self.refused("fits, but it goes on beyond the points; ask for a part of it", report, points)
            with self.subTest(name, points="and once around"):
                self.refused("comes past point 4 more than once", report, [a, between, (432, 200), end], part=True)
        with self.subTest("an outline of four lines, each with a lateral at its corner"):  # the first point is the last one, too
            corners = [(100, 100), (300, 100), (300, 300), (100, 300), (100, 100)]
            sides = "".join(way(p, q) + way(p, (2 * p[0] - 200, 2 * p[1] - 200)) for p, q in itertools.pairwise(corners))
            self.assertEqual(choose_path(self.report(sides), corners)["length_pt"], 800)

    def test_a_loop_in_the_middle_of_a_stroke_is_refused(self):
        """As above, but the main goes on behind the manhole: 500 pt. A given point on the loop says that it belongs to the line."""
        a, node, manhole, end = (50, 200), (150, 200), (300, 200), (500, 200)
        for name, content in (("cut at a lateral", way(a, node) + way(node, (150, 260)) + ring(node, manhole, ends=end)), ("one stroke", ring(a, manhole, ends=end))):
            for points in ([a, (100, 200), end], [a, end]):
                with self.subTest(name, points=points):
                    self.refused("comes back to 300.00,200.00 after a loop of 100.5 pt, which would count", self.report(content), points)
        corners = [a, manhole, (300, 300), (250, 300), manhole, end]
        found = choose_path(self.report(way(*corners)), [a, (275, 300), end])
        self.assertAlmostEqual(found["length_pt"], length(corners), places=3)

    def test_two_ways_between_two_given_points_need_a_point_between(self):
        """Two uprights in one stroke with a cross piece at their feet, y = 100, and another cross piece 7 pt above it."""
        report = self.report(way((100, 300), (100, 100), (130, 100), (130, 300)) + way((100, 107), (130, 107)))
        corners = [(100, 300), (100, 107), (130, 107), (130, 300)]
        for points in (corners, corners[::-1], [(100.3, 299.6), (100.4, 107.3), (129.7, 107.4), (130.2, 299.7)]):
            with self.subTest(points=points):
                self.refused("2 ways lead from point 2 to point 3: this line, 4.* pt where it is .* pt straight", report, points)
        # the wanted cross piece has another width; something else in the style of the line leaves the lower one and comes back to it
        lower = self.report(way((100, 300), (100, 100), (130, 100), (130, 300)) + way((100, 100), (115, 96), (130, 100)) + " 2 w" + way((100, 107), (130, 107)))
        self.refused("2 ways lead from point 2 to point 3: this line, 44.0 pt where it is 30.0 pt straight", lower, corners)
        for between, expected in (((115, 107), 416), ((115, 106.5), 416), ((115, 100), 430)):
            for points in (corners[:2] + [between] + corners[2:], (corners[:2] + [between] + corners[2:])[::-1]):
                with self.subTest(between=between, first=points[0]):
                    self.assertAlmostEqual(choose_path(report, points)["length_pt"], expected, places=3)
        self.assertEqual(choose_path(report, [(100, 300), (100, 100), (130, 100), (130, 300)])["length_pt"], 430)

    def test_a_way_turns_at_a_given_point_from_the_side_of_a_longer_line(self):
        """From a main into a lateral that begins between its ends."""
        report = self.report(way((100, 300), (500, 300)) + way((300, 300), (300, 200)))
        for node in ((300, 300), (300.5, 299.5)):
            found = choose_path(report, [(100, 300), node, (300, 200)])
            self.assertAlmostEqual(found["length_pt"], 300, places=3)
            self.assertIn("put together from 2 lines", found["doubts"][0])

    def test_the_length_against_the_way_over_the_points_is_the_first_doubt(self):
        """The one sign that stood on most wrong lines of real sheets and on no right one."""
        half = [(200 - 100 * math.cos(math.radians(a)), 200 + 100 * math.sin(math.radians(a))) for a in range(0, 181, 5)]
        corner = [(50, 200), (250, 200), (250, 300), (300, 300)]
        for name, line, points, expected in (
                ("straight", [(50, 200), (400, 200)], [(50, 200), (200, 200), (400, 200)], None),
                ("a quarter of a circle, one point between", half[:19], half[:19:9], None),
                ("half a circle, one point between", half, half[::18], "11% longer than the way over the points, 314.1 pt against 282.8 pt. Is there a curve"),
                ("a corner that nobody clicked", corner, [corner[0], (150, 200), corner[-1]],
                 "25% longer than the way over the points, 350.0 pt against 280.3 pt, and from point 2 to point 3 it is 250.0 pt against 180.3 pt. Is there")):
            with self.subTest(name):
                doubts = choose_path(self.report(way(*line)), points)["doubts"]
                self.assertEqual(len(doubts), bool(expected))
                self.assertIn(expected or "", "".join(doubts))
        shorter = {"request": {"tolerance_pt": 1}, "from_point_to_point": [{"pt": 47, "straight_pt": 50}, {"pt": 49, "straight_pt": 50}]}
        self.assertIn("4% shorter than the way over the points, 96.0 pt against 100.0 pt. Is it another line?", target_paths.over_the_points(shorter)[1])
        shorter["request"]["tolerance_pt"] = 3  # that much a hand clicks to and fro on a short line
        self.assertIsNone(target_paths.over_the_points(shorter)[1])
        found = choose_path(self.report(way((50, 200), (250, 200), (250, 300))), [(50, 200), (250, 300)])  # with two points nobody knows the corners
        self.assertEqual((found["doubts"], target_paths.over_the_points(found)), ([], (None, None)))

    def test_what_stops_a_line_anyway_is_said_first(self):
        """Nobody is asked for a point between if the line is refused with that point, too: here for a lane line of filled dashes."""
        def dash(x, end):
            return f" {x} 199 m {x} 201 l {end} 199 l h {x} 201 m {end} 199 l {end} 201 l h f"
        report = self.report("".join(dash(50 + 20 * n, 62 + 20 * n) for n in range(10)))
        for points in ([(50, 200), (242, 200)], [(50, 200), (116, 200), (242, 200)]):
            with self.subTest(points=points):
                self.refused("^the line is the edge of a filled area, not a drawn line$", report, points)

    def test_the_end_has_to_lie_on_a_line(self):
        dashes = "".join(way((50 + 20 * n, 200), (60 + 20 * n, 200)) for n in range(10))
        self.refused("0 fit", self.report(dashes), [(50, 200), (110, 200), (225, 200)], part=True)
        found = choose_path(self.report(dashes), [(50, 200), (110, 200), (215, 200)], part=True)
        self.assertEqual((found["length_pt"], found["part_of_a_longer_line"]), (165, True))
        self.refused("0 fit", self.report(dashes), [(50, 200), (110, 200), (215, 200)])

    def test_a_closed_outline_is_cut_open_if_a_point_says_which_way_round(self):
        report = self.report(" 100 200 m 300 200 l 300 300 l 100 300 l h S")
        near = [(150, 200), (300, 250), (250, 300)]
        self.refused("closed outline", report, [near[0], near[-1]], part=True)
        for points, expected in ((near, 300), (near[::-1], 300), ([(150, 200), (100, 250), (250, 300)], 300),
                                 ([(110, 200), (300, 250), (110, 300)], 480), ([(110, 200), (100, 250), (110, 300)], 120),
                                 ([(100, 250), (100, 200), (250, 200)], 200), ([(100, 200), (300, 200), (300, 300)], 300),
                                 ([(250, 300), (300, 250), (100, 200)], 350)):  # the last three pass the corner where the file begins
            with self.subTest(points=points):
                found = choose_path(report, points, part=True)
                self.assertAlmostEqual(found["length_pt"], expected, places=3)
                self.assertEqual((found["part_of_a_longer_line"], found["at_the_points"][0]["is"]), (True, "on the line"))
                self.assertEqual([place["taken"] for place in found["at_the_points"]], [list(point) for point in points])

    def test_lines_past_the_same_points_that_differ_in_length_stay_a_refusal(self):
        """Two lines past three points: 0.4 pt apart, the one or the other; and one with a detour of 40 pt."""
        beside = way((50, 200), (400, 200)) + " q 0.6 G" + way((50, 200.4), (400, 200.4)) + " Q"
        found = choose_path(self.report(beside), [(50, 200), (225, 200), (400, 200)])
        self.assertEqual((found["length_pt"], found["doubts"]), (350, ["is it the line you mean? 1 more comes past all points, and the lengths differ by 0.00 pt at most"]))
        detour = way((50, 200), (400, 200)) + " q 0.6 G" + way((50, 200), (100, 200), (100, 220), (120, 220), (120, 200), (400, 200)) + " Q"
        self.refused("2 fit", self.report(detour), [(50, 200), (225, 200), (400, 200)])


class NeighbourTests(PathCase):
    def test_neighbour_within_the_tolerance_is_refused_whatever_it_is(self):
        """The wanted line is black, 1 pt wide, from (50, 200) to (400, 200)."""
        wanted, ends = way((50, 200), (400, 200)), [(50, 200), (400, 200)]
        neighbours = {
            "existing service beside it": " q 0.6 G 0.6 w [10 3 2 3] 0 d" + way((50, 200.8), (400, 200.8)) + " Q",
            "leader along it": " q 0.4 w" + way((50, 200.5), (400, 200.5), (430, 230)) + " Q",
            "restoration edge": " q 1 0 0 RG 50 200.9 350 40 re S Q",
            "longer line": " q 0.4 w" + way((20, 200.9), (450, 200.9)) + " Q",
            "curve back to the other end, a ring": " 50 200 m 150 300 300 300 400 200 c S",
        }
        for name, content in neighbours.items():
            with self.subTest(name):
                error = self.refused("expected one line", self.report(wanted + content), ends)
                self.assertGreaterEqual(len(error.nearby), 1 if "ring" in name else 2)  # line and curve form one ring
                self.assertTrue(all(line["style"] and line["why_not"] for line in error.nearby))
        far = "".join(content.replace("200.", "206.") for name, content in neighbours.items() if "200." in content)
        found = choose_path(self.report(wanted + far), ends, tolerance_pt=2)
        self.assertEqual((found["length_pt"], found["points"]), (350, [[50, 200], [400, 200]]))

    def test_line_drawn_again_from_the_same_end_is_no_continuation(self):
        """The second line starts where the first one ends and runs back over it. It does not lead anywhere."""
        report = self.report(way((50, 200), (400, 200)) + way((400, 200), (250, 200)))
        found = choose_path(report, [(50, 200), (400, 200)])
        self.assertEqual((found["length_pt"], len(found["runs_along"])), (350, 1))

    def test_what_the_file_draws_twice_counts_once(self):
        """A tenth to a fifth of the objects of real sheets were in the file twice. No point can tell them apart, and the length is one."""
        a, m, b = (50, 200), (225, 200), (400, 260)
        whole, back, halves = way(a, m, b), way(b, m, a), way(a, m) + way(m, b)
        for name, content, again in (("once more", whole * 2, 1), ("three times, once from the other end", whole + back + whole, 2),
                                     ("pieces that are joined", halves * 2, 1), ("one half only", halves + way(m, b), 0)):
            with self.subTest(name):
                found = choose_path(self.report(content), [a, b])
                self.assertAlmostEqual(found["length_pt"], 175 + math.hypot(175, 60), places=3)
                self.assertEqual((found.get("drawn_again", 0), found["runs_along"], found["other_ways"]), (again, [], []))
        # another colour is another line. On the same course it has the same length: the one on top is taken, the other named
        grey = " q 0.6 G 3 w{} Q"
        for name, content, color in (("grey below", grey.format(whole) + whole, 0), ("grey on top", whole + grey.format(back), 0.6),
                                     ("grey below, and longer", grey.format(way((20, 200), a, m, b)) + whole, 0)):
            with self.subTest(name):
                found = choose_path(self.report(content), [a, b])
                self.assertAlmostEqual(found["length_pt"], 175 + math.hypot(175, 60), places=3)
                self.assertEqual((found["style"]["color"], [line["style"]["color"] for line in found["runs_along"]]), ([color] * 3, [[0.6 - color] * 3]))
        # 0.3 pt beside it is not the same course, and round a corner not either
        for name, content in (("beside", way((50, 200.3), (225, 200.3), (400, 260.3))), ("round a corner", way(a, (225, 150), b)),
                              ("the same ends, a small detour", way(a, (200, 200), (210, 201), (220, 200), m, b))):
            with self.subTest(name):
                self.refused("expected one line|not the only way|more come past", self.report(whole + grey.format(content)), [a, b])

    def test_the_edge_of_a_filled_patch_has_no_width(self):
        """Another way round over a patch that has no line around it. On a real sheet this ended the program."""
        patch = (" q 0.6 G 1.5 w" + way((100, 200), (100, 260)) + " 0.9 g 100 200 m 100 260 l 200 260 l 200 200 l f 2 w"
                 + way((200, 200), (200, 260)) + " Q")
        found = choose_path(self.report(way((50, 200), (400, 200)) + patch), [(50, 200), (400, 200)])
        self.assertEqual((found["length_pt"], [way["other_widths"] for way in found["other_ways"]]), (350, [[0, 2]]))

    def test_neighbour_on_a_part_of_the_line_is_named(self):
        report = self.report(way((50, 200), (400, 200)) + " q 0.6 G" + way((100, 200.5), (220, 200.5)) + " Q")
        found = choose_path(report, [(50, 200), (400, 200)])
        self.assertEqual([round(line["length_pt"] / 5) * 5 for line in found["runs_along"]], [120])
        self.assertEqual(found["runs_along"][0]["style"]["color"], [0.6, 0.6, 0.6])

    def test_wanted_line_in_pieces_is_a_rival_all_the_same(self):
        """The points lie on the black main, or as near to it. Nothing but the grey line beside it is drawn in one piece."""
        ends, main = [(50, 200), (400, 200)], way((50, 200), (225, 200)) + way((225, 200), (400, 200))
        lateral, grey = way((225, 200), (225, 300)), " q 0.6 G 0.6 w"
        beside, short = (grey + way((50, 200.8), (end, 200.8)) + " Q" for end in (400, 398))
        dashes = "".join(way((50 + 9 * n, 200), (56 + 9 * n, 200)) for n in range(39))
        edge = way((50, 201.6), (220, 201.6), (220, 260)) + way((230, 260), (230, 201.6), (400, 201.6))
        cases = {
            "a lateral joins the main": (main + lateral + beside, ends, "lies nearer to point 1, 2"),
            "the other line makes a detour": (main + lateral + grey + way((50.5, 200.5), (50.5, 260), (400.5, 260), (400.5, 200.5))
                                              + " Q", ends, "lies nearer to point 1, 2"),
            "dashes as separate strokes": (dashes + short, [(50, 200), (398, 200)], "lies nearer to point 1, 2"),
            "both points in gaps of the dashes": (dashes + beside, [(57.5, 200), (399, 200)], "run along it"),
            "points on the axis of a pipe, one edge open at a tee": (way(*ends) + edge, [(50, 200.8), (400, 200.8)], "run along it"),
        }
        for name, (content, near, words) in cases.items():
            with self.subTest(name):
                self.refused(words, self.report(content), near, part="gaps" in name)
        found = choose_path(self.report(main + lateral + beside), [(50, 200.8), (400, 200.8)], tolerance_pt=0.5)
        self.assertEqual(found["style"]["color"], [0.6, 0.6, 0.6])

    def test_wanted_line_in_pieces_between_the_same_two_ends(self):
        """The main runs 400 pt straight on, in pieces. A grey line leads from one end to the other in one piece, around."""
        a, m, n, b, lateral = (50, 200), (250, 200), (300, 200), (450, 200), way((250, 200), (250, 100))
        main, grey = way(a, m) + way(m, b) + lateral, " q 0.6 G 0.6 w{} Q"
        around = way(a, (150, 320), (350, 320), b)
        beside = way((50, 200.5), (50, 320), (450, 320), (450, 200.5))
        cases = {
            "the same end points": (main + grey.format(around), [a, b]),
            "a piece that ends on a corner of the lateral": (way(a, m, (250, 100)) + way(m, b) + grey.format(around), [a, b]),
            "a detour that starts beside it, points between the two": (main + grey.format(beside), [(50, 200.3), (450, 200.3)]),
            "a main that changes its width twice": (way(a, m) + " 1.5 w" + way(m, n) + " 2 w" + way(n, b) + " 1 w" + lateral
                                                    + grey.format(around), [a, b]),
        }
        for name, (content, near) in cases.items():
            with self.subTest(name):
                error = self.refused("others that meet end to end come past all points", self.report(content), near)
                self.assertGreaterEqual(len(error.nearby), 3)
        found = choose_path(self.report(cases["the same end points"][0]), [a, (250, 320), b])
        self.assertEqual(found["style"]["color"], [0.6, 0.6, 0.6])

    def test_a_main_that_changes_its_width_beside_the_line(self):
        """The main at y=200 is drawn with three widths, none of them for half of the way. The grey line is no main."""
        main = " 1 w" + way((50, 200), (180, 200)) + " 1.5 w" + way((180.5, 200), (320, 200)) + " 2 w" + way((320.5, 200), (450, 200))
        report = self.report(main + " q 0.6 G 0.6 w" + way((50, 200.8), (450, 200.8)) + " Q")
        self.refused("others run along it, .* for (99|100)% of the way: .* 1.0 pt .* 1.5 pt .* 2.0 pt", report,
                     [(50, 200.45), (450, 200.45)])

    def test_lines_that_only_cross_are_no_rivals(self):
        """A hatch over the line, steeper than 18 degrees, and a tick at its end."""
        hatch = " q 0.3 w" + "".join(way((x, 190), (x + 20, 210)) for x in range(40, 400, 5)) + " Q "
        report = self.report(way((50, 200), (400, 200)) + hatch + " 0.4 w" + way((400, 195), (400, 205)))
        self.assertEqual(choose_path(report, [(50, 200), (400, 200)])["length_pt"], 350)

    def test_wrong_feature_is_not_offered(self):
        """The points lie on the duct, but the only line there is a leader that ends on it."""
        leader = way((225, 200), (260, 260))
        error = self.refused("0 fit", self.report(leader + text(262, 262, "V-01")), [(50, 200), (400, 200)])
        self.assertEqual(error.nearby, [])
        error = self.refused("0 fit", self.report(leader + text(262, 262, "V-01")), [(225, 200), (400, 200)])
        self.assertEqual([entry["text"] for entry in error.nearby[0]["nearby_text"]], ["V-01"])
        self.assertIn("does not come within", error.nearby[0]["why_not"])

    def test_nearby_text_and_style_are_shown(self):
        report = self.report(" 0 0 1 RG 0.8 w [6 2] 0 d" + way((50, 200), (400, 200)) + text(200, 206, "EX. 250 W")
                             + text(200, 300, "FAR AWAY") + " 1 g" + text(100, 206, "WHITE"))
        found = choose_path(report, [(50, 200), (400, 200)])
        self.assertEqual((found["style"]["color"], found["style"]["width"]), ([0, 0, 1], 0.8))
        self.assertEqual([entry["text"] for entry in found["nearby_text"]], ["EX. 250 W"])
        self.assertEqual(nearby_text(report, to_reader(report, [(500, 20), (560, 20)])), [])

    def test_list_shows_every_line_near_the_points(self):
        report = self.report(way((50, 200), (400, 200)) + way((50, 210), (400, 210)) + way((50, 300), (400, 300)))
        found = list_lines(report, [(60, 203)], within=12)
        self.assertEqual([(line["from"][1], line["distance_pt"]) for line in found], [(200, 3), (210, 7)])
        with self.assertRaisesRegex(TargetRefusal, "no line within 12 pt"):
            list_lines(report, [(60, 100)], within=12)


class HiddenTests(PathCase):
    def test_line_that_does_not_show_in_full_is_refused(self):
        three = [(50, 200), (200, 200), (350, 200), (500, 200)]
        steps = [(50 + 2 * n, 200) for n in range(226)]
        for name, content, reason in (
                ("middle segment painted over", way(*three) + "1 g 195 190 160 20 re f", "160 pt|159 pt|161 pt"),
                ("the same with short segments", way(*steps) + "1 g 195 190 160 20 re f", "more than a label"),
                ("most of it painted over", way(*three) + "1 g 80 190 390 20 re f", "blank, or painted over"),
                ("an end painted over", way(*three) + "1 g 40 190 40 20 re f", "near both of its ends"),
                ("a short last segment painted over", way((50, 200), (490, 200), (500, 200)) + "1 g 485 190 20 20 re f",
                 "near both of its ends"),
                ("one segment cut off by a clip", way((50, 200), (200, 200)) + "q 0 0 300 400 re W n"
                 + way((200, 200), (500, 200)) + "Q", "cut off by a clip"),
                ("one segment transparent", way((50, 200), (200, 200)) + "q /CLEAR gs" + way((200, 200), (500, 200)) + "Q",
                 "0 fit")):
            with self.subTest(name):
                self.refused(reason, self.report(content), [(50, 200), (500, 200)])

    def test_label_on_a_line_of_short_segments_is_allowed_and_shown(self):
        """A label may cover a stretch of a line. It must not matter in how many segments the line was drawn."""
        steps = [(50 + 2 * n, 200) for n in range(226)]
        for name, content in (("one segment", way(steps[0], steps[-1])), ("225 segments", way(*steps)),
                              ("dashed, 225 segments", "q [12 6] 0 d" + way(*steps) + " Q ")):
            with self.subTest(name):
                found = choose_path(self.report(content + "1 g 250 190 40 20 re f"), [steps[0], steps[-1]])
                self.assertEqual(found["length_pt"], 450)
                self.assertEqual(len(found["covered"]), 1)
                self.assertAlmostEqual(found["covered"][0][0], 200, delta=8)
                self.assertAlmostEqual(found["covered"][0][1], 240, delta=8)
        self.assertEqual(choose_path(self.report("[12 6] 0 d" + way(*steps)), [steps[0], steps[-1]])["covered"], [])

    def test_part_of_a_line_of_many_strokes_ends_at_the_points(self):
        """The ends of the strokes are 0.04 pt apart, which is still one end. The gaps are part of the way."""
        strokes = "".join(way((round(50 + 4.04 * n, 2), 200), (round(54 + 4.04 * n, 2), 200)) for n in range(100))
        report = self.report(strokes)
        for start, end in ((50, 400), (200, 400), (131, 333)):
            for near in ([(start, 200), (end, 200)], [(end, 200), (start, 200)]):
                with self.subTest(near=near):
                    found = choose_path(report, near, part=True)
                    self.assertAlmostEqual(found["length_pt"], end - start, delta=0.05)
                    for point, asked in ((found["points"][0], near[0]), (found["points"][-1], near[1])):
                        self.assertLessEqual(math.dist(point, asked), 0.05)
        covered = choose_path(self.report(strokes + "1 g 330 190 40 20 re f"), [(50, 200), (453, 200)])["covered"]
        self.assertEqual(len(covered), 1)
        self.assertAlmostEqual(covered[0][0], 280, delta=1)
        self.assertAlmostEqual(covered[0][1], 320, delta=1)

    def test_line_that_leaves_the_visible_page_is_refused(self):
        report = self.report(way((50, 200), (200, 200), (350, 200)), keys=[("CropBox", "[100 100 500 300]")])
        self.refused("outside the visible page", report, [(50, 200), (350, 200)])
        found = choose_path(report, [(120, 200), (350, 200)], part=True)
        self.assertEqual((found["length_pt"], found["points"][0]), (230, [120, 200]))

    def test_part_of_a_line_that_leaves_the_page_or_a_clip_elsewhere(self):
        """Lines of a neighbouring sheet often run far beyond the page. The stretch that shows can be chosen."""
        long, clip = way((-500, 200), (1100, 200)), "q 100 0 200 400 re W n" + way((50, 200), (500, 200)) + " Q "
        for name, content in (("page", long), ("clip", clip)):
            report = self.report(content)
            with self.subTest(name):
                found = choose_path(report, [(120, 200), (280, 200)], part=True)
                self.assertEqual((found["length_pt"], found["covered"]), (160, []))
                self.refused("runs outside|cut off by a clip", report, [(120, 200), (700 if long is content else 320, 200)], part=True)

    def test_line_that_runs_back_over_itself_is_refused(self):
        """550 pt in the file, 450 pt on the sheet."""
        self.refused("runs twice over the same stretch", self.report(way((50, 200), (400, 200), (300, 200), (300, 100))),
                     [(50, 200), (300, 100)])

    def test_a_page_that_was_not_read_completely_is_refused(self):
        """MuPDF goes on after an error. What it left out may be the wanted line, or a second one that fits as well."""
        ends = [(50, 200), (400, 200)]
        whole = (way(*ends) + "".join(way((20 + n % 500, 20), (30 + n % 400, 25 + n % 90)) for n in range(400))).encode()
        packed = zlib.compress(whole)

        def broken(name, content, keys=(("Filter", "/FlateDecode"),)):
            path = self.save(" ", name)
            with fitz.open(path) as doc:
                stream = doc[0].get_contents()[0]
                doc.update_stream(stream, content, new=False, compress=False)
                for key, value in keys:
                    doc.xref_set_key(stream, key, value)
                doc.save(path.with_name("new " + name))
            return path.with_name("new " + name)

        plain = self.save(whole.decode(), "whole.pdf").read_bytes()
        cut = Path(self.tmp.name) / "cut.pdf"
        cut.write_bytes(plain[:plain.rfind(b"stream", 0, plain.rfind(b"endstream")) + 2000])
        page = self.save(way(*ends), "page.pdf")
        with fitz.open(page) as doc:
            doc.update_object(doc[0].xref, "<</Type/Font>>")
            doc.save(page.with_name("no page.pdf"))
        self.assertEqual(choose_path(inspect_pdf(broken("fine.pdf", packed)), ends)["length_pt"], 350)
        for name, path in (("content breaks off", broken("half.pdf", packed[:len(packed) // 2])),
                           ("a form is missing", self.save(way(*ends) + "/Fm1 Do", "form.pdf")),
                           ("unknown operators", self.save("xx " * 130 + way(*ends), "operators.pdf")),
                           ("the file breaks off", cut), ("the page is none", page.with_name("no page.pdf"))):
            with self.subTest(name):
                run = subprocess.run([sys.executable, ROOT / "tools" / "target_paths.py", path, "--near", "50,200 400,200"],
                                     capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
                self.assertTrue(run.stdout.startswith("REVIEW REQUIRED: "), run.stdout)
                self.assertEqual(run.stdout.count("\n"), 1, run.stdout)
                self.assertNotIn("Traceback", run.stderr)

    def test_what_is_not_read_is_named(self):
        def layer(on):
            path = self.save("/OC /L BDC" + way((50, 200), (400, 200)) + "EMC", f"{on}.pdf")
            with fitz.open(path) as doc:
                number = doc.add_ocg("WATER MAIN", on=on)
                doc.xref_set_key(doc[0].xref, "Resources", f"<</Properties<</L {number} 0 R>>>>")
                doc.save(path.with_name("layer " + path.name))
            return inspect_pdf(path.with_name("layer " + path.name))

        self.refused("switched off are not read: WATER MAIN", layer(False), [(50, 200), (400, 200)])
        self.assertEqual(choose_path(layer(True), [(50, 200), (400, 200)])["length_pt"], 350)
        path = self.save(" ", "markup.pdf")
        with fitz.open(path) as doc:
            doc[0].add_line_annot((50, 200), (400, 200))
            doc.save(path.with_name("marked.pdf"))
        self.refused("1 markups saved on this page are not read", inspect_pdf(path.with_name("marked.pdf")), [(50, 200), (400, 200)])
        strips = dict(self.report(" 10 10 580 380 re S"), images=[[0, 100 * n, 600, 100 * n + 100] for n in range(4)])
        self.refused("100% of this page: it is a scan", strips, [(50, 200), (400, 200)])

    def test_scan_is_called_a_scan(self):
        for name, content, words in (("picture only", "", "An image covers 100% of this page: it is a scan"),
                                     ("picture and frame", " 10 10 580 380 re S", "it is a scan"),
                                     ("empty page", None, "no vector line on this page")):
            with self.subTest(name):
                report = self.report(content or "", image=None if content is None else (0, 0, 600, 400), name=f"{name}.pdf")
                self.refused(words + ".*Measure by hand", report, [(50, 200), (400, 200)])
                with self.assertRaisesRegex(TargetRefusal, "Measure by hand"):
                    list_lines(report, [(300, 200)])


class PartTests(PathCase):
    def test_part_only_when_it_is_asked_for(self):
        report = self.report(way(*BEND))
        near = [(100, 50), (260, 200)]
        error = self.refused("0 fit", report, near)
        self.assertIn("goes on beyond the points, by 50.0 pt and 100.0 pt", error.nearby[0]["why_not"])
        found = choose_path(report, near, part=True)
        self.assertPoints(found["points"], [(100, 50), (200, 50), (260, 130), (260, 200)])
        self.assertAlmostEqual(found["length_pt"], 100 + 100 + 70, places=3)
        self.assertTrue(found["part_of_a_longer_line"])

    def test_points_beside_the_line_are_put_on_it_and_the_distance_is_shown(self):
        found = choose_path(self.report(way(*BEND)), [(100, 50.6), (260.8, 200)], part=True)
        self.assertPoints(found["points"], [(100, 50), (200, 50), (260, 130), (260, 200)])
        self.assertEqual([(place["distance_pt"], place["is"]) for place in found["at_the_points"]],
                         [(0.6, "on the line"), (0.8, "on the line")])
        near_the_end = choose_path(self.report(way(*BEND)), [(50.7, 50), (260, 200)], part=True)
        self.assertEqual((near_the_end["points"][0], near_the_end["at_the_points"][0]["is"]), ([50, 50], "end of the line"))

    def test_part_of_a_curve(self):
        a, b, c, d = CurveTests.ARC
        report = self.report(f" 300 100 m {b[0]} {b[1]} {c[0]} {c[1]} 200 200 c S")
        half = CurveTests.on_curve(CurveTests.ARC, 0.5)  # by symmetry the middle of the arc
        found = choose_path(report, [a, half], part=True)
        self.assertAlmostEqual(found["length_pt"], CurveTests.true_length(CurveTests.ARC) / 2, delta=0.05)

    def test_line_that_comes_back_past_a_point_is_refused(self):
        hairpin = way((50, 200), (400, 200), (400, 201.2), (50, 201.2))
        self.refused("more than once", self.report(hairpin), [(100, 200.6), (300, 200.6)], part=True)
        self.assertAlmostEqual(choose_path(self.report(hairpin), [(100, 200), (300, 200)], tolerance_pt=0.5, part=True)["length_pt"],
                               200, places=3)

    def test_part_that_starts_near_a_sharp_corner(self):
        """3 pt before the tip the two sides are 0.5 pt apart, but 6 pt of line lie between them. At the tip it is no matter."""
        report, side = self.report(way((50, 100), (500, 100), (60, 177))), math.dist((500, 100), (104, 169.3))
        for near in ([(497, 100), (104, 169.3)], [(104, 169.3), (497, 100)]):
            self.refused("point [12] more than once", report, near, part=True)
            self.assertAlmostEqual(choose_path(report, near, tolerance_pt=0.2, part=True)["length_pt"], 3 + side, places=3)
        self.assertAlmostEqual(choose_path(report, [(499.4, 100.1), (104, 169.3)], part=True)["length_pt"], side, delta=1)

    def test_points_in_another_order_are_refused(self):
        error = self.refused("0 fit", self.report(way(*BEND)), [(50, 50), (260, 300), (260, 130)], part=True)
        self.assertIn("another order", error.nearby[0]["why_not"])

    def test_covered_part_of_a_line_that_shows_elsewhere(self):
        report = self.report(way((50, 200), (550, 200)) + "1 g 95 190 60 20 re f")
        self.assertEqual(choose_path(report, [(50, 200), (550, 200)])["covered"], [[45, 105]])
        self.refused("does not show", report, [(100, 200), (150, 200)], part=True)

    def test_runs_on_the_repository_sheet_agree_with_its_printed_stations(self):
        """Stations come from the texts of the sheet, the plan coordinates of 0+000 and the scale from it as well."""
        report = repository_sheet()
        runs = {"S-M1": ((238.35, 1024), (654.47, 1024)), "S-M2": ((686.22, 1024), (1054.41, 1084.78)),
                "S-RCE1": ((1054.41, 1084.78), (1132.26, 1100.26)), "S-M3": ((1171.18, 1107.99), (1588.21, 1037.34))}
        schedule = {name: (float(a[0]) * 1000 + float(a[1:].replace("+", "")), float(b[0]) * 1000 + float(b[1:].replace("+", "")))
                    for name, a, b in re.findall(r"(S-\w+)\s+(\d\+[\d.]+)\s+(\d\+[\d.]+)",
                                                 "\n".join(line["text"] for line in report["text_lines"]))}
        self.assertEqual(set(schedule), set(runs))
        with fitz.open(ROOT / "examples" / "synthetic_sheet_marked.pdf") as marked:  # the same runs, saved by the PDF tool
            saved = {marked.xref_get_key(xref, "Subj")[1].split(" | ")[1]:
                     [float(n) for n in marked.xref_get_key(xref, "Vertices")[1].strip("[]").split()]
                     for xref, kind, _ in marked[0].annot_xrefs() if kind == fitz.PDF_ANNOT_POLY_LINE}
        for name, near in runs.items():
            with self.subTest(name):
                found = choose_path(report, near, part=True)
                start, end = schedule[name]
                self.assertAlmostEqual(found["length_pt"] / 72 * 0.0254 * 500, end - start, delta=0.01)
                self.assertPoints(found["points"], list(zip(saved[name][::2], saved[name][1::2])), within=0.02)
                self.assertEqual(found["style"]["dashes"], "[ 5 3 ] 0")
        whole = choose_path(report, [(210, 1024), (1627.32, 1029.556)])
        self.assertAlmostEqual(whole["length_pt"] / 72 * 0.0254 * 500, 253.03, delta=0.05)


class FrameTests(PathCase):
    PAGES = [(rotation, crop, media) for rotation in (0, 90, 180, 270)
             for crop in (None, "[40 60 520 340]", "[-30 -30 520 340]") for media in (None, "[-50 -40 550 360]", "[550 360 -50 -40]")]

    def keys(self, rotation, crop, media):
        return [(key, value) for key, value in (("Rotate", str(rotation)), ("CropBox", crop), ("MediaBox", media)) if value]

    def test_points_come_back_as_they_are_written_in_the_file(self):
        """The operators are in PDF user space whatever the page boxes and the rotation are."""
        line = [(100, 100), (300, 100), (420, 250)]
        path = self.save(way(*line) + way((100, 300), (300, 300)), more_pages=[self.keys(*page) for page in self.PAGES[1:]])
        for number, page in enumerate(self.PAGES):
            with self.subTest(page=page):
                report = inspect_pdf(path, number)
                self.assertPoints(choose_path(report, [line[0], line[-1]])["points"], line)
                shown = to_reader(report, line)
                self.assertPoints(to_user_space(report, shown), line)
                self.assertPoints(choose_path(report, [shown[0], shown[-1]], frame="reader")["points"], line)

    def test_y_that_was_not_turned_around_is_noticed(self):
        report = self.report(way((50, 120), (200, 120), (300, 180)))
        shown = to_reader(report, [(50, 120), (300, 180)])
        self.assertEqual(shown, [[50, 280], [300, 220]])
        self.refused("A line fits if the points are read in the frame 'reader'", report, shown)
        self.refused("A line fits if the points are read in the frame 'pdf'", report, [(50, 120), (300, 180)], frame="reader")
        self.refused("frame: expected", report, shown, frame="up")

    def test_user_unit_is_refused(self):
        report = self.report(way((50, 120), (200, 120)), keys=[("UserUnit", "2")])
        self.refused("UserUnit", report, [(50, 120), (200, 120)])

    def test_malformed_points(self):
        report = self.report(way((50, 120), (200, 120)))
        for near in ([], [(50, 120)], None, [(50, 120), (200, float("nan"))], [(50, 120), (200,)], [(50, 120), "200"],
                     [(50, 120), (50, 120)], [(50, 120), (55, 120)]):
            with self.subTest(near=near), self.assertRaises(TargetRefusal):
                choose_path(report, near)
        for tolerance in (0, -1, 6, True, None):
            with self.subTest(tolerance=tolerance), self.assertRaises(TargetRefusal):
                choose_path(report, [(50, 120), (200, 120)], tolerance_pt=tolerance)


class SheetTests(PathCase):
    def test_the_lines_of_a_sheet_are_joined_once_for_all_questions(self):
        """The answers are those of a sheet of its own for each question, also after a line was turned or refused."""
        report = self.report(" 1 w" + way(*BEND) + way((60, 60), (300, 60)) + way((300, 60), (300, 120)) + way((180, 60), (180, 150))
                             + way((180, 150), (240, 150), (240, 60)) + " 3 w" + way((60, 90), (150, 90)))
        sheet, questions = Sheet(report), [(BEND, {}), (BEND[::-1], {}), ([(60, 60), (300, 120)], {}), ([(300, 120), (60, 60)], {}),
                                           ([(60, 90), (150, 90)], {}), ([(150, 90), (70, 90)], {"part": True}), (BEND, {})]
        answers = []
        for near, how in questions * 2:
            for given in ({}, {"sheet": sheet}):
                try:
                    answers.append(json.dumps(choose_path(report, near, **how, **given)))
                except TargetRefusal as refusal:
                    answers.append(str(refusal))
        self.assertEqual(answers[::2], answers[1::2])
        self.assertEqual(len(set(answers)), 6)
        self.assertEqual(sum("not the only way" in answer for answer in answers), 8)
        with self.assertRaisesRegex(TargetRefusal, "another report"):
            choose_path(dict(report), BEND, sheet=sheet)


class NearTests(unittest.TestCase):
    """The grid only saves time: it has to find what looking at every segment finds."""

    def test_the_grid_finds_what_looking_at_every_segment_finds(self):
        some = random.Random(7)

        def at():  # also negative, and often exactly on a line of the grid
            return [some.choice((some.uniform(-60, 240), 5.0 * some.randint(-12, 48))) for _ in (0, 1)]

        def segment(a):
            return some.choice((at(), [a[0], at()[1]], [at()[0], a[1]], [a[0] + some.uniform(-2, 2), a[1] + some.uniform(-2, 2)]))
        lines = []
        for number in range(700):  # the last 300 lie in one corner, as text drawn in strokes does
            points = [at() if number < 400 else [some.uniform(100, 108), some.uniform(100, 108)]]
            for _ in range(some.randint(1, 5)):
                points.append(segment(points[-1]) if number < 400 else [some.uniform(100, 108), some.uniform(100, 108)])
            lines.append({"points": points})
        near, hits = Near(lines), 0
        self.assertTrue(near.fine)
        for within in (JOIN, 0.5, 1, 5, 12.5, 40):
            for _ in range(120):
                a, b = (line := some.choice(lines))["points"][:2]
                point = some.choice((at(), a, [(p + q) / 2 for p, q in zip(a, b)]))
                every = {(number, step): distance for number, line in enumerate(lines)
                         for step, (p, q) in enumerate(zip(line["points"], line["points"][1:])) if (distance := _nearest(point, p, q)[0]) <= within}
                hits += len(every)
                self.assertEqual(near.at(point, within), every)
        self.assertGreater(hits, 2000)


# Two views on one sheet, 600 x 400 pt. Plan 1:500 at the left, detail 1:50 at the right. 100 mm on paper are 283.46 pt.
KNOWN = 40 * M  # 40 mm on paper: 20 m in the plan, 2 m in the detail
PLAN = {"viewport": "plan", "page_index": 0, "box": [20, 20, 290, 380],
        "resolved": {"ratio": 500, "read_from": "title under the view"},
        "verified": {"basis": "scale bar 0 to 20 m", "known_m": 20, "points": [[40, 40], [40 + KNOWN, 40]]}}
DETAIL = {"viewport": "detail A", "page_index": 0, "box": [310, 20, 580, 380],
          "resolved": {"ratio": 50, "read_from": "title under the detail"},
          "verified": {"basis": "scale bar 0 to 2 m", "known_m": 2, "points": [[330, 40], [330 + KNOWN, 40]]}}
RUN = [(50, 200), (50 + 60 * M, 200)]  # 60 mm on paper
SAME_IN_DETAIL = [(340, 200), (340 + 60 * M, 200)]


def of(report, views):
    """The views as somebody would write them for this drawing."""
    return [dict(view, source_sha256=report["source_sha256"]) for view in views] if isinstance(views, list) else views


def changed(view, **changes):
    return {**json.loads(json.dumps(view)), **changes}


class ViewTests(PathCase):
    def drawing(self, extra="", plan="SCALE 1:500", detail="SCALE 1:50"):
        return self.report(way(*RUN) + way(*SAME_IN_DETAIL) + text(40, 60, plan) + text(330, 60, detail) + extra)

    def length(self, report, views, near=RUN, **how):
        return preview_length(report, choose_path(report, near, **how), of(report, views))

    def test_two_views_with_two_scales_on_one_page(self):
        """The same 60 mm on paper: 30 m in the plan, 3 m in the detail."""
        report = self.drawing()
        for near, expected, name in ((RUN, 30, "plan"), (SAME_IN_DETAIL, 3, "detail A")):
            found = self.length(report, [PLAN, DETAIL], near)
            self.assertEqual((found["blocked"], found["view"], found["printed_scale_agrees"]), ([], name, True))
            self.assertAlmostEqual(found["length_m"], expected, places=3)
        wrong = [changed(PLAN, resolved=DETAIL["resolved"]), DETAIL]
        found = self.length(report, wrong)
        self.assertIsNone(found["length_m"])
        self.assertRegex(" ".join(found["blocked"]), "1:50 was given, but the sheet prints another scale")
        self.assertRegex(" ".join(found["blocked"]), "a known 20 m measures 2.00 m")

    def test_no_length_without_one_clear_and_tested_scale(self):
        across = way((200, 300), (400, 300))
        cases = {
            "no view lies under this line": (self.drawing(), [DETAIL], RUN),
            "several views lie under this line: plan, inset": (self.drawing(), [PLAN, changed(PLAN, viewport="inset")], RUN),
            "several views lie under this line: plan, detail A": (self.drawing(across), [PLAN, DETAIL], [(200, 300), (400, 300)]),
            "leaves the view plan": (self.drawing(), [changed(PLAN, box=[20, 20, 200, 380])], RUN),
            "SCALE_RESOLVED missing": (self.drawing(), [changed(PLAN, resolved=None, verified=None)], RUN),
            "SCALE_VERIFIED missing": (self.drawing(), [changed(PLAN, verified=None)], RUN),
            "was compared with the place it was read from":
                (self.drawing(), [changed(PLAN, verified=dict(PLAN["verified"], basis="Title under the view"))], RUN),
            "a known 20 m measures 16.00 m": (self.drawing(plan="SCALE 1:400"), [changed(
                PLAN, resolved={"ratio": 400, "read_from": "title under the view"})], RUN),
            "known length lies outside the box":
                (self.drawing(), [changed(PLAN, box=[20, 150, 290, 380])], RUN),
            "the known length lies in several views":
                (self.drawing(), [PLAN, changed(DETAIL, box=[30, 30, 60, 50])], RUN),
            "NOT TO SCALE: 'N.T.S.' in the view": (self.drawing(text(200, 350, "N.T.S.")), [PLAN, DETAIL], RUN),
            "NOT TO SCALE: 'DETAIL NTS' 2 pt beside": (self.drawing(text(40, 9, "DETAIL NTS")), [PLAN, DETAIL], RUN),
            "does not show": (self.drawing(" 1 g" + text(200, 350, "NOT TO SCALE")), [PLAN], RUN),
            "prints another scale: 'SCALE 1:250'": (self.drawing(plan="SCALE 1:250"), [PLAN, DETAIL], RUN),
            "prints another scale: '1:250'": (self.drawing(text(200, 350, "1:250")), [PLAN, DETAIL], RUN),
            "cannot read: 'SCALE 1/500'": (self.drawing(plan="SCALE 1/500"), [PLAN, DETAIL], RUN),
            "no scale is printed at this view, and elsewhere the sheet only has 'SCALE 1:250'":
                (self.drawing(text(520, 380, "SCALE 1:250"), plan="PLAN"),
                 [changed(PLAN, box=[20, 20, 290, 250]), changed(DETAIL, box=[310, 20, 580, 250])], RUN),
            "as in a profile: 'H 1:500   V 1:100'": (self.drawing(plan="H 1:500   V 1:100"), [PLAN, DETAIL], RUN),
            "as in a profile: 'SCALE 1:500 VERT. EXAG. 5:1'": (self.drawing(plan="SCALE 1:500 VERT. EXAG. 5:1"), [PLAN, DETAIL], RUN),
            "as in a profile: 'VERTICAL EXAGGERATION 5X'": (self.drawing(text(200, 350, "VERTICAL EXAGGERATION 5X")), [PLAN], RUN),
            "as in a profile: 'SCALE 1:500/1:100'": (self.drawing(plan="SCALE 1:500/1:100"), [PLAN, DETAIL], RUN),
            "as in a profile: 'SCALE 1:500/100'": (self.drawing(plan="SCALE 1:500/100"), [PLAN, DETAIL], RUN),
            "as in a profile: 'H:1:500 V:1:100'": (self.drawing(plan="H:1:500 V:1:100"), [PLAN, DETAIL], RUN),
            "prints another scale: 'DETAIL A/1:20'": (self.drawing(text(200, 350, "DETAIL A/1:20")), [PLAN, DETAIL], RUN),
            "prints another scale: 'DETAIL A:1:20'": (self.drawing(text(200, 350, "DETAIL A:1:20")), [PLAN, DETAIL], RUN),
            "cannot read: 'DETAIL 1:1:20'": (self.drawing(text(200, 350, "DETAIL 1:1:20")), [PLAN, DETAIL], RUN),
            "prints another scale: 'DETAIL A 1:20'": (self.drawing(text(200, 350, "DETAIL A 1:20")), [PLAN, DETAIL], RUN),
            "prints another scale: 'SLOPE DETAIL 1:20'": (self.drawing(text(200, 350, "SLOPE DETAIL 1:20")), [PLAN, DETAIL], RUN),
            "prints another scale: 'TAPERED INLET 1:20'":
                (self.drawing(text(200, 350, "TAPERED INLET 1:20")), [PLAN, DETAIL], RUN),
            "prints another scale: 'SLOPE PROTECTION 1:20'":
                (self.drawing(text(200, 350, "SLOPE PROTECTION 1:20")), [PLAN, DETAIL], RUN),
            "prints another scale: 'SLOPE 2 1:20'": (self.drawing(text(200, 350, "SLOPE 2 1:20")), [PLAN, DETAIL], RUN),
            "prints another scale: 'SECTION A-A (1:10)'":
                (self.drawing(text(200, 350, r"SECTION A-A \(1:10\)")), [PLAN, DETAIL], RUN),
            "prints another scale: '1/2\" = 1":
                (self.drawing(text(200, 350, "1/2\" = 1'-0\"")), [PLAN, DETAIL], RUN),
            "NOT TO SCALE: 'NOT-TO-SCALE' in the view": (self.drawing(text(200, 350, "NOT-TO-SCALE")), [PLAN, DETAIL], RUN),
            "NOT TO SCALE: 'NOT TO SCALE' in the view":
                (self.drawing(text(200, 350, "NOT TO") + text(200, 340, "SCALE")), [PLAN, DETAIL], RUN),
            "NOT TO SCALE: 'PLAN NOT TO SCALE' in the view":
                (self.drawing(text(200, 350, "PLAN NOT") + text(210, 340, "TO") + text(205, 330, "SCALE")), [PLAN, DETAIL], RUN),
        }
        for words, (report, views, near) in cases.items():
            with self.subTest(words):
                found = self.length(report, views, near)
                self.assertIsNone(found["length_m"])
                self.assertIsNone(found["scale"])
                self.assertFalse(found["printed_scale_agrees"])
                self.assertIn(words, " / ".join(found["blocked"]))

    def test_second_scale_of_a_profile_in_every_way_it_is_printed(self):
        """Sloping line in a view that was tested along the stations only. Each note has one scale across and one up."""
        for note in ("1:500H/100V", "1:500 (H) / 100 (V)", "1:500 / V 100", "1:500 & 100", "1:500 AND 100", "1:500 HORIZ. 100 VERT.",
                     "1:500 HORIZONTAL", "H 1:500, V AS NOTED", "HORIZONTAL SCALE 1:500", "HOR. 1:500", "1 cm = 5 m H",
                     "1 cm = 5 m / 1 m", "1 cm = 5 m / 1", "1:500 @ A1 HORIZONTAL", "1:500 @ A1 (H)", "1:500 @A1 HORIZ., VERT. AS NOTED", "1:500 HORIZONTALLY",
                     "HORIZONTAL SCALE (A1) 1:500", "HORIZONTAL SCALE A1 1:500", "H @ A1 1:500", "1:500, 100 VERT", "1:500 - 100 (V)",
                     "1:500; 100 V", "1:500 24x36 HORIZ", "1:500 STATIONS (HORIZ.)", "1:500 HORIZ. & VERT. AS NOTED", "1:500 H & V 100",
                     "HORIZ. & VERT. 100, 1:500"):
            with self.subTest(note):
                printed = note.replace("(", r"\(").replace(")", r"\)")
                found = self.length(self.drawing(plan="PROFILE  SCALE " + printed), [PLAN, DETAIL])
                self.assertEqual((found["length_m"], found["printed_scale_agrees"]), (None, False))
                self.assertIn("as in a profile: 'PROFILE SCALE", " ".join(" ".join(found["blocked"]).split()))
        view = changed(PLAN, resolved={"ratio": 480, "read_from": "title under the view"}, verified=dict(PLAN["verified"], known_m=19.2))
        for note, expected in (("1\"=40'", 28.8), ("1\"=40'/4'", None), ("1\"=40'H/4'V", None), ("1\"=40'-0\" & 4'-0\"", None),
                               ("1 INCH = 40 FEET HORIZ", None), ("1\"=40' (A1) HORIZ", None), ("1\"=40' HORIZ & VERT 4'", None),
                               ("1\"=40'/4", None), ("1\"=40' / 4 VERT", None), ("1\"=40'/5.0", None), ("1\"=40' | 101", 28.8),
                               ("HORIZ & VERT 1\"=40'", 28.8), ("1\"=40' H&V", 28.8)):
            with self.subTest(note):
                found = self.length(self.drawing(plan="SCALE " + note), [view, DETAIL])["length_m"]
                self.assertEqual(found and round(found, 3), expected)

    def test_profile_scale_in_the_title_block_for_a_view_without_a_note(self):
        """The profile has only its name, and its known length lies along the stations. The scales stand in the title block."""
        views = [changed(PLAN, box=[20, 20, 290, 290])]
        cases = {"SCALE H 1:500 V 1:100": None, "HORIZ. 1:500  VERT. 1:100": None, "SCALE 1:500/100": None, "HORIZONTAL SCALE 1:500": None,
                 "HORIZONTAL SCALE": None, "SCALE VERT.": None, "HORIZONTAL AND VERTICAL SCALE 1:500": 30,
                 "SCALE 1:500 VERTICAL EXAGGERATION 5X": None, "SCALE 1:500 N.T.S.": None, "SCALE 1:500": 30, "SCALES 1:500": 30}
        for note, expected in cases.items():
            with self.subTest(note):
                report = self.report(way(*RUN) + text(40, 60, "PROFILE") + text(40, 385, note) + text(400, 385, "DETAIL B 1:20, 1:10"))
                found = self.length(report, views)
                self.assertEqual((found["length_m"] and round(found["length_m"], 3), found["printed_scale_agrees"]), (expected, bool(expected)))
                if not expected:
                    self.assertIn("no scale is printed at this view, and elsewhere the sheet has", " / ".join(found["blocked"]))

    def test_letters_beside_a_scale_that_name_no_direction(self):
        for note in ("H 1:500 V 1:500", "SECTION H-H 1:500", "DETAIL V 1:500", "1:500 V-DITCH", "HORIZONTAL CONTROL PLAN 1:500", "1:500 @ A1",
                     "HORIZ. AND VERT. SCALE 1:500", "HORIZONTAL & VERTICAL SCALE 1:500", "SCALE 1:500 HORIZ. & VERT.", r"SCALE 1:500 \(H&V\)",
                     "SCALE 1:500 H/V", "HORIZONTAL AND VERTICAL CONTROL PLAN 1:500", "VERTICAL CURVE PLAN 1:500", "SCALE 1:500 VER 2"):
            with self.subTest(note):
                self.assertAlmostEqual(self.length(self.drawing(plan=note), [PLAN, DETAIL])["length_m"], 30, places=3)

    def test_notes_that_do_not_speak_against_a_scale(self):
        for name, extra, plan in (("slope", text(200, 350, "SLOPE 1:3"), "SCALE 1:500"),
                                  ("batter", text(200, 350, "BATTER 1:1.5 MAX"), "SCALE 1:500"),
                                  ("other words of a slope", text(200, 350, r"SIDE SLOPES 1:3 \(33%\) OR FLATTER, TYP.")
                                   + text(200, 330, "H:V = 1:2"), "SCALE 1:500"),
                                  ("two texts far apart", text(60, 350, "DO NOT") + text(200, 250, "SCALE BAR"), "SCALE 1:500"),
                                  ("title block", text(200, 350, "DO NOT SCALE DRAWING"), "SCALE 1:500"),
                                  ("title block for a view without a note", text(520, 390, "SCALE 1:500"), "PLAN"),
                                  ("in the other view", text(400, 350, "DETAIL B NTS"), "SCALE 1:500"),
                                  ("other words for it", "", "SCALE 1 mm = 0.5 m"), ("nothing printed", "", "PLAN")):
            with self.subTest(name):
                views = [changed(PLAN, box=[20, 20, 290, 370]), changed(DETAIL, box=[310, 20, 580, 370])]
                if "title block for" in name:
                    views = [changed(view, box=[*view["box"][:3], 250]) for view in views]
                found = self.length(self.drawing(extra, plan), views)
                self.assertAlmostEqual(found["length_m"], 30, places=3)
                self.assertEqual(found["printed_scale_agrees"], name != "nothing printed")

    def test_a_note_that_contradicts_the_view_it_stands_at_speaks_to_the_others_as_well(self):
        """A real sheet: two views at 1:750 by the file, and the only printed note, 1:1000, beside the first one.

        With both views given, the second got a length and nobody was told; given alone, it was refused.
        """
        def alike(name, box):
            return changed(DETAIL, viewport=name, box=box, resolved=PLAN["resolved"], verified=dict(DETAIL["verified"], known_m=20))
        second = alike("plan B", DETAIL["box"])
        report = self.drawing(plan="SCALE 1:1000", detail="PLAN B")
        words = "no scale is printed at this view, and elsewhere the sheet only has 'SCALE 1:1000'"
        for views in ([PLAN, second], [second]):
            found = self.length(report, views, SAME_IN_DETAIL)
            self.assertIsNone(found["length_m"])
            self.assertIn(words, " / ".join(found["blocked"]))
        # the first view explains the note, or the sheet prints the ratio somewhere as well: a length, and what is printed is said
        explained = changed(PLAN, resolved={"ratio": 1000, "read_from": "title under the view"}, verified=dict(PLAN["verified"], known_m=40))
        found = self.length(report, [explained, second], SAME_IN_DETAIL)
        self.assertAlmostEqual(found["length_m"], 30, places=3)
        self.assertEqual((found["printed_scale_agrees"], found["printed_scale"]), (False, "nowhere on the sheet"))
        self.assertEqual([(note["text"], note["where"]) for note in found["scale_notes"]], [("SCALE 1:1000", "at the view plan")])
        found = self.length(self.drawing(text(520, 390, "SCALE 1:500"), plan="SCALE 1:1000", detail="PLAN B"),
                            [PLAN, alike("plan B", [310, 20, 580, 300])], SAME_IN_DETAIL)
        self.assertAlmostEqual(found["length_m"], 30, places=3)
        self.assertEqual((found["printed_scale_agrees"], found["printed_scale"]), (True, "elsewhere on the sheet"))

    def test_where_the_scale_of_a_view_is_printed(self):
        views = [changed(PLAN, box=[20, 20, 290, 250]), changed(DETAIL, viewport="plan B", box=[310, 20, 580, 250],
                                                               resolved=PLAN["resolved"], verified=dict(DETAIL["verified"], known_m=20))]
        for where, plan, other, extra in (("at this view", "SCALE 1:500", "PLAN B", ""), ("only at another view: plan B", "PLAN A", "SCALE 1:500", ""),
                                          ("elsewhere on the sheet", "PLAN A", "PLAN B", text(520, 390, "SCALE 1:500")), ("nowhere on the sheet", "PLAN A", "PLAN B", "")):
            with self.subTest(where):
                found = self.length(self.drawing(extra, plan=plan, detail=other), views)
                self.assertAlmostEqual(found["length_m"], 30, places=3)
                self.assertEqual((found["printed_scale"], found["printed_scale_agrees"]), (where, where in ("at this view", "elsewhere on the sheet")))

    def test_not_to_scale_in_the_title_block_holds_for_a_view_without_a_note(self):
        """12 views on 3 real sheets: the sheet says N.T.S. once, in the title block, and each view got a length."""
        views = [changed(PLAN, box=[20, 20, 290, 250]), changed(DETAIL, box=[310, 20, 580, 250])]
        found = self.length(self.drawing(text(520, 390, "SCALE: N.T.S."), plan="PLAN", detail="DETAIL A"), views)
        self.assertIsNone(found["length_m"])
        self.assertIn("no scale is printed at this view, and elsewhere the sheet has NOT TO SCALE: 'SCALE: N.T.S.'", " / ".join(found["blocked"]))
        self.assertIn("if that belongs to another view, give that view as well; its name, page and box are enough", " / ".join(found["blocked"]))
        # one that prints its scale is not concerned, nor one whose scale the sheet prints somewhere, nor the plan when a detail is meant
        for extra, plan in ((text(520, 390, "SCALE: N.T.S."), "SCALE 1:500"), (text(520, 390, "SCALE: N.T.S.") + text(300, 385, "SCALE 1:500"), "PLAN"),
                            (text(400, 230, "DETAIL A NTS"), "PLAN")):
            with self.subTest(extra=extra, plan=plan):
                self.assertAlmostEqual(self.length(self.drawing(extra, plan=plan, detail="DETAIL A"), views)["length_m"], 30, places=3)
        with self.subTest("a plan with nothing but a scale bar, beside a key plan"):
            drawing = self.drawing(text(520, 390, "KEY PLAN N.T.S."), plan="PLAN", detail="DETAIL A")
            self.assertIsNone(self.length(drawing, views[:1])["length_m"])
            key_plan = {"viewport": "key plan", "page_index": 0, "box": [500, 380, 590, 398]}
            self.assertAlmostEqual(self.length(drawing, [views[0], key_plan])["length_m"], 30, places=3)

    def test_ordinary_slope_notes_are_no_scale(self):
        for note, length in (("DITCH SIDE SLOPES 1:3", 30), ("SLOPE 1:3 TO MATCH EXISTING GROUND", 30), ("EMBANKMENT SLOPE 1:2", 30),
                             ("GRASSED SLOPE 1:3", 30), ("1:3 SLOPE TO DITCH", 30), ("RIPRAP ON 1:2 SLOPE", 30), ("SLOPES 1:3 U.N.O.", 30),
                             ("SLOPE AT MAX. 1:1.5 TO DITCH", 30),
                             ("SLOPE OF 1:3", 30), ("SLOPES TO BE 1:3 IN CUT", 30), ("1:3 SIDESLOPES", 30), ("1:3 BACKSLOPE", 30),
                             ("1:3 BACK SLOPE", 30), ("BACKSLOPE DETAIL 1:3", None), ("SLOPE OF CULVERT INLET 1:20", None), ("EMBANKMENT SLOPE 1:20", None), ("DITCH SLOPE DETAIL 1:2", None),
                             ("SLOPE PROTECTION 1:2", None), ("TAPERED INLET 1:2", None), ("DITCH SLOPE 1:3 SCALE 1:4", None)):
            with self.subTest(note):
                found = self.length(self.drawing(text(200, 350, note, 5)), [PLAN, DETAIL])["length_m"]
                self.assertEqual(found and round(found, 3), length)

    def test_profile_on_the_repository_sheet_gives_no_length(self):
        """Along the profile 1:500 even passes the test with its own grid. Only the printed note tells."""
        report, views = repository_sheet(), json.loads((ROOT / "examples" / "views_synthetic.json").read_text(encoding="utf-8"))
        surface = next(line for line in list_lines(report, [(210, 1584 - 1164.57)], within=3) if line["segments"] > 100)
        chosen = choose_path(report, [surface["from"], surface["to"]])
        found = preview_length(report, chosen, views)
        self.assertIsNone(found["length_m"])
        self.assertEqual(len(found["blocked"]), 1)
        self.assertIn("different scales, for example across and up", found["blocked"][0])
        run = choose_path(report, [(686.22, 1024), (1054.41, 1084.78)], part=True)  # S-M2, 0+084.00 to 0+150.00
        self.assertAlmostEqual(preview_length(report, run, views)["length_m"], 66, delta=0.01)

    def test_printed_ratios(self):
        for words, expected in (("SCALE 1:500", [500]), ("H 1:500 V 1:100", [500, 100]), ("1:1,000", [1000]), ("1:1 000", [1000]),
                                ("1 : 250 @ A1", [250]), ("1:1.5", [1.5]), ("1\"=20'", [240]), ("SCALE: 1/8\" = 1'-0\"", [96]),
                                ("1 1/2\" = 1'-0\"", [8]), ("1 mm = 0.5 m", [500]), ("1 INCH = 40 FEET", [480]),
                                ("1:500/1:100", [500, 100]), ("SCALE 1:500/100", [500, 100]), ("1:1,000 / 200", [1000, 200]),
                                ("H:1:500 V:1:100", [500, 100]), ("SCALE:1:20", [20]), ("DETAIL A/1:20", [20]),
                                ("DETAIL A:1:20", [20]), ("DETAIL 3:1:20", [20]), ("DETAIL 3/1:20", [20]),
                                ("1\"=40'/1\"=4'", [480, 48]), ("DETAIL A/1/2\"=1'-0\"", [24]), ("1:1:6 MORTAR", []),
                                ("SCALE 1:500/24.12.2026", [500]), ("SCALE 1:500 / 2026-12-24", [500]), ("1:500/24/12/2026", [500]),
                                ("SCALE 1:500 / 3 OF 5", [500]),
                                ("SCALE 1:500 | 2026", [500]), ("1:500 | 24 DEC 2026", [500]), ("1:500/24-DEC-26", [500]),
                                ("SCALE 1:500 | 101", [500]), ("1:500 | 100", [500, 100]), ("1:200/2000", [200, 2000]),
                                ("1:500/125", [500, 125]), ("1:960/192", [960, 192]), ("1\"=40'/4/24/2026", [480]),
                                ("1\"=40' / 24.12.2026", [480]), ("1\"=40' / 3 OF 5", [480]), ("1\"=40'/1/2\"=1'", [480, 24]),
                                ("1\"=40' / 1 1/2\"=1'", [480, 8]), ("1 cm = 5 m / 1 cm = 1 m", [500, 100]), ("1 cm = 5 m/1", [500, 100]), ("SCALE 1:500/2", [500]), ("1:100/2", [100, 2]), ("1:1000/50", [1000, 50]),
                                ("0.1:5", []), ("SCALE 1:500/A1", [500]), ("STA 11:500", []), ("1:2:4 MIX", []), ("10:30", []), ("SCALE 1:0", [])):
            with self.subTest(words):
                self.assertEqual(printed_ratios(words), expected)

    def test_views_of_another_file_give_no_length(self):
        """The same run and the same views file, but the sheet was issued again at another scale and does not print it."""
        old, new = (self.report(way(*RUN) + text(40, 60, f"PLAN REV {rev} SCALE AS SHOWN")) for rev in "AB")
        views = of(old, [PLAN])
        self.assertAlmostEqual(preview_length(old, choose_path(old, RUN), views)["length_m"], 30, places=3)
        found = preview_length(new, choose_path(new, RUN), views)
        self.assertEqual((found["length_m"], found["scale"]), (None, None))
        self.assertIn("the views belong to another file; read the scale on this one", found["blocked"][0])
        self.assertIn(new["source_sha256"], found["blocked"][0])
        both = preview_length(new, choose_path(new, RUN), views + of(new, [PLAN]))
        self.assertAlmostEqual(both["length_m"], 30, places=3)

    def test_view_that_was_not_renewed_with_the_others_blocks(self):
        """The plan has the hash of this file, the detail that of the one before. Nobody knows what lies under its box now."""
        report, old = self.drawing(detail="DETAIL"), [dict(DETAIL, source_sha256="a" * 64)]
        found = preview_length(report, choose_path(report, RUN), of(report, [PLAN]) + old)
        self.assertIsNone(found["length_m"])
        self.assertIn("the views detail A belong to another file", found["blocked"][0])
        both = preview_length(report, choose_path(report, RUN), of(report, [PLAN, changed(DETAIL, viewport="DETAIL A")]) + old)
        self.assertAlmostEqual(both["length_m"], 30, places=3)

    def test_unusable_views_are_refused(self):
        report = self.drawing()
        chosen = choose_path(report, RUN)
        for name, views in (("no list", PLAN), ("empty", []), ("unknown field", [changed(PLAN, cutouts=1)]),
                            ("box upside down", [changed(PLAN, box=[20, 380, 290, 20])]), ("no name", [changed(PLAN, viewport=" ")]),
                            ("page as text", [changed(PLAN, page_index="0")]), ("same name", [PLAN, changed(DETAIL, viewport="Plan")]),
                            ("scale as a list", [changed(PLAN, resolved=[500])])):
            with self.subTest(name), self.assertRaisesRegex(TargetRefusal, "views"):
                preview_length(report, chosen, of(report, views))
        for name, view in (("no file", PLAN), ("file as a name", dict(PLAN, source_sha256="sheet.pdf"))):
            with self.subTest(name), self.assertRaisesRegex(TargetRefusal, "views.*source_sha256"):
                preview_length(report, chosen, [view])
        self.assertIn("no view lies", preview_length(report, chosen, of(report, [changed(PLAN, page_index=1)]))["blocked"][0])


class RowTests(PathCase):
    def setUp(self):
        super().setUp()
        self.report_ = self.report(way(*RUN) + text(40, 60, "SCALE 1:500"))
        self.chosen = choose_path(self.report_, RUN)
        self.preview = preview_length(self.report_, self.chosen, of(self.report_, [PLAN]))

    def row(self, **changes):
        fields = {"plan_id": "S-M1", "subject": "DUCT | S-M1 | synthetic run", "source_revision": "A", "preview": self.preview}
        return proposed_row(self.chosen, **{**fields, **changes})

    def test_row_is_a_proposal_and_cannot_become_a_measurement(self):
        item = self.row(bid_item_id="SYN-1")
        self.assertEqual(row_errors(item), [])
        self.assertFalse({"computed_quantity", "native_readback", "location_check", "independent_evidence"} & set(item))
        self.assertEqual((item["geometry"]["points"], item["created_by"]), (self.chosen["points"], "agent"))
        self.assertEqual(item["markup_id"], "OP-" + proposal_key(item)[:12].upper())
        self.assertEqual(self.row(bid_item_id="SYN-1"), item)
        proposed = add_event(item, "AI_PROPOSED", "agent", "2026-12-23T20:00:00Z")
        report = check({"schema_version": 2, "markups": [proposed]})
        self.assertEqual((report["result"], report["rows"][0]["scale_verified"]), ("RECORDED", True))
        self.assertIsNone(report["rows"][0]["measured_quantity"])
        with self.assertRaisesRegex(ValueError, "native readback absent"):
            add_event(proposed, "MEASURED", "agent", "2026-12-23T20:00:00Z")

    def test_scale_that_was_blocked_does_not_reach_the_register(self):
        report = self.report(way(*RUN) + text(40, 60, "PLAN NTS"))
        chosen = choose_path(report, RUN)
        preview = preview_length(report, chosen, of(report, [PLAN]))
        item = proposed_row(chosen, "S-M1", "DUCT | S-M1 | synthetic run", "A", preview)
        self.assertNotIn("scale", item)
        self.assertIn("no scale: NOT TO SCALE", item["note"])

    def test_edited_or_foreign_selection_is_refused(self):
        moved = dict(self.chosen, points=[[50, 210], self.chosen["points"][1]])
        with self.assertRaisesRegex(TargetRefusal, "was changed"):
            preview_length(self.report_, moved, of(self.report_, [PLAN]))
        with self.assertRaisesRegex(TargetRefusal, "was changed"):
            proposed_row(moved, "S-M1", "DUCT", "A")
        other = self.report(way(*RUN) + way((50, 300), (250, 300)), name="other.pdf")
        with self.assertRaisesRegex(TargetRefusal, "another page"):
            preview_length(other, self.chosen, of(other, [PLAN]))
        with self.assertRaisesRegex(TargetRefusal, "another page or line"):
            proposed_row(choose_path(other, [(50, 300), (250, 300)]), "S-M2", "DUCT", "A", self.preview)

    def test_row_that_the_register_would_refuse_is_not_made(self):
        for changes, words in (({"plan_id": " S-M1"}, "plan_id"), ({"subject": "QA CHECK - DO NOT SUM | trace"}, "do_not_sum"),
                               ({"source_revision": ""}, "source_revision"), ({"computed_quantity": 30}, "unknown field")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, words):
                self.row(**changes)
        self.assertTrue(self.row(subject="QA CHECK - DO NOT SUM | trace", do_not_sum=True)["do_not_sum"])


class PreviewTests(PathCase):
    @staticmethod
    def box_of(pixels, wanted):
        rows = [pixels.samples[y * pixels.stride:(y + 1) * pixels.stride] for y in range(pixels.height)]
        hits = [(n // 3, y) for y, row in enumerate(rows) if row.strip(b"\xff")
                for n in range(0, len(row), 3) if wanted(*row[n:n + 3])]
        return hits and [min(x for x, _ in hits), min(y for _, y in hits), max(x for x, _ in hits), max(y for _, y in hits)]

    def test_overlay_lies_on_the_line_on_turned_cropped_and_shifted_pages(self):
        line, pages = [(100, 100), (300, 100), (420, 250)], FrameTests.PAGES[::4]
        # Both lines belong to one drawing object, as in a file that puts all lines of a style into one path.
        path = self.save(" 100 100 m 300 100 l 420 250 l 100 101.5 m 300 101.5 l S ",
                         more_pages=[FrameTests.keys(self, *page) for page in pages[1:]])
        before = path.read_bytes()
        for number, page in enumerate(pages):
            with self.subTest(page=page):
                png = Path(self.tmp.name) / f"{number}.png"
                chosen = choose_path(inspect_pdf(path, number), [line[0], line[-1]])
                self.assertEqual(preview_path(path, chosen, png, dpi=72)["others_drawn"], 1)
                self.assertEqual(path.read_bytes(), before)
                with fitz.open(path) as doc:
                    black = self.box_of(doc[number].get_pixmap(), lambda r, g, b: max(r, g, b) < 150)
                red = self.box_of(fitz.Pixmap(str(png)), lambda r, g, b: r > 200 and g < 90 and b < 90)
                self.assertLessEqual(max(abs(p - q) for p, q in zip(black, red)), 2, (black, red))
                orange = self.box_of(fitz.Pixmap(str(png)), lambda r, g, b: r > 200 and 110 < g < 200 and b < 120)
                self.assertTrue(orange)

    def test_preview_draws_only_what_was_chosen_from_this_file(self):
        path = self.save(way(*BEND) + way((50, 60), (200, 60)))
        chosen, png = choose_path(inspect_pdf(path), [BEND[0], BEND[-1]]), Path(self.tmp.name) / "new.png"
        for name, selection in (("moved", dict(chosen, points=[[50, 60], [200, 60]])),
                                ("other request", dict(chosen, request=dict(chosen["request"], near=[(50, 60), (200, 60)]))),
                                ("no hash", dict(chosen, geometry_hash=None)), ("other page", dict(chosen, page_index=1))):
            with self.subTest(name), self.assertRaises(TargetRefusal):
                preview_path(path, selection, png)
        path.write_bytes(path.read_bytes() + b"\n% changed")
        with self.assertRaisesRegex(TargetRefusal, "SHA changed"):
            preview_path(path, chosen, png)
        self.assertFalse(png.exists())


class CommandTests(PathCase):
    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([str(arg) for arg in args])
        return code, out.getvalue()

    def test_exit_codes(self):
        path = self.save(way(*RUN) + way((50, 230), (200, 230)) + text(40, 60, "SCALE 1:500"))
        views, png = Path(self.tmp.name) / "views.json", Path(self.tmp.name) / "new.png"
        views.write_text(json.dumps(of(inspect_pdf(path), [PLAN])), encoding="utf-8")
        near = ("--near", " ".join(f"{x},{y}" for x, y in RUN))
        code, words = self.run_main(path, *near, "--views", views, "--preview-png", png)
        found = json.loads(words)
        self.assertEqual((code, found["length"]["length_m"], found["preview"]["status"]), (0, 30, "PREVIEW_ONLY_REVIEW_REQUIRED"))
        self.assertTrue(png.read_bytes().startswith(b"\x89PNG"))
        views.write_text(json.dumps(of(inspect_pdf(path), [changed(PLAN, verified=None)])), encoding="utf-8")
        code, words = self.run_main(path, *near, "--views", views)
        self.assertEqual((code, json.loads(words)["length"]["length_m"]), (1, None))
        code, words = self.run_main(path, *near, "--preview-png", png)
        self.assertEqual((code, words[:15]), (2, "REVIEW REQUIRED"))
        code, words = self.run_main(path, "--near", "50,200 50,300")
        self.assertEqual((code, words[:15]), (2, "REVIEW REQUIRED"))
        code, words = self.run_main(path, "--near", "60,215", "--list")
        self.assertEqual((code, len(json.loads(words))), (0, 2))
        code, words = self.run_main(path, "--near=-50,-20 -10,30")  # a page can start below zero
        self.assertEqual((code, words[:15]), (2, "REVIEW REQUIRED"))
        code, words = self.run_main(path, *near, "--max-items", 1)
        self.assertEqual((code, "more than 1 lines" in words, "--max-items" in words), (2, True, True))
        for extra in (("--views", views), ("--preview-png", png.with_name("other.png"))):
            with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
                self.run_main(path, "--near", "60,215", "--list", *extra)
            self.assertEqual(caught.exception.code, 2)

    def test_every_line_of_the_repository_sheet_is_either_whole_or_alone(self):
        """Nothing is lost on the way from items to lines: the lengths of both add up to the same."""
        report = repository_sheet()
        items = 0
        for item in report["vectors"]:
            if item["type"] == "line":
                items += math.dist(item["start"], item["end"])
            elif item["type"] == "bezier":
                items += length(flat_curve(item["points"])[0])
            elif item["type"] == "rectangle":
                items += 2 * (item["rect"][2] - item["rect"][0] + item["rect"][3] - item["rect"][1])
            else:
                a, b, d, c = item["points"]
                items += length([a, b, c, d, a])
        self.assertAlmostEqual(sum(length(line["points"]) for line in whole_lines(report)), items, places=4)
        self.assertEqual([note["text"] for note in scale_notes(report)], ["SCALE 1:500", "H 1:500   V 1:100"])


if __name__ == "__main__":
    unittest.main()
