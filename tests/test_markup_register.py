"""Register version 2: what it accepts, and every way found so far to get past it.

Offline and synthetic. No test here shows that Revu returned a number or that a named
person decided anything; several show that the tool does not claim so.
"""
import contextlib
import copy
import hashlib
import io
import json
import math
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from markup_register import add_event, check, digest, fingerprint, main, proposal_key, validate  # noqa: E402
from target_vectors import choose_line  # noqa: E402
from validate_register import validate as validate_comment  # noqa: E402
from vector_readback import inspect_pdf  # noqa: E402

AT = "2026-12-23T20:00:00Z"
RUN = [[100, 200], [383.4646, 200]]  # 50 m on the ground at 1:500
KNOWN = [[100, 300], [638.5827, 300]]  # 95 m at 1:500
SQUARE = [[100, 100], [241.7323, 100], [241.7323, 241.7323], [100, 241.7323]]  # 25 m x 25 m at 1:500
REVIEW = {"reviewer": "Fictional Estimator", "decision_ref": "SYN-REVIEW-1", "decided_on": "2026-12-23"}


def row(**changes):
    """A length whose evidence is complete, without any history yet."""
    item = {"markup_id": "SYN-001", "plan_id": "S-M1", "subject": "DUCT | S-M1 | synthetic run",
            "page_label": "1", "source_revision": "A", "source_sha256": "a" * 64, "page_index": 0,
            "measurement_type": "Length", "unit": "m", "do_not_sum": False, "bid_item_id": "33.01",
            "geometry": {"points": RUN},
            "scale": {"viewport": "plan", "box": [0, 0, 1000, 500],
                      "resolved": {"ratio": 500, "read_from": "title block"},
                      "verified": {"basis": "printed stations", "known_m": 95, "points": KNOWN}},
            "computed_quantity": 50,
            "native_readback": {"saved_pdf_sha256": "b" * 64, "source_pdf_sha256": "a" * 64,
                                "native_markup_id": "SYN-001", "measurement_type": "Length", "unit": "m",
                                "quantity": 50, "points": RUN},
            "location_check": {"image_sha256": "c" * 64, "on_intended_feature": True, "checked_by": "agent"},
            "independent_evidence": {"kind": "schedule", "ref": "duct schedule, run 1", "value": 50},
            "events": []}
    item.update(copy.deepcopy(changes))
    return copy.deepcopy(item)


def take(item, *states, **extra):
    for state in states:
        item = add_event(item, state, "agent", AT, **extra)
    return item


def register(*rows):
    return {"schema_version": 2, "markups": list(rows)}


def scale_at(ratio, known, ends):
    return {"viewport": "plan", "box": [0, 0, 1000, 500], "resolved": {"ratio": ratio, "read_from": "title block"},
            "verified": {"basis": "printed stations", "known_m": known, "points": ends}}


def with_scale(**changes):
    scale = copy.deepcopy(row()["scale"])
    scale.update(changes)
    return row(scale=scale)


def drawn(kind, pts, quantity, **changes):
    """A row whose geometry, readback, type and second number all follow the given shape."""
    unit = {"Length": "m", "Area": "m2", "Volume": "m3", "Count": "ea"}[kind]
    receipt = dict(row()["native_readback"], measurement_type=kind, unit=unit, quantity=quantity, points=pts)
    return row(**{"measurement_type": kind, "unit": unit, "geometry": {"points": pts}, "native_readback": receipt,
                  "computed_quantity": quantity, "scale": None if kind == "Count" else row()["scale"],
                  "independent_evidence": {"kind": "schedule", "ref": "synthetic list", "value": quantity}, **changes})


class RegisterCase(unittest.TestCase):
    def refused(self, item, state, words, **extra):
        with self.assertRaisesRegex(ValueError, words):
            take(item, state, **extra)


class ProposalKeyTests(unittest.TestCase):
    def test_same_intention_has_the_same_key(self):
        key = proposal_key(row())
        for same in (row(markup_id="ANOTHER-ID"), row(geometry={"points": RUN[::-1]}), row(source_sha256="A" * 64),
                     row(geometry={"points": [[100.0, 200.0], [383.46461, 200.0]]}), row(computed_quantity=7)):
            self.assertEqual(proposal_key(same), key)
        area = drawn("Area", SQUARE, 625)
        for pts in (SQUARE[1:] + SQUARE[:1], SQUARE[::-1], SQUARE[2:] + SQUARE[:2]):
            self.assertEqual(proposal_key(drawn("Area", pts, 625)), proposal_key(area))
        spots = [[1, 2], [30, 4], [5, 60]]
        self.assertEqual(proposal_key(drawn("Count", spots, 3)), proposal_key(drawn("Count", spots[::-1], 3)))

    def test_another_intention_has_another_key(self):
        others = [row(source_sha256="d" * 64), row(source_revision="B"), row(page_index=1), row(page_label="C-2"),
                  row(plan_id="S-M2"), row(do_not_sum=True), row(geometry={"points": [*RUN, [400, 210]]}),
                  row(geometry={"points": [[100, 200], [383.5, 200]]}), drawn("Area", SQUARE, 625),
                  drawn("Volume", SQUARE, 625, depth_m=1), drawn("Volume", SQUARE, 1250, depth_m=2)]
        self.assertEqual(len({proposal_key(item) for item in [row(), *others]}), len(others) + 1)

    def test_a_proposal_without_points_has_no_key(self):
        for geometry in (None, {"points": []}, {"points": [[1, float("nan")]]}):
            with self.subTest(geometry=geometry), self.assertRaisesRegex(ValueError, "no geometry"):
                proposal_key(row(geometry=geometry))


class RegisterTests(RegisterCase):
    def test_allowed_path_to_qa_checked(self):
        item = take(row(), "AI_PROPOSED", "MEASURED", "QA_CHECKED")
        report = check(register(item))
        self.assertEqual((report["result"], report["errors"], report["open"]), ("RECORDED", [], []))
        self.assertEqual(report["rows"][0]["measured_quantity"], 50)
        self.assertFalse(report["reviewer_authenticated"] or report["native_receipt_authenticated"])

    def test_denied_transitions(self):
        proposed = take(row(), "AI_PROPOSED")
        measured = take(proposed, "MEASURED")
        for item, state in ((row(), "MEASURED"), (proposed, "QA_CHECKED"), (proposed, "APPROVED"),
                            (measured, "AI_PROPOSED"), (measured, "APPROVED"), (measured, "DONE")):
            with self.subTest(state=state):
                self.refused(item, state, "starts with|illegal|unknown")
        checked = take(measured, "QA_CHECKED")
        self.refused(checked, "ESTIMATOR_REVIEWED", "only be set by a human")
        self.refused(checked, "REJECTED-REWORK", "needs a reason")

    def test_no_quantity_without_a_verified_scale(self):
        verified = row()["scale"]["verified"]
        cases = {
            "SCALE_RESOLVED missing": row(scale=None),
            "SCALE_VERIFIED missing: a known": with_scale(verified=None),
            "SCALE_VERIFIED missing: the ratio": with_scale(verified=dict(verified, basis="Title-block")),
            "scale is wrong: a known 95 m measures 92.15 m":  # printed at 97 percent, so it is shorter on paper
                with_scale(verified=dict(verified, points=[[100, 300], [622.425, 300]])),
            "outside the box": with_scale(box=[0, 0, 300, 500]),
            "known length lies outside": with_scale(verified=dict(verified, points=[[100, 900], [638.5827, 900]])),
            "geometry lies outside": with_scale(box=[0, 250, 1000, 500]),  # in another view than the known length
            "SCALE_VERIFIED missing: a known length, its two ends": with_scale(verified=dict(verified, points=KNOWN[:1])),
            "viewport and the box": with_scale(box=None),
        }
        incomplete = (("RESOLVED missing", {"resolved": {"read_from": "title block"}}),
                      ("RESOLVED missing", {"resolved": {"ratio": 500}}), ("viewport", {"viewport": ""}),
                      ("VERIFIED missing", {"verified": dict(verified, basis=" ")}),
                      ("VERIFIED missing", {"verified": dict(verified, known_m=None)}))
        for words, item in [*cases.items(), *((words, with_scale(**change)) for words, change in incomplete)]:
            with self.subTest(words=words):
                self.refused(take(item, "AI_PROPOSED"), "MEASURED", words)
        resolved_only = take(with_scale(verified=None), "AI_PROPOSED")
        line = check(register(resolved_only))["rows"][0]
        self.assertEqual((line["scale_resolved"], line["scale_verified"], line["measured_quantity"]), (True, False, None))
        self.assertIn("not resolved", " ".join(validate(register(with_scale(resolved=None)))[0]))

    def test_no_area_of_an_outline_that_crosses_itself(self):
        """Two lobes that go round in opposite directions cancel each other: 233 m2 were recorded where 833 m2 are covered."""
        bow = [[100, 100], [400, 300], [400, 100], [100, 250]]
        for kind, quantity, more in (("Area", 233.35, {}), ("Volume", 466.7, {"depth_m": 2})):
            with self.subTest(kind=kind):
                self.refused(take(drawn(kind, bow, quantity, **more), "AI_PROPOSED"), "MEASURED", "the outline crosses itself")
        bridge = [[100, 100], [400, 100], [400, 400], [100, 400], [100, 100], [200, 200], [200, 300], [300, 300], [300, 200], [200, 200]]
        take(drawn("Area", bridge, 2489.12), "AI_PROPOSED", "MEASURED")  # a cut-out that is reached over a bridge is fine

    def test_scale_is_verified_only_for_the_ratio_in_use(self):
        """The test of the scale was a typed number: with another ratio it still said verified."""
        half = with_scale(resolved={"ratio": 250, "read_from": "title block"})
        half.update(computed_quantity=25, native_readback=dict(half["native_readback"], quantity=25),
                    independent_evidence=dict(half["independent_evidence"], value=25))
        self.refused(take(half, "AI_PROPOSED"), "MEASURED", "a known 95 m measures 47.50 m at 1:250")
        self.assertFalse(check(register(take(half, "AI_PROPOSED")))["rows"][0]["scale_verified"])
        by_hand = with_scale(verified=dict(half["scale"]["verified"], measured_m=95))
        self.assertIn("unknown field: scale.verified.measured_m", " ".join(validate(register(by_hand))[0]))

    def test_the_markup_itself_is_no_known_length(self):
        """With its own ends and its own 25 m as the known length, a run of 50 m was verified at 1:250."""
        bent = [RUN[0], [240, 260], RUN[1]]
        for run, ends in ((RUN, RUN), (RUN, RUN[::-1]), (RUN, [[100.5, 200.5], [383, 200]]), (bent, RUN)):
            with self.subTest(run=run, ends=ends):
                metres = sum(math.dist(p, q) for p, q in zip(run, run[1:])) * 250 * 0.0254 / 72
                item = drawn("Length", run, metres, scale=scale_at(250, 25, ends))
                self.refused(take(item, "AI_PROPOSED"), "MEASURED", "use another printed dimension or the scale bar")
                self.assertFalse(check(register(take(item, "AI_PROPOSED")))["rows"][0]["scale_verified"])
        beside = drawn("Length", RUN, 50, scale=scale_at(500, 50, [[100, 210], [383.4646, 210]]))
        self.assertEqual(take(beside, "AI_PROPOSED", "MEASURED")["events"][-1]["to"], "MEASURED")  # its dimension line

    def test_a_known_length_is_long_enough_to_test_a_scale(self):
        """A length of 0.1 pt came out right at every ratio, because its own number was as small."""
        for ratio, metres, enough in ((500, 0.018, False), (500, 8.7, False), (500, 8.9, True),
                                      (1000, 25, True), (1000, 10, False)):  # 25 m is a usual scale bar: 71 pt
            with self.subTest(ratio=ratio, metres=metres):
                ends = [[100, 300], [100 + metres / (ratio * 0.0254 / 72), 300]]
                item = take(drawn("Length", RUN, ratio / 10, scale=scale_at(ratio, metres, ends)), "AI_PROPOSED")
                if enough:
                    self.assertEqual(take(item, "MEASURED")["events"][-1]["to"], "MEASURED")
                else:
                    self.refused(item, "MEASURED", r"known length is \d+\.\d points on paper; under 50 the picking")

    def test_one_viewport_has_one_ratio(self):
        """The same two ends were 95 m in one row and 47.5 m in the next, and both scales were verified."""
        def second(ratio=250, number=2, **changes):
            name, pts = f"SYN-00{number}", [[100, 200 + 10 * number], [383.4646, 200 + 10 * number]]
            item = drawn("Length", pts, ratio / 10,
                         **{"markup_id": name, "scale": scale_at(ratio, ratio * 0.19, KNOWN), **changes})
            item["native_readback"]["native_markup_id"] = name
            return item
        first = take(row(), "AI_PROPOSED", "MEASURED", "QA_CHECKED")
        named = "this viewport is 1:250 in SYN-002 and 1:500 in SYN-001"
        box = {**scale_at(250, 47.5, KNOWN), "viewport": "Plan view"}  # another name for the same box
        name = {**scale_at(250, 47.5, KNOWN), "viewport": "PLAN", "box": [0, 0, 1000, 499]}  # the same name, another box
        for changes in ({}, {"scale": box}, {"scale": name}):
            with self.subTest(changes=changes):
                wrong = take(dict(second(), **changes), "AI_PROPOSED", "MEASURED")
                report = check(register(first, wrong))
                self.assertEqual([(r["measured_quantity"], r["scale_verified"]) for r in report["rows"]], [(None, False)] * 2)
                self.assertEqual([named in text for text in report["open"]], [True, True])
        apart = {**scale_at(250, 25, [[100, 310], [383.4646, 310]]), "viewport": "detail 1", "box": [0, 0, 700, 320]}
        for other in (take(second(), "AI_PROPOSED"), take(wrong, "REJECTED-REWORK", reason="wrong scale"),  # not in use
                      take(second(do_not_sum=True, subject="SUPERSEDED by SYN-001"), "AI_PROPOSED", "MEASURED"),
                      take(second(page_index=1, page_label="2"), "AI_PROPOSED", "MEASURED"),
                      take(second(scale=apart), "AI_PROPOSED", "MEASURED"),
                      take(second(ratio=501), "AI_PROPOSED", "MEASURED")):  # the same scale, set by hand
            with self.subTest(status=other["events"][-1]["to"], page=other["page_index"], scale=other["scale"]):
                report = check(register(first, other))
                self.assertEqual((report["rows"][0]["measured_quantity"], report["rows"][0]["scale_verified"]), (50, True))

    def test_tolerance_is_one_percent_and_a_metre_for_a_run(self):
        run = row()
        long_run = drawn("Length", [[0, 0], [2267.7165, 0]], 400, scale=dict(row()["scale"], box=[0, 0, 2448, 1584]))
        area = drawn("Area", SQUARE, 625)
        for item, value, agrees in ((run, 50.49, True), (run, 49.55, True), (run, 50.6, False),
                                    (run, 49.4, False), (long_run, 400.9, True), (long_run, 403.9, False),
                                    (area, 630, True), (area, 633, False), (area, 619, True), (area, 618, False)):
            with self.subTest(quantity=item["computed_quantity"], value=value):
                item = dict(item, independent_evidence=dict(item["independent_evidence"], value=value))
                item = take(item, "AI_PROPOSED", "MEASURED")
                if agrees:
                    self.assertEqual(check(register(take(item, "QA_CHECKED")))["result"], "RECORDED")
                else:
                    self.refused(item, "QA_CHECKED", f"says {value} .*, the markup {item['computed_quantity']} ")
        pots = [[20 * (n % 20), 20 * (n // 20)] for n in range(101)]
        self.refused(take(drawn("Count", pots, 101, independent_evidence=dict(row()["independent_evidence"], value=100)),
                          "AI_PROPOSED", "MEASURED"), "QA_CHECKED", "says 100 ea, the markup 101 ea")  # no percent of a count
        for quantity, follows in ((50.45, True), (50.55, False), (49.45, False)):
            item = take(drawn("Length", RUN, quantity), "AI_PROPOSED")
            if follows:
                self.assertEqual(take(item, "MEASURED")["events"][-1]["to"], "MEASURED")
            else:
                self.refused(item, "MEASURED", "does not follow")

    def test_a_contradiction_is_open_at_every_status(self):
        for value in (52, 750):
            fresh = row(independent_evidence=dict(row()["independent_evidence"], value=value))
            proposed = take(fresh, "AI_PROPOSED")
            measured = take(proposed, "MEASURED")
            for item in (fresh, proposed, measured, take(measured, "REJECTED-REWORK", reason="wrong pipe")):
                with self.subTest(value=value, events=len(item["events"])):
                    report = check(register(item))
                    self.assertEqual((report["result"], report["rows"][0]["measured_quantity"]), ("REVIEW_REQUIRED", None))
                    self.assertEqual(report["open"][-1], f"markups[0]: CHECK: independent evidence says {value} m, "
                                                         "the markup 50 m; a person decides")
        for change in (None, dict(measured["independent_evidence"], value=50)):  # it does not go away with its number
            with self.subTest(change=change):
                report = check(register(dict(measured, independent_evidence=change)))
                self.assertEqual((report["result"], report["rows"][0]["measured_quantity"]), ("REVIEW_REQUIRED", None))
                self.assertIn("evidence changed after MEASURED", " ".join(report["open"]))
        full = row()["independent_evidence"]
        for before in (None, {"kind": "schedule"}, dict(full, ref="run 1")):  # a number added later, or a better reference
            item = take(row(independent_evidence=before), "AI_PROPOSED", "MEASURED")
            self.assertEqual(check(register(dict(item, independent_evidence=full)))["result"], "RECORDED")
        for text in ("52 m", [52], 0):  # a number that is not read cannot contradict anything
            item = row(independent_evidence=dict(row()["independent_evidence"], value=text))
            self.assertIn("independent_evidence.value", " ".join(validate(register(item))[0]))

    def test_nothing_is_counted_or_drawn_twice(self):
        near = [RUN[0], [RUN[0][0] + 0.6, 200.5]]
        back = [[383.4646, 200.4], [240, 200.3], [100, 200.2]]  # by hand, in two pieces, a hair beside the way out
        for name, item in (("one point clicked twice", drawn("Count", [RUN[0], RUN[0]], 2)),
                           ("one symbol clicked twice", drawn("Count", near, 2)),
                           ("out and back", drawn("Length", [*RUN, RUN[0]], 100)),
                           ("out and part of the way back", drawn("Length", [*RUN, [326.7717, 200]], 60)),
                           ("out and back by hand", drawn("Length", [*RUN, *back], 100)),
                           ("outline drawn twice", drawn("Area", SQUARE * 2, 1250))):
            with self.subTest(name):
                self.refused(take(item, "AI_PROPOSED"), "MEASURED", "twice")
        ring = [*SQUARE, SQUARE[0]]
        hole = [[150, 150], [150, 180], [180, 180], [180, 150], [150, 150]]
        arc = [[300 + 100 * math.cos(a / 10), 200 + 100 * math.sin(a / 10)] for a in range(25)]
        chords = sum(math.dist(p, q) for p, q in zip(arc, arc[1:])) * 500 * 0.0254 / 72
        for name, item in (("closed ring", drawn("Length", ring, 100)),
                           ("last vertex clicked twice", drawn("Length", [*RUN, RUN[1]], 50)),
                           ("arc in short chords", drawn("Length", arc, chords)),
                           ("there and back 3 pt apart", drawn("Length", [*RUN, [383.4646, 203], [100, 203]], 100.53)),
                           ("two symbols 3 pt apart", drawn("Count", [RUN[0], [103, 200]], 2)),
                           ("cut-out reached over a bridge", drawn("Area", [SQUARE[0], *hole, *SQUARE], 625 - 28.003))):
            with self.subTest(name):
                self.assertEqual(take(item, "AI_PROPOSED", "MEASURED")["events"][-1]["to"], "MEASURED")

    def test_count_needs_no_scale_but_one_native_count_per_point(self):
        receipt = dict(row()["native_readback"], measurement_type="Count", unit="ea", quantity=2)
        count = row(measurement_type="Count", unit="ea", scale=None, computed_quantity=2, native_readback=receipt,
                    independent_evidence={"kind": "schedule", "ref": "bend list", "value": 2})
        done = check(register(take(count, "AI_PROPOSED", "MEASURED", "QA_CHECKED")))
        self.assertEqual((done["result"], done["rows"][0]["scale_verified"]), ("RECORDED", None))
        three = dict(count, computed_quantity=3, native_readback=dict(receipt, quantity=3))
        self.refused(take(three, "AI_PROPOSED"), "MEASURED", "does not follow")
        self.refused(take(dict(count, geometry=None), "AI_PROPOSED"), "MEASURED", "geometry of the markup missing")
        circle = dict(count, native_readback=dict(receipt, measurement_type=None))
        self.refused(take(circle, "AI_PROPOSED"), "MEASURED", "native measurement of this type")
        self.assertIn("belong together", " ".join(validate(register(row(unit="ea")))[0]))  # a length to dodge the scale

    def test_area_and_volume_follow_from_the_geometry(self):
        for item in (drawn("Area", SQUARE, 625), drawn("Volume", SQUARE, 1250, depth_m=2)):
            self.assertEqual(check(register(take(item, "AI_PROPOSED", "MEASURED")))["result"], "RECORDED")
        self.refused(take(row(**{**item, "depth_m": None}), "AI_PROPOSED"), "MEASURED", "without depth_m")
        ratio = 1e200  # its square is too large to compute, and that must not agree with every area
        endless = {"viewport": "plan", "box": [0, 0, 1000, 500], "resolved": {"ratio": ratio, "read_from": "title block"},
                   "verified": {"basis": "printed stations", "points": RUN, "known_m": 283.4646 * ratio * 0.0254 / 72}}
        self.refused(take(drawn("Area", SQUARE, 625, scale=endless), "AI_PROPOSED"), "MEASURED", "does not follow")

    def test_readback_must_be_complete_and_of_this_geometry(self):
        receipt = row()["native_readback"]
        cases = {
            "geometry read back": dict(receipt, points=None),
            "is not the one recorded": dict(receipt, points=[[100, 209], [383.4646, 209]]),
            "one recorded": dict(receipt, points=[RUN[0], [383.4646, 200.06]]),
            "structured saved native readback absent": None,
            "untouched source": dict(receipt, saved_pdf_sha256="a" * 64),
            "mismatch": dict(receipt, quantity=51),
        }
        for words, value in cases.items():
            with self.subTest(words=words):
                self.refused(take(row(native_readback=value), "AI_PROPOSED"), "MEASURED", words)
        for same in (RUN[::-1], [RUN[0], [383.4646, 200.04]]):  # drawn the other way round; rounded by the file
            item = row(native_readback=dict(receipt, points=same))
            self.assertEqual(take(item, "AI_PROPOSED", "MEASURED")["events"][-1]["to"], "MEASURED")
        for field, value in (("native_markup_id", "SYN-9"), ("source_pdf_sha256", "d" * 64), ("unit", "m2")):
            self.refused(take(row(native_readback=dict(receipt, **{field: value})), "AI_PROPOSED"), "MEASURED", "mismatch")
        # The tool measured at 1:250 while the record says 1:500: both numbers agree with each other only.
        self.refused(take(row(computed_quantity=None), "AI_PROPOSED"), "MEASURED", "computed quantity missing")
        half = row(computed_quantity=25, native_readback=dict(receipt, quantity=25))
        self.refused(take(half, "AI_PROPOSED"), "MEASURED", r"does not follow .*50\.00 m")

    def test_qa_needs_a_look_and_a_second_number(self):
        measured = take(row(), "AI_PROPOSED", "MEASURED")
        look, other = measured["location_check"], measured["independent_evidence"]
        for change, words in (({"location_check": None}, "rendered image"),
                              ({"location_check": dict(look, on_intended_feature=False)}, "rendered image"),
                              ({"location_check": dict(look, image_sha256=None)}, "rendered image"),
                              ({"location_check": dict(look, checked_by=" ")}, "rendered image"),
                              ({"independent_evidence": None}, "no independent evidence"),
                              ({"independent_evidence": dict(other, kind="readback")}, "no independent evidence"),
                              ({"independent_evidence": dict(other, ref="")}, "no independent evidence"),
                              ({"independent_evidence": {"kind": "schedule", "ref": "run 1"}}, "no independent evidence"),
                              ({"independent_evidence": dict(other, value=52)}, "says 52 m, the markup 50 m")):
            with self.subTest(change=change):
                self.refused(dict(measured, **change), "QA_CHECKED", words)
        self.assertEqual(check(register(take(measured, "QA_CHECKED")))["rows"][0]["location_checked_by"], "agent")

    def test_changed_evidence_makes_the_status_stale(self):
        checked = take(row(), "AI_PROPOSED", "MEASURED", "QA_CHECKED")
        ratio = copy.deepcopy(checked["scale"])
        ratio["resolved"]["ratio"] = 501
        for change in ({"scale": ratio}, {"source_revision": "B"}, {"plan_id": "S-M9"},
                       {"location_check": dict(checked["location_check"], checked_by="someone else")}):
            with self.subTest(change=change):
                changed = dict(checked, **change)
                report = check(register(changed))
                self.assertEqual((report["result"], report["rows"][0]["measured_quantity"]), ("REVIEW_REQUIRED", None))
                self.assertIn("evidence changed", " ".join(report["open"]))
                self.refused(changed, "ESTIMATOR_REVIEWED", "evidence changed", review=REVIEW)
        again = take(take(changed, "REJECTED-REWORK", reason="looked at by another person"), "MEASURED", "QA_CHECKED")
        self.assertEqual(len(again["events"]), 6)
        self.assertNotIn("evidence changed", " ".join(check(register(again))["open"]))  # up to date, but see HistoryTests

    def test_notes_and_number_format_do_not_make_it_stale(self):
        checked = take(row(), "AI_PROPOSED", "MEASURED", "QA_CHECKED")
        resaved = json.loads(json.dumps(checked).replace('"computed_quantity": 50,', '"computed_quantity": 50.0,'))
        resaved["note"] = "trench is shared with the water main"
        self.assertIsInstance(resaved["computed_quantity"], float)
        self.assertEqual(check(register(resaved))["result"], "RECORDED")

    def test_structure(self):
        for change, words in (({"source_revision": " "}, "source_revision"), ({"source_sha256": "abc"}, "64 hex"),
                              ({"page_index": True}, "zero-based"), ({"markup_id": "SYN-001 "}, "padding"),
                              ({"bid_item": "33.01"}, "unknown field: bid_item"),
                              ({"do_not_sum": "yes"}, "true or false")):
            with self.subTest(change=change):
                self.assertIn(words, " ".join(validate(register(row(**change)))[0]))
        item = row()
        del item["source_revision"]
        self.assertIn("missing field: source_revision", " ".join(validate(register(item))[0]))
        self.assertIn("duplicate", " ".join(validate(register(row(), row(source_sha256="A" * 64)))[0]))
        self.assertEqual(validate(register(take(row(), "AI_PROPOSED"),
                                           take(row(markup_id="SYN-002", source_sha256="A" * 64), "AI_PROPOSED"))), ([], []))
        for version in (None, True, 1, "2", 3):
            self.assertTrue(validate({"schema_version": version, "markups": [row()]})[0])
        self.assertEqual(check(register())["result"], "REVIEW_REQUIRED")  # nothing in it, nothing checked
        self.assertEqual(check(register(row()))["open"], ["markups[0]: no event yet; record AI_PROPOSED"])
        for broken in (None, [], {"schema_version": 2}, register(None), register(row(events=None)),
                       register(row(events=[None])), register(row(subject=7, unit=[], scale=5, geometry=[1]))):
            self.assertEqual(check(broken)["result"], "MALFORMED")

    def test_a_field_that_nobody_reads_is_refused_at_every_level(self):
        """A cut-out written into the geometry went unread, and the whole area counted."""
        self.assertEqual(validate(dict(register(take(row(), "AI_PROPOSED")), cutouts=[]))[0], ["unknown field: cutouts"])
        for path in ("geometry", "scale", "scale.resolved", "scale.verified", "native_readback", "location_check",
                     "independent_evidence"):
            *outer, last = path.split(".")
            for value, words in ((None, f"unknown field: {path}.cutouts"), ([1], f"{path}: expected an object")):
                with self.subTest(path=path, value=value):
                    item = row()
                    holder = item[outer[0]] if outer else item
                    holder[last] = value or dict(holder[last], cutouts=[SQUARE])
                    self.assertIn(words, " ".join(validate(register(item))[0]))
        # A cut-out can also sit inside a field that is known.
        for value in ({"cutouts": SQUARE, "deduct_m2": 112}, [112], 112):
            for name in ("bid_item_id", "station", "created_by", "note"):
                with self.subTest(name=name, value=value):
                    self.assertEqual(validate(register(row(**{name: value})))[0], [f"markups[0]: {name}: expected text"])
        for value in ({"gross": 625, "deduct_m2": 112}, [625, -112]):
            for name in ("computed_quantity", "depth_m"):
                with self.subTest(name=name, value=value):
                    self.assertIn(f"markups[0]: {name}: ", " ".join(validate(register(row(**{name: value})))[0]))
            for path in ("scale.viewport", "scale.resolved.read_from", "scale.verified.known_m", "native_readback.quantity",
                         "location_check.checked_by", "independent_evidence.ref"):
                with self.subTest(path=path, value=value):
                    item = holder = row()
                    *outer, last = path.split(".")
                    for name in outer:
                        holder = holder[name]
                    holder[last] = value
                    self.assertEqual(validate(register(item))[0], [f"markups[0]: {path}: expected a single value"])
        self.assertIn("depth_m: a number above zero", " ".join(validate(register(drawn("Area", SQUARE, 625, depth_m=2)))[0]))

    def test_one_register_holds_one_source_one_revision_and_each_markup_once(self):
        first = take(row(), "AI_PROPOSED")
        for change, words in (({"markup_id": "SYN-002", "source_sha256": "d" * 64}, "another source PDF or revision"),
                              ({"markup_id": "SYN-002", "source_revision": "B"}, "another source PDF or revision"),
                              ({"page_index": 1, "page_label": "2"}, "duplicate markup id")):
            with self.subTest(change=change):
                report = check(register(first, take(row(**change), "AI_PROPOSED")))
                self.assertEqual(report["result"], "MALFORMED")
                self.assertIn(words, " ".join(report["errors"]))

    def test_qa_only_markup_never_becomes_a_quantity(self):
        for change in ({"do_not_sum": True}, {"subject": "QA CHECK - DO NOT SUM | sample"}, {"subject": "qa-check: run"},
                       {"subject": "NOT COUNTED - drawn twice"}, {"subject": "SUPERSEDED by S-M7"},
                       {"subject": "REFERENCE - counted on sheet C-201 | Duct"}):
            self.assertIn("contradict", " ".join(validate(register(row(**change)))[0]))
        self.assertEqual(validate(register(take(row(subject="DUCT | reference point 4 to 5"), "AI_PROPOSED"))), ([], []))
        sample = take(row(do_not_sum=True, subject="QA CHECK - DO NOT SUM | sample"), "AI_PROPOSED", "MEASURED")
        self.assertIsNone(check(register(sample))["rows"][0]["measured_quantity"])
        self.refused(sample, "QA_CHECKED", "DO NOT SUM")


def later(**time):
    return (datetime.now(timezone.utc) + timedelta(**time)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FabricatedApprovalTests(unittest.TestCase):
    def setUp(self):
        self.checked = take(row(), "AI_PROPOSED", "MEASURED", "QA_CHECKED")

    def forge(self, *events):
        """Write events by hand, with links and digests that fit: the file alone cannot show more than that."""
        item = copy.deepcopy(self.checked)
        for to, extra in events:
            item["events"].append({"to": to, "at": AT, "by": "agent-7", "geometry": item["geometry"],
                                   "evidence": digest(item, to), "previous": fingerprint(item["events"][-1]), **extra})
        return register(item)

    def test_status_cannot_be_typed_in(self):
        self.assertIn("not a field", " ".join(check(register(dict(self.checked, status="APPROVED")))["errors"]))

    def test_event_without_link_step_or_decision_is_malformed(self):
        loose = copy.deepcopy(self.checked)
        loose["events"].append(dict(loose["events"][-1], to="ESTIMATOR_REVIEWED", review=REVIEW))
        for forged, words in ((register(loose), "history was edited"), (self.forge(("APPROVED", {"review": REVIEW})), "illegal"),
                              (self.forge(("ESTIMATOR_REVIEWED", {})), "only be set by a human"),
                              (self.forge(("ESTIMATOR_REVIEWED", {"review": {"reviewer": "agent-7"}})), "needs reviewer")):
            with self.subTest(words=words):
                self.assertIn(words, " ".join(check(forged)["errors"]))

    def test_every_event_says_who_when_and_on_what(self):
        for change, words in (({"by": " "}, "by .who"), ({"at": "yesterday"}, "at .UTC"), ({"at": None}, "at .UTC"),
                              ({"at": "2026-12-23T19:59:59Z"}, "dated before"), ({"evidence": None}, "digest missing"),
                              ({"at": later(hours=25)}, "in the future"), ({"at": "2099-01-01T00:00:00Z"}, "in the future"),
                              ({"colour": "red"}, "malformed"), ({"reason": {"deduct_m2": 112}}, "a reason is text"),
                              ({"geometry": RUN}, "geometry: expected"),
                              ({"geometry": {"points": RUN, "cutouts": [SQUARE]}}, "geometry: expected")):
            with self.subTest(change=change):
                forged = self.forge(("REJECTED-REWORK", {"reason": "again"}), ("MEASURED", change))
                self.assertRegex(" ".join(check(forged)["errors"]), words)
        for fine in ({"at": later(hours=23)}, {"geometry": None}):
            self.assertEqual(validate(self.forge(("REJECTED-REWORK", {"reason": "again", **fine})))[0], [])

    def test_decision_date_must_fit_the_evidence(self):
        for day, words in (("2026-11-01", "older than"), ("2027-02-01", "after it was recorded"), ("soon", "not a date")):
            with self.subTest(day=day), self.assertRaisesRegex(ValueError, words):
                take(self.checked, "ESTIMATOR_REVIEWED", review=dict(REVIEW, decided_on=day))

    def test_a_perfect_forgery_is_still_never_reported_as_approved(self):
        report = check(self.forge(("ESTIMATOR_REVIEWED", {"review": REVIEW}), ("APPROVED", {"review": REVIEW})))
        self.assertEqual((report["errors"], report["result"]), ([], "REVIEW_REQUIRED"))
        self.assertIn("confirm it with that person", report["unconfirmed_decisions"][0])
        self.assertFalse(report["reviewer_authenticated"])
        self.assertNotIn("approved_quantity", json.dumps(report))

    def test_only_a_person_sends_an_approval_back(self):
        approved = take(self.checked, "ESTIMATOR_REVIEWED", "APPROVED", review=REVIEW)
        with self.assertRaisesRegex(ValueError, "only a person"):
            take(approved, "REJECTED-REWORK", reason="addendum 2")
        self.assertEqual(take(approved, "REJECTED-REWORK", reason="addendum 2", review=REVIEW)["events"][-1]["to"],
                         "REJECTED-REWORK")


class HistoryTests(RegisterCase):
    def test_row_rewritten_after_measured_is_stale_under_every_later_status(self):
        """Only the last digest was compared, so a typed-in QA_CHECKED covered up another geometry."""
        longer = [[100, 200], [440.1575, 200]]  # 60 m instead of the 50 m that were recorded
        rewritten = dict(drawn("Length", longer, 60), events=take(row(), "AI_PROPOSED", "MEASURED")["events"])
        rewritten["events"].append({"to": "QA_CHECKED", "at": AT, "by": "x", "geometry": rewritten["geometry"],
                                    "evidence": digest(rewritten, "QA_CHECKED"),
                                    "previous": fingerprint(rewritten["events"][-1])})
        report = check(register(rewritten))
        self.assertEqual((report["errors"], report["rows"][0]["measured_quantity"]), ([], None))
        self.assertIn("evidence changed after MEASURED", " ".join(report["open"]))
        edited = take(row(), "AI_PROPOSED", "MEASURED")
        edited["events"][-1]["geometry"] = {"points": longer}  # the last event has no link behind it that would show this
        self.assertIn("evidence changed after MEASURED", " ".join(check(register(edited))["open"]))

    def test_a_row_sent_back_is_open_until_something_in_it_has_changed(self):
        for states in (("AI_PROPOSED",), ("AI_PROPOSED", "MEASURED"), ("AI_PROPOSED", "MEASURED", "QA_CHECKED")):
            with self.subTest(sent_back_from=states[-1]):
                back = take(take(row(), *states), "REJECTED-REWORK", reason="wrong pipe")
                report = check(register(back))
                self.assertEqual((report["result"], report["open"]), ("REVIEW_REQUIRED", ["markups[0]: sent back: wrong pipe"]))
                for again in ("MEASURED", "AI_PROPOSED"):
                    with self.assertRaisesRegex(ValueError, "the same as when it was sent back: wrong pipe"):
                        take(dict(back, note="looked at it again"), again)
                moved = dict(drawn("Length", [[100, 220], [383.4646, 220]], 50), events=back["events"])
                self.assertEqual(check(register(take(moved, "MEASURED")))["result"], "RECORDED")
                again = take(take(moved, "MEASURED"), "REJECTED-REWORK", reason="still wrong")
                with self.assertRaisesRegex(ValueError, "sent back: wrong pipe"):  # and not to the first one either
                    take(dict(back, events=again["events"]), "MEASURED")

    def test_a_row_sent_back_waits_for_a_person_while_its_geometry_is_the_same(self):
        """Only the readback and a second number were added, which every row needs, and the wrong pipe was QA_CHECKED."""
        later = ("native_readback", "computed_quantity", "location_check", "independent_evidence")
        back = take(take(row(**{key: None for key in later}), "AI_PROPOSED"), "REJECTED-REWORK", reason="wrong pipe")
        reason = "markups[0]: sent back: wrong pipe; the geometry is still the one that was sent back, a person has to confirm it"
        clicked = [[100, 200], [240, 200.3], [383.4646, 200]]  # and with one click more
        by_hand = [[383, 200.6], [100.4, 199.5]]  # the same line, drawn again from the other end
        for item in (row(), drawn("Length", clicked, 50), drawn("Length", by_hand, 49.85)):
            with self.subTest(points=item["geometry"]["points"]):
                again = take(dict(item, events=back["events"]), "MEASURED", "QA_CHECKED")
                report = check(register(again))
                self.assertEqual((report["open"], report["rows"][0]["measured_quantity"]), ([reason], None))
        confirmed = take(again, "ESTIMATOR_REVIEWED", review=REVIEW)
        report = check(register(confirmed))
        self.assertEqual((report["open"], report["rows"][0]["measured_quantity"]), ([], 49.85))
        self.assertEqual(len(report["unconfirmed_decisions"]), 1)
        twice = dict(take(confirmed, "REJECTED-REWORK", reason="addendum 2", review=REVIEW), station="0+000")
        self.assertEqual(check(register(take(twice, "MEASURED")))["open"],  # only the reason since that decision
                         [reason.replace("wrong pipe", "addendum 2")])
        # A proposal that was moved after it was recorded: what was sent back is where it lay then.
        moved = dict(take(row(), "AI_PROPOSED"), geometry={"points": [[100, 220], [383.4646, 220]]})
        moved = take(moved, "REJECTED-REWORK", reason="wrong pipe")
        moved["native_readback"].update(points=moved["geometry"]["points"])
        self.assertEqual(check(register(take(moved, "MEASURED")))["open"], [reason])
        self.assertEqual(check(register(take(dict(row(), events=moved["events"]), "MEASURED")))["open"], [])

    def test_a_person_closes_a_contradiction_on_record(self):
        wrong = dict(row()["independent_evidence"], value=52)
        item = take(row(independent_evidence=wrong), "AI_PROPOSED", "MEASURED")
        item = dict(item, independent_evidence={"kind": "printed_dimension", "ref": "answer to question 3", "value": 50})
        self.refused(item, "QA_CHECKED", "evidence changed after MEASURED")
        item = take(take(item, "REJECTED-REWORK", reason="the schedule is wrong, answer 3"), "MEASURED", "QA_CHECKED")
        report = check(register(item))
        self.assertEqual((len(report["open"]), report["rows"][0]["measured_quantity"]), (1, None))
        self.assertIn("the schedule is wrong, answer 3", report["open"][0])
        report = check(register(take(item, "ESTIMATOR_REVIEWED", review=REVIEW)))
        self.assertEqual((report["open"], report["rows"][0]["measured_quantity"]), ([], 50))

    def test_an_older_copy_shows_every_changed_value(self):
        measured = take(row(station="0+084", note="CHECK with the designer"), "AI_PROPOSED", "MEASURED")
        other = dict(measured["independent_evidence"], ref="run 2", value=50.1)
        for change, shown in (({"bid_item_id": "99.99"}, 'bid_item_id was "33.01", now "99.99"'),
                              ({"station": "9+999"}, 'station was "0+084", now "9+999"'),
                              ({"station": None}, 'station was "0+084", now null'),
                              ({"note": None}, 'note was "CHECK with the designer", now null'),
                              ({"independent_evidence": other}, "independent_evidence.value was 50, now 50.1")):
            with self.subTest(change=change):
                report = check(register(dict(measured, **change)), register(measured))
                self.assertEqual((report["result"], report["errors"]), ("REVIEW_REQUIRED", []))
                self.assertIn(f"markups[0]: {shown}", report["open"])
                self.assertIsNone(report["rows"][0]["measured_quantity"])
        # What a row was measured again on is shown as well: a later event does not hide the change.
        moved = dict(measured, **{key: value for key, value in drawn("Length", [[100, 220], [383.4646, 220]], 50).items()
                                  if key in ("geometry", "native_readback")})
        moved = take(take(moved, "REJECTED-REWORK", reason="wrong pipe"), "MEASURED")
        self.assertEqual(check(register(moved))["result"], "RECORDED")
        self.assertIn("geometry.points was", " ".join(check(register(moved), register(measured))["open"]))
        # Evidence and events that are added are the normal course of work.
        proposed = take(row(geometry=None, independent_evidence=None, scale=dict(row()["scale"], verified=None)), "AI_PROPOSED")
        added = take(dict(row(), events=proposed["events"]), "MEASURED")
        self.assertEqual(check(register(added, take(row(markup_id="SYN-002"), "AI_PROPOSED")), register(proposed))["open"], [])

    def test_an_older_copy_shows_a_history_that_was_rewritten_as_a_whole(self):
        older = register(take(row(), "AI_PROPOSED", "MEASURED", "QA_CHECKED"))
        rewritten = row()
        for state in ("AI_PROPOSED", "MEASURED", "QA_CHECKED"):
            rewritten = add_event(rewritten, state, "someone else", AT)
        self.assertEqual(check(register(rewritten))["result"], "RECORDED")  # every link fits: no trace in the file itself
        self.assertIn("changed or removed", " ".join(check(register(rewritten), older)["errors"]))
        self.assertIn("older register: schema_version", " ".join(check(older, {"schema_version": 1, "markups": []})["errors"]))
        empty = check(older, register())
        self.assertEqual((empty["result"], empty["open"]),
                         ("REVIEW_REQUIRED", ["older register: it has no markup rows; nothing was compared"]))

    def test_an_older_copy_shows_what_the_links_alone_cannot(self):
        checked = take(row(), "AI_PROPOSED", "MEASURED", "QA_CHECKED")
        older = register(checked)
        edited = copy.deepcopy(checked)
        edited["events"][1]["by"] = "someone else"
        self.assertIn("history was edited", " ".join(check(register(edited))["errors"]))
        shortened = dict(checked, events=checked["events"][:2])
        self.assertEqual(check(register(shortened))["errors"], [])  # a cut end leaves no trace in the file itself
        self.assertIn("changed or removed", " ".join(check(register(shortened), older)["errors"]))
        self.assertIn("gone", " ".join(check(register(), older)["errors"]))
        withdrawn = take(take(row(markup_id="SYN-003"), "AI_PROPOSED"), "REJECTED-REWORK", reason="wrong pipe")
        self.assertEqual(check(register(withdrawn))["rows"][0]["status"], "REJECTED-REWORK")  # logged, not deleted
        longer = take(checked, "REJECTED-REWORK", reason="addendum 2")
        self.assertEqual(check(register(longer, row(markup_id="SYN-002")), older)["errors"], [])


class CommandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def save(self, data, name="register.json"):
        path = self.folder / name
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return path

    def run_main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = main([str(arg) for arg in args])
        return code, out.getvalue()

    def test_event_writes_a_new_file_and_leaves_the_register_alone(self):
        first = self.save(register(row(), row(markup_id="SYN-002", native_readback=None)))
        before, second, third = first.read_bytes(), self.folder / "2.json", self.folder / "3.json"
        both = ("--markup", "SYN-001", "SYN-002")
        self.assertEqual(self.run_main("event", first, *both, "--to", "AI_PROPOSED", "--by", "agent", "--out", second)[0], 0)
        self.assertEqual(first.read_bytes(), before)
        code, text = self.run_main("event", second, *both, "--to", "MEASURED", "--by", "agent", "--out", third)
        self.assertEqual((code, third.exists()), (2, False))  # one bad row: nothing is recorded for the other
        self.assertIn("SYN-002", text)
        self.assertEqual(self.run_main("event", second, "--markup", "SYN-001", "--to", "MEASURED", "--by", "agent",
                                       "--out", third)[0], 0)
        self.assertEqual(self.run_main("event", second, "--markup", "SYN-001", "--to", "MEASURED", "--by", "agent",
                                       "--out", third)[0], 2)  # never over an existing file
        self.assertIn("no such markup", self.run_main("event", second, "--markup", "SYN-001", "SYN-009", "--to", "MEASURED",
                                                      "--by", "agent", "--out", self.folder / "4.json")[1])
        self.assertEqual(self.run_main("check", third, "--pdf", ROOT / "examples/synthetic_sheet.pdf")[0], 2)  # which revision?
        self.assertEqual(self.run_main("check", third, "--since", second)[0], 0)
        self.assertEqual(self.run_main("check", second, "--since", third)[0], 2)

    def test_a_revision_without_its_pdf_is_refused(self):
        """Nothing would read it, and a register of revision A would pass for B with exit 0."""
        first = self.save(register(take(row(), "AI_PROPOSED", "MEASURED")))
        self.assertEqual(self.run_main("check", first)[0], 0)
        code, text = self.run_main("check", first, "--revision", "B")
        self.assertEqual(code, 2)
        self.assertIn("--pdf and --revision belong together", text)

    def test_an_option_with_an_empty_value_is_not_skipped(self):
        """A script whose variables were empty got exit 0, although nothing had been compared."""
        first = self.save(register(take(row(), "AI_PROPOSED", "MEASURED")))
        for options in (("--pdf", "", "--revision", ""), ("--pdf", "", "--revision", "A"), ("--since", "")):
            with self.subTest(options=options):
                code, text = self.run_main("check", first, *options)
                self.assertEqual((code, text.split(":")[0]), (2, "REFUSED"), text)

    def test_a_second_ratio_for_one_viewport_is_not_recorded(self):
        half = drawn("Length", [[100, 220], [383.4646, 220]], 25, markup_id="SYN-002", scale=scale_at(250, 47.5, KNOWN))
        half["native_readback"]["native_markup_id"] = "SYN-002"
        first = self.save(register(take(row(), "AI_PROPOSED", "MEASURED"), take(half, "AI_PROPOSED")))
        out = self.folder / "2.json"
        code, text = self.run_main("event", first, "--markup", "SYN-002", "--to", "MEASURED", "--by", "agent", "--out", out)
        self.assertEqual((code, out.exists()), (2, False))
        self.assertIn("this viewport is 1:250 in SYN-002 and 1:500 in SYN-001", text)
        back = ("event", first, "--markup", "SYN-001", "--to", "REJECTED-REWORK", "--by", "agent", "--reason", "wrong scale")
        self.assertEqual(self.run_main(*back, "--out", out)[0], 0)  # the way out: the wrong one goes back first
        self.assertEqual(self.run_main("event", out, "--markup", "SYN-002", "--to", "MEASURED", "--by", "agent",
                                       "--out", self.folder / "3.json")[0], 0)

    def test_a_decision_cannot_be_recorded_by_a_script(self):
        checked = self.save(register(take(row(), "AI_PROPOSED", "MEASURED", "QA_CHECKED")))
        out = self.folder / "out.json"
        today = main.__globals__["datetime"].now(main.__globals__["timezone"].utc).date().isoformat()
        command = ("event", checked, "--markup", "SYN-001", "--to", "ESTIMATOR_REVIEWED", "--by", "agent", "--out", out)
        person = ("--reviewer", "Fictional Estimator", "--decision-ref", "SYN-1", "--decided-on", today)
        self.assertEqual(self.run_main(*command)[0], 2)
        with mock.patch("sys.stdin") as stdin, mock.patch("builtins.input", return_value="SYN-1") as typed:
            stdin.isatty.return_value = False
            self.assertEqual((self.run_main(*command, *person)[0], out.exists(), typed.called), (2, False, False))
            stdin.isatty.return_value = True
            typed.side_effect = EOFError  # NUL counts as a terminal on Windows and ends at once
            self.assertEqual((self.run_main(*command, *person)[0], out.exists()), (2, False))
            typed.side_effect = None
            typed.return_value = "yes"
            self.assertEqual((self.run_main(*command, *person)[0], out.exists()), (2, False))
            typed.return_value = "SYN-1"
            code, text = self.run_main(*command, *person)
        self.assertEqual(code, 0)
        self.assertIn("NOT verified", text)
        self.assertEqual(self.run_main("check", out)[0], 1)  # recorded is not confirmed

    def test_letters_outside_the_code_page_survive_a_windows_pipe(self):
        """A pipe has the system code page there: the file was written and the command still said REFUSED."""
        plan = "\u0422\u0440\u0430\u043d\u0448\u0435\u044f-1"
        first = self.save(register(row(plan_id=plan)))
        out = self.folder / f"{plan}.json"
        for args in (("event", first, "--markup", "SYN-001", "--to", "AI_PROPOSED", "--by", "agent", "--out", out),
                     ("check", out)):
            pipe = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
            with self.subTest(args[0]), contextlib.redirect_stdout(pipe):
                self.assertEqual(main([str(arg) for arg in args]), 0)
            pipe.flush()
            self.assertIn(plan, pipe.buffer.getvalue().decode("utf-8"))

    def test_nothing_is_left_behind_when_the_new_file_cannot_be_written(self):
        first, out = self.save(register(row())), self.folder / "out.json"
        code, text = self.run_main("event", first, "--markup", "SYN-001", "--to", "AI_PROPOSED", "--by", "agent \udcff",
                                   "--out", out)
        self.assertEqual((code, out.exists()), (2, False), text)

    def test_ambiguous_files_are_refused(self):
        good = json.dumps(register(take(row(), "AI_PROPOSED")))
        self.assertEqual(self.run_main("check", self.save(good))[0], 0)
        for bad in (good.replace('"do_not_sum": false', '"do_not_sum": true, "do_not_sum": false'),
                    good.replace('"computed_quantity": 50', '"computed_quantity": NaN'), good[:-1], "[]"):
            self.assertNotEqual(bad, good)
            self.assertEqual(self.run_main("check", self.save(bad))[0], 2)


class ExampleTests(unittest.TestCase):
    """The example register against the PDFs it describes. The readback comes from a saved file, not from a live Revu."""

    @classmethod
    def setUpClass(cls):
        cls.path = ROOT / "examples/markup_register_synthetic.json"
        cls.register = json.loads(cls.path.read_text(encoding="utf-8"))
        cls.source, cls.marked = ROOT / "examples/synthetic_sheet.pdf", ROOT / "examples/synthetic_sheet_marked.pdf"

    def test_example_is_complete_for_the_source_in_this_repository(self):
        report = check(self.register, source=(self.source, "A"))
        self.assertEqual((report["result"], report["errors"], report["open"]), ("REVIEW_REQUIRED", [], [
            "markups[0]: CHECK: independent evidence says 75.0 m, the markup 73.4 m; a person decides"]))
        self.assertEqual([(r["plan_id"], r["status"], r["measured_quantity"], r["scale_verified"]) for r in report["rows"]],
                         [("S-M1", "MEASURED", None, True), ("S-M2", "QA_CHECKED", 66, True)])
        without = copy.deepcopy(self.register)
        del without["markups"][0]["independent_evidence"]  # the 75.0 m gone, and the question with it
        self.assertEqual([r["measured_quantity"] for r in check(without)["rows"]], [None, 66])
        stale = check(self.register, source=(self.source, "B"))
        self.assertEqual((stale["result"], [r["measured_quantity"] for r in stale["rows"]]),
                         ("REVIEW_REQUIRED", [None, None]))

    def test_geometry_off_the_sheet_is_open(self):
        for change in ("geometry", "known length"):
            with self.subTest(change):
                item = dict(copy.deepcopy(self.register["markups"][1]), events=[])
                item["scale"]["box"] = [0, 0, 99999, 9999]
                holders = [item["geometry"], item["native_readback"]] if change == "geometry" else [item["scale"]["verified"]]
                for holder in holders:
                    holder["points"] = [[x + 50000, y] for x, y in holder["points"]]
                moved = register(take(item, "AI_PROPOSED", "MEASURED"))
                self.assertEqual(check(moved)["result"], "RECORDED")
                report = check(moved, source=(self.source, "A"))
                line = report["rows"][0]
                self.assertEqual((report["result"], line["measured_quantity"], line["scale_verified"]),
                                 ("REVIEW_REQUIRED", None, False))
                self.assertIn("off the sheet", " ".join(report["open"]))

    def test_every_value_is_in_the_saved_files(self):
        saved = hashlib.sha256(self.marked.read_bytes()).hexdigest()
        with fitz.open(self.marked) as doc:
            height = doc[0].rect.height
            marks = {a.info["id"]: (a.info["content"], [[x, height - y] for x, y in a.vertices])
                     for a in doc[0].annots() if a.vertices}
        duct = choose_line(inspect_pdf(self.source), (210, 560), (748.6, 560))  # station 0+000 to the bend at 0+095.00
        for item in self.register["markups"]:
            with self.subTest(plan_id=item["plan_id"]):
                content, vertices = marks[item["markup_id"]]
                receipt, scale = item["native_readback"], item["scale"]
                self.assertEqual(receipt["saved_pdf_sha256"], saved)
                self.assertTrue(content.endswith(f"{receipt['quantity']:.2f} m"))
                for a, b in zip(vertices, receipt["points"], strict=True):
                    self.assertAlmostEqual(a[0], b[0], delta=0.01)
                    self.assertAlmostEqual(a[1], b[1], delta=0.01)
                for a, b in zip((duct["start"], duct["end"]), scale["verified"]["points"], strict=True):
                    self.assertAlmostEqual(a[0], b[0], delta=0.01)
                    self.assertAlmostEqual(height - a[1], b[1], delta=0.01)

    def test_the_schedule_contradicts_s_m1_so_it_stays_measured(self):
        run = dict(self.register["markups"][0], location_check=self.register["markups"][1]["location_check"])
        with self.assertRaisesRegex(ValueError, "says 75.0 m, the markup 73.4 m; a person decides$"):
            add_event(run, "QA_CHECKED", "agent", run["events"][-1]["at"])

    def test_comment_overwritten_by_the_host_changes_nothing(self):
        # The host did this in the example: the comment is its own text and no longer says who, what or which status.
        with tempfile.TemporaryDirectory() as folder, fitz.open(self.marked) as doc:
            page = doc[0]
            mark = next(a for a in page.annots() if a.info["id"] == self.register["markups"][0]["markup_id"])
            self.assertEqual(mark.info["content"], "Duct\r73.40 m")
            self.assertTrue(validate_comment(mark.info["content"]))
            before = self.path.read_bytes()
            mark.set_info(content="overwritten again")
            doc.save(Path(folder) / "copy.pdf")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(check(self.register, source=(self.source, "A"))["rows"][1]["measured_quantity"], 66)
        self.assertIn("unknown field: comment", " ".join(validate(register(row(comment="STATUS=APPROVED")))[0]))


if __name__ == "__main__":
    unittest.main()
