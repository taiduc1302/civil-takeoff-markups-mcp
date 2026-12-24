"""Existing legacy traceability-string validator regression tests.

The legacy parser validates structure only. It is not an authoritative saved
register and cannot authenticate a human reviewer.
"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from validate_register import validate, parse_comment  # noqa: E402

GOOD = ("PLAN_ID=S-M1;SHEET=C-101;SOURCE=SYN-U-0002 rev A;BIDITEM=33.01;"
        "STA=0+005.00-0+078.40;STATUS=MEASURED;SCALE_VERIFIED=Y (independent);"
        "CREATED_BY=MCP;NOTE=synthetic fixture")


class LegacyRegisterTests(unittest.TestCase):
    def test_baseline_valid_structure(self):
        self.assertEqual(validate(GOOD), [])

    def test_missing_field_fails(self):
        self.assertIn("missing or empty", " ".join(validate(GOOD.replace("PLAN_ID=S-M1;", ""))))

    def test_invalid_status_rejected(self):
        self.assertTrue(validate(GOOD.replace("STATUS=MEASURED", "STATUS=READY")))

    def test_unknown_creator_rejected(self):
        self.assertTrue(validate(GOOD.replace("CREATED_BY=MCP", "CREATED_BY=ROBOT")))

    def test_invalid_scale_indicator_rejected(self):
        self.assertTrue(validate(GOOD.replace("SCALE_VERIFIED=Y (independent)", "SCALE_VERIFIED=MAYBE")))

    def test_legacy_parser_preserves_equals_in_note(self):
        self.assertEqual(parse_comment(GOOD + ";NOTE=a=b")["NOTE"], "a=b")

    def test_measured_or_checked_without_verified_scale_is_refused(self):
        # Until 2026-12 this was accepted and noted here as a known limit for #3.
        for status in ("MEASURED", "QA_CHECKED"):
            for answer in ("N", "NO (not tested)"):
                with self.subTest(status=status, answer=answer):
                    text = GOOD.replace("STATUS=MEASURED", f"STATUS={status}").replace("Y (independent)", answer)
                    self.assertIn("scale is not verified", " ".join(validate(text)))
        self.assertEqual(validate(GOOD.replace("STATUS=MEASURED", "STATUS=AI_PROPOSED")
                                  .replace("Y (independent)", "N")), [])

    def test_a_string_cannot_show_a_persons_decision(self):
        for status in ("ESTIMATOR_REVIEWED", "APPROVED"):
            self.assertIn("person", " ".join(validate(GOOD.replace("STATUS=MEASURED", f"STATUS={status}"))))

    def test_ambiguous_strings_are_refused(self):
        self.assertIn("STATUS is given more than once", " ".join(validate("STATUS=AI_PROPOSED;" + GOOD)))
        self.assertIn("without KEY=", " ".join(validate(GOOD + ";and one more thing")))
        self.assertIn("SCALE_VERIFIED", " ".join(validate(GOOD.replace("Y (independent)", "Yesterday nobody checked"))))

    def test_command_reads_a_string_only_when_asked_for_the_old_format(self):
        def run(*args):
            return subprocess.run([sys.executable, str(ROOT / "tools/validate_register.py"), *args],
                                  capture_output=True, text=True)
        self.assertEqual(run(GOOD).returncode, 2)
        old = run("--legacy-comment", GOOD)
        self.assertEqual(old.returncode, 0)
        self.assertIn("not evidence", old.stdout)
        self.assertEqual(run("--legacy-comment", GOOD.replace("SHEET=C-101;", "")).returncode, 1)


if __name__ == "__main__":
    unittest.main()
