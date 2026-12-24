"""Totals of a version 2 register and the export: every way found to get a wrong sum. Offline and synthetic."""
import contextlib
import copy
import hashlib
import io
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from markup_register import add_event, fingerprint  # noqa: E402
from quantity_export import (area_on, build_export, length_on, main, on_each_other, total_quantities,  # noqa: E402
                             verify_export)
from revision_lineage import add_revision, attach_register, current  # noqa: E402
from revision_lineage import main as lineage_main  # noqa: E402

AT = "2026-12-23T20:00:00Z"
SHA = {"A": "a" * 64, "B": "b" * 64}
SAVED = {"A": "e" * 64, "B": "d" * 64}  # every revision has its own file with the markups
# At 1:500 one metre is 2 mm on paper, 5.669291 points. All quantities below are worked out from that by hand.
M = 72 / 12.7
UNITS = {"Length": "m", "Area": "m2", "Volume": "m3", "Count": "ea"}


def line(x, y, metres):
    return [[x, y], [round(x + metres * M, 4), y]]


def box(x, y, wide, high):
    right, top = round(x + wide * M, 4), round(y + high * M, 4)
    return [[x, y], [right, y], [right, top], [x, top]]


def row(plan_id, kind, pts, quantity, bid_item="33.01", revision="A", states=("AI_PROPOSED", "MEASURED", "QA_CHECKED"), **changes):
    ident = changes.pop("markup_id", f"ID-{plan_id}")
    unit = UNITS[kind]
    item = {"markup_id": ident, "plan_id": plan_id, "subject": f"SCOPE | {plan_id} | synthetic", "page_label": "C-101",
            "source_revision": revision, "source_sha256": SHA[revision], "page_index": 0, "measurement_type": kind,
            "unit": unit, "do_not_sum": False, "bid_item_id": bid_item, "geometry": {"points": pts},
            "computed_quantity": quantity,
            "native_readback": {"saved_pdf_sha256": SAVED[revision], "source_pdf_sha256": SHA[revision], "native_markup_id": ident,
                                "measurement_type": kind, "unit": unit, "quantity": quantity, "points": pts},
            "location_check": {"image_sha256": "c" * 64, "on_intended_feature": True, "checked_by": "Fictional Person"},
            "independent_evidence": {"kind": "schedule", "ref": "synthetic list", "value": quantity}, "events": []}
    if kind != "Count":
        item["scale"] = {"viewport": "plan", "box": [0, 0, 2000, 2000], "resolved": {"ratio": 500, "read_from": "title"},
                         "verified": {"basis": "printed 100 m bar", "known_m": 100, "points": [[10, 10], [576.9291, 10]]}}
    item.update(changes)
    for state in states:
        item = add_event(copy.deepcopy(item), state, "agent", AT)
    return item


def register(*rows):
    return {"schema_version": 2, "markups": list(rows)}


def sheets(digest):
    parts = {name: digest * 64 for name in ("page", "linework", "text", "picture")}
    return [{"index": 0, "label": "C-101", "label_from": "pdf", "digest": fingerprint(parts), "parts": parts,
             "scale_notes": [], "markups": {"count": 0, "digest": "0" * 64}}]


def lineage(*names):
    result = None
    for name in names:
        result = add_revision(result, name, {"pdf_sha256": SHA[name], "reader": "synthetic", "sheets": sheets(name.lower())})
    return result


NOW = current(lineage("A"))
PIPES = (row("S-M1", "Length", line(100, 200, 50), 50), row("S-M2", "Length", line(100, 300, 25.5), 25.5))
MIXED = (*PIPES, row("R-1", "Area", box(100, 400, 20, 10), 200, "32.01"),
         row("E-1", "Volume", box(100, 600, 10, 10), 150, "31.01", depth_m=1.5),
         row("V-1", "Count", [[700, 700], [800, 700], [900, 700]], 3, "33.05"))


def total(*rows, source=NOW):
    return total_quantities(register(*rows), source, ())


class TotalTests(unittest.TestCase):
    def blocked(self, words, *rows, **more):
        report = total(*rows, **more)
        self.assertEqual((report["result"], report["totals"]), ("BLOCKED", []), report)
        self.assertRegex("; ".join(report["open"]), words)
        return report

    def test_every_kind_adds_up_by_bid_item(self):
        report = total(*MIXED)
        self.assertEqual((report["result"], report["open"]), ("TOTALS", []))
        self.assertEqual([(item["bid_item_id"], item["quantity"], item["unit"]) for item in report["totals"]],
                         [("31.01", 150, "m3"), ("32.01", 200, "m2"), ("33.01", 75.5, "m"), ("33.05", 3, "ea")])
        self.assertEqual(report["totals"][2]["plan_ids"], ["S-M1", "S-M2"])
        self.assertFalse(report["commercial_handoff_authorized"] or report["bax_reconciled"])

    def test_one_open_row_blocks_every_total(self):
        self.blocked("CHECK: independent evidence says 60", *MIXED[1:], row(
            "S-M1", "Length", line(100, 200, 50), 50, states=("AI_PROPOSED", "MEASURED"),
            independent_evidence={"kind": "schedule", "ref": "list", "value": 60}))
        self.blocked("MEASURED is not QA_CHECKED", PIPES[0], row(
            "S-M3", "Length", line(100, 500, 10), 10, states=("AI_PROPOSED", "MEASURED")))
        self.blocked("AI_PROPOSED is not QA_CHECKED", PIPES[0], row("S-M3", "Length", line(100, 500, 10), 10,
                                                                   states=("AI_PROPOSED",)))
        stale = copy.deepcopy(PIPES[0])
        stale["scale"]["viewport"] = "profile"
        self.blocked("evidence changed", stale, PIPES[1])
        self.blocked("sent back", PIPES[0], add_event(PIPES[1], "REJECTED-REWORK", "agent", AT, reason="wrong line"))

    def test_missing_native_measurement_blocks(self):
        for change in (None, dict(PIPES[1]["native_readback"], measurement_type="PolyLine")):
            broken = dict(copy.deepcopy(PIPES[1]), native_readback=change)
            self.blocked("native", PIPES[0], broken)

    def test_bid_item(self):
        self.blocked("no bid item", PIPES[0], row("S-M3", "Length", line(100, 500, 10), 10, None))
        self.blocked("no bid item, or one with padding", PIPES[0], row("S-M3", "Length", line(100, 500, 10), 10, "33.01 "))
        self.blocked("is spelled 'PIPE A' elsewhere", row("S-M1", "Length", line(100, 200, 50), 50, "PIPE A"),
                     row("S-M3", "Length", line(100, 500, 10), 10, "Pipe  a"))
        self.blocked("mixed units in bid item 33.01: m and m2", PIPES[0], row("R-1", "Area", box(100, 400, 20, 10), 200))

    def test_stale_revision_never_counts(self):
        self.blocked("stale: measured on revision A .*asked for is B", *PIPES, source=current(lineage("A", "B")))
        self.blocked("page 0 of revision A is not labelled C-9", PIPES[0], row("S-M9", "Length", line(100, 700, 5), 5,
                                                                             page_label="C-9"))
        self.assertEqual(total(PIPES[0], row("S-M9", "Length", line(100, 700, 5), 5, revision="B"))["result"], "MALFORMED")

    def test_line_that_was_sent_back_on_an_earlier_revision_waits_for_a_person(self):
        source = current(lineage("A", "B"))
        old = add_event(row("S-M1", "Length", line(100, 200, 50), 50), "REJECTED-REWORK", "agent", AT, reason="the gas main")
        corrected = add_event(dict(row("S-M1", "Length", line(100, 300, 50), 50), events=old["events"]), "MEASURED", "agent", AT)
        same, other = (row("S-M1", "Length", line(100, y, 50), 50, revision="B") for y in (200, 300))
        review = {"reviewer": "Fictional Estimator", "decision_ref": "SYN-1", "decided_on": AT[:10]}
        decided = add_event(same, "ESTIMATOR_REVIEWED", "agent", AT, review=review)
        for name, now, before, result, words in (
                ("the same line", same, old, "BLOCKED", "is still that line, a person has to confirm it"),
                ("corrected on A, and the wrong one again", same, corrected, "BLOCKED", "is still that line"),
                ("another line", other, old, "TOTALS", "this is another line; look whether that was the reason"),
                ("corrected on A, and that one again", other, corrected, "TOTALS", ""), ("a person decided", decided, old, "TOTALS", "")):
            with self.subTest(name):
                report = total_quantities(register(now), source, [("A", register(before))])
                texts = "; ".join(report["open"] + report["notes"])
                self.assertEqual((report["result"], words in texts, "the gas main" in texts), (result, True, bool(words)), report)

    def test_the_same_shape_that_was_sent_back_however_it_was_drawn(self):
        """On one revision and on the next: a loop from another corner or the middle of a side, a count in another order."""
        def spots(*xs):
            return [[x, 700.4] for x in xs]
        a, b, c, d = box(100, 200, 12.5, 12.5)
        m, a_box = [a[0], (a[1] + d[1]) / 2], [a, b, c, d]
        cases = {"another corner": ("Length", [a, b, c, d, a], [c, d, a, b, c], 50, True),
                 "the other way round": ("Length", [a, b, c, d, a], [b, a, d, c, b], 50, True),
                 "by hand from the middle of a side": ("Length", [a, b, c, d, a], [m, d, c, b, a, [m[0], m[1] - 1.5]], 50, True),
                 "an area that is a volume now": ("Volume", a_box, a_box, 312.5, True),
                 "a count in another order": ("Count", spots(700, 800, 900), spots(800, 700, 900.5), 3, True),
                 "another count": ("Count", spots(700, 800, 900), spots(800, 700, 902), 3, False),
                 "not closed any more": ("Length", [a, b, c, d, a], [a, b, c, d], 37.5, False)}
        for name, (kind, then, now, quantity, same) in cases.items():
            depth = {"depth_m": 2} if kind == "Volume" else {}
            before = {"Count": 3, "Volume": 156.25}.get(kind, 50)
            old = add_event(row("S-M1", "Area" if depth else kind, then, before), "REJECTED-REWORK", "agent", AT, reason="the old fence")
            again = dict(row("S-M1", kind, now, quantity, **depth), events=old["events"])
            for state in ("AI_PROPOSED", "MEASURED", "QA_CHECKED"):
                again = add_event(again, state, "agent", AT)
            for where, report in (("one revision", total(again)), ("the next one", total_quantities(
                    register(row("S-M1", kind, now, quantity, revision="B", **depth)), current(lineage("A", "B")), [("A", register(old))]))):
                with self.subTest(name, where=where):
                    self.assertEqual((report["result"], "the old fence" in " ".join(report["open"])),
                                     ("BLOCKED", True) if same else ("TOTALS", False), report)

    def test_a_decision_on_one_line_does_not_settle_another_one(self):
        """y=200 is the gas main and was sent back. A person decided on the line at y=300. Then y=200 comes again."""
        review = {"reviewer": "Fictional Estimator", "decision_ref": "SYN-1", "decided_on": AT[:10]}

        def at(y, revision, *before, decided=False, back=None):
            item = dict(row("S-M1", "Length", line(100, y, 50), 50, revision=revision), events=list(before))
            for state in ("AI_PROPOSED", "MEASURED", "QA_CHECKED"):
                item = add_event(item, state, "agent", AT)
            item = add_event(item, "ESTIMATOR_REVIEWED", "agent", AT, review=review) if decided else item
            return add_event(item, "REJECTED-REWORK", "agent", AT, reason=back, review=review) if back else item
        main = at(200, "A", back="the gas main")["events"]
        good = at(300, "A", *main, decided=True)
        short = at(300, "A", *main, decided=True, back="5 m short")
        on_b = at(300, "B", decided=True, back="5 m short")["events"]
        sources = {name: current(lineage(*names)) for name, names in (("A", "A"), ("B", "AB"))}
        for name, revision, now, before, reason in (
                ("on one revision", "A", at(200.2, "A", *short["events"]), [], "the gas main"),
                ("decided on A", "B", at(200, "B"), [("A", good)], "the gas main"),
                ("decided on B, sent back there", "B", at(200, "B", *on_b), [("A", at(200, "A", back="the gas main"))], "the gas main"),
                ("the line that was decided on", "B", at(300, "B"), [("A", good)], None),
                ("decided on the same line", "B", at(200, "B"), [("A", at(200.2, "A", *main, decided=True))], None),
                ("the same line, decided again", "A", at(200.2, "A", *short["events"], decided=True), [], None)):
            with self.subTest(name):
                report = total_quantities(register(now), sources[revision], [(at_a, register(older)) for at_a, older in before])
                self.assertEqual((report["result"], [text for text in report["open"] if "still" in text and str(reason) in text] != []),
                                 ("BLOCKED", True) if reason else ("TOTALS", False), report)
                self.assertEqual(report["notes"], [])

    def test_a_line_that_was_sent_back_and_comes_under_another_name_is_a_note(self):
        for name, y, label, words in (("the same line", 200, "C-101", True), ("another line", 300, "C-101", False),
                                      ("on another sheet", 200, "C-102", False)):
            with self.subTest(name):
                old = add_event(row("S-M1", "Length", line(100, y, 50), 50, page_label=label), "REJECTED-REWORK", "agent", AT,
                                reason="the gas main")
                now = row("S-M1R", "Length", line(100, 200, 50)[::-1], 50, revision="B")
                report = total_quantities(register(now), current(lineage("A", "B")), [("A", register(old))], ["S-M1"])
                self.assertEqual((report["result"], [item["plan_id"] for item in report["dropped"]]), ("TOTALS", ["S-M1"]), report)
                self.assertEqual(report["notes"], ["S-M1R: S-M1, which was named as dropped, was this line on revision A, and there it was "
                                                   "sent back: the gas main; look whether that still holds"] if words else [])

    def test_a_dropped_duplicate_of_a_row_that_stood_beside_it_is_no_note(self):
        """S-M1 was on this line on revision A already, under its own name, and was not sent back."""
        twin = add_event(row("S-M2", "Length", line(100, 200, 50), 50, markup_id="ID-twin"), "REJECTED-REWORK", "agent", AT,
                         reason="the same as S-M1, listed twice")
        for name, beside, notes in (("beside it", line(100, 200, 50), 0), ("on another line", line(100, 300, 50), 1)):
            with self.subTest(name):
                old = register(row("S-M1", "Length", beside, 50), twin)
                report = total_quantities(register(row("S-M1", "Length", line(100, 200, 50), 50, revision="B")),
                                          current(lineage("A", "B")), [("A", old)], ["S-M2"])
                self.assertEqual((report["result"], len(report["notes"])), ("TOTALS", notes), report["notes"])

    def test_what_an_earlier_revision_had_is_not_forgotten(self):
        now = register(row("S-M1", "Length", line(100, 200, 50), 50, revision="B"))
        source = current(lineage("A", "B"))

        def result(before, dropped=()):
            report = total_quantities(now, source, before, dropped)
            return report["result"], "; ".join(report["open"]), [item["plan_id"] for item in report["dropped"]]
        self.assertEqual(result([("A", register(PIPES[0]))]), ("TOTALS", "", []))
        self.assertEqual(result([("A", register(*PIPES))]), (
            "BLOCKED", "S-M2 was in the register of revision A and does not count in this one; "
                       "measure it again, or name it as dropped", []))
        self.assertEqual(result([("A", register(*PIPES))], ["s-m2"]), ("TOTALS", "", ["S-M2"]))
        self.assertIn("revision A is missing", result([("A", None)])[1])
        self.assertEqual(result([("A", {})]), ("TOTALS", "", []))
        self.assertIn("revision A never had a register", total_quantities(now, source, [("A", {})])["notes"][0])
        with self.assertRaisesRegex(ValueError, "nothing of that name is missing: s-m1"):
            result([("A", register(*PIPES))], ["S-M1", "S-M2"])

    def test_a_name_that_was_there_twice_is_not_satisfied_by_one_row(self):
        now, source = row("S-M1", "Length", line(100, 200, 50), 50, revision="B"), current(lineage("A", "B"))
        second = row("s-m1", "Length", line(100, 300, 62), 62, markup_id="ID-second")
        before = [("A", register(PIPES[0], second))]
        report = total_quantities(register(now), source, before)
        self.assertEqual((report["result"], report["totals"]), ("BLOCKED", []))
        self.assertIn("s-m1 was there 2 times in the register of revision A and counts 1 time in this one", report["open"][0])
        renamed = row("S-M1b", "Length", line(100, 300, 62), 62, revision="B")
        report = total_quantities(register(now, renamed), source, before, ["S-M1"])
        self.assertEqual((report["result"], report["totals"][0]["quantity"]), ("TOTALS", 112))
        self.assertEqual(report["dropped"], [{"plan_id": "s-m1", "last_on_revision": "A"}])

    def test_a_row_that_is_only_kept_for_reference_has_not_been_measured_again(self):
        source, before = current(lineage("A", "B")), [("A", register(*PIPES))]
        counts = row("S-M1", "Length", line(100, 200, 50), 50, revision="B")
        aside = row("S-M2", "Length", line(100, 300, 25.5), 25.5, revision="B", do_not_sum=True,
                    subject="REFERENCE - DO NOT SUM | S-M2 | old line", states=("AI_PROPOSED", "MEASURED"))
        report = total_quantities(register(counts, aside), source, before)
        self.assertEqual((report["result"], report["totals"]), ("BLOCKED", []))
        self.assertIn("S-M2 was in the register of revision A and does not count in this one", "; ".join(report["open"]))
        report = total_quantities(register(counts, aside), source, before, ["S-M2"])
        self.assertEqual((report["result"], report["totals"][0]["quantity"]), ("TOTALS", 50))
        # The other way round nothing is missing: a check line of revision A never counted, so it need not come back.
        check_line = row("S-M2", "Length", line(100, 300, 25.5), 25.5, do_not_sum=True,
                         subject="QA CHECK - DO NOT SUM | S-M2 | trace", states=("AI_PROPOSED", "MEASURED"))
        self.assertEqual(total_quantities(register(counts), source, [("A", register(PIPES[0], check_line))])["result"], "TOTALS")

    def test_the_readback_of_an_older_revision_is_none_for_this_one(self):
        now = row("S-M1", "Length", line(100, 200, 50), 50, revision="B")
        source, before = current(lineage("A", "B")), [("A", register(PIPES[0]))]
        self.assertEqual(total_quantities(register(now), source, before)["result"], "TOTALS")
        for old_file in (SAVED["A"], SAVED["A"].upper(), SHA["A"]):  # the file with the old markups, or the old drawing
            native = dict(now["native_readback"], saved_pdf_sha256=old_file)
            relabelled = row("S-M1", "Length", line(100, 200, 50), 50, revision="B", native_readback=native)
            report = total_quantities(register(relabelled), source, before)
            with self.subTest(old_file=old_file[:4]):
                self.assertEqual((report["result"], report["totals"]), ("BLOCKED", []))
                self.assertIn("markups[0]: read back from a file of an earlier revision", "; ".join(report["open"]))
        # The same drawing under a new letter: the file with the markups may be the same one as well.
        found = {"pdf_sha256": SHA["A"], "reader": "synthetic", "sheets": sheets("a")}
        again = row("S-M1", "Length", line(100, 200, 50), 50, source_revision="B")
        report = total_quantities(register(again), current(add_revision(lineage("A"), "B", found)), before)
        self.assertEqual(report["result"], "TOTALS", report["open"])

    def test_qa_only_rows_are_left_out_by_name_and_do_not_block(self):
        check_line = row("QA-1", "Length", line(100, 200, 50), 50, subject="QA CHECK - DO NOT SUM | QA-1 | trace",
                         do_not_sum=True, states=("AI_PROPOSED", "MEASURED"))
        retired = dict(copy.deepcopy(PIPES[1]), markup_id="OLD", subject="SUPERSEDED | S-M2 | old", do_not_sum=True)
        report = total(*PIPES, check_line, retired)
        self.assertEqual((report["result"], report["totals"][0]["quantity"]), ("TOTALS", 75.5))
        self.assertEqual([item["label"] for item in report["excluded"]], ["DO NOT SUM", "SUPERSEDED"])
        self.assertTrue(report["open_in_excluded"])
        hidden = dict(copy.deepcopy(check_line), do_not_sum=False)
        self.assertEqual(total(*PIPES, hidden)["result"], "MALFORMED")

    def test_nothing_to_total_is_not_zero(self):
        self.blocked("nothing to total")
        self.blocked("nothing to total", row("QA-1", "Length", line(1, 1, 50), 50, subject="NOT COUNTED | QA-1",
                                             do_not_sum=True, states=("AI_PROPOSED", "MEASURED")))

    def test_ids_that_differ_only_in_form(self):
        self.blocked("duplicate markup id: ID-S-M1 and id-s-m1", PIPES[0],
                     row("S-M3", "Length", line(100, 500, 10), 10, markup_id="id-s-m1"))
        self.blocked("plan row measured twice: S-M1 and s-m1", PIPES[0],
                     row("s-m1", "Length", line(100, 500, 10), 10, markup_id="OTHER"))
        self.assertEqual(total(PIPES[0], dict(PIPES[1], markup_id=" X"))["result"], "MALFORMED")

    def test_same_proposal_twice(self):
        self.blocked("the same proposal as ID-S-M1", PIPES[0],
                     row("S-M1", "Length", line(100, 200, 50)[::-1], 50, markup_id="SECOND"))

    def test_markups_on_each_other_in_one_bid_item(self):
        half_on = row("S-X", "Length", [[300, 200.4], [300 + 40 * M, 200.4]], 40)  # 100 to 383, and 300 to 527
        report = self.blocked("S-M1 and S-X lie on each other; one bid item would count that twice", PIPES[0], half_on)
        self.assertIn("37%", "".join(report["open"]))  # 84.5 of 226.8 points
        backwards = row("S-X", "Length", [[383.4646, 200], [240, 200.3], [100, 200]], 50)
        self.blocked("lie on each other", PIPES[0], backwards)
        area = row("R-2", "Area", box(100 + 15 * M, 400, 20, 10), 200, "32.01")
        report = self.blocked("25% of R-1 and R-2", MIXED[2], area)
        spots = row("V-2", "Count", [[900.3, 700], [10, 700]], 2, "33.05")
        self.blocked("50% of V-1 and V-2", MIXED[4], spots)
        many = row("V-3", "Count", [[20 * number, 1000 + step] for number in range(1, 80) for step in (0, 20)] + [[700, 700]],
                   159, "33.05")
        self.blocked("V-1 and V-3", MIXED[4], many)

    def test_markups_on_each_other_in_two_bid_items_are_a_note(self):
        trench = row("T-1", "Length", line(100, 200, 50), 50, "31.02")
        report = total(PIPES[0], trench)
        self.assertEqual(report["result"], "TOTALS")
        self.assertEqual(report["notes"], ["100% of S-M1 and T-1 lie on each other, in bid items 33.01 and 31.02"])

    def test_neighbours_that_only_touch_or_cross_count(self):
        joined = row("S-N", "Length", [PIPES[0]["geometry"]["points"][1], [383.4646 + 20 * M, 200]], 20)
        crossing = row("S-C", "Length", [[200, 200 - 10 * M], [200, 200 + 10 * M]], 20)
        beside = row("S-B", "Length", line(100, 202, 50), 50)
        other_page = row("S-P", "Length", line(100, 200, 50), 50, page_index=1, page_label="C-102")
        report = total(PIPES[0], joined, crossing, beside, other_page, source=dict(NOW, labels=["C-101", "C-102"]))
        self.assertEqual((report["result"], report["totals"][0]["quantity"]), ("TOTALS", 190))
        next_to = row("R-2", "Area", box(100 + 20 * M, 400, 20, 10), 200, "32.01")
        self.assertEqual(total(MIXED[2], next_to)["totals"][0]["quantity"], 400)

    def test_readbacks_from_two_files_are_mentioned(self):
        later = row("S-M3", "Length", line(100, 500, 10), 10)
        later = row("S-M3", "Length", line(100, 500, 10), 10,
                    native_readback=dict(later["native_readback"], saved_pdf_sha256="f" * 64))
        self.assertIn("2 saved files", total(PIPES[0], later)["notes"][0])

    def test_a_persons_decision_is_counted_but_not_believed(self):
        review = {"reviewer": "Fictional Person", "decision_ref": "SYN-1", "decided_on": "2026-12-23"}
        reviewed = add_event(PIPES[0], "ESTIMATOR_REVIEWED", "agent", AT, review=review)
        report = total(reviewed)
        self.assertEqual((report["result"], len(report["unconfirmed_decisions"])), ("TOTALS", 1))
        self.assertFalse(report["reviewer_authenticated"])


class SharedStretchTests(unittest.TestCase):
    """The geometry behind it, against values that are known without computing."""

    def test_common_length(self):
        base = [[0, 0], [100, 0]]
        for other, expected in ((base, 100), ([[40, 0], [200, 0]], 61), ([[100, 0.5], [0, 0.5]], 100),
                                ([[0, 1.5], [100, 1.5]], 0), ([[50, -50], [50, 50]], 0), ([[100, 0], [200, 0]], 0),
                                ([[0, 0], [30, 0], [30, 40]], 31)):
            with self.subTest(other=other):
                self.assertAlmostEqual(length_on(base, other), expected, places=3)
        wave = [[x, 0.4 * (-1) ** x] for x in range(101)]  # traced by a shaky hand
        self.assertAlmostEqual(length_on(base, wave), 100, places=3)

    def test_common_area(self):
        square = [[0, 0], [10, 0], [10, 10], [0, 10]]
        self.assertAlmostEqual(area_on(square, square), 100)
        self.assertAlmostEqual(area_on(square, [[5, 5], [15, 5], [15, 15], [5, 15]][::-1]), 25)
        self.assertAlmostEqual(area_on(square, [[0, 0], [10, 0], [0, 10]]), 50)
        self.assertAlmostEqual(area_on(square, [[5, -5], [15, 5], [5, 15], [-5, 5]]), 100)
        self.assertAlmostEqual(area_on(square, [[10, 0], [20, 0], [20, 10], [10, 10]]), 0)
        ring = [[0, 0], [30, 0], [30, 30], [0, 30], [0, 0], [10, 10], [10, 20], [20, 20], [20, 10], [10, 10]]
        self.assertAlmostEqual(area_on(ring, [[10, 10], [20, 10], [20, 20], [10, 20]]), 0)  # it lies in the cut-out
        circle = [[50 + 20 * math.cos(a / 50 * math.pi), 50 + 20 * math.sin(a / 50 * math.pi)] for a in range(100)]
        half_plane = [[50, 0], [200, 0], [200, 200], [50, 200]]
        self.assertAlmostEqual(area_on(circle, half_plane), 50 * 400 * math.sin(math.pi / 50) / 2, places=6)

    def test_a_flat_crossing_is_still_a_crossing(self):
        base = [[0, 0], [400, 0]]
        for degrees in (45, 22.5, 15, 11.25):  # the usual bends and branches
            x, y = (math.cos(math.radians(degrees)), math.sin(math.radians(degrees)))
            across = [[200 - 150 * x, -150 * y], [200 + 150 * x, 150 * y]]
            branch = [[200, 0], [200 + 150 * x, 150 * y]]
            for other in (across, branch):
                with self.subTest(degrees=degrees, other=other):
                    self.assertEqual((length_on(other, base), length_on(base, other)), (0, 0))
        bend = [[100, -100], [200, 0], [200 + 150 * math.cos(math.radians(11.25)), 150 * math.sin(math.radians(11.25))]]
        self.assertEqual((length_on(bend, base), length_on(base, bend)), (0, 0))  # steep before the line and flat after it
        flat = [[200 - 150 * math.cos(math.radians(5)), -150 * math.sin(math.radians(5))],
                [200 + 150 * math.cos(math.radians(5)), 150 * math.sin(math.radians(5))]]
        self.assertAlmostEqual(length_on(flat, base), 2 / math.sin(math.radians(5)), places=3)  # nearly side by side
        beside = [[200, 0], [220, 0], [300, 30]]  # 20 points on the line, and then away from it
        self.assertAlmostEqual(length_on(beside, base), 20 + 1 / math.sin(math.atan2(30, 80)), places=3)

    def test_a_short_line_on_a_long_one_is_no_crossing(self):
        stub = row("S-T", "Length", [[200, 200], [204, 200]], 0.71)  # 4 points, less than a crossing may have
        self.assertEqual(on_each_other(PIPES[0], stub), 1)
        self.assertEqual(on_each_other(stub, PIPES[0]), 1)

    def test_a_hair_over_the_neighbour_is_within_the_tolerance(self):
        for overlap, share in ((0.1, 0), (0.4, 0.02)):  # metres of 20
            neighbour = row("R-2", "Area", box(100 + (20 - overlap) * M, 400, 20, 10), 200, "32.01")
            self.assertAlmostEqual(on_each_other(MIXED[2], neighbour), share, places=5)

    def test_different_things_do_not_meet(self):
        self.assertEqual(on_each_other(PIPES[0], row("R", "Area", box(100, 200, 50, 5), 250)), 0)
        self.assertEqual(on_each_other(MIXED[4], MIXED[2]), 0)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.lineage = attach_register(lineage("A"), "register.json", "9" * 64, register(*MIXED))
        self.export = build_export(register(*MIXED), "9" * 64, self.lineage, {})

    def tampered(self, change, rehash=True):
        """A changed copy; rehash: whoever changed it brought the manifest up to date as well."""
        data = copy.deepcopy(self.export)
        change(data["parts"])
        if rehash:
            data["manifest"]["sha256"] = {name: fingerprint(part) for name, part in data["parts"].items()}
        return verify_export(data)

    def test_intact_after_a_trip_through_a_file(self):
        report = verify_export(json.loads(json.dumps(self.export)))
        self.assertEqual((report["result"], report["problems"]), ("INTACT", []))
        self.assertEqual(report["totals"][2]["quantity"], 75.5)
        self.assertEqual((report["warning"], report["signed"]), ("NOT APPROVED / NOT FOR BID", False))

    def test_any_changed_missing_added_or_renamed_part_is_noticed(self):
        for name in self.export["parts"]:
            with self.subTest(part=name):
                data = copy.deepcopy(self.export)
                data["parts"][name] = {"another": "content"}
                self.assertIn(f"changed part: {name}", verify_export(data)["problems"])
                del data["parts"][name]
                self.assertEqual(verify_export(data)["problems"], [f"missing part: {name}"])
                data["parts"][name + "s"] = self.export["parts"][name]
                self.assertEqual(verify_export(data)["result"], "CHANGED")
        data = copy.deepcopy(self.export)
        data["parts"]["rates"] = {}
        self.assertEqual(verify_export(data)["problems"], ["unknown part: rates"])
        data = copy.deepcopy(self.export)
        data["manifest"]["sha256"]["rates"] = data["manifest"]["sha256"].pop("totals")
        self.assertEqual(verify_export(data)["problems"], ["no hash for: totals", "hash without a part: rates"])
        self.assertIn("expected contract", verify_export(dict(self.export, manifest=dict(self.export["manifest"], by="x")))
                      ["problems"][0])

    def test_another_version_is_refused(self):
        for change in ({"version": 2}, {"version": True}, {"name": "other"}, {"extra": 1}):
            data = copy.deepcopy(self.export)
            data["manifest"]["contract"].update(change)
            with self.subTest(change=change):
                self.assertIn("expected contract", verify_export(data)["problems"][0])
        for broken in (None, [], {}, {"manifest": {}, "parts": {}}, {"manifest": None, "parts": self.export["parts"]}):
            self.assertEqual(verify_export(broken)["result"], "CHANGED")

    def test_parts_that_contradict_each_other_are_noticed_even_with_new_hashes(self):
        def quantity(parts):
            parts["totals"][2]["quantity"] = 755

        def both(parts):
            quantity(parts)
            parts["readback"]["ID-S-M1"]["computed_quantity"] = parts["readback"]["ID-S-M1"]["native"]["quantity"] = 729.5

        def approve(parts):
            parts["statement"]["commercial_handoff_authorized"] = True

        def drop_row(parts):
            parts["totals"].pop()

        def exclude(parts):
            parts["measurements"][0].update(do_not_sum=True, subject="NOT COUNTED | S-M1")

        def opened(parts):
            parts["open"]["open"] = ["markups[0]: something"]

        def status(parts):
            parts["measurements"][0]["status"] = "APPROVED"

        def lose(parts):
            del parts["geometry"]["ID-S-M1"]

        def revision(parts):
            parts["source"]["revision"] = "B"

        def other_register(parts):
            parts["source"]["register_sha256"] = "5" * 64

        def extra_geometry(parts):
            parts["geometry"]["ID-X"] = None

        def row_twice(parts):
            parts["measurements"].append(parts["measurements"][0])

        def cut_out(parts):
            parts["geometry"]["ID-S-M1"]["cutouts"] = []

        def two_scales(parts):  # both come out right by themselves: 283.46 points are 25 m at 1:250
            parts["scale"]["ID-S-M1"]["resolved"]["ratio"] = 250
            parts["scale"]["ID-S-M1"]["verified"]["known_m"] = 50
            parts["readback"]["ID-S-M1"]["computed_quantity"] = parts["readback"]["ID-S-M1"]["native"]["quantity"] = 25
            parts["independent_evidence"]["ID-S-M1"]["value"] = 25
            parts["totals"][2]["quantity"] = 50.5

        def blocked(parts):
            parts["statement"]["result"] = "BLOCKED"
            parts["open"]["open"] = ["something"]

        def approved(parts):
            parts["statement"]["result"] = "APPROVED"

        def number_for_no(parts):  # 0 == False, but not in JSON
            parts["statement"]["commercial_handoff_authorized"] = 0

        def yes_for_one(parts):
            parts["open"]["unconfirmed_decisions"] = False

        def forget_decisions(parts):
            parts["open"]["unconfirmed_decisions"] = 2

        def forget_notes(parts):
            del parts["open"]["notes"]

        def say_approved(parts):
            parts["open"]["approved_by"] = "somebody"

        def source_remark(parts):
            parts["source"]["note"] = "approved"

        def entry_remark(parts):
            parts["source"]["lineage"][0]["note"] = "approved"

        def readback_remark(parts):
            parts["readback"]["ID-S-M1"]["note"] = "approved"

        def row_remark(parts):
            parts["measurements"][0]["approved"] = True

        def dropped(parts):
            parts["excluded"]["dropped"] = ["S-M9"]

        def dropped_from_nowhere(parts):
            parts["excluded"]["dropped"] = [{"plan_id": "S-M9", "last_on_revision": "Z"}]

        def no_first_step(parts):
            parts["review"]["ID-S-M1"] = parts["review"]["ID-S-M1"][-1:]

        def step_remark(parts):
            parts["review"]["ID-S-M1"][0]["by"] = "somebody"

        def backwards(parts):
            parts["review"]["ID-S-M1"][1]["at"] = "2026-12-22T20:00:00Z"

        def no_hash(parts):
            parts["source"]["lineage"][0]["register_sha256"].insert(0, "none")

        def skipped_step(parts):
            del parts["review"]["ID-S-M1"][1]

        def nobody_decided(parts):
            parts["review"]["ID-S-M1"].append(dict(parts["review"]["ID-S-M1"][-1], to="ESTIMATOR_REVIEWED"))
            parts["measurements"][0]["status"] = "ESTIMATOR_REVIEWED"
            parts["open"]["unconfirmed_decisions"] = 1

        def name_in_it(parts):
            parts["location_check"]["ID-S-M1"]["checked_by"] = "Fictional Person"

        for change, words in ((quantity, "totals: do not follow"), (both, "does not follow from its own geometry"),
                              (approve, "claims more"), (drop_row, "totals: do not follow"), (exclude, "excluded"),
                              (opened, "although something is open"), (status, "status is not the last"),
                              (lose, "malformed"), (revision, "last revision"), (other_register, "last revision"),
                              (extra_geometry, "geometry: another set"), (row_twice, "there twice"),
                              (cut_out, "unknown field: geometry.cutouts"), (two_scales, "this viewport is 1:250"),
                              (blocked, "blocked, but with totals"), (approved, "unknown result"),
                              (number_for_no, "claims more"), (yes_for_one, "open: "), (forget_decisions, "0 decisions"),
                              (forget_notes, "open: "), (say_approved, "open: "), (source_remark, "source: "),
                              (entry_remark, "source: "), (readback_remark, "readback: "), (row_remark, "measurements: "),
                              (dropped, "excluded: "), (dropped_from_nowhere, "excluded: "),
                              (no_first_step, "starts with AI_PROPOSED"), (step_remark, "malformed step"),
                              (skipped_step, "AI_PROPOSED"), (nobody_decided, "ESTIMATOR_REVIEWED"),
                              (name_in_it, "name of a person"), (backwards, "dated before"), (no_hash, "source: ")):
            with self.subTest(change=change.__name__):
                report = self.tampered(change)
                self.assertEqual((report["result"], report["totals"]), ("CHANGED", []))
                self.assertRegex("; ".join(report["problems"]), words)
                self.assertRegex("; ".join(self.tampered(change, rehash=False)["problems"]), "changed part")

    def test_a_note_that_was_taken_out_is_noticed(self):
        rows = register(PIPES[0], row("T-1", "Length", line(100, 200, 50), 50, "31.02"))
        self.export = build_export(rows, "8" * 64, attach_register(lineage("A"), "r.json", "8" * 64, rows), {})
        self.assertEqual(verify_export(self.export)["result"], "INTACT")
        self.assertIn("open: a note is gone", self.tampered(lambda parts: parts["open"]["notes"].clear())["problems"][0])

    def test_a_decision_travels_without_the_name(self):
        rows = register(add_event(PIPES[0], "ESTIMATOR_REVIEWED", "agent", AT, review={
            "reviewer": "Fictional Person", "decision_ref": "SYN-1", "decided_on": "2026-12-23"}))
        self.export = build_export(rows, "8" * 64, attach_register(lineage("A"), "r.json", "8" * 64, rows), {})
        self.assertEqual(verify_export(self.export)["open"]["unconfirmed_decisions"], 1)

        def none_left(parts):
            parts["open"]["unconfirmed_decisions"] = 0
        self.assertIn("1 decisions", self.tampered(none_left)["problems"][0])

        def signed(parts):
            parts["review"]["ID-S-M1"][-1]["review"]["reviewer"] = "Fictional Person"
        self.assertIn("name of a person", self.tampered(signed)["problems"][0])

    def test_excluded_rows_travel_with_their_label(self):
        check_line = row("QA-1", "Length", line(100, 200, 50), 50, subject="QA CHECK - DO NOT SUM | QA-1 | trace",
                         do_not_sum=True, states=("AI_PROPOSED", "MEASURED"))
        retired = add_event(dict(copy.deepcopy(PIPES[1]), markup_id="OLD"), "REJECTED-REWORK", "agent", AT, reason="old line")
        retired.update(subject="SUPERSEDED | S-M2 | old", do_not_sum=True)
        rows = register(*MIXED, check_line, retired)
        report = verify_export(build_export(rows, "8" * 64, attach_register(lineage("A"), "r.json", "8" * 64, rows), {}))
        self.assertEqual((report["result"], [item["label"] for item in report["excluded"]["rows"]]),
                         ("INTACT", ["DO NOT SUM", "SUPERSEDED"]))
        self.assertEqual(report["totals"][2]["quantity"], 75.5)
        self.assertIn("sent back: (reason in the register)", " ".join(report["open"]["open_in_excluded"]))
        self.assertNotIn("old line", json.dumps(report))

    def test_blocked_register_is_exported_without_totals(self):
        rows = register(*MIXED, row("S-M9", "Length", line(100, 900, 5), 5, states=("AI_PROPOSED",)))
        export = build_export(rows, "8" * 64, attach_register(lineage("A"), "r.json", "8" * 64, rows), {})
        self.assertEqual((export["parts"]["statement"]["result"], export["parts"]["totals"]), ("BLOCKED", []))
        report = verify_export(export)
        self.assertEqual((report["result"], report["totals"]), ("BLOCKED", []))
        export["parts"]["open"]["open"] = []
        export["manifest"]["sha256"]["open"] = fingerprint(export["parts"]["open"])
        self.assertIn("without a reason", verify_export(export)["problems"][0])

    def test_no_names_remarks_or_paths_travel(self):
        rows = [add_event(PIPES[0], "ESTIMATOR_REVIEWED", "Recorder Name", AT, review={
            "reviewer": "Fictional Person", "decision_ref": "SYN-1", "decided_on": "2026-12-23"}),
            dict(copy.deepcopy(PIPES[1]), note="call Fictional Person", created_by="Fictional Person")]
        export = build_export(register(*rows), "8" * 64, attach_register(lineage("A"), "private name.json", "8" * 64,
                                                                         register(*rows)), {})
        text = json.dumps(export)
        for name in ("Fictional", "Recorder", "private name", "agent"):
            self.assertNotIn(name, text)
        self.assertIn("SYN-1", text)
        self.assertEqual(verify_export(export)["result"], "INTACT")
        for path in ("C:\\Users\\somebody\\list.xlsx", "see /home/somebody/list", "\\\\server\\share", "file:///x",
                     "W:Shared\\list.xlsx", "W:My lists\\list.xlsx", "/c/Users/somebody/list", "(/w/Shared/list)",
                     "//server/share/list", "~/list", "~somebody/list",
                     "%USERPROFILE%\\list", "$HOME/list", "${HOME}/list", "$env:USERPROFILE\\list", "/Volumes/disk/list",
                     "/srv/lists/one", "\\Users\\somebody\\list", "Users\\somebody\\list", "smb://server/share"):
            bad = register(row("S-M1", "Length", line(100, 200, 50), 50,
                               independent_evidence={"kind": "schedule", "ref": path, "value": 50}))
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "looks like a path of this computer"):
                build_export(bad, "8" * 64, attach_register(lineage("A"), "r.json", "8" * 64, bad), {})
        for text in ("profile: sheet 1:500, and/or list", "1/2 in, 5/8 in", "0.45 m/s, 12 m3/h", "C.E. 0+005.00 to 0+055.00",
                     "W: 1.9 m, H: 2 m", "https://example.org/lists/one.html", "S/W and N/E", "slope 2H:1V", "list 12/23/2026",
                     "50%/50%", "~5/8 in", "A / B / C", "$/m, about $12/m", "N/A", "sheet C-101/C-102"):
            fine = register(row("S-M1", "Length", line(100, 200, 50), 50,
                                independent_evidence={"kind": "schedule", "ref": text, "value": 50}))
            with self.subTest(text=text):
                build_export(fine, "8" * 64, attach_register(lineage("A"), "r.json", "8" * 64, fine), {})

    def test_only_the_register_in_force_is_exported(self):
        with self.assertRaisesRegex(ValueError, "attach it first"):
            build_export(register(*PIPES), "7" * 64, self.lineage, {})
        with self.assertRaisesRegex(ValueError, "attach it first"):
            build_export(register(*MIXED), "9" * 64, add_revision(self.lineage, "B", {
                "pdf_sha256": SHA["B"], "reader": "synthetic", "sheets": sheets("b")}), {})

    def test_dropped_rows_are_named_in_the_export(self):
        now = register(row("S-M1", "Length", line(100, 200, 50), 50, revision="B"))
        both = attach_register(add_revision(self.lineage, "B", {
            "pdf_sha256": SHA["B"], "reader": "synthetic", "sheets": sheets("b")}), "b.json", "8" * 64, now)
        gone = ["E-1", "R-1", "S-M2", "V-1"]
        report = verify_export(build_export(now, "8" * 64, both, {"A": register(*MIXED)}, gone))
        self.assertEqual((report["result"], [item["plan_id"] for item in report["excluded"]["dropped"]]), ("INTACT", gone))
        report = verify_export(build_export(now, "8" * 64, both, {"A": register(*MIXED)}, gone[1:]))
        self.assertEqual((report["result"], report["totals"]), ("BLOCKED", []))


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.register, self.lineage, self.out = (self.dir / name for name in ("register.json", "lineage.json", "export.json"))
        self.save(*MIXED)

    def save(self, *rows):
        self.register.write_text(json.dumps(register(*rows)), encoding="utf-8")
        digest = hashlib.sha256(self.register.read_bytes()).hexdigest()
        self.lineage.write_text(json.dumps(attach_register(lineage("A"), "register.json", digest, register(*rows))),
                                encoding="utf-8")

    def run_main(self, *argv, code=0):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(main([str(word) for word in argv]), code, said.getvalue())
        return said.getvalue()

    def test_total_export_verify(self):
        self.assertEqual(json.loads(self.run_main("total", self.register, "--lineage", self.lineage))["result"], "TOTALS")
        done = json.loads(self.run_main("export", self.register, "--lineage", self.lineage, "--out", self.out))
        self.assertEqual(done["file_sha256"], hashlib.sha256(self.out.read_bytes()).hexdigest())
        self.run_main("verify", self.out, "--sha256", done["file_sha256"])
        self.assertIn("not the file with that hash", self.run_main("verify", self.out, "--sha256", "0" * 64, code=2))
        self.assertIn("already exists", self.run_main("export", self.register, "--lineage", self.lineage, "--out",
                                                      self.out, code=2))

    def test_verify_needs_neither_the_drawing_nor_pymupdf(self):
        self.run_main("export", self.register, "--lineage", self.lineage, "--out", self.out)
        alone = self.dir / "alone"
        alone.mkdir()
        self.out.rename(alone / "export.json")
        code = ("import sys; sys.modules['fitz'] = sys.modules['pymupdf'] = None; sys.path.insert(0, sys.argv[1]); "
                "import quantity_export; raise SystemExit(quantity_export.main(['verify', 'export.json']))")
        done = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "tools")], cwd=alone, capture_output=True, text=True)
        self.assertEqual((done.returncode, json.loads(done.stdout)["result"]), (0, "INTACT"), done.stderr)

    def test_older_lineage_beside_a_newer_one_is_refused(self):
        newer = add_revision(json.loads(self.lineage.read_text(encoding="utf-8")), "B", {
            "pdf_sha256": SHA["B"], "reader": "synthetic", "sheets": sheets("b")})
        (self.dir / "lineage-2.json").write_text(json.dumps(newer), encoding="utf-8")
        said = self.run_main("total", self.register, "--lineage", self.lineage, code=2)
        self.assertIn("lineage.json is out of date: it does not contain lineage-2.json", said)
        self.assertIn("attach it first", self.run_main("total", self.register, "--lineage", self.dir / "lineage-2.json", code=2))

    def test_newer_lineage_that_cannot_be_read_is_not_passed_over(self):
        newer = add_revision(json.loads(self.lineage.read_text(encoding="utf-8")), "B", {
            "pdf_sha256": SHA["B"], "reader": "synthetic", "sheets": sheets("b")})
        whole, edited = json.dumps(newer), copy.deepcopy(newer)
        edited["revisions"][1]["note"] = "typed in by hand"
        other = self.dir / "lineage-2.json"
        for name, content in (("saved with a byte order mark", b"\xef\xbb\xbf" + whole.encode()),
                              ("edited", json.dumps(edited).encode()),
                              ("cut off", whole[:-40].encode()), ("empty", b""), ("in UTF-16", whole.encode("utf-16"))):
            other.write_bytes(content)
            with self.subTest(name):
                self.assertIn("REFUSED: lineage-2.json", self.run_main("total", self.register, "--lineage", self.lineage, code=2))
        other.write_text(json.dumps({"some": "list"}), encoding="utf-8")  # readable, and no lineage
        self.run_main("total", self.register, "--lineage", self.lineage)

    def test_register_in_the_folder_that_the_lineage_does_not_know_is_a_note(self):
        def notes(*argv):
            return json.loads(self.run_main(*argv, "--lineage", self.lineage))["notes"]
        total_of = ("total", self.register)
        first_step = dict(PIPES[0], markup_id="PROPOSAL-1", events=PIPES[0]["events"][:1])
        for name in ("native_readback", "computed_quantity"):
            first_step.pop(name)
        (self.dir / "step.json").write_text(json.dumps(register(first_step)), encoding="utf-8")
        self.assertEqual(notes(*total_of), [])  # a step on the way to the attached register
        later = register(add_event(MIXED[0], "REJECTED-REWORK", "agent", AT, reason="wrong"), *MIXED[1:])
        (self.dir / "a2.json").write_text(json.dumps(later), encoding="utf-8")
        (self.dir / "b1.json").write_text(json.dumps(register(row("S-M1", "Length", line(100, 200, 50), 50, revision="B"))),
                                          encoding="utf-8")
        (self.dir / "c1.json").write_text(json.dumps(dict(later, markups=[{}])), encoding="utf-8")
        words = [f"{name} is a register that is not attached, and it {what}; attach it, or move it out of the folder" for name, what in
                 (("a2.json", "holds rows or steps that the lineage does not know"),
                  ("b1.json", "holds rows or steps that the lineage does not know"), ("c1.json", "is damaged"))]
        self.assertEqual(notes(*total_of), words)
        self.assertEqual(notes("export", self.register, "--out", self.out), words)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(lineage_main(["check", str(self.lineage)]), 0)
        self.assertEqual(json.loads(said.getvalue())["notes"], words)

    def test_readback_from_a_file_that_only_an_older_register_names(self):
        def attach(known, name, *rows):
            data = json.dumps(register(*rows)).encode()
            (self.dir / name).write_bytes(data)
            older = json.loads((self.dir / "a1.json").read_bytes()) if name == "a2.json" else None
            return attach_register(known, name, hashlib.sha256(data).hexdigest(), register(*rows), older)
        self.lineage.unlink()
        again = add_event(PIPES[0], "REJECTED-REWORK", "agent", AT, reason="wrong scale")
        again = dict(copy.deepcopy(again), native_readback=dict(again["native_readback"], saved_pdf_sha256="7" * 64))
        for state in ("MEASURED", "QA_CHECKED"):
            again = add_event(again, state, "agent", AT)
        known = attach(attach(lineage("A"), "a1.json", PIPES[0]), "a2.json", again)
        known = add_revision(known, "B", {"pdf_sha256": SHA["B"], "reader": "synthetic", "sheets": sheets("b")})
        now = row("S-M1", "Length", line(100, 200, 50), 50, revision="B")
        now = row("S-M1", "Length", line(100, 200, 50), 50, revision="B",
                  native_readback=dict(now["native_readback"], saved_pdf_sha256=SAVED["A"]))
        self.lineage.write_text(json.dumps(attach(known, "b1.json", now)), encoding="utf-8")
        said = json.loads(self.run_main("total", self.dir / "b1.json", "--lineage", self.lineage, code=1))
        self.assertIn("markups[0]: read back from a file of an earlier revision", "; ".join(said["open"]))
        said = json.loads(self.run_main("export", self.dir / "b1.json", "--lineage", self.lineage, "--out", self.out, code=1))
        self.assertEqual((said["result"], said["totals"]), ("BLOCKED", []))
        (self.dir / "a1.json").unlink()  # what it said is not known any more
        said = json.loads(self.run_main("total", self.dir / "b1.json", "--lineage", self.lineage, code=1))
        self.assertIn("revision A: a1.json is missing, so it is not known which files were read then", said["open"])

    def test_the_export_has_to_be_a_json_file(self):
        for name in ("export", "export.txt", "export.JSON"):
            said = self.run_main("export", self.register, "--lineage", self.lineage, "--out", self.dir / name, code=2)
            self.assertIn("must end in .json", said)
            self.assertFalse((self.dir / name).exists())

    def test_changed_or_older_register_is_refused(self):
        text = self.register.read_text(encoding="utf-8")
        self.register.write_text(text + " ", encoding="utf-8")
        self.assertIn("it was changed", self.run_main("total", self.register, "--lineage", self.lineage, code=2))
        self.register.write_text(text, encoding="utf-8")
        copy_of_it = self.dir / "older.json"
        copy_of_it.write_text(json.dumps(register(*PIPES)), encoding="utf-8")
        self.assertIn("attach it first", self.run_main("total", copy_of_it, "--lineage", self.lineage, code=2))

    def test_blocked_exits_with_1_and_a_broken_run_leaves_nothing_to_sum(self):
        self.save(*MIXED, row("S-M9", "Length", line(100, 900, 5), 5, states=("AI_PROPOSED",)))
        self.assertEqual(json.loads(self.run_main("total", self.register, "--lineage", self.lineage, code=1))["totals"], [])
        with mock.patch("register_proposals.os.link", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_main("export", self.register, "--lineage", self.lineage, "--out", self.out)
        self.assertFalse(self.out.exists())
        self.run_main("export", self.register, "--lineage", self.lineage, "--out", self.out, code=1)
        self.run_main("verify", self.out, code=1)
        whole = self.out.read_text(encoding="utf-8")
        for cut in (len(whole) // 3, len(whole) - 3):  # a file cut off in the middle
            self.out.write_text(whole[:cut], encoding="utf-8")
            self.assertIn("REFUSED", self.run_main("verify", self.out, code=2))
            self.out.unlink()
            self.register.write_text(self.register.read_text(encoding="utf-8")[:-3], encoding="utf-8")
            self.assertIn("REFUSED", self.run_main("total", self.register, "--lineage", self.lineage, code=2))


if __name__ == "__main__":
    unittest.main()
