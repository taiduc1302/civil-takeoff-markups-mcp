"""Register version 2: what it accepts, and every way found so far to get past it.

Offline and synthetic. No test here shows that Revu returned a number or that a named
person decided anything; several show that the tool does not claim so.
"""
import contextlib
import copy
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from markup_register import add_event, check, digest, fingerprint, main, validate  # noqa: E402
from target_vectors import choose_line  # noqa: E402
from validate_register import validate as validate_comment  # noqa: E402
from vector_readback import inspect_pdf  # noqa: E402

AT = "2026-12-23T20:00:00Z"
RUN = [[100, 200], [383.4646, 200]]  # 50 m on the ground at 1:500
REVIEW = {"reviewer": "Fictional Estimator", "decision_ref": "SYN-REVIEW-1", "decided_on": "2026-12-23"}


def row(**changes):
    """A length whose evidence is complete, without any history yet."""
    item = {"markup_id": "SYN-001", "plan_id": "S-M1", "subject": "DUCT | S-M1 | synthetic run",
            "page_label": "1", "source_revision": "A", "source_sha256": "a" * 64, "page_index": 0,
            "measurement_type": "Length", "unit": "m", "do_not_sum": False, "bid_item_id": "33.01",
            "geometry": {"points": RUN},
            "scale": {"viewport": "plan", "box": [0, 0, 1000, 500],
                      "resolved": {"ratio": 500, "read_from": "title block"},
                      "verified": {"basis": "printed stations", "known_m": 95, "measured_m": 95.01}},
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


def with_scale(**changes):
    scale = copy.deepcopy(row()["scale"])
    scale.update(changes)
    return row(scale=scale)


class RegisterTests(unittest.TestCase):
    def refused(self, item, state, words, **extra):
        with self.assertRaisesRegex(ValueError, words):
            take(item, state, **extra)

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
            "scale is wrong": with_scale(verified=dict(verified, measured_m=92.2)),  # printed at 97 percent
            "outside the box": with_scale(box=[0, 0, 300, 500]),
            "viewport and the box": with_scale(box=None),
        }
        for words, item in cases.items():
            with self.subTest(words=words):
                self.refused(take(item, "AI_PROPOSED"), "MEASURED", words)
        resolved_only = take(with_scale(verified=None), "AI_PROPOSED")
        line = check(register(resolved_only))["rows"][0]
        self.assertEqual((line["scale_resolved"], line["scale_verified"], line["measured_quantity"]), (True, False, None))
        self.assertIn("not resolved", " ".join(validate(register(with_scale(resolved=None)))[0]))

    def test_count_needs_no_scale_but_one_native_count_per_point(self):
        receipt = dict(row()["native_readback"], measurement_type="Count", unit="ea", quantity=2)
        count = row(measurement_type="Count", unit="ea", scale=None, computed_quantity=2, native_readback=receipt,
                    independent_evidence={"kind": "schedule", "ref": "bend list", "value": 2})
        done = check(register(take(count, "AI_PROPOSED", "MEASURED", "QA_CHECKED")))
        self.assertEqual((done["result"], done["rows"][0]["scale_verified"]), ("RECORDED", None))
        three = dict(count, computed_quantity=3, native_readback=dict(receipt, quantity=3))
        self.refused(take(three, "AI_PROPOSED"), "MEASURED", "does not follow")
        circle = dict(count, native_readback=dict(receipt, measurement_type=None))
        self.refused(take(circle, "AI_PROPOSED"), "MEASURED", "native measurement of this type")
        self.assertIn("belong together", " ".join(validate(register(row(unit="ea")))[0]))  # a length to dodge the scale

    def test_area_and_volume_follow_from_the_geometry(self):
        square = [[100, 100], [241.7323, 100], [241.7323, 241.7323], [100, 241.7323]]  # 25 m x 25 m
        for kind, unit, quantity, extra in (("Area", "m2", 625, {}), ("Volume", "m3", 1250, {"depth_m": 2})):
            receipt = dict(row()["native_readback"], measurement_type=kind, unit=unit, quantity=quantity, points=square)
            item = row(measurement_type=kind, unit=unit, computed_quantity=quantity, native_readback=receipt,
                       geometry={"points": square}, **extra)
            self.assertEqual(check(register(take(item, "AI_PROPOSED", "MEASURED")))["result"], "RECORDED")
        self.refused(take(row(**{**item, "depth_m": None}), "AI_PROPOSED"), "MEASURED", "without depth_m")

    def test_readback_must_be_complete_and_of_this_geometry(self):
        receipt = row()["native_readback"]
        moved = [[100, 210], [383.4646, 210]]
        cases = {
            "geometry read back": dict(receipt, points=None),
            "is not the one recorded": dict(receipt, points=moved),
            "structured saved native readback absent": True,
            "untouched source": dict(receipt, saved_pdf_sha256="a" * 64),
            "mismatch": dict(receipt, quantity=51),
        }
        for words, value in cases.items():
            with self.subTest(words=words):
                self.refused(take(row(native_readback=value), "AI_PROPOSED"), "MEASURED", words)
        backwards = row(native_readback=dict(receipt, points=RUN[::-1]))
        self.assertEqual(take(backwards, "AI_PROPOSED", "MEASURED")["events"][-1]["to"], "MEASURED")
        # The tool measured at 1:250 while the record says 1:500: both numbers agree with each other only.
        half = row(computed_quantity=25, native_readback=dict(receipt, quantity=25))
        self.refused(take(half, "AI_PROPOSED"), "MEASURED", r"does not follow .*50\.00 m")

    def test_qa_needs_a_look_and_a_second_number(self):
        measured = take(row(), "AI_PROPOSED", "MEASURED")
        look, other = measured["location_check"], measured["independent_evidence"]
        for change, words in (({"location_check": None}, "rendered image"),
                              ({"location_check": dict(look, on_intended_feature=False)}, "rendered image"),
                              ({"independent_evidence": None}, "no independent evidence"),
                              ({"independent_evidence": dict(other, kind="readback")}, "no independent evidence"),
                              ({"independent_evidence": dict(other, value=52)}, "says 52 m, the markup 50 m")):
            with self.subTest(change=change):
                self.refused(dict(measured, **change), "QA_CHECKED", words)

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
        self.assertEqual((check(register(again))["result"], len(again["events"])), ("RECORDED", 6))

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
        for version in (None, True, 1, "2", 3):
            self.assertTrue(validate({"schema_version": version, "markups": [row()]})[0])
        self.assertEqual(check(register())["result"], "REVIEW_REQUIRED")  # nothing in it, nothing checked
        for broken in (None, [], {"schema_version": 2}, register(None), register(row(events=None)),
                       register(row(events=[None])), register(row(subject=7, unit=[], scale=5, geometry=[1]))):
            self.assertEqual(check(broken)["result"], "MALFORMED")

    def test_qa_only_markup_never_becomes_a_quantity(self):
        for change in ({"do_not_sum": True}, {"subject": "QA CHECK - DO NOT SUM | sample"}, {"subject": "qa-check: run"}):
            self.assertIn("contradict", " ".join(validate(register(row(**change)))[0]))
        sample = take(row(do_not_sum=True, subject="QA CHECK - DO NOT SUM | sample"), "AI_PROPOSED", "MEASURED")
        self.assertIsNone(check(register(sample))["rows"][0]["measured_quantity"])
        self.refused(sample, "QA_CHECKED", "DO NOT SUM")


class FabricatedApprovalTests(unittest.TestCase):
    def setUp(self):
        self.checked = take(row(), "AI_PROPOSED", "MEASURED", "QA_CHECKED")

    def forge(self, *events):
        """Write events by hand, with links and digests that fit: the file alone cannot show more than that."""
        item = copy.deepcopy(self.checked)
        for to, extra in events:
            item["events"].append({"to": to, "at": AT, "by": "agent-7", "evidence": digest(item, to),
                                   "previous": fingerprint(item["events"][-1]), **extra})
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
                              ({"colour": "red"}, "malformed")):
            with self.subTest(change=change):
                forged = self.forge(("REJECTED-REWORK", {"reason": "again"}), ("MEASURED", change))
                self.assertRegex(" ".join(check(forged)["errors"]), words)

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


class HistoryTests(unittest.TestCase):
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
        self.assertEqual(self.run_main("check", third, "--since", second)[0], 0)
        self.assertEqual(self.run_main("check", second, "--since", third)[0], 2)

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
            code, text = self.run_main(*command, *person)
        self.assertEqual(code, 0)
        self.assertIn("NOT verified", text)
        self.assertEqual(self.run_main("check", out)[0], 1)  # recorded is not confirmed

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
        self.assertEqual((report["result"], report["open"]), ("RECORDED", []))
        self.assertEqual([(r["plan_id"], r["status"], r["measured_quantity"]) for r in report["rows"]],
                         [("S-M1", "MEASURED", 73.4), ("S-M2", "QA_CHECKED", 66)])
        stale = check(self.register, source=(self.source, "B"))
        self.assertEqual((stale["result"], [r["measured_quantity"] for r in stale["rows"]]),
                         ("REVIEW_REQUIRED", [None, None]))

    def test_every_value_is_in_the_saved_files(self):
        saved = hashlib.sha256(self.marked.read_bytes()).hexdigest()
        with fitz.open(self.marked) as doc:
            height = doc[0].rect.height
            drawn = {a.info["id"]: (a.info["content"], [[x, height - y] for x, y in a.vertices])
                     for a in doc[0].annots() if a.vertices}
        duct = choose_line(inspect_pdf(self.source), (210, 560), (748.6, 560))  # station 0+000 to the bend at 0+095.00
        for item in self.register["markups"]:
            with self.subTest(plan_id=item["plan_id"]):
                content, vertices = drawn[item["markup_id"]]
                receipt, scale = item["native_readback"], item["scale"]
                self.assertEqual(receipt["saved_pdf_sha256"], saved)
                self.assertTrue(content.endswith(f"{receipt['quantity']:.2f} m"))
                for a, b in zip(vertices, receipt["points"], strict=True):
                    self.assertAlmostEqual(a[0], b[0], delta=0.01)
                    self.assertAlmostEqual(a[1], b[1], delta=0.01)
                measured = abs(duct["end"][0] - duct["start"][0]) * scale["resolved"]["ratio"] * 0.0254 / 72
                self.assertAlmostEqual(measured, scale["verified"]["measured_m"], delta=0.005)

    def test_the_schedule_contradicts_s_m1_so_it_stays_measured(self):
        run = dict(self.register["markups"][0], location_check=self.register["markups"][1]["location_check"])
        with self.assertRaisesRegex(ValueError, "says 75.0 m, the markup 73.4 m$"):
            add_event(run, "QA_CHECKED", "agent", "2027-01-31T00:00:00Z")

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
        self.assertEqual(check(self.register, source=(self.source, "A"))["result"], "RECORDED")
        self.assertIn("unknown field: comment", " ".join(validate(register(row(comment="STATUS=APPROVED")))[0]))


if __name__ == "__main__":
    unittest.main()
