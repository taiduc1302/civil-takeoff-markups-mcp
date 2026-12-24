"""Proposals into a register: once, whole or not at all. Offline and synthetic."""
import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import register_proposals  # noqa: E402
from markup_register import add_event, check  # noqa: E402
from register_proposals import add_proposals, as_text, main, same_shape, write_new  # noqa: E402

AT = "2026-12-23T20:00:00Z"
RUN = [[100, 200], [383.4646, 200]]
SQUARE = [[100, 100], [241.7323, 100], [241.7323, 241.7323], [100, 241.7323]]


def proposal(plan_id="S-M1", pts=RUN, kind="Length", **changes):
    unit = {"Length": "m", "Area": "m2", "Volume": "m3", "Count": "ea"}[kind]
    item = {"plan_id": plan_id, "subject": f"DUCT | {plan_id} | synthetic", "source_sha256": "a" * 64,
            "source_revision": "A", "page_index": 0, "page_label": "1", "measurement_type": kind, "unit": unit,
            "do_not_sum": False, "geometry": {"points": pts}, "bid_item_id": "33.01"}
    item.update(changes)
    return copy.deepcopy(item)


def add(register, *proposals):
    return add_proposals(register, list(proposals), "agent", AT)


class ProposalTests(unittest.TestCase):
    def test_new_rows_start_as_proposals_and_nothing_else(self):
        register, report = add(None, proposal(), proposal("R-1", SQUARE, "Area"))
        self.assertEqual((report["result"], report["added"]), ("ADDED", ["S-M1", "R-1"]))
        found = check(register)
        self.assertEqual([(row["status"], row["measured_quantity"]) for row in found["rows"]], [("AI_PROPOSED", None)] * 2)
        self.assertEqual(found["errors"], [])
        self.assertTrue(all(row["markup_id"].startswith("PROPOSAL-") for row in register["markups"]))

    def test_same_proposals_again_change_nothing(self):
        items = [proposal(), proposal("R-1", SQUARE, "Area"), proposal("V-1", [[5, 5], [90, 90]], "Count")]
        first, _ = add(None, *items)
        other_way = [proposal(pts=RUN[::-1]), proposal("R-1", SQUARE[2:] + SQUARE[:2], "Area", source_sha256="A" * 64),
                     proposal("V-1", [[90, 90], [5, 5]], "Count", note="a remark is no other measurement")]
        for again in (items, other_way, items + items):
            second, report = add(first, *again)
            self.assertEqual((second, report["result"], report["added"]), (first, "NOTHING_TO_ADD", []))
            self.assertEqual(set(report["unchanged"]), {"S-M1", "R-1", "V-1"})
        twice, report = add(None, proposal(), proposal())
        self.assertEqual((len(twice["markups"]), report["added"], report["unchanged"]), (1, ["S-M1"], ["S-M1"]))

    def test_row_that_got_its_real_id_and_rounded_points_is_still_the_same(self):
        register, _ = add(None, proposal())
        register["markups"][0].update(markup_id="REAL-ID", geometry={"points": [[100.0, 200.0], [383.46, 200.0]]})
        again, report = add(register, proposal())
        self.assertEqual((again, report["unchanged"]), (register, ["S-M1"]))

    def test_same_plan_row_with_other_content_is_a_conflict_and_stops_everything(self):
        first, _ = add(None, proposal())
        cases = {"geometry is another one": proposal(pts=[[100, 200], [390, 200]]),
                 "bid_item_id": proposal(bid_item_id="33.02"), "page_label": proposal(page_label="2"),
                 "measurement_type": proposal(kind="Area", pts=SQUARE), "do_not_sum": proposal(
                     do_not_sum=True, subject="QA CHECK - DO NOT SUM | S-M1 | x"),
                 "plan_id": proposal("s-m1")}
        for words, item in cases.items():
            with self.subTest(words=words):
                after, report = add(first, proposal("NEW", [[1, 1], [80, 1]]), item)
                self.assertEqual((after, report["result"], report["added"]), (first, "CONFLICT", []))
                self.assertEqual(len(report["conflicts"]), 1)
                self.assertIn(words, report["conflicts"][0])
        _, report = add(None, proposal(), proposal(pts=[[100, 200], [390, 200]]))  # both in one file
        self.assertEqual(report["result"], "CONFLICT")

    def test_rejected_row_is_not_replaced_by_a_new_one(self):
        first, _ = add(None, proposal())
        first["markups"][0] = add_event(first["markups"][0], "REJECTED-REWORK", "agent", AT, reason="wrong kerb")
        self.assertEqual(add(first, proposal())[1]["result"], "NOTHING_TO_ADD")
        self.assertEqual(add(first, proposal(pts=[[1, 1], [80, 1]]))[1]["result"], "CONFLICT")

    def test_same_line_under_two_plan_rows_is_pointed_out(self):
        _, report = add(None, proposal(), proposal("S-M9", RUN[::-1]), proposal("S-M8", RUN, page_index=1))
        self.assertEqual(report["notes"], ["S-M9 has the same geometry as S-M1"])

    def test_results_and_unknown_fields_are_refused(self):
        event = {"to": "AI_PROPOSED"}
        for words, change in (("has no computed_quantity", {"computed_quantity": 50}),
                              ("has no native_readback", {"native_readback": {}}),
                              ("has no location_check", {"location_check": {"checked_by": "x"}}),
                              ("has no events", {"events": [event]}), ("unknown field: cutouts", {"cutouts": []}),
                              ("points of the geometry", {"geometry": {"points": []}}),
                              ("points of the geometry", {"geometry": None}), ("source_sha256", {"source_sha256": None}),
                              ("do_not_sum", {"do_not_sum": "no"}), ("plan_id", {"plan_id": " S-M1"})):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                add(None, proposal(**change))
        for empty in ([], None, {}):
            with self.assertRaisesRegex(ValueError, "at least one"):
                add_proposals(None, empty, "agent", AT)

    def test_two_sources_do_not_share_a_register(self):
        first, _ = add(None, proposal())
        for change in ({"source_revision": "B"}, {"source_sha256": "b" * 64}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "another source"):
                add(first, proposal("S-M2", [[1, 1], [80, 1]], **change))

    def test_same_shape(self):
        bridge = [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0], [4, 4], [4, 6], [6, 6], [6, 4], [4, 4]]
        self.assertTrue(same_shape("Area", bridge, bridge[3:] + bridge[:3]))
        self.assertTrue(same_shape("Area", SQUARE, [[x + 0.01, y] for x, y in SQUARE[::-1]]))
        self.assertFalse(same_shape("Area", SQUARE, [SQUARE[i] for i in (0, 2, 1, 3)]))
        self.assertFalse(same_shape("Count", [[0, 0], [0, 0.04]], [[0, 0], [9, 9]]))
        self.assertFalse(same_shape("Length", [], []))


class WholeOrNothingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.input = self.dir / "proposals.json"
        self.input.write_text(json.dumps({"schema_version": 2, "proposals": [proposal()]}), encoding="utf-8")
        self.out = self.dir / "register-1.json"

    def run_main(self, *argv):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = main([str(word) for word in argv])
        return code, said.getvalue()

    def test_dry_run_writes_nothing(self):
        code, said = self.run_main(self.input, "--by", "agent")
        self.assertEqual((code, json.loads(said)["added"], json.loads(said)["written_to"]), (0, ["S-M1"], None))
        self.assertEqual(os.listdir(self.dir), ["proposals.json"])

    def test_second_run_writes_no_second_file(self):
        self.assertEqual(self.run_main(self.input, "--by", "agent", "--out", self.out)[0], 0)
        next_one = self.dir / "register-2.json"
        code, said = self.run_main(self.input, "--by", "agent", "--register", self.out, "--out", next_one)
        self.assertEqual((code, json.loads(said)["result"]), (0, "NOTHING_TO_ADD"))
        self.assertFalse(next_one.exists())
        kept = self.out.read_bytes()
        code, said = self.run_main(self.input, "--by", "agent", "--out", self.out)
        self.assertEqual((code, self.out.read_bytes()), (2, kept))
        self.assertIn("already exists", said)

    def test_conflict_writes_nothing_and_exits_with_1(self):
        self.run_main(self.input, "--by", "agent", "--out", self.out)
        self.input.write_text(json.dumps({"schema_version": 2, "proposals": [
            proposal("S-M2", [[1, 1], [80, 1]]), proposal(pts=[[1, 1], [99, 1]])]}), encoding="utf-8")
        code, _ = self.run_main(self.input, "--by", "agent", "--register", self.out, "--out", self.dir / "register-2.json")
        self.assertEqual((code, sorted(os.listdir(self.dir))), (1, ["proposals.json", "register-1.json"]))

    def test_a_run_broken_at_any_step_leaves_no_half_file_and_can_be_repeated(self):
        really_open = os.fdopen

        class Half:
            def __init__(self, *args):
                self.file = really_open(*args)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.file.close()

            def write(self, data):
                self.file.write(data[:len(data) // 2])
                raise KeyboardInterrupt

        steps = {"tempfile.mkstemp": KeyboardInterrupt, "os.fdopen": Half, "os.fsync": KeyboardInterrupt,
                 "os.link": KeyboardInterrupt}
        for name, effect in steps.items():
            with self.subTest(step=name):
                with mock.patch(f"register_proposals.{name}", side_effect=effect), \
                        contextlib.suppress(KeyboardInterrupt):
                    self.run_main(self.input, "--by", "agent", "--out", self.out)
                self.assertEqual(os.listdir(self.dir), ["proposals.json"])
        self.assertEqual(self.run_main(self.input, "--by", "agent", "--out", self.out)[0], 0)
        self.assertEqual(len(json.loads(self.out.read_text(encoding="utf-8"))["markups"]), 1)

    def test_a_process_killed_before_the_file_has_its_name_leaves_only_the_part(self):
        """os._exit skips every cleanup, as a power cut does."""
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import register_proposals as r; "
                "os.link = lambda *_: os._exit(9); r.write_new(sys.argv[2], 'x' * 100000)")
        done = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "tools"), str(self.out)])
        self.assertEqual((done.returncode, self.out.exists()), (9, False))
        left = [name for name in os.listdir(self.dir) if name != "proposals.json"]
        self.assertTrue(len(left) == 1 and left[0].endswith(".part"), left)
        write_new(self.out, "complete")
        self.assertEqual(self.out.read_text(encoding="utf-8"), "complete")

    def test_drive_without_links(self):
        with mock.patch("register_proposals.os.link", side_effect=PermissionError):
            write_new(self.out, "one")
            with self.assertRaises(FileExistsError):
                write_new(self.out, "two")
        self.assertEqual((self.out.read_text(encoding="utf-8"), len(os.listdir(self.dir))), ("one", 2))

    def test_the_register_has_to_be_a_json_file(self):
        code, said = self.run_main(self.input, "--by", "agent", "--out", self.dir / "register-1")
        self.assertEqual((code, (self.dir / "register-1").exists()), (2, False))
        self.assertIn("must end in .json", said)

    def test_malformed_input_exits_with_2(self):
        for text in ("{", '{"schema_version": 2}', '{"schema_version": 1, "proposals": []}', '{"schema_version": 2, "proposals": []}',
                     '{"schema_version": 2, "proposals": [7]}', "[]"):
            self.input.write_text(text, encoding="utf-8")
            with self.subTest(text=text):
                code, said = self.run_main(self.input, "--by", "agent", "--out", self.out)
                self.assertEqual((code, said[:7], self.out.exists()), (2, "REFUSED", False))
        self.assertEqual(self.run_main(self.dir / "none.json", "--by", "agent")[0], 2)
        self.input.write_text(as_text({"schema_version": 2, "proposals": [proposal()]}), encoding="utf-8")
        self.assertEqual(self.run_main(self.input, "--by", " ")[0], 2)


if __name__ == "__main__":
    unittest.main()
