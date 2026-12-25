"""The bridge between register and markup tool: every step, and every way found to get a wrong or doubled markup.

Offline and synthetic. The host here is a stand-in that is not Revu; no test shows that Revu takes a payload.
Markups "drawn by hand" are written key by key in this file, without the stand-in.
"""
import contextlib
import copy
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
from bridge_host import HostError, HostTimeout, Refused, capability_tier, count_route  # noqa: E402
from markup_register import add_event, check, proposal_key  # noqa: E402
from revu_bridge import (approve, checklist, crosses_itself, main, make_plan, preflight, read_back, read_journal,  # noqa: E402
                         record, same_shape, write)
from revu_stand_in import StandIn, main as stand_in_main, make_copy  # noqa: E402

AT = "2026-12-23T20:00:00Z"
RUN = [[100, 200], [383.4646, 200]]  # 100 mm on paper: 50 m at 1:500
SQUARE = [[100, 100], [241.7323, 100], [241.7323, 241.7323], [100, 241.7323]]  # 50 mm: 25 m x 25 m at 1:500
KNOWN = [[100, 300], [638.5827, 300]]  # 190 mm: 95 m at 1:500
BARE = "An error occurred invoking 'add_markup'."


def by_hand(subject, pts, text, closed=False, more="", ratio=500):
    """A native measurement as raw PDF keys, in the form of the saved example of this repository."""
    kind = "/Subtype /Polygon /IT /PolygonDimension /MeasurementTypes 129" if closed else \
        "/Subtype /PolyLine /IT /PolyLineDimension /MeasurementTypes 130"
    return (f"<< /Type /Annot {kind} /Rect [ 1 2 3 4 ] /Subj ({subject}) /Contents (Length\\r{text}) /Label (Length) "
            f"/Vertices [ {' '.join(f'{x} {y}' for x, y in pts)} ] /Measure << /Subtype /RL /R (scale) "
            f"/X [ << /U (m) /C {ratio * 0.0254 / 72:.7f} >> ] /D [ << /U (m) /C 1 >> ] /A [ << /U (sq m) /C 1 >> ] >> {more} >>")


class BridgeCase(unittest.TestCase):
    def approval_for(self, plan, saved):
        """The approval, after the saved file took the place of the approved copy."""
        approval = approve(plan, "Fictional Estimator", "SYN-1")
        shutil.copy(saved, plan["target_pdf"])
        return approval

    def fresh_copy(self):
        path = self.dir / "fresh.pdf"
        shutil.copy(self.source, path)
        return path

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.source, self.copy = self.dir / "sheet.pdf", self.dir / "copy.pdf"
        with fitz.open() as doc:
            for _ in range(2):
                page = doc.new_page(width=1000, height=700)
                page.draw_line((100, 500), (383.4646, 500))
                page.insert_text((100, 90), "SYNTHETIC SHEET")
            doc.save(self.source)
        make_copy(self.source, self.copy, [(0, None, 500), (1, None, 500)])

    def row(self, name="S-M1", kind="Length", pts=RUN, **changes):
        import hashlib
        item = {"markup_id": f"NEW-{name}", "plan_id": name, "subject": f"DUCT | {name} | synthetic run", "page_label": "1",
                "source_revision": "A", "source_sha256": hashlib.sha256(self.source.read_bytes()).hexdigest(),
                "page_index": 0, "measurement_type": kind, "unit": {"Length": "m", "Area": "m2", "Count": "ea", "Volume": "m3"}[kind],
                "do_not_sum": False, "geometry": {"points": pts}, "events": [],
                "scale": {"viewport": "plan", "box": [0, 0, 1000, 700], "resolved": {"ratio": 500, "read_from": "title block"},
                          "verified": {"basis": "printed stations", "known_m": 95, "points": KNOWN}}}
        item.update(changes)
        return add_event(copy.deepcopy(item), "AI_PROPOSED", "agent", AT)

    def register(self, *rows):
        return {"schema_version": 2, "markups": list(rows)}

    def host(self, **options):
        host = StandIn(self.copy, **options)
        self.addCleanup(host.doc.close)
        return host

    def plan(self, register, host=None, **options):
        return make_plan(register, self.source, "A", self.copy, host, **options)

    def written(self, register, **options):
        """(plan, approval, host, report) of one run with a fresh host."""
        plan = self.plan(register, self.host())
        approval, host = approve(plan, "Fictional Estimator", "SYN-1"), self.host(**options)
        return plan, approval, host, write(plan, approval, host)

    def states(self, report):
        return [entry["state"] for entry in report["operations"].values()]

    def on_paper(self, path=None):
        """Subjects of everything drawn in the saved file, read without the tools."""
        with fitz.open(path or self.copy) as doc:
            return [annot.info["subject"] for page in doc for annot in page.annots()]

    def draw(self, *marks, page=0, name="saved.pdf", start=None):
        """Save another copy with these raw markups, as somebody would who drew them by hand."""
        path = self.dir / name
        with fitz.open(start or self.source) as doc:
            refs = []
            for number, body in enumerate(marks):
                refs.append(doc.get_new_xref())
                doc.update_object(refs[-1], body if "/NM" in body else body.replace("<<", f"<< /NM (HAND{number})", 1))
            doc.xref_set_key(doc[page].xref, "Annots", "[" + " ".join(f"{ref} 0 R" for ref in refs) + "]")
            doc.save(path)
        return path

    def refused(self, kind, call, *args, **options):
        with self.assertRaises(Refused) as caught:
            call(*args, **options)
        self.assertIn(kind, [p["kind"] for p in caught.exception.problems], caught.exception)
        return caught.exception


class PlanTests(BridgeCase):
    def test_payload_is_a_live_measurement_set_in_the_creation_call(self):
        register = self.register(self.row(), self.row("R-1", "Area", SQUARE), self.row("Q-1", pts=[[100, 400], [200, 400]],
                                 subject="QA CHECK - DO NOT SUM | Q-1 | trace", do_not_sum=True))
        length, area, trace = [op["payload"] for op in self.plan(register)["operations"]]
        name = "OP-" + proposal_key(register["markups"][0])[:12].upper()
        self.assertEqual(length, {"pageNumber": 1, "shape": {"path": "M 100.000 200.000 L 383.465 200.000"},
                                  "properties": {"type": "PolyLine", "intent": "Perimeter", "label": "Length", "color": "#1A59D9",
                                                 "linewidth": 2, "subject": f"DUCT | S-M1 | synthetic run | {name}"}})
        self.assertEqual((area["properties"]["type"], area["properties"]["intent"]), ("Polygon", "Area"))
        self.assertEqual(area["shape"]["path"], "M 100.000 100.000 L 241.732 100.000 L 241.732 241.732 L 100.000 241.732 H")
        self.assertTrue(trace["properties"]["subject"].startswith("QA CHECK - DO NOT SUM | "))

    def test_expected_quantity_follows_from_paper_and_scale(self):
        plan = self.plan(self.register(self.row(), self.row("R-1", "Area", SQUARE)))
        for op, metres in zip(plan["operations"], (50, 625)):
            self.assertAlmostEqual(op["expected_quantity"], metres, places=2)

    def test_operation_id_is_the_same_on_every_try_and_stands_once_in_the_subject(self):
        first = self.plan(self.register(self.row()))["operations"][0]
        again = self.row(subject=first["payload"]["properties"]["subject"], markup_id=first["operation_id"], pts=RUN[::-1])
        self.assertEqual(self.plan(self.register(again))["operations"][0]["payload"]["properties"]["subject"],
                         first["payload"]["properties"]["subject"])

    def test_only_proposals_are_drawn_and_the_others_are_named(self):
        measured = self.row("S-M2", pts=[[100, 400], [383.4646, 400]])
        receipt = {"saved_pdf_sha256": "b" * 64, "source_pdf_sha256": measured["source_sha256"], "native_markup_id": "NEW-S-M2",
                   "measurement_type": "Length", "unit": "m", "quantity": 50, "points": measured["geometry"]["points"]}
        measured = add_event(dict(measured, native_readback=receipt, computed_quantity=50), "MEASURED", "agent", AT)
        plan = self.plan(self.register(self.row(), measured, self.row("S-M3", pts=[[100, 450], [300, 450]])), markups=["NEW-S-M1"])
        self.assertEqual([op["plan_id"] for op in plan["operations"]], ["S-M1"])
        self.assertEqual([left["why"] for left in plan["left_out"]], ["not asked for", "not asked for"])
        plan = self.plan(self.register(self.row(), measured))
        self.assertEqual(plan["left_out"], [{"markup_id": "NEW-S-M2", "why": "MEASURED, not AI_PROPOSED"}])
        self.refused("NOTHING_TO_DRAW", self.plan, self.register(measured))
        self.refused("NO_SUCH_ROW", self.plan, self.register(self.row()), markups=["S-M9"])

    def test_row_that_must_not_be_drawn_stops_the_whole_plan(self):
        scale = self.row()["scale"]
        bow = [[100, 100], [200, 200], [200, 100], [100, 200]]
        cases = {
            "SCALE": self.row("X", scale=None),
            "SCALE ": self.row("X", scale=dict(scale, resolved={"ratio": 250, "read_from": "title block"})),
            "NO_ROUTE": self.row("X", "Count", [[5, 5]], scale=None),
            "NO_ROUTE ": self.row("X", "Volume", SQUARE, depth_m=2),
            "NO_GEOMETRY": self.row("X", geometry=None),
            "DRAWN_TWICE": self.row("X", pts=[[100, 200], [300, 200], [100, 200]]),
            "CROSSES_ITSELF": self.row("X", "Area", bow),
            "OFF_SHEET": self.row("X", pts=[[100, 200], [1200, 200]]),
            "STALE_OPERATION": self.row("X", subject="DUCT | X | synthetic run | OP-0123456789AB"),
            "SAME_TWICE": self.row("S-M1", markup_id="ANOTHER", pts=RUN[::-1]),
            "MISMATCH": self.row("X", page_label="C-9")}
        for kind, wrong in cases.items():
            with self.subTest(kind=kind):
                self.refused(kind.strip(), self.plan, self.register(self.row(), wrong))

    def test_count_is_a_matter_of_version_not_of_principle(self):
        self.assertIn("documents one for Revu 21.10 and later", count_route()["text"])
        host = self.host().describe()
        self.assertIsNone(count_route(host)["tier"])  # nothing follows from the stand-in
        real = dict(host, host="Revu", host_version="21.10", stand_in=False)
        self.assertEqual(count_route(real)["tier"], "PRODUCT_DOCUMENTED")
        self.assertEqual(count_route(dict(real, host_version="21.9.2"))["tier"], None)
        exposed = count_route(dict(real, measurements=["Count"]))
        self.assertEqual((exposed["tier"], exposed["sent_by_this_bridge"]), ("CURRENT_SURFACE_EXPOSED", False))
        self.assertTrue(all("circle is no count" in count_route(d)["text"] for d in (None, host, real)))


class DocumentTests(BridgeCase):
    def test_target_is_a_copy_that_shows_the_same_drawing(self):
        register = self.register(self.row())
        self.assertNotEqual(self.source.read_bytes(), self.copy.read_bytes())  # a scale was stored in it
        self.assertEqual(preflight(register, self.source, "A", self.copy)["result"], "READY")
        with fitz.open(self.source) as doc:
            doc[0].draw_line((100, 300), (103, 300), width=0.3)
            doc.save(self.dir / "revised.pdf")
        for kind, target in (("NO_COPY", "none.pdf"), ("IS_THE_SOURCE", "sheet.pdf"), ("WRONG_CONTENT", "revised.pdf")):
            with self.subTest(kind=kind):
                self.refused(kind, make_plan, register, self.source, "A", self.dir / target)

    def test_second_name_of_the_source_is_the_source(self):
        """A hard link: another name, the same file. What is written into it is written into the source."""
        link = self.dir / "work.pdf"
        os.link(self.source, link)
        self.refused("IS_THE_SOURCE", make_plan, self.register(self.row()), self.source, "A", link)

    def test_copy_that_became_the_source_after_the_approval_is_not_written(self):
        make_copy(self.source, self.dir / "scaled.pdf", [(0, None, 500), (1, None, 500)])
        self.source = self.dir / "scaled.pdf"  # a drawing with a scale in it, so that its copy has the same bytes
        self.copy = self.fresh_copy()
        register = self.register(self.row())
        plan = self.plan(register, self.host())
        approval = approve(plan, "Fictional Estimator", "SYN-1")
        self.copy.unlink()
        os.link(self.source, self.copy)
        before = self.source.read_bytes()
        self.refused("IS_THE_SOURCE", write, plan, approval, self.host())
        self.assertEqual(self.source.read_bytes(), before)

    def test_source_or_revision_that_is_not_the_one_in_the_register(self):
        register = self.register(self.row())
        self.refused("MISMATCH", make_plan, register, self.copy, "A", self.source)
        self.refused("MISMATCH", make_plan, register, self.source, "B", self.copy)

    def test_state_of_the_document_or_connector_is_never_called_a_payload_fault(self):
        said = {"MCP disabled": ("connector", "MCP_DISABLED"),
                "Revu needs to be restarted to use MCP": ("connector", "NEEDS_RESTART"),
                "MCP command already in progress": ("connector", "BUSY"), "No active document": ("document", "NO_DOCUMENT"),
                "Cannot modify ReadOnly markups": ("document", "READ_ONLY"),
                "Not allowed due to security restrictions": ("document", "SECURITY"),
                "File is locked": ("document", "LOCKED"), "something new": ("connector", "UNKNOWN_ERROR")}
        for text, (about, kind) in said.items():
            for method in ("describe", "front_document", "page_scales"):
                with self.subTest(text=text, method=method):
                    host = self.host(fail={method: [HostError(text)]})
                    error = self.refused(kind, self.plan, self.register(self.row()), host)
                    self.assertEqual(error.problems[0]["about"], about)
        self.refused("TIMEOUT", self.plan, self.register(self.row()), self.host(fail={"front_document": [HostTimeout()]}))

    def test_document_in_front(self):
        for kind, front in {"WRONG_DOCUMENT": {"path": str(self.source)}, "READ_ONLY": {"read_only": True},
                            "SHARED_SESSION": {"shared_session": True}, "UNSAVED": {"unsaved": True},
                            "MALFORMED_ANSWER": {"path": None}}.items():
            with self.subTest(kind=kind):
                self.refused(kind, self.plan, self.register(self.row()), self.host(front=front))

    def test_scale_of_the_host_must_be_the_tested_one_at_this_place(self):
        cases = {"NO_SCALE": [], "NO_SCALE ": [(0, [0, 0, 300, 700], 500)], "WRONG_SCALE": [(0, None, 250)],
                 "TWO_SCALES": [(0, None, 500), (0, [0, 0, 600, 600], 100)]}
        for number, (kind, scales) in enumerate(cases.items()):
            with self.subTest(kind=kind):
                self.copy = self.dir / f"copy{number}.pdf"
                make_copy(self.source, self.copy, scales)
                self.refused(kind.strip(), self.plan, self.register(self.row()), self.host())
        self.copy = self.dir / "two-views.pdf"
        make_copy(self.source, self.copy, [(0, [0, 0, 1000, 350], 500), (0, [0, 350, 1000, 700], 100)])
        self.assertEqual(len(self.plan(self.register(self.row()), self.host())["operations"]), 1)

    def test_capabilities_and_versions(self):
        cases = {"MISSING_TOOL": {"tools": ["add_markup"]}, "MISSING_KIND": {"measurements": ["Area"]},
                 "PAYLOAD_FORM": {"payload_form": "key-value pairs"}, "NO_VERSION": {"host_version": "21"},
                 "NO_VERSION ": {"connector_version": None}, "MALFORMED_ANSWER": {"tools": None},
                 "MALFORMED_ANSWER ": {"stand_in": None}}
        for kind, about in cases.items():
            with self.subTest(kind=kind, about=about):
                self.refused(kind.strip(), self.plan, self.register(self.row()), self.host(**about))


class ApprovalTests(BridgeCase):
    def setUp(self):
        super().setUp()
        self.made = self.plan(self.register(self.row()), self.host())

    def test_nothing_is_written_without_an_approval_of_exactly_this(self):
        good, host = approve(self.made, "Fictional Estimator", "SYN-1"), self.host()
        other = self.plan(self.register(self.row("S-M2", pts=[[100, 400], [300, 400]])), self.host())
        for kind, approval in {"MISSING": None, "MISSING ": {"kind": "something"}, "INCOMPLETE": dict(good, by=" "),
                               "INCOMPLETE ": dict(good, at="yesterday"), "FUTURE": dict(good, at="2999-01-01T00:00:00Z"),
                               "OTHER_PLAN": approve(other, "Fictional Estimator", "SYN-1")}.items():
            with self.subTest(kind=kind):
                self.refused(kind.strip(), write, self.made, approval, host)
        self.assertNotIn("add_markups", host.calls)
        self.assertFalse(good["authenticated"])

    def test_approval_is_void_when_payload_file_or_host_changed(self):
        good = approve(self.made, "Fictional Estimator", "SYN-1")
        edited = copy.deepcopy(self.made)
        edited["operations"][0]["payload"]["shape"]["path"] = "M 100 200 L 900 200"
        self.refused("EDITED", write, edited, good, self.host())
        self.refused("HOST_CHANGED", write, self.made, good, self.host(host_version="0.2"))
        shutil.copy(self.draw(by_hand("NOTE | X | y", RUN, "50.00 m"), start=self.copy), self.copy)
        self.refused("FILE_CHANGED", write, self.made, good, self.host())

    def test_plan_for_a_person_is_not_written_by_the_bridge(self):
        plan = self.plan(self.register(self.row()))
        self.refused("NO_HOST", write, plan, approve(plan, "Fictional Estimator", "SYN-1"), self.host())


class WriteTests(BridgeCase):
    def setUp(self):
        super().setUp()
        self.reg = self.register(self.row(), self.row("S-M2", pts=[[100, 400], [300, 400]]), self.row("R-1", "Area", SQUARE))

    def test_written_once_and_saved(self):
        *_, host, report = self.written(self.reg)
        self.assertEqual((report["result"], self.states(report)), ("WRITTEN", ["WRITTEN"] * 3))
        self.assertEqual((host.calls.count("add_markups"), len(self.on_paper())), (1, 3))
        self.assertFalse(report["status_moved"])

    def test_retry_never_writes_twice(self):
        plan, approval, _, first = self.written(self.reg)
        saved = self.copy.read_bytes()
        for _ in range(2):
            host = self.host()
            again = write(plan, approval, host)
            self.assertEqual((again["result"], self.states(again)), ("WRITTEN", ["ALREADY_THERE"] * 3))
            self.assertEqual([entry["native_id"] for entry in again["operations"].values()],
                             [entry["native_id"] for entry in first["operations"].values()])
            self.assertNotIn("add_markups", host.calls)
        fresh = self.plan(self.reg, self.host())  # a new plan for the same proposals changes nothing either
        self.assertEqual(self.states(write(fresh, approve(fresh, "Fictional Estimator", "SYN-2"), self.host())), ["ALREADY_THERE"] * 3)
        self.assertEqual(self.copy.read_bytes(), saved)  # a receipt names this file by its hash
        self.assertEqual(len(self.on_paper()), 3)

    def test_timeout_before_the_write_took_effect(self):
        plan, approval, host, report = self.written(self.reg, fail={"add_markups": [HostTimeout("60 s")]})
        self.assertEqual((report["result"], self.states(report), report["saved"]), ("OPEN", ["NOT_WRITTEN"] * 3, False))
        self.assertIn("TIMEOUT", report["operations"][plan["operations"][0]["operation_id"]]["reason"])
        self.assertEqual(host.calls.count("add_markups"), 1)  # looked, not sent again
        self.assertEqual(self.states(write(plan, approval, self.host())), ["WRITTEN"] * 3)
        self.assertEqual(len(self.on_paper()), 3)

    def test_timeout_after_the_write_took_effect(self):
        *_, host, report = self.written(self.reg, fail={"add_markups": ["timeout after"]})
        self.assertEqual((report["result"], self.states(report)), ("WRITTEN", ["WRITTEN"] * 3))
        self.assertEqual((host.calls.count("add_markups"), len(self.on_paper())), (1, 3))

    def test_write_that_takes_effect_after_somebody_looked(self):
        plan, approval, host, report = self.written(self.reg, fail={"add_markups": ["timeout late"]})
        self.assertEqual(self.states(report), ["NOT_WRITTEN"] * 3)
        self.assertEqual(self.states(write(plan, approval, host)), ["ALREADY_THERE"] * 3)
        self.assertEqual((host.calls.count("add_markups"), len(self.on_paper())), (1, 3))

    def test_uncertain_write_that_cannot_be_looked_up_stays_unknown_and_is_not_sent_again(self):
        for what in ("timeout after", HostTimeout()):
            with self.subTest(what=what):
                self.copy = self.dir / f"copy-{len(str(what))}.pdf"
                make_copy(self.source, self.copy, [(0, None, 500)])
                plan, approval, host, report = self.written(self.reg, fail={
                    "add_markups": [what], "list_markups": [None, HostTimeout()]})
                self.assertEqual((report["result"], self.states(report)), ("OPEN", ["UNKNOWN"] * 3))
                host.fail = {"list_markups": [HostError("MCP command already in progress")]}
                self.refused("BUSY", write, plan, approval, host)
                self.assertEqual(host.calls.count("add_markups"), 1)
                self.assertEqual(self.states(write(plan, approval, host)),
                                 ["ALREADY_THERE" if what == "timeout after" else "WRITTEN"] * 3)
                self.assertEqual(len(self.on_paper()), 3)

    def test_errors_during_the_write_are_sorted_by_whose_problem_they_are(self):
        for text, words in ((BARE, "payload/MALFORMED_PAYLOAD"), ("File is locked", "document/LOCKED"),
                            ("Revu needs to be restarted to use MCP", "connector/NEEDS_RESTART")):
            with self.subTest(text=text):
                report = self.written(self.reg, fail={"add_markups": [HostError(text)]})[3]
                self.assertEqual(self.states(report), ["NOT_WRITTEN"] * 3)
                self.assertIn(words, next(iter(report["operations"].values()))["reason"])
        self.assertEqual(self.on_paper(), [])

    def test_stand_in_refuses_a_malformed_payload_as_a_whole(self):
        plan, host = self.plan(self.reg), self.host()
        good = [op["payload"] for op in plan["operations"]]
        for change in ({"shape": {"path": "M 1 2"}}, {"pageNumber": 7}, {"properties": {"type": "Length", "intent": "Length",
                       "subject": "x"}}, {"shape": {"path": "M 1 2 L a b"}}, {"properties": None}):
            with self.subTest(change=change), self.assertRaisesRegex(HostError, "error occurred invoking"):
                host.add_markups([good[0], {**good[1], **change}])
        self.assertEqual(host.list_markups(0), [])

    def test_answer_without_ids_is_settled_by_looking(self):
        *_, report = self.written(self.reg, fail={"add_markups": ["answer"]})
        self.assertEqual((report["result"], self.states(report)), ("WRITTEN", ["WRITTEN"] * 3))

    def test_part_of_a_batch(self):
        plan, approval, _, report = self.written(self.reg, fail={"add_markups": ["partial"]})
        self.assertEqual((report["result"], self.states(report)), ("OPEN", ["WRITTEN", "NOT_WRITTEN", "NOT_WRITTEN"]))
        self.assertEqual(self.states(write(plan, approval, self.host())), ["ALREADY_THERE", "WRITTEN", "WRITTEN"])
        self.assertEqual(len(set(self.on_paper())), 3)
        self.assertEqual(len(self.on_paper()), 3)

    def test_nothing_more_is_sent_after_the_first_failure(self):
        plan = self.plan(self.reg, self.host())
        host = self.host(fail={"add_markups": [None, HostError(BARE)]})
        report = write(plan, approve(plan, "Fictional Estimator", "SYN-1"), host, batch_size=1)
        self.assertEqual(self.states(report), ["WRITTEN", "NOT_WRITTEN", "NOT_SENT"])
        self.assertEqual(host.calls.count("add_markups"), 2)

    def test_crash_leaves_a_visible_open_operation(self):
        plan = self.plan(self.reg, self.host())
        approval = approve(plan, "Fictional Estimator", "SYN-1")
        with self.assertRaises(KeyboardInterrupt):
            write(plan, approval, self.host(fail={"add_markups": [KeyboardInterrupt()]}))
        self.assertEqual(read_journal(self.copy)[-1]["event"], "sending")
        lock = Path(f"{self.copy}.lock")
        lock.write_text("", encoding="utf-8")  # what a killed process leaves behind
        host = self.host()
        self.refused("ANOTHER_RUN", write, plan, approval, host)
        self.assertEqual(host.calls, [])
        lock.unlink()
        self.assertEqual(self.states(write(plan, approval, host)), ["WRITTEN"] * 3)
        self.assertFalse(lock.exists())

    def test_journal_that_was_cut_off_or_edited(self):
        plan, approval, *_ = self.written(self.reg)
        path = Path(f"{self.copy}.journal.jsonl")
        whole = path.read_bytes()
        path.write_bytes(whole + b'{"event": "send')
        self.assertEqual(self.states(write(plan, approval, self.host())), ["ALREADY_THERE"] * 3)
        self.assertEqual(len(read_journal(self.copy)), whole.count(b"\n") + 1)
        path.write_bytes(whole.replace(b'"found"', b'"other"'))
        self.refused("EDITED", write, plan, approval, self.host())
        for odd in (b'{"previous": null}\n', b'{"event": "found", "operations": [1], "previous": null}\n',
                    b'{"event": "sending", "operations": {}, "previous": null}\n'):
            path.write_bytes(odd)
            self.refused("DAMAGED", write, plan, approval, self.host())
        path.write_bytes(b"x\n" + whole)
        self.refused("DAMAGED", write, plan, approval, self.host())

    def test_markup_that_was_there_and_is_gone_is_not_drawn_again(self):
        plan, approval, host, report = self.written(self.reg, fail={"save": [HostTimeout()]})
        self.assertEqual((report["result"], report["person_has_to_save"], report["problems"][0]["kind"]), ("OPEN", True, "TIMEOUT"))
        fresh = self.host()  # the program was closed without saving
        self.assertEqual(self.states(write(plan, approval, fresh)), ["LOST"] * 3)
        self.assertNotIn("add_markups", fresh.calls)

    def test_write_that_takes_effect_in_the_moment_of_the_next_call_is_reported_as_doubled(self):
        """The one way left to get two markups; the document names it, and nothing of it reaches the register."""
        plan, approval, host, first = self.written(self.reg, fail={"add_markups": ["timeout later"]})
        self.assertEqual(self.states(first), ["NOT_WRITTEN"] * 3)
        report = write(plan, approval, host)
        self.assertEqual((report["result"], self.states(report)), ("OPEN", ["DUPLICATE"] * 3))
        host.save()
        receipt = read_back(plan, self.copy, report)
        self.assertIn("2 markups in the saved file carry this operation id", receipt["operations"][0]["problems"][0])

    def test_old_version_of_the_same_plan_row_in_the_copy(self):
        *_, report = self.written(self.register(self.row()))
        self.assertEqual(report["result"], "WRITTEN")
        moved = self.row(pts=[[100, 220], [383.4646, 220]])
        self.refused("OLD_VERSION", self.plan, self.register(moved), self.host())
        self.refused("OLD_VERSION", self.plan, self.register(moved))
        both = self.register(self.row(), self.row(pts=[[100, 220], [383.4646, 220]], markup_id="SECOND-PIECE"))
        self.assertEqual(len(self.plan(both, self.host())["operations"]), 2)  # two pieces of one plan row are no old version
        self.refused("ALREADY_IN_COPY", self.plan, self.register(self.row()))

    def put_into_copy(self, *marks):
        """The working copy after a person drew in it and saved it."""
        shutil.copy(self.draw(*marks, start=self.copy), self.copy)

    def test_measurement_in_the_copy_without_an_id_of_this_bridge(self):
        moved = [[100, 220], [383.4646, 220]]
        cases = {  # name: (kind, subject in the copy, points, row to draw)
            "the same line, drawn by hand": ("OLD_VERSION", "DUCT | S-M1 | synthetic run", RUN, self.row()),
            "an older line, drawn by hand": ("OLD_VERSION", "DUCT | S-M1 | synthetic run", moved, self.row()),
            "the plan id in a free subject": ("OLD_VERSION", "Storm duct S-M1", moved, self.row(subject="Storm duct S-M1")),
            "another name in the same place": ("ALREADY_IN_COPY", "Length measurement", RUN[::-1], self.row())}
        whole = self.copy.read_bytes()
        for name, (kind, subject, pts, row) in cases.items():
            for more in ("", "/IRT 5 0 R"):
                self.copy.write_bytes(whole)
                self.put_into_copy(by_hand(subject, pts, "50.00 m", more=more))
                with self.subTest(name=name, more=more):
                    self.refused(kind, self.plan, self.register(row))
                    self.refused(kind, self.plan, self.register(row), self.host())
        self.copy.write_bytes(whole)
        label = "<< /Type /Annot /Subtype /FreeText /Rect [ 1 2 3 4 ] /Subj (LABEL | S-M1 | note) /Contents (50.00 m) >>"
        self.put_into_copy(by_hand("DUCT | R-S-M1 | other", moved, "50.00 m"), by_hand("Duct R-S-M1", moved, "50.00 m"),
                           by_hand("Duct S-M10", moved, "50.00 m"), by_hand("DUCT | S-M2 | from S-M1 on", moved, "50.00 m"), label)
        self.assertEqual(len(self.plan(self.register(self.row()), self.host())["operations"]), 1)

    def test_measurement_that_the_source_itself_has(self):
        self.source = self.draw(by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m"), start=self.copy)
        self.copy = self.fresh_copy()  # the same bytes, and the measurement is in them
        self.refused("OLD_VERSION", self.plan, self.register(self.row()))
        self.refused("OLD_VERSION", self.plan, self.register(self.row()), self.host())

    def test_renamed_copy_without_the_id_is_not_written_again(self):
        self.written(self.register(self.row()))
        with fitz.open(self.copy) as doc:
            doc.xref_set_key(next(doc[0].annots()).xref, "Subj", "(DUCT | S-M1 | synthetic run)")
            data = doc.tobytes()
        self.copy = self.dir / "copy-v2.pdf"
        self.copy.write_bytes(data)
        self.refused("OLD_VERSION", self.plan, self.register(self.row()), self.host())

    def test_lost_id_after_a_broken_run_is_not_sent_again(self):
        def cut(mark):
            return dict(mark, subject=mark["subject"][:-3])
        whole = self.copy.read_bytes()
        for name, fail in (("killed", None), ("late", {"add_markups": ["timeout late"]}),
                           ("not looked up", {"add_markups": ["timeout after"], "list_markups": [None, HostTimeout()]})):
            with self.subTest(name=name):
                self.copy = self.dir / f"{name}.pdf"
                self.copy.write_bytes(whole)
                plan, host = self.plan(self.register(self.row()), self.host()), self.host(distort=cut, fail=fail)
                approval, real = approve(plan, "Fictional Estimator", "SYN-1"), host.add_markups
                if name == "killed":
                    def killed(payload):
                        real(payload)
                        host.add_markups = real
                        raise KeyboardInterrupt
                    host.add_markups = killed
                    with self.assertRaises(KeyboardInterrupt):
                        write(plan, approval, host)
                else:
                    self.assertIn(self.states(write(plan, approval, host))[0], ("UNKNOWN", "NOT_WRITTEN"))
                for _ in range(2):
                    self.assertEqual(self.states(write(plan, approval, host)), ["WRONG_ID"])
                self.assertEqual((host.calls.count("add_markups"), len(host.doc[0].annot_xrefs())), (1, 1))

    def test_unsaved_markup_of_somebody_else_is_not_saved_with_ours(self):
        plan = self.plan(self.reg, self.host())
        approval, host = approve(plan, "Fictional Estimator", "SYN-1"), self.host(fail={"save": [False]})
        write(plan, approval, host)
        host.doc[0].add_rect_annot((10, 10, 50, 50)).set_info(title="Somebody")
        before = self.copy.read_bytes()
        self.refused("UNSAVED", write, plan, approval, host)
        self.assertEqual(self.copy.read_bytes(), before)

    def write_the_corrected_row(self, first):
        """The row is written and nobody saves. Then it is corrected and written into the same open document: refused."""
        plan, host = self.plan(self.register(first), self.host()), self.host(fail={"save": [False]})
        self.assertTrue(write(plan, approve(plan, "Fictional Estimator", "SYN-1"), host)["person_has_to_save"])
        before = self.copy.read_bytes()
        plan = self.plan(self.register(self.row(pts=[[100, 220], [383.4646, 220]])), host)
        self.refused("UNSAVED", write, plan, approve(plan, "Fictional Estimator", "SYN-2"), host)
        self.assertEqual((host.calls.count("add_markups"), self.copy.read_bytes()), (1, before))

    def test_old_version_that_is_not_saved_yet_on_whatever_page(self):
        for first in (self.row(), self.row(page_index=1, page_label="2")):
            with self.subTest(page=first["page_label"]):
                self.copy = self.dir / f"page-{first['page_label']}.pdf"
                make_copy(self.source, self.copy, [(0, None, 500), (1, None, 500)])
                self.write_the_corrected_row(first)

    def test_annotation_without_an_id_does_not_hide_an_unsaved_markup(self):
        line = "<< /Type /Annot /Subtype /Line /Rect [ 10 10 90 90 ] /L [ 10 10 90 90 ] /Subj (Line) >>"
        self.put_into_copy(line, line)
        with fitz.open(self.copy) as doc:
            for xref, *_ in doc[0].annot_xrefs():
                doc.xref_set_key(xref, "NM", "null")
            data = doc.tobytes()
        self.copy.write_bytes(data)
        self.write_the_corrected_row(self.row())
        self.copy = self.dir / "another.pdf"
        self.copy.write_bytes(data)
        plan = self.plan(self.reg, self.host())  # the two lines alone are no obstacle, also not after a lost answer
        approval, host = approve(plan, "Fictional Estimator", "SYN-1"), self.host(fail={"add_markups": [HostTimeout()]})
        self.assertEqual(self.states(write(plan, approval, host)), ["NOT_WRITTEN"] * 3)
        self.assertEqual(self.states(write(plan, approval, host)), ["WRITTEN"] * 3)

    def test_link_on_the_sheet_is_no_new_markup(self):
        self.put_into_copy("<< /Type /Annot /Subtype /Link /Rect [ 10 10 90 90 ] >>")
        self.assertEqual(self.written(self.reg)[3]["result"], "WRITTEN")

    def test_source_that_was_replaced_after_the_approval(self):
        plan = self.plan(self.reg, self.host())
        self.source.write_bytes(self.source.read_bytes() + b"\n")
        self.refused("MISMATCH", write, plan, approve(plan, "Fictional Estimator", "SYN-1"), self.host())

    def test_result_survives_a_lock_that_somebody_deleted(self):
        host, plan = self.host(), self.plan(self.reg, self.host())
        real = host.save

        def save():
            Path(f"{self.copy}.lock").unlink()
            return real()
        host.save = save
        self.assertEqual(write(plan, approve(plan, "Fictional Estimator", "SYN-1"), host)["result"], "WRITTEN")

    def test_markup_on_a_wrong_page_or_without_its_id_is_not_sent_a_second_time(self):
        for name, distort, fail, first in (
                ("page", lambda m: dict(m, page_index=1), None, "WRITTEN"),
                ("subject", lambda m: dict(m, subject=m["subject"][:-3]), None, "WRONG_ID"),
                ("silent", lambda m: dict(m, subject=m["subject"][:-3]), {"add_markups": ["timeout after"]}, "WRONG_ID")):
            with self.subTest(name=name):
                self.copy = self.dir / f"{name}.pdf"
                make_copy(self.source, self.copy, [(0, None, 500), (1, None, 500)])
                plan, approval, host, report = self.written(self.register(self.row()), distort=distort, fail=fail)
                self.assertEqual(self.states(report), [first])
                self.assertEqual(self.states(write(plan, approval, host)), ["ALREADY_THERE" if first == "WRITTEN" else first])
                self.assertEqual(host.calls.count("add_markups"), 1)

    def test_broken_connection_is_looked_up_like_a_timeout(self):
        host = self.host()
        plan, real = self.plan(self.reg, self.host()), host.add_markups

        def broken(payload):
            real(payload)
            raise ConnectionResetError("gone")
        host.add_markups = broken
        approval = approve(plan, "Fictional Estimator", "SYN-1")
        for size in (0, -1, None):
            with self.assertRaises(ValueError):
                write(plan, approval, host, batch_size=size)
        self.assertEqual(self.states(write(plan, approval, host)), ["WRITTEN"] * 3)

    def test_foreign_markup_in_the_copy_ends_the_approval(self):
        plan, approval, *_ = self.written(self.reg, fail={"add_markups": ["partial"]})
        with fitz.open(self.copy) as doc:
            doc[0].add_line_annot((10, 10), (90, 90))
            data = doc.tobytes()
        self.copy.write_bytes(data)
        self.refused("FILE_CHANGED", write, plan, approval, self.host())

    def test_change_by_somebody_else_stops_the_next_run(self):
        plan, approval, host, _ = self.written(self.reg)
        host.add_markups([plan["operations"][0]["payload"]])  # not through the bridge
        self.refused("UNSAVED", write, plan, approval, host)
        host.save()
        self.refused("FILE_CHANGED", write, plan, approval, host)

    def test_host_that_names_other_ids_or_does_not_save(self):
        host = self.host()
        real, host.add_markups = host.add_markups, lambda payload: [f"ID{i}" for i, _ in enumerate(real(payload))]
        plan = self.plan(self.reg, self.host())
        for _ in range(3):  # it does not settle itself by running again
            self.assertEqual(self.states(write(plan, approve(plan, "F", "1"), host)), ["WRONG_ID"] * 3)
        self.assertEqual(host.calls.count("add_markups"), 1)
        for name, what, person, kinds in (("lie", "lie", True, ["NOT_SAVED"]), ("person", "no", True, [])):
            with self.subTest(name=name):
                self.copy = self.dir / f"{name}.pdf"
                make_copy(self.source, self.copy, [(0, None, 500)])
                report = self.written(self.reg, fail={"save": [what]})[3]
                self.assertEqual((report["result"], report["saved"], report["person_has_to_save"]), ("OPEN", False, person))
                self.assertEqual([p["kind"] for p in report["problems"]], kinds)

    def test_person_saves_and_the_rest_is_sent_under_the_same_approval(self):
        plan, approval, host, _ = self.written(self.reg, fail={"add_markups": ["partial"], "save": ["no"]})
        self.assertIs(host.save(), True)  # by a person, later
        self.assertEqual(self.states(write(plan, approval, self.host())), ["ALREADY_THERE", "WRITTEN", "WRITTEN"])
        with fitz.open(self.copy) as doc:
            doc[0].delete_annot(next(doc[0].annots()))
            data = doc.tobytes()
        self.copy.write_bytes(data)
        self.refused("FILE_CHANGED", write, plan, approval, self.host())


class ShapeTests(unittest.TestCase):
    """Two shapes on each other, and outlines that cross themselves. The expected answers follow from drawing them."""
    NOTCH = [[100, 100], [500, 100], [500, 500], [300, 300], [100, 500]]  # a square with a notch from the top

    def test_same_corners_in_another_order_are_another_shape(self):
        below = [[100, 100], [300, 300], [500, 100], [500, 500], [100, 500]]  # as long and as large, the notch from below
        zigzag = [[100, 300], [300, 400], [300, 200], [500, 300]]
        for reach in (0.05, 1):
            self.assertFalse(same_shape(self.NOTCH, below, True, reach))
            self.assertFalse(same_shape(zigzag, [zigzag[0], zigzag[2], zigzag[1], zigzag[3]], False, reach))

    def test_same_way_from_any_corner_or_end_with_extra_clicks(self):
        ring = self.NOTCH
        clicked = [[100, 100], [250, 100.4], [251, 99.6], [500, 100], [500, 499.5], [400, 400.3], [300, 300], [100, 500], [100, 300]]
        for start in range(len(ring)):
            turned = ring[start:] + ring[:start]
            for other in (turned, turned[::-1]):
                self.assertTrue(same_shape(ring, other, True, 0.05), other)
                self.assertTrue(same_shape(clicked, other, True, 1), other)
                self.assertFalse(same_shape(clicked, other, True, 0.2), other)
        line = [[100, 300], [300, 400], [300, 200], [500, 300]]
        self.assertTrue(same_shape(line, line[::-1], False, 0.05))
        self.assertTrue(same_shape(line, [line[0], [200, 350.5], *line[1:]], False, 1))
        self.assertFalse(same_shape(line, line[:3], False, 1))
        self.assertFalse(same_shape(line, [*line, [500, 302]], False, 1))
        self.assertFalse(same_shape([*line[:2], [200, 350], [300, 400], *line[2:]], line, False, 1))  # goes back and forth

    def test_outline_that_crosses_itself_anywhere(self):
        crossing = {
            "between corners": [[0, 0], [100, 100], [100, 0], [0, 100]],
            "at a corner of both sides": [[100, 100], [200, 200], [400, 400], [400, 0], [200, 200], [100, 300]],
            "a corner on another side": [[100, 100], [400, 400], [400, 0], [200, 200], [100, 300]],
            "twice around": [[0, 0], [100, 0], [100, 100], [0, 100], [0, 0], [100, 0], [100, 100], [0, 100]],
            "a loop within": [[0, 0], [300, 0], [300, 200], [100, 200], [100, 100], [200, 100], [200, 300], [0, 300]]}
        for name, ring in crossing.items():
            for turned in (ring, ring[::-1], ring[2:] + ring[:2]):
                with self.subTest(name=name, turned=turned):
                    self.assertTrue(crosses_itself(turned))
        fine = {
            "notch": self.NOTCH,
            "cut-out over a bridge": [[0, 0], [300, 0], [300, 300], [0, 300], [0, 0], [100, 100], [100, 200], [200, 200], [200, 100],
                                      [100, 100]],
            "two parts that meet in a point": [[0, 0], [100, 0], [100, 100], [200, 100], [200, 200], [100, 200], [100, 100], [0, 100]],
            "an extra click": [[0, 0], [50, 0], [100, 0], [100, 100], [0, 100]]}
        for name, ring in fine.items():
            with self.subTest(name=name):
                self.assertFalse(crosses_itself(ring))
                self.assertFalse(crosses_itself(ring[::-1]))


class ReadbackTests(BridgeCase):
    def drawn(self, *rows, distort=None):
        """(register, receipt) of one run whose markups are changed on the way into the file."""
        register = self.register(*(rows or [self.row()]))
        plan, _, _, report = self.written(register, distort=distort)
        return register, read_back(plan, self.copy, report)

    def hand(self, *marks, row=None, **options):
        """(register, receipt) of markups that a person drew and saved."""
        register = self.register(row or self.row())
        return register, read_back(self.plan(register), self.draw(*marks, **options), host={"created_by": "GUI", "host_version": "21.10"})

    def test_simulated_numbers_reconcile_and_still_move_no_status(self):
        register, receipt = self.drawn(self.row(), self.row("R-1", "Area", SQUARE))
        self.assertEqual((receipt["result"], receipt["stand_in"]), ("RECONCILED", True))
        self.assertEqual([op["native_readback"]["quantity"] for op in receipt["operations"]], [50.0, 625.0])
        updated, recorded, still_open = record(register, receipt, "agent")
        self.assertEqual((updated, recorded), (register, []))
        self.assertTrue(all("a simulated number moves no status" in entry["why"] for entry in still_open))
        # The same file handed in as if a person had drawn it: it is signed, so nothing changes.
        by_hand_plan = make_plan(register, self.source, "A", self.fresh_copy())
        receipt = read_back(by_hand_plan, self.copy, host={"host": "Revu", "host_version": "21.10", "created_by": "GUI"})
        self.assertTrue(receipt["stand_in"])
        self.assertEqual(record(register, receipt, "agent")[1], [])

    def test_saved_file_that_differs_from_the_plan(self):
        changes = {
            "subject in the saved file": lambda m: dict(m, subject=m["subject"].replace("DUCT", "PIPE")),
            "agree on whether": lambda m: dict(m, subject="DO NOT SUM " + m["subject"]),
            "points are not the planned": lambda m: dict(m, points=[(100, 201), (383.46, 201)]),
            "quantity is 40.0 m, the planned geometry gives 50.00 m": lambda m: dict(m, number=40.0),
            "does not follow from its own points": lambda m: dict(m, number=49.6),  # stale, but within 1 percent
            "zero or less": lambda m: dict(m, number=0.0),
            "measured at 1:250.0, the register tested 1:500": lambda m: dict(m, ratio=250, number=25.0),
            "not in m": lambda m: dict(m, unit="ft"),
            "it is on page 2": lambda m: dict(m, page_index=1),
            "it is Area in m2": lambda m: dict(m, shape=("Polygon", "Area"), points=SQUARE, number=625.0, unit="sq m"),
            "it is not in the saved file": lambda m: dict(m, subject=m["subject"][:-3])}
        for number, (words, distort) in enumerate(changes.items()):
            with self.subTest(words=words):
                self.copy = self.dir / f"copy-{number}.pdf"
                make_copy(self.source, self.copy, [(0, None, 500), (1, None, 500)])
                register = self.register(self.row())
                plan, _, host, report = self.written(register, distort=distort)
                host.save()
                receipt = read_back(plan, self.copy, report)
                self.assertEqual((receipt["result"], receipt["operations"][0]["state"]), ("OPEN", "OPEN"))
                self.assertIn(words, " ".join(receipt["operations"][0]["problems"]))

    def test_file_that_was_not_saved_after_the_write(self):
        register = self.register(self.row())
        before = self.dir / "before.pdf"
        shutil.copy(self.copy, before)
        plan, _, _, report = self.written(register)
        self.refused("NOT_SAVED", read_back, plan, before, report)
        self.refused("NOT_SAVED", read_back, plan, self.source, report)
        self.refused("NOT_WRITTEN", read_back, plan, self.copy)
        self.refused("OTHER_PLAN", read_back, plan, self.copy, dict(report, plan_digest="0" * 64))
        self.refused("MISSING", read_back, plan, self.copy, dict(report, approval=None))
        by_person = make_plan(register, self.source, "A", self.fresh_copy())
        self.refused("NOT_SAVED", read_back, by_person, self.dir / "fresh.pdf")

    def test_saved_file_with_another_drawing_under_the_markup(self):
        plan = self.plan(self.register(self.row()))
        with fitz.open(self.source) as doc:
            doc[0].draw_line((100, 510), (300, 510))
            doc.save(self.dir / "revised.pdf")
        good = by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m")
        self.refused("OTHER_DRAWING", read_back, plan, self.draw(good, start=self.dir / "revised.pdf"))
        self.source.write_bytes(self.copy.read_bytes())
        self.refused("MISMATCH", read_back, plan, self.dir / "saved.pdf")

    def test_uncertain_write_stays_open_whatever_the_file_shows(self):
        register = self.register(self.row())
        plan, _, host, report = self.written(register, fail={"add_markups": ["timeout after"],
                                                             "list_markups": [None, HostTimeout()]})
        host.save()
        receipt = read_back(plan, self.copy, report)
        self.assertIn("write: UNKNOWN", receipt["operations"][0]["problems"][-1])

    def test_markup_drawn_by_a_person_becomes_measured(self):
        plan_subject = "DUCT | S-M1 | synthetic run"
        name = self.plan(self.register(self.row()))["operations"][0]["operation_id"]
        near = [[100.4, 200.3], [250, 200.2], [383.1, 199.8]]  # half a point off and one click more
        cases = ((f"{plan_subject} | {name}", RUN, "50.00 m", "operation id"), (plan_subject, RUN, "50.00 m", "plan id"),
                 (plan_subject, near[::-1], "49.87 m", "plan id"))
        for subject, pts, text, found_by in cases:
            with self.subTest(subject=subject, pts=pts):
                register, receipt = self.hand(by_hand(subject, pts, text))
                self.assertEqual((receipt["result"], receipt["stand_in"], receipt["operations"][0]["found_by"]),
                                 ("RECONCILED", False, found_by), receipt["operations"][0]["problems"])
                updated, recorded, still_open = record(register, receipt, "agent", AT)
                self.assertEqual((recorded, still_open), (["HAND0"], []))
                report = check(updated)
                self.assertEqual((report["result"], report["rows"][0]["status"], report["rows"][0]["measured_quantity"]),
                                 ("RECORDED", "MEASURED", float(text.split()[0])))
                self.assertEqual(updated["markups"][0]["created_by"], "GUI")

    def test_markup_drawn_by_a_person_that_is_not_the_planned_one(self):
        subject, off = "DUCT | S-M1 | synthetic run", [[100, 202], [383.4646, 202]]
        cases = {"points are not the planned": [by_hand(subject, off, "50.00 m")],
                 "0 measurements": [by_hand("DUCT | S-M2 | synthetic run", RUN, "50.00 m")],
                 "2 measurements": [by_hand(subject, RUN, "50.00 m"), by_hand("DUCT | S-M1 | rest", off, "50.00 m")],
                 "subject in the saved file": [by_hand("DUCT | S-M1 | another run", RUN, "50.00 m")],
                 "measured at 1:100.0": [by_hand(subject, RUN, "10.00 m", ratio=100)],
                 "grouped with another": [by_hand(subject + " | " + self.plan(self.register(self.row()))["operations"][0][
                     "operation_id"], RUN, "50.00 m", more="/IRT 5 0 R")]}
        for words, marks in cases.items():
            with self.subTest(words=words):
                register, receipt = self.hand(*marks)
                self.assertIn(words, " ".join(receipt["operations"][0]["problems"]))
                self.assertEqual(record(register, receipt, "agent")[:2], (register, []))

    def test_payload_that_an_agent_sent_over_its_own_connection_needs_the_approval(self):
        register, sent = self.register(self.row()), {"host": "Revu", "host_version": "21.10", "created_by": "MCP"}
        plan = self.plan(register)
        subject = plan["operations"][0]["payload"]["properties"]["subject"]
        saved = self.draw(by_hand(subject, RUN, "50.00 m"))
        for host in ({}, {"created_by": "mcp"}, {"created_by": None}, None):
            self.refused("WHO_DREW", read_back, plan, saved, host=host)
        self.refused("MISSING", read_back, plan, saved, host=sent)
        good = approve(plan, "Fictional Estimator", "SYN-1")
        self.refused("OTHER_PLAN", read_back, plan, saved, host=sent, approval=dict(good, plan_digest="0" * 64))
        for changed in ({"by": "Somebody Else"}, {"at": "1999-01-01T00:00:00Z"}, {"authenticated": True}):
            self.refused("EDITED", read_back, plan, saved, host=sent, approval={**good, **changed})
        receipt = read_back(plan, saved, host=sent, approval=good)
        self.assertIn("the approval was for copy.pdf, and this is another file", receipt["operations"][0]["problems"])
        self.assertEqual(record(register, receipt, "agent")[:2], (register, []))
        shutil.copy(saved, self.copy)  # the agent wrote into the approved copy
        receipt = read_back(plan, saved, host=sent, approval=good)
        self.assertEqual((receipt["approval"]["reference"], receipt["route"]), ("SYN-1", "by hand"))
        self.assertEqual(record(register, receipt, "agent")[0]["markups"][0]["created_by"], "MCP")
        self.assertEqual(capability_tier("Length", dict(self.host().describe(), stand_in=False), [receipt]), "CURRENT_SURFACE_EXPOSED")

    def test_one_operation_id_twice_is_open_also_if_one_is_grouped(self):
        plan = self.plan(self.register(self.row()))
        mark = by_hand(plan["operations"][0]["payload"]["properties"]["subject"], RUN, "50.00 m")
        for more in ("", "/IRT 5 0 R"):
            receipt = self.hand(mark, mark[:-2] + more + " >>")[1]
            self.assertEqual((receipt["result"], receipt["operations"][0]["problems"]),
                             ("OPEN", ["2 markups in the saved file carry this operation id"]))

    def test_measurement_of_an_unknown_kind_is_named_and_counts_as_a_second_one(self):
        mark = by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m")
        odd = by_hand("DUCT | S-M9 | extra", [[100, 400], [300, 400]], "35.28 m").replace("Types 130", "Types 134")
        receipt = self.hand(mark, odd)[1]
        self.assertEqual([extra["subject"] for extra in receipt["measurements_not_in_the_plan"]], ["DUCT | S-M9 | extra"])
        receipt = self.hand(mark, mark.replace("Types 130", "Types 134"))[1]
        self.assertIn("2 measurements in the saved file carry the plan id", receipt["operations"][0]["problems"][0])

    def test_a_line_drawn_without_the_measuring_tool_is_named(self):
        """A person drew a plain polyline and typed the length. The row stays open, and the reason says what is there."""
        plain = f"<< /Type /Annot /Subtype /PolyLine /Rect [ 1 2 3 4 ] /Subj (DUCT | S-M1 | synthetic run) /Contents (50.00 m) /Vertices [ {' '.join(f'{x} {y}' for x, y in RUN)} ] >>"
        receipt = self.hand(plain)[1]
        self.assertEqual(receipt["operations"][0]["problems"], [
            "0 measurements in the saved file carry the plan id S-M1; one is needed. "
            "A markup that carries it is there, but it is no measurement: it was drawn without the measuring tool"])

    def test_one_markup_does_not_serve_two_rows(self):
        register = self.register(self.row(), self.row(pts=[[100, 200], [383.4646, 200.5]], markup_id="SECOND-PIECE"))
        receipt = read_back(self.plan(register), self.draw(by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m")),
                            host={"created_by": "GUI", "host_version": "21.10"})
        self.assertEqual([op["state"] for op in receipt["operations"]], ["RECONCILED", "OPEN"])
        self.assertIn("already taken for", receipt["operations"][1]["problems"][0])

    def test_edited_receipt_is_not_recorded(self):
        register, receipt = self.hand(by_hand("DUCT | S-M1 | synthetic run", [[100, 200], [380, 200]], "49.39 m"))
        self.assertEqual(receipt["result"], "OPEN")
        receipt["operations"][0]["problems"] = []
        self.assertIn("it was edited", record(register, receipt, "agent")[2][0]["why"])
        for key in ("host", "operations"):
            self.refused("INCOMPLETE", record, register, {name: value for name, value in receipt.items() if name != key}, "agent")
        del receipt["operations"][0]["rests_on"]
        self.refused("INCOMPLETE", record, register, receipt, "agent")

    def test_label_with_the_plan_id_is_not_taken_for_the_measurement(self):
        label = "<< /Type /Annot /Subtype /FreeText /Rect [ 1 2 3 4 ] /Subj (LABEL | S-M1 | note) /Contents (50.00 m) >>"
        self.assertEqual(self.hand(label, by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m"))[1]["result"], "RECONCILED")

    def test_area_may_start_at_another_corner(self):
        row = self.row("R-1", "Area", SQUARE, subject="RESTO | R-1 | patch")
        ring = SQUARE[2:] + SQUARE[:2]
        register, receipt = self.hand(by_hand("RESTO | R-1 | patch", ring[::-1], "625.00 sq m", closed=True), row=row)
        self.assertEqual(record(register, receipt, "agent")[1:], (["HAND0"], []), receipt["operations"][0]["problems"])

    def test_measurements_that_nobody_planned_are_named(self):
        other = by_hand("DUCT | S-M9 | extra", [[100, 400], [300, 400]], "35.28 m")
        receipt = self.hand(by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m"), other)[1]
        self.assertEqual([extra["subject"] for extra in receipt["measurements_not_in_the_plan"]], ["DUCT | S-M9 | extra"])

    def test_row_that_changed_since_the_payload_is_not_recorded(self):
        register, receipt = self.hand(by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m"))
        changed = copy.deepcopy(register)
        changed["markups"][0]["scale"]["viewport"] = "profile"
        for now in (changed, self.register(self.row(pts=[[100, 200], [380, 200]]))):
            self.assertIn("changed since the payload", record(now, receipt, "agent")[2][0]["why"])
        self.assertIn("no such row", record(self.register(self.row("S-M2")), receipt, "agent")[2][0]["why"])
        updated = record(register, receipt, "agent")[0]
        self.assertIn("no such row", record(updated, receipt, "agent")[2][0]["why"])  # not a second time

    def measured(self, **options):
        """A row that a person drew, and that was read back from saved.pdf as HAND0."""
        register, receipt = self.hand(by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m"), **options)
        return record(register, receipt, "agent", AT)[0]["markups"][0]

    def test_old_markup_of_a_row_that_was_corrected_is_an_old_version(self):
        """The id of a measured row is the one of its markup. Drawn again, the row must not vouch for the old one."""
        sent_back = add_event(self.measured(start=self.copy), "REJECTED-REWORK", "agent", AT, reason="wrong trench")
        moved = [[100, 220], [383.4646, 220]]
        corrected = add_event(dict(sent_back, geometry={"points": moved}), "AI_PROPOSED", "agent", AT)
        replaced = self.row(pts=moved, markup_id="IN-ITS-PLACE")
        shutil.copy(self.dir / "saved.pdf", self.copy)
        for name, rows in (("corrected", [corrected]), ("replaced", [sent_back, replaced])):
            with self.subTest(name=name):
                self.refused("OLD_VERSION", self.plan, self.register(*rows))
                self.refused("OLD_VERSION", self.plan, self.register(*rows), self.host())
                self.assertEqual(make_plan(self.register(*rows), self.source, "A", self.fresh_copy())["operations"][0]["points"], moved)

    def test_proposal_that_is_measured_or_listed_already(self):
        near = by_hand("DUCT | S-M1 | synthetic run", [[383.1, 199.8], [100.4, 200.3]], "49.87 m")  # half a point off
        register, receipt = self.hand(near)
        measured = record(register, receipt, "agent", AT)[0]["markups"][0]
        again, fresh = self.row(markup_id="AGAIN"), self.fresh_copy()
        self.refused("SAME_TWICE", make_plan, self.register(measured, again), self.source, "A", fresh)
        self.refused("SAME_TWICE", make_plan, self.register(self.row(), again), self.source, "A", fresh, markups=["AGAIN"])
        trace = self.row(markup_id="TRACE", subject="QA CHECK - DO NOT SUM | S-M1 | trace", do_not_sum=True)
        piece = self.row(markup_id="PIECE", pts=[[100, 220], [383.4646, 220]])
        plan = make_plan(self.register(measured, trace, piece), self.source, "A", fresh)
        self.assertEqual([op["markup_id"] for op in plan["operations"]], ["TRACE", "PIECE"])

    def test_real_example_of_this_repository(self):
        """synthetic_sheet_marked.pdf was saved by the real program; version and connector were not written down."""
        register = json.loads((ROOT / "examples/markup_register_synthetic.json").read_text(encoding="utf-8"))
        for row in register["markups"]:
            row["events"] = row["events"][:1]
            for key in ("native_readback", "computed_quantity", "location_check"):
                row.pop(key, None)
        sheet = ROOT / "examples/synthetic_sheet.pdf"
        shutil.copy(sheet, self.dir / "work.pdf")
        plan = make_plan(register, sheet, "A", self.dir / "work.pdf")
        self.refused("WHO_DREW", read_back, plan, ROOT / "examples/synthetic_sheet_marked.pdf", host={"host_version": "0.0"})
        receipt = read_back(plan, ROOT / "examples/synthetic_sheet_marked.pdf", host={"created_by": "MCP"},
                            approval=self.approval_for(plan, ROOT / "examples/synthetic_sheet_marked.pdf"))
        updated, recorded, still_open = record(register, receipt, "agent")
        self.assertEqual((receipt["result"], updated, recorded), ("RECONCILED", register, []))
        self.assertTrue(all("exact version of the program" in entry["why"] for entry in still_open))
        # With a version, here an invented one, the same file moves both rows.
        receipt = read_back(plan, ROOT / "examples/synthetic_sheet_marked.pdf", host={"host_version": "0.0", "created_by": "GUI"})
        updated, recorded, still_open = record(register, receipt, "agent")
        self.assertEqual((recorded, still_open), (["MUACCEXIPACWGRDZ", "UFVWCXDAJBVLHMIE"], []))
        self.assertEqual([row["computed_quantity"] for row in updated["markups"]], [73.4, 66.0])
        self.assertEqual(len(receipt["measurements_not_in_the_plan"]), 7)
        self.assertIn("CHECK", check(updated)["open"][0])  # 75.0 in the schedule is still not explained


class ClaimTests(BridgeCase):
    def test_tier_never_exceeds_what_was_seen(self):
        stand_in = self.host().describe()
        real = dict(stand_in, host="Revu", host_version="21.10.1", stand_in=False)
        self.assertEqual(capability_tier("Length"), "PRODUCT_DOCUMENTED")
        self.assertEqual(capability_tier("Length", real), "CURRENT_SURFACE_EXPOSED")
        self.assertEqual(capability_tier("Length", dict(real, tools=[])), "PRODUCT_DOCUMENTED")
        self.assertIsNone(capability_tier("Length", dict(real, tools=[], host_version="21.9")))
        self.assertIsNone(capability_tier("Volume"))
        register = self.register(self.row())
        plan, _, _, report = self.written(register)
        receipt = read_back(plan, self.copy, report)
        self.assertIsNone(capability_tier("Length", stand_in, [receipt]))
        self.assertEqual(capability_tier("Length", real, [receipt]), "CURRENT_SURFACE_EXPOSED")
        # A receipt from a real host does not exist here; this is only the rule for one.
        invented = dict(receipt, host=real, stand_in=False)
        self.assertEqual(capability_tier("Length", real, [invented]), "LIVE_TESTED")
        for other in (dict(invented, route="by hand"), dict(invented, operations=[dict(receipt["operations"][0], state="OPEN")])):
            self.assertEqual(capability_tier("Length", real, [other]), "CURRENT_SURFACE_EXPOSED")
        self.assertEqual(capability_tier("Area", real, [invented]), "CURRENT_SURFACE_EXPOSED")
        self.assertEqual(capability_tier("Length", dict(real, host_version="21.11"), [invented]), "CURRENT_SURFACE_EXPOSED")


class StandInTests(BridgeCase):
    def test_points_land_where_the_payload_says_on_a_rotated_cropped_and_offset_page(self):
        with fitz.open(self.source) as doc:
            for key, value in (("MediaBox", "[ -50 -20 950 680 ]"), ("CropBox", "[ 0 0 900 600 ]"), ("Rotate", "90")):
                doc.xref_set_key(doc[0].xref, key, value)
            data = doc.tobytes()
        self.source.write_bytes(data)
        self.copy = self.dir / "rotated.pdf"
        make_copy(self.source, self.copy, [(0, None, 500)])
        *_, report = self.written(self.register(self.row()))
        self.assertEqual(report["result"], "WRITTEN")
        with fitz.open(self.copy) as doc:
            annot = next(doc[0].annots())
            spots, box = ([float(v) for v in doc.xref_get_key(annot.xref, key)[1].strip("[]").split()] for key in ("Vertices", "Rect"))
        self.assertEqual(spots, [100, 200, 383.46, 200])
        self.assertTrue(90 < box[0] < 100 and 190 < box[1] < 200 and 383 < box[2] < 394 and 200 < box[3] < 210, box)

    def test_command_makes_a_copy_and_overwrites_nothing(self):
        out = self.dir / "new.pdf"
        for code in (0, 2):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(stand_in_main([str(self.source), str(out), "--ratio", "500", "--box", "0", "0", "500", "500"]), code)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(stand_in_main([str(self.source), str(self.dir / "x.pdf"), "--ratio", "0"]), 2)


class CommandTests(BridgeCase):
    def call(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([str(arg) for arg in args])
        return code, out.getvalue()

    def file(self, name, value=None):
        path = self.dir / name
        if value is not None:
            path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_from_register_to_receipt_with_the_stand_in(self):
        register = self.file("register.json", self.register(self.row()))
        common = [register, "--pdf", self.source, "--revision", "A", "--target", self.copy, "--stand-in"]
        plan, approval, written = (self.file(name) for name in ("plan.json", "approval.json", "written.json"))
        self.assertEqual(self.call("preflight", *common)[0], 0)
        self.assertEqual(self.call("payload", *common, "--out", plan)[0], 0)
        self.assertEqual(self.call("write", plan, plan, "--stand-in", "--out", written)[0], 2)
        self.assertEqual(self.call("approve", plan, "--by", "F", "--ref", "SYN-1", "--out", approval)[0], 0)
        self.assertEqual(self.call("write", plan, approval, "--stand-in", "--out", written)[0], 0)
        calls = len(self.on_paper())
        self.assertEqual(self.call("write", plan, approval, "--stand-in", "--out", written)[0], 2)  # never overwritten
        self.assertEqual(len(self.on_paper()), calls)
        code, text = self.call("readback", plan, register, "--saved", self.copy, "--written", written, "--by", "agent",
                               "--receipt", self.file("receipt.json"), "--out", self.file("register-2.json"))
        self.assertEqual((code, json.loads(text)["measured"]), (1, []))
        self.assertIn("SIMULATED", text)
        self.assertEqual(json.loads(self.file("register-2.json").read_text(encoding="utf-8")),
                         json.loads(register.read_text(encoding="utf-8")))

    def test_by_hand(self):
        register, plan, steps = self.file("register.json", self.register(self.row())), self.file("plan.json"), self.file("steps.txt")
        common = [register, "--pdf", self.source, "--revision", "A", "--target", self.copy]
        self.assertEqual(self.call("payload", *common, "--out", plan, "--checklist", steps)[0], 0)
        self.assertIn("expected: about 50.00 m", steps.read_text(encoding="utf-8"))
        for terminal in (False, True):  # none at all; NUL on Windows, which calls itself one and ends at once
            with mock.patch("sys.stdin") as stdin, mock.patch("builtins.input", side_effect=EOFError):
                stdin.isatty.return_value = terminal
                code, text = self.call("approve", plan, "--by", "F", "--ref", "SYN-1", "--out", self.file("a.json"))
            self.assertEqual((code, "typed at a terminal" in text), (2, True))
        saved = self.draw(by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m"))
        common = ["readback", plan, register, "--saved", saved, "--by", "agent", "--host-version", "21.10"]
        receipt, out = self.file("r.json"), self.file("register-2.json")
        for wrong in (["--receipt", out, "--out", out], ["--receipt", receipt, "--out", self.dir / "nowhere" / "r2.json"],
                      ["--receipt", receipt, "--out", out]):  # one name twice; no such folder; nobody said who drew it
            self.assertEqual(self.call(*common, *wrong, *(["--created-by", "GUI"] if wrong[1:] != [receipt, "--out", out] else []))[0], 2)
            self.assertFalse(receipt.exists() or out.exists())
        code, text = self.call(*common, "--created-by", "GUI", "--receipt", receipt, "--out", out)
        self.assertEqual((code, json.loads(text)["measured"]), (0, ["HAND0"]))

    def test_second_batch_in_the_same_copy(self):
        first, line = by_hand("DUCT | S-M1 | synthetic run", RUN, "50.00 m"), [[100, 400], [383.4646, 400]]
        second = by_hand("DUCT | S-M2 | synthetic run", line, "50.00 m")
        register, plan = self.file("register.json", self.register(self.row(), self.row("S-M2", pts=line))), self.file("plan.json")
        common = ["--pdf", self.source, "--revision", "A", "--target", self.copy, "--out"]
        read = ["--by", "agent", "--host-version", "21.10", "--created-by", "GUI", "--receipt"]
        self.assertEqual(self.call("payload", register, *common, plan, "--markup", "NEW-S-M1")[0], 0)
        saved, after = self.draw(first, start=self.copy), self.file("register-2.json")
        self.assertEqual(self.call("readback", plan, register, "--saved", saved, *read, self.file("r.json"), "--out", after)[0], 0)
        shutil.copy(saved, self.copy)
        plan = self.file("plan-2.json")
        without = self.file("without.pdf")
        shutil.copy(self.source, without)
        for file, gone in ((self.copy, []), (without, ["HAND0"])):  # deleted before this plan was made, or measured elsewhere
            with self.subTest("not in this copy", gone=gone):
                other = self.file(f"plan-{len(gone)}-gone.json")
                code, text = self.call("payload", after, *common[:-2], file, "--out", other)
                self.assertEqual((code, json.loads(text)["measured_but_not_in_this_copy"]), (0, gone))
                marks = [second.replace("<<", "<< /NM (HAND1)", 1)] if gone else [first, second]
                code, text = self.call("readback", other, after, "--saved", self.draw(*marks, start=self.source), *read,
                                       self.file(f"r-{len(gone)}-gone.json"), "--out", self.file(f"out-{len(gone)}-gone.json"))
                self.assertEqual((code, json.loads(text)["measured_but_not_in_this_copy"]), (0, gone))
        self.assertEqual(self.call("payload", after, *common, plan)[0], 0)
        stretched = by_hand("DUCT | S-M1 | synthetic run", [[100, 200], [666.9291, 200]], "100.00 m")
        nobody = by_hand("DUCT | S-M9 | extra", [[100, 450], [300, 450]], "35.28 m")
        for number, (marks, code, still_open, extra) in enumerate((
                ([first, second], 0, [], []), ([stretched, second], 1, ["HAND0"], []), ([first, second, nobody], 1, [], ["HAND2"]),
                ([first.replace("<<", "<< /NM (HAND0) /F 2", 1), second], 1, ["HAND0"], []))):
            with self.subTest(number=number):
                found, text = self.call("readback", plan, after, "--saved", self.draw(*marks, start=self.source), *read,
                                        self.file(f"r-{number}.json"), "--out", self.file(f"out-{number}.json"))
                report = json.loads(text)
                self.assertEqual((found, report["measured"], [item["markup_id"] for item in report["open"]],
                                  [mark["native_id"] for mark in report["measurements_not_in_the_plan"]]),
                                 (code, ["HAND1"], still_open, extra))
                if marks[0] is stretched:
                    self.assertIn("50.0 m, the saved file now has 100.0 m", report["open"][0]["why"])
        path = " ".join(f"{x} {y}" for x, y in RUN)
        plain = f"<< /Type /Annot /Subtype /PolyLine /Rect [ 1 2 3 4 ] /Subj (NOT A DUCT - ignore) /Vertices [ {path} ] >>"
        renumbered = second.replace("<<", "<< /NM (HAND1)", 1)
        for number, (marks, words) in enumerate((([plain, second], "a plain PolyLine"), ([renumbered], "it is gone from the copy"))):
            with self.subTest("no measurement any more", number=number):
                found, text = self.call("readback", plan, after, "--saved", self.draw(*marks, start=self.source), *read,
                                        self.file(f"r-gone-{number}.json"), "--out", self.file(f"out-gone-{number}.json"))
                report = json.loads(text)
                self.assertEqual((found, report["measured"], [item["markup_id"] for item in report["open"]]), (1, ["HAND1"], ["HAND0"]))
                self.assertIn(words, report["open"][0]["why"])

    def test_measured_row_that_contradicts_its_evidence_is_open(self):
        for value, code in ((50, 0), (80, 1)):
            with self.subTest(value=value):
                evidence = {"kind": "printed_dimension", "ref": "sheet 1", "value": value}
                register = self.file(f"register-{value}.json", self.register(self.row(independent_evidence=evidence)))
                plan, out = self.file(f"plan-{value}.json"), self.file(f"out-{value}.json")
                self.call("payload", register, "--pdf", self.source, "--revision", "A", "--target", self.copy, "--out", plan)
                found, text = self.call("readback", plan, register, "--saved", self.draw(by_hand(
                    "DUCT | S-M1 | synthetic run", RUN, "50.00 m")), "--by", "agent", "--host-version", "21.10", "--created-by", "GUI",
                    "--receipt", self.file(f"r-{value}.json"), "--out", out)
                report = json.loads(text)
                self.assertEqual((found, report["measured"], [item["markup_id"] for item in report["open"]]),
                                 (code, ["HAND0"], ["HAND0"] * code))
                self.assertEqual("independent evidence says 80 m" in text, bool(code))

    def test_refusals_end_with_exit_2_and_leave_nothing(self):
        register = self.file("register.json", self.register(self.row()))
        args = [register, "--pdf", self.source, "--revision", "B", "--target", self.copy]
        self.assertEqual(self.call("preflight", *args)[0], 2)
        code, text = self.call("payload", *args, "--out", self.file("plan.json"))
        self.assertEqual((code, "source revision differs" in text, self.file("plan.json").exists()), (2, True, False))
        self.assertEqual(self.call("approve", register, "--by", "F", "--ref", "1", "--out", self.file("a.json"))[0], 2)

    def test_checklist_names_everything_a_person_needs(self):
        text = checklist(self.plan(self.register(self.row("Q-1", subject="QA CHECK - DO NOT SUM | Q-1 | trace", do_not_sum=True))))
        for words in ("scale 1:500", "label 1", "M 100.000 200.000 L 383.465 200.000", "50.00 m", "not summed", "| OP-"):
            self.assertIn(words, text)


if __name__ == "__main__":
    unittest.main()
