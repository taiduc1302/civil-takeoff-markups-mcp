"""Guardrails for synthetic preview only, never actual bid quantities."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from reconcile_quantity_preview import main, preview_quantities
from validate_evidence_register import validate

SOURCE = {"sha256": "a" * 64, "revision": "A"}


def line(name, quantity=10.0, **changes):
    row = {"markup_id": name, "page_index": 0, "page_label": "SYN-C-101", "plan_id": "SYN-PLAN",
           "source_sha256": "a" * 64, "source_revision": "A",
           "status": "QA_CHECKED", "measurement_type": "Length", "unit": "m",
           "scale_resolved": True, "scale_verified": True, "scale_basis": "independent SYN dimension",
           "visual_location_checked": True, "independent_evidence": "synthetic schedule and preview",
           "computed_quantity": quantity, "bid_item_id": "SYN-PIPE",
           "native_readback": {"saved_pdf_sha256": "b" * 64, "native_markup_id": name,
                               "source_pdf_sha256": "a" * 64, "measurement_type": "Length",
                               "unit": "m", "quantity": quantity},
           "do_not_sum": False}
    row.update(changes)
    return row


def as_type(row, kind, unit):
    """The same row measured as another type; the receipt follows."""
    row.update(measurement_type=kind, unit=unit)
    row["native_readback"].update(measurement_type=kind, unit=unit)
    return row


def doc(*rows):
    return {"schema_version": 1, "markups": list(rows)}


class PreviewTests(unittest.TestCase):
    def test_two_good_rows_preview_only_never_authorized(self):
        r = preview_quantities(doc(line("L-1"), line("L-2", 15)), SOURCE)
        self.assertEqual(r["result"], "PREVIEW_ONLY")
        self.assertEqual(r["preview_totals"][0]["quantity"], 25)
        self.assertFalse(r["commercial_handoff_authorized"])
        self.assertFalse(r["human_review_authenticated"])

    def test_qa_only_is_excluded_not_summed(self):
        qa = line("QA")
        qa.update(do_not_sum=True, subject="QA CHECK - DO NOT SUM")
        r = preview_quantities(doc(line("L-1"), qa), SOURCE)
        self.assertEqual(r["preview_totals"][0]["quantity"], 10)
        self.assertEqual(len(r["excluded"]), 1)
        del qa["subject"]  # the flag alone is enough
        r = preview_quantities(doc(line("L-1"), qa), SOURCE)
        self.assertEqual((r["preview_totals"][0]["quantity"], len(r["excluded"])), (10, 1))

    def test_stale_revision_blocks_all_other_totals(self):
        stale = line("L-2")
        stale["source_revision"] = "B"
        r = preview_quantities(doc(line("L-1"), stale), SOURCE)
        self.assertEqual(r["result"], "BLOCKED")
        self.assertEqual(r["preview_totals"], [])
        self.assertIn("stale", " ".join(r["unresolved"]))

    def test_duplicate_contribution_blocks_all(self):
        r = preview_quantities(doc(line("L-1"), line("L-1")), SOURCE)
        self.assertEqual(r["preview_totals"], [])
        self.assertIn("duplicate", " ".join(r["unresolved"]))

    def test_missing_mapping_and_unverified_location_block(self):
        bad = line("L-2")
        bad["bid_item_id"] = ""
        bad["visual_location_checked"] = False
        r = preview_quantities(doc(line("L-1"), bad), SOURCE)
        self.assertEqual(r["result"], "BLOCKED")
        self.assertIn("mapping", " ".join(r["unresolved"]))

    def test_mixed_units_same_bid_item_block(self):
        area = as_type(line("A-1", 25), "Area", "m2")
        r = preview_quantities(doc(line("L-1"), area), SOURCE)
        self.assertEqual(r["result"], "BLOCKED")
        self.assertIn("mixed units", " ".join(r["unresolved"]))

    def test_type_in_the_unit_of_another_type_blocks(self):
        """Version 1 looks at the unit of a Count only, so 10 m of pipe written as 10 m2 would be added to an area."""
        area = as_type(line("A-1", 25), "Area", "m2")
        for kind in ("Length", "Volume"):
            with self.subTest(kind):
                r = preview_quantities(doc(area, as_type(line("L-1"), kind, "m2")), SOURCE)
                self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
                self.assertIn("incompatible measurement type/unit", " ".join(r["unresolved"]))

    def test_bool_native_receipt_no_longer_suffices(self):
        bad = line("L-1")
        bad["native_readback"] = True
        r = preview_quantities(doc(bad), SOURCE)
        self.assertEqual(r["preview_totals"], [])
        self.assertIn("readback", " ".join(r["unresolved"]))

    def test_forged_approval_is_not_authentication(self):
        approved = line("L-1", status="APPROVED",
                        human_review={"reviewer": "Someone", "decision": "APPROVE",
                                      "decision_ref": "SYN-1", "reviewed_on": "2026-11-17"})
        r = preview_quantities(doc(approved), SOURCE)
        self.assertEqual(r["result"], "PREVIEW_ONLY")
        self.assertFalse(r["human_review_authenticated"])
        self.assertFalse(r["commercial_handoff_authorized"])

    def test_approval_without_a_recorded_human_decision_blocks(self):
        for status in ("ESTIMATOR_REVIEWED", "APPROVED"):
            for review in (None, {"reviewer": "Someone", "decision": "APPROVE"}):
                with self.subTest(status=status, review=review):
                    row = line("L-1", status=status, human_review=review)
                    r = preview_quantities(doc(line("L-2"), row), SOURCE)
                    self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
                    self.assertIn("human decision", " ".join(r["unresolved"]))

    def test_fixture_and_every_total_satisfy_the_v1_register_contract(self):
        self.assertEqual(validate(doc(line("L-1"))), ([], []))
        for field in ("page_index", "page_label", "scale_resolved"):
            with self.subTest(missing=field):
                row = line("L-1")
                del row[field]
                self.assertEqual(preview_quantities(doc(row), SOURCE)["result"], "BLOCKED")
        self.assertEqual(preview_quantities(doc(line("L-1", scale_resolved=False)), SOURCE)["result"], "BLOCKED")

    def test_one_native_markup_is_counted_once_whatever_plan_or_page_it_is_listed_under(self):
        for changes in ({"plan_id": "SYN-PLAN-2"}, {"bid_item_id": "SYN-OTHER"}, {"page_index": 1}):
            with self.subTest(changes):
                r = preview_quantities(doc(line("L-1"), line("L-1", **changes)), SOURCE)
                self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
                self.assertIn("duplicate", " ".join(r["unresolved"]))

    def test_padded_identity_cannot_hide_a_duplicate(self):
        r = preview_quantities(doc(line("L-1"), line("L-1 ")), SOURCE)
        self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))

    def test_one_bid_item_spelled_two_ways_blocks(self):
        """Otherwise a trailing space splits a total, or hides mixed units under one item."""
        for spelling in ("SYN-PIPE ", "syn-pipe", " SYN-PIPE"):
            with self.subTest(spelling):
                area = as_type(line("A-1", 25, bid_item_id=spelling), "Area", "m2")
                r = preview_quantities(doc(line("L-1"), area), SOURCE)
                self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
                self.assertIn("spelled", " ".join(r["unresolved"]))

    def test_qa_only_label_is_recognised_however_it_is_written(self):
        for subject in ("QA CHECK - DO NOT SUM | A", "qa check - do  not sum", "QA_DO_NOT_SUM", "QA CHECK: DO-NOT-SUM"):
            with self.subTest(subject):
                r = preview_quantities(doc(line("L-1"), line("QA", 99, subject=subject, do_not_sum=True)), SOURCE)
                self.assertEqual((r["preview_totals"][0]["quantity"], len(r["excluded"])), (10, 1))
                r = preview_quantities(doc(line("L-1"), line("QA", 99, subject=subject)), SOURCE)
                self.assertEqual((r["result"], r["preview_totals"], r["excluded"]), ("BLOCKED", [], []))
                self.assertIn("subject says DO NOT SUM but do_not_sum is false", " ".join(r["unresolved"]))

    def test_qa_check_subject_that_claims_to_be_quantity_blocks(self):
        r = preview_quantities(doc(line("L-1", subject="QA CHECK - sample trace")), SOURCE)
        self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
        self.assertIn("QA CHECK", " ".join(r["unresolved"]))

    def test_row_that_does_not_say_whether_it_is_summed_blocks(self):
        """Version 1 reads a missing do_not_sum as false, so a check line of 99 m would be added as quantity."""
        silent = line("L-2", 99)
        del silent["do_not_sum"]
        self.assertEqual(validate(doc(silent)), ([], []))
        r = preview_quantities(doc(line("L-1"), silent), SOURCE)
        self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
        self.assertIn("do_not_sum must be explicit", " ".join(r["unresolved"]))

    def test_nothing_to_total_is_not_a_clean_preview(self):
        qa = line("QA", do_not_sum=True, subject="QA CHECK - DO NOT SUM")
        for rows in ((), (qa,)):
            with self.subTest(rows=len(rows)):
                r = preview_quantities(doc(*rows), SOURCE)
                self.assertEqual(r["result"], "BLOCKED")
                self.assertIn("no contributing rows", " ".join(r["unresolved"]))

    def test_count_needs_a_native_count_not_a_static_shape(self):
        native = as_type(line("C-1", 4, bid_item_id="SYN-MH"), "Count", "ea")
        self.assertEqual(preview_quantities(doc(native), SOURCE)["preview_totals"][0]["quantity"], 4)
        for reported in (None, "Circle", "Length"):
            with self.subTest(reported=reported):
                static = as_type(line("C-1", 1, bid_item_id="SYN-MH"), "Count", "ea")
                static["native_readback"]["measurement_type"] = reported
                r = preview_quantities(doc(static), SOURCE)
                self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))

    def test_saved_file_must_differ_from_the_source_and_be_one_file(self):
        for saved in ("A" * 64, "", None):  # the source itself, or no file named: nothing was saved
            with self.subTest(saved=saved):
                same = line("L-1")
                same["native_readback"]["saved_pdf_sha256"] = saved
                r = preview_quantities(doc(same), SOURCE)
                self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
        other = line("L-2")
        other["native_readback"]["saved_pdf_sha256"] = "c" * 64
        r = preview_quantities(doc(line("L-1"), other), SOURCE)
        self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
        self.assertIn("saved files", " ".join(r["unresolved"]))

    def test_hash_letter_case_is_not_a_revision(self):
        r = preview_quantities(doc(line("L-1")), {"sha256": "A" * 64, "revision": "A"})
        self.assertEqual(r["result"], "PREVIEW_ONLY")

    def test_nonfinite_quantities_fail_closed(self):
        for val in (float("nan"), float("inf"), -1, 0, None, True):
            with self.subTest(value=val):
                bad = line("L-1")
                bad["computed_quantity"] = val
                r = preview_quantities(doc(bad), SOURCE)
                self.assertEqual(r["result"], "BLOCKED")

    def test_inconsistent_receipt_rejected(self):
        bad = line("L-2")
        bad["native_readback"]["quantity"] = 50
        r = preview_quantities(doc(line("L-1"), bad), SOURCE)
        self.assertEqual(r["preview_totals"], [])
        self.assertIn("receipt", " ".join(r["unresolved"]))

    def test_malformed_identity_and_flags_refuse_without_crash(self):
        bad = line("L-1")
        bad["plan_id"] = []
        bad["do_not_sum"] = "false"
        bad["status"] = []
        r = preview_quantities(doc(bad), SOURCE)
        self.assertEqual(r["result"], "BLOCKED")
        self.assertEqual(r["preview_totals"], [])
        self.assertIn("identity", " ".join(r["unresolved"]))

    def test_receipt_for_another_markup_source_or_unit_blocks(self):
        for field, value in (("native_markup_id", "L-9"), ("source_pdf_sha256", "d" * 64), ("unit", "m2")):
            with self.subTest(field):
                row = line("L-2")
                row["native_readback"][field] = value
                r = preview_quantities(doc(line("L-1"), row), SOURCE)
                self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
                self.assertIn("receipt fields", " ".join(r["unresolved"]))

    def test_another_pdf_under_the_same_revision_letter_blocks(self):
        other = line("L-2", source_sha256="d" * 64)
        other["native_readback"]["source_pdf_sha256"] = "d" * 64
        r = preview_quantities(doc(line("L-1"), other), SOURCE)
        self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
        self.assertIn("mismatched source", " ".join(r["unresolved"]))

    def test_markup_taken_out_of_the_count_needs_the_label_and_the_flag(self):
        """docs/field-lessons.md keeps such a markup in the file and relabels it instead of deleting it.

        The label alone used to be enough. That dropped a pipe of 40 m whose subject only mentioned the words.
        """
        for subject, label in (("NOT COUNTED - drawn twice | was DUCT | S-M9", "NOT COUNTED"), ("not_counted", "NOT COUNTED"),
                               ("SUPERSEDED by L-1", "SUPERSEDED"), ("PIPE 300 PVC, fittings not counted", "NOT COUNTED"),
                               ("PIPE 300, replaces superseded run 4", "SUPERSEDED"),
                               ("REFERENCE - counted on sheet C-201", "REFERENCE"), ("[reference_only] pipe", "REFERENCE")):
            with self.subTest(subject):
                r = preview_quantities(doc(line("L-1"), line("L-2", 40, subject=subject, do_not_sum=True)), SOURCE)
                self.assertEqual((r["preview_totals"][0]["quantity"], len(r["excluded"])), (10, 1))
                r = preview_quantities(doc(line("L-1"), line("L-2", 40, subject=subject)), SOURCE)
                self.assertEqual((r["result"], r["preview_totals"], r["excluded"]), ("BLOCKED", [], []))
                self.assertIn(f"subject says {label} but do_not_sum is false", " ".join(r["unresolved"]))

    def test_reference_is_a_label_only_as_the_first_word(self):
        for subject in ("PIPE 300 | reference sheet C-201", "REFERENCED on C-201 | pipe", "CROSS-REFERENCE 4 | pipe"):
            with self.subTest(subject):
                r = preview_quantities(doc(line("L-1"), line("L-2", 40, subject=subject)), SOURCE)
                self.assertEqual((r["preview_totals"][0]["quantity"], r["excluded"]), (50, []))

    def test_subject_that_is_not_text_blocks_instead_of_hiding_its_label(self):
        for subject in (["QA CHECK - DO NOT SUM"], {"text": "QA CHECK - DO NOT SUM"}, 7):
            with self.subTest(subject):
                r = preview_quantities(doc(line("L-1"), line("QA", 99, subject=subject)), SOURCE)
                self.assertEqual((r["result"], r["preview_totals"]), ("BLOCKED", []))
                self.assertIn("subject", " ".join(r["unresolved"]))

    def test_command_exit_codes(self):
        good, source = json.dumps(doc(line("L-1"))), json.dumps(SOURCE)
        check_line = json.dumps(doc(line("L-1"), line("QA", 99, do_not_sum=True)))
        # JSON keeps the last of two equal keys: the 99 m check line would be added as quantity.
        twice = check_line.replace('"do_not_sum": true', '"do_not_sum": true, "do_not_sum": false')
        cases = {"good": (good, source, 0), "check line": (check_line, source, 0),
                 "not checked yet": (json.dumps(doc(line("L-1", status="MEASURED"))), source, 1),
                 "broken file": ("{", source, 2), "key given twice": (twice, source, 2),
                 "revision given twice": (good, source.replace('"revision"', '"revision": "Z", "revision"'), 2)}
        with tempfile.TemporaryDirectory() as tmp:
            files = Path(tmp) / "register.json", Path(tmp) / "source.json"
            for name, (*texts, expected) in cases.items():
                for path, text in zip(files, texts):
                    path.write_text(text, encoding="utf-8")
                out = io.StringIO()
                with self.subTest(name), contextlib.redirect_stdout(out):
                    self.assertEqual(main([str(path) for path in files]), expected, out.getvalue())


if __name__ == "__main__":
    unittest.main()
