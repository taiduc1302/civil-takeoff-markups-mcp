"""Pure offline contract tests. Never call Bluebeam or assert a real human identity."""
import contextlib
import copy
import importlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from validate_evidence_register import main, validate  # noqa: E402

ROW = {
    "markup_id": "synthetic-001", "page_index": 0, "page_label": "SYN-C-101",
    "source_sha256": "a" * 64, "source_revision": "A", "plan_id": "S-M1",
    "status": "AI_PROPOSED", "measurement_type": "Length", "unit": "m",
    "scale_resolved": False, "scale_verified": False,
}


def register(row=None):
    return {"schema_version": 1, "markups": [copy.deepcopy(row or ROW)]}


class EvidenceRegisterTests(unittest.TestCase):
    def test_proposed_requires_no_invented_measurement(self):
        self.assertEqual(validate(register()), ([], []))

    def test_measured_needs_native_saved_readback_and_verified_scale(self):
        d = register()
        d["markups"][0]["status"] = "MEASURED"
        errors, pending = validate(d)
        self.assertEqual(errors, [])
        self.assertTrue(any("readback" in m for m in pending))
        d["markups"][0].update(native_readback=True, computed_quantity=10.0)
        # Until 2026-12 this row passed: 10 m read at a scale that nobody had tested (#3).
        self.assertIn("scale", " ".join(validate(d)[1]))
        d["markups"][0].update(scale_resolved=True, scale_verified=True, scale_basis="independent synthetic bar")
        self.assertEqual(validate(d), ([], []))

    def test_scale_gate_cannot_be_avoided(self):
        for change, word in (({"scale_verified": True}, "not resolved"), ({"unit": "ea"}, "Count"),
                             ({"measurement_type": "Count"}, "Count"), ({"do_not_sum": "yes"}, "do_not_sum")):
            with self.subTest(change=change):
                self.assertIn(word, " ".join(validate(register(dict(ROW, **change)))[0]))

    def test_command_never_reports_success_for_a_decision_or_an_ambiguous_file(self):
        def run(text):
            with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as out:
                path = Path(folder) / "register.json"
                path.write_text(text, encoding="utf-8")
                return main([str(path)]), out.getvalue()
        proposed = json.dumps(register())
        self.assertEqual(run(proposed)[0], 0)
        approved = dict(ROW, status="APPROVED", native_readback=True, computed_quantity=10.0, scale_resolved=True,
                        scale_verified=True, scale_basis="bar", visual_location_checked=True,
                        independent_evidence="schedule",
                        human_review={"reviewer": "agent-7", "reviewed_on": "x", "decision_ref": "x",
                                      "decision": "APPROVE"})
        code, text = run(json.dumps(register(approved)))
        self.assertEqual(code, 1)
        self.assertIn("only what the file says", text)
        self.assertEqual(run(json.dumps({"schema_version": 1, "markups": []}))[0], 1)
        twice = proposed.replace('"scale_verified": false', '"scale_verified": false, "scale_verified": true')
        for bad in (twice, proposed.replace('"schema_version": 1', '"schema_version": true'),
                    proposed.replace('"page_index": 0', '"page_index": NaN')):
            self.assertNotEqual(bad, proposed)
            self.assertEqual(run(bad)[0], 2)

    def test_qa_checked_needs_independent_scale_location_and_quantity(self):
        d = register()
        d["markups"][0].update(status="QA_CHECKED", native_readback=True, computed_quantity=10.0)
        errors, pending = validate(d)
        self.assertEqual(errors, [])
        self.assertTrue(any("scale" in m for m in pending))
        self.assertTrue(any("location" in m for m in pending))
        self.assertTrue(any("independent" in m for m in pending))
        d["markups"][0].update(scale_resolved=True, scale_verified=True,
                               scale_basis="synthetic 25m independent bar check",
                               visual_location_checked=True,
                               independent_evidence="synthetic plan schedule")
        self.assertEqual(validate(d), ([], []))

    def test_unverified_scale_blocks_qa(self):
        d = register()
        d["markups"][0].update(status="QA_CHECKED", native_readback=True, computed_quantity=10.0,
                               scale_resolved=True, scale_verified=False,
                               scale_basis="unspecified", visual_location_checked=True,
                               independent_evidence="synthetic schedule")
        self.assertIn("scale", " ".join(validate(d)[1]))

    def test_human_approval_needs_logged_review_but_does_not_authenticate(self):
        d = register()
        d["markups"][0].update(status="APPROVED", native_readback=True, computed_quantity=10.0,
                               scale_resolved=True, scale_verified=True,
                               scale_basis="independent synthetic bar",
                               visual_location_checked=True,
                               independent_evidence="synthetic schedule")
        self.assertTrue(any("human" in s for s in validate(d)[1]))
        d["markups"][0]["human_review"] = {
            "reviewer": "Fictional Estimator", "reviewed_on": "2026-11-02",
            "decision_ref": "SYN-REVIEW-001", "decision": "APPROVE",
        }
        self.assertEqual(validate(d), ([], []))

    def test_qa_only_measurement_is_not_eligible_for_approval(self):
        d = register()
        d["markups"][0].update(status="QA_CHECKED", native_readback=True, computed_quantity=1.0,
                               scale_resolved=True, scale_verified=True, scale_basis="independent",
                               visual_location_checked=True, independent_evidence="synthetic",
                               do_not_sum=True)
        self.assertIn("QA-only", " ".join(validate(d)[1]))

    def test_same_native_id_and_page_twice_fails(self):
        d = register()
        d["markups"].append(copy.deepcopy(d["markups"][0]))
        self.assertIn("duplicate", " ".join(validate(d)[0]))

    def test_wrong_hash_or_page_fails(self):
        d = register()
        d["markups"][0]["source_sha256"] = "not-a-hash"
        d["markups"][0]["page_index"] = -1
        errors, _ = validate(d)
        self.assertTrue(any("sha256" in e for e in errors))
        self.assertTrue(any("page_index" in e for e in errors))

    def test_malformed_review_and_unit_fail_closed_not_crash(self):
        d = register()
        d["markups"][0].update(status="APPROVED", unit=["m"], human_review=None)
        errors, pending = validate(d)
        self.assertTrue(any("unit" in e for e in errors))
        self.assertTrue(any("human" in p for p in pending))

    def test_malformed_status_types_are_rejected_without_crashing(self):
        for bad_status in ([], {}, 7, None):
            with self.subTest(status=bad_status):
                d = register()
                d["markups"][0]["status"] = bad_status
                errors, pending = validate(d)
                self.assertIn("status", " ".join(errors))
                self.assertEqual(pending, [])

    def test_unsupported_schema_rejected(self):
        d = register()
        d["schema_version"] = 999
        self.assertIn("schema_version", " ".join(validate(d)[0]))

    def test_command_refuses_a_key_given_twice_and_a_number_that_is_none(self):
        good = json.dumps(register())
        cases = {good: 0, good.replace('"scale_verified": false', '"scale_verified": true, "scale_verified": false'): 2,
                 good.replace('"page_index": 0', '"page_index": NaN'): 2}
        self.assertEqual(len(cases), 3)
        with tempfile.TemporaryDirectory() as tmp:
            for number, (text, expected) in enumerate(cases.items()):
                path = Path(tmp) / f"register{number}.json"
                path.write_text(text, encoding="utf-8")
                with self.subTest(number), contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(main([str(path)]), expected, out.getvalue())


class CommandOutputTests(unittest.TestCase):
    def test_a_file_name_outside_the_code_page_is_refused_and_not_a_crash(self):
        """A pipe on Windows has the system code page. The error message itself ended there, with exit code 1 instead of 2."""
        name = "\u0440\u0435\u0435\u0441\u0442\u0440"
        with tempfile.TemporaryDirectory() as folder:
            missing, broken = Path(folder) / f"{name}.json", Path(folder) / f"{name}.pdf"
            broken.write_bytes(b"%PDF-1.7 broken")
            for tool, args in (("validate_evidence_register", [missing]), ("verify_source_register", [missing, broken, "A"]),
                               ("reconcile_quantity_preview", [missing, missing]), ("target_vectors", [broken, 0, 1, 1, 90, 1]),
                               ("open_pdf_studio_adapter", [missing]), ("validate_municipal_checks", [missing])):
                pipe = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
                with self.subTest(tool), contextlib.redirect_stdout(pipe):
                    self.assertEqual(importlib.import_module(tool).main([str(arg) for arg in args]), 2)
                    pipe.flush()
                    self.assertIn(name, pipe.buffer.getvalue().decode("utf-8"))
        for tool, args in (("validate_register", ["--legacy-comment", f"PLAN_ID=1;STATUS={name}"]),
                           ("qa_state_transitions", [name, "APPROVED"])):
            pipe = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
            with self.subTest(tool), contextlib.redirect_stdout(pipe), mock.patch.object(sys, "argv", [tool, *args]):
                self.assertEqual(importlib.import_module(tool).main(), 1)
                pipe.flush()
                self.assertIn(name, pipe.buffer.getvalue().decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
