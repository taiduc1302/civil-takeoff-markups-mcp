#!/usr/bin/env python3
"""From a proposal in the register to a markup in a PDF and back to a readback, one checked step at a time.

    python tools/revu_bridge.py payload register.json --pdf sheet.pdf --revision A --target copy.pdf --out plan.json
    python tools/revu_bridge.py approve plan.json --by NAME --ref REFERENCE --out approval.json
    python tools/revu_bridge.py write plan.json approval.json --stand-in --out written.json
    python tools/revu_bridge.py readback plan.json register.json --saved copy.pdf --by NAME \\
        --receipt receipt.json --out register-2.json

preflight -> payload -> approval to write -> write -> read the SAVED file -> reconcile -> receipt. Each step
refuses if the one before it is missing or no longer fits. A markup is found again by an operation id at the
end of its subject, so a retry never writes it twice.

There is no connection to Revu in this repository. `write` knows only the stand-in, and a number from the
stand-in moves no status. For the real program a person or an agent sends the payload, somebody saves, and
`readback` reads the saved file. The approval is one to WRITE proposals into a copy. It is no review of a
quantity, and nobody checks who gave it.

Exit codes: 0 done and nothing open, 1 something is open, 2 refused or malformed.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bridge_host import (AUTHOR, SHAPES, VERSION, Refused, asked, capability_refusals, classify, count_route, describe,
                         document_refusals, file_hash, problem, scale_refusals)
from markup_register import (ONE_SPOT, SAME_POINT, TOLERANCE, WITH_QUANTITY, add_event, differs, digest, drawn_quantity, drawn_twice,
                             fingerprint, moment, part, points, proposal_key, same_path, scale_problems, status_of, two_ratios,
                             typed_again, validate)
from reconcile_quantity_preview import good_text, not_summed
from saved_markups import UNSEEN, path_length, read_saved, ring_area
from validate_candidates import parse_path
from validate_evidence_register import load_json, utf8_output

OPERATION = re.compile(r"\s*\|\s*(OP-[0-9A-F]{12})\s*\Z")
NO_ID = "no id: "
BATCH = 50  # markups in one call; batches of about a hundred were safe with the real connector
DONE = ("WRITTEN", "ALREADY_THERE")
LISTED = ("native_id", "subject", "page_index", "measurement_type", "unit", "quantity", "points", "problems")
SAME_PLACE = ("plan_id", "page_index", "measurement_type", "do_not_sum")


def now_text():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- what is sent: register row -> payload -----------------------------------------------------------------------


def operation_id(row):
    """The name of one intended measurement, the same on every retry."""
    return "OP-" + proposal_key(row)[:12].upper()


def operation_in(subject):
    found = OPERATION.search(subject)
    return found[1] if found else None


def without_operation(subject):
    return OPERATION.sub("", subject).strip()


def crosses_itself(ring):
    """Does the outline of an area cross itself? Its area would be wrong, and the host rejects the whole batch.

    Between two corners that is seen from the sides. Through a corner it is not, so the sheet is cut into strips
    in which no side starts, ends or meets another one: everywhere the outline has to go around once or not at all.
    A cut-out over a bridge and two parts that meet in a point are fine.
    """
    def side(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    edges = list(zip(ring, ring[1:] + ring[:1]))
    if any(side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0
           for i, (a, b) in enumerate(edges) for c, d in edges[:i]):
        return True
    levels = sorted({y for _, y in ring})  # sides that do not cross can only meet at a corner of one of them
    right = wrong = 0
    around = 1 if sum(a[0] * b[1] - b[0] * a[1] for a, b in edges) > 0 else -1
    for bottom, top in zip(levels, levels[1:]):
        middle, turns = (bottom + top) / 2, 0
        cuts = sorted((a[0] + (middle - a[1]) / (b[1] - a[1]) * (b[0] - a[0]), 1 if a[1] > b[1] else -1)
                      for a, b in edges if min(a[1], b[1]) < middle < max(a[1], b[1]))
        for (x, turn), (following, _) in zip(cuts, cuts[1:]):
            turns += turn * around
            piece = (following - x) * (top - bottom)
            right, wrong = right + piece * (turns == 1), wrong + piece * (turns not in (0, 1))
    return wrong > right / 1000  # less than that is rounding, where two sides lie on each other


def payload_of(row):
    """One add_markup entry. The intent is part of the creation call; set afterwards it has no effect."""
    shape, intent = SHAPES[row["measurement_type"]]
    closed, pts = shape == "Polygon", points(row["geometry"])
    path = " ".join(f"{'L' if i else 'M'} {x:.3f} {y:.3f}" for i, (x, y) in enumerate(pts)) + (" H" if closed else "")
    if any(math.dist(p, q) > SAME_POINT for p, q in zip(parse_path(path, closed=closed), pts)):
        raise ValueError("the path in the payload is not the geometry of the row")
    look = ({"label": "QA CHECK", "color": "#00B050", "linewidth": 1.5} if row["do_not_sum"] else
            {"label": "Length", "color": "#1A59D9", "linewidth": 2} if not closed else
            {"label": "Area", "color": "#7A2DB3", "linewidth": 0.75, "colorfill": "#7A2DB3", "opacityfill": 0.25})
    subject = f"{without_operation(row['subject'])} | {operation_id(row)}"
    return {"pageNumber": row["page_index"] + 1, "shape": {"path": path},
            "properties": {"type": shape, "intent": intent, "subject": subject, **look}}


def row_refusals(row):
    """Why this row must not be drawn as it is."""
    name, kind, pts = row["markup_id"], row["measurement_type"], points(part(row, "geometry"))
    if kind not in SHAPES:
        return [problem("capability", "NO_ROUTE", count_route()["text"] if kind == "Count" else "a volume is an area with a "
                        "depth; draw the area by hand, set its depth in the program and read the saved file", name)]
    refusals = [problem("register", "SCALE", text, name) for text in scale_problems(row)]
    if len(pts) < (3 if kind == "Area" else 2):
        return refusals + [problem("register", "NO_GEOMETRY", "the row has no usable points", name)]
    if operation_in(row["subject"]) not in (None, operation_id(row)):
        refusals.append(problem("register", "STALE_OPERATION", "the subject carries the operation id of another geometry, "
                                "sheet or plan row; take it out if this is a new proposal", name))
    if drawn_twice(kind, pts):
        refusals.append(problem("register", "DRAWN_TWICE", "the path runs twice over the same stretch", name))
    if kind == "Area" and crosses_itself(pts):
        refusals.append(problem("register", "CROSSES_ITSELF", "the outline crosses itself", name))
    elif (path_length(pts) if kind == "Length" else ring_area(pts) / max(path_length(pts), SAME_POINT)) < SAME_POINT:
        refusals.append(problem("register", "NO_GEOMETRY", "the path has no length, or the outline no area", name))
    return refusals


# --- preflight, plan, approval -----------------------------------------------------------------------------------


def same_sheets(source_pdf, other_pdf, pages):
    """Reasons why the other file does not show the same drawing as the source, markups aside."""
    import fitz
    with fitz.open(source_pdf) as source, fitz.open(other_pdf) as other:
        if len(source) != len(other):
            return ["it has another number of pages than the source"]
        for index in sorted(pages):
            a, b = source[index], other[index]
            if (a.mediabox, a.cropbox, a.rotation, a.get_label()) != (b.mediabox, b.cropbox, b.rotation, b.get_label()):
                return [f"its page {index + 1} has another size, rotation or label than in the source"]
            pictures = [page.get_pixmap(annots=False, colorspace=fitz.csGRAY).samples for page in (a, b)]
            if pictures[0] != pictures[1]:
                return [f"its page {index + 1} does not show the same drawing as in the source"]
    return []


def chosen(register, markups=None):
    """(rows to draw, [{markup_id, why}] of the rows left out). Only proposals are drawn."""
    rows = register["markups"]
    unknown = set(markups or ()) - {row["markup_id"] for row in rows}
    if unknown:
        raise Refused([problem("register", "NO_SUCH_ROW", f"not in the register: {', '.join(sorted(unknown))}")])
    take, left = [], []
    for row in rows:
        why = "not asked for" if markups is not None and row["markup_id"] not in markups else \
            None if status_of(row) == "AI_PROPOSED" else f"{status_of(row) or 'no event yet'}, not AI_PROPOSED"
        if why:
            left.append({"markup_id": row["markup_id"], "why": why})
        else:
            take.append(row)
    return take, left


def register_refusals(register, rows, cropboxes):
    """What is wrong with the rows to draw. cropboxes: {index of the row: box} of the rows that fit the source."""
    refusals, names, measured = [], {}, [row for row in register["markups"] if status_of(row) in WITH_QUANTITY]
    for index, row in enumerate(register["markups"]):
        if status_of(row) == "AI_PROPOSED" and points(part(row, "geometry")):  # also one that is left out this time
            names.setdefault(operation_id(row), []).append(row)
        if not any(row is other for other in rows):
            continue
        refusals += row_refusals(row)
        pts, box = points(part(row, "geometry")), cropboxes.get(index)
        if box and any(not box[i] <= p[i] <= box[i + 2] for p in pts for i in (0, 1)):
            refusals.append(problem("register", "OFF_SHEET", "the geometry lies off the visible sheet", row["markup_id"]))
        refusals += [problem("register", "SAME_TWICE", f"this is measured already as {other['markup_id']}", row["markup_id"])
                     for other in measured if all(other[key] == row[key] for key in SAME_PLACE) and same_shape(
                         points(part(other, "geometry")), pts, row["measurement_type"] == "Area", ONE_SPOT)]
    return refusals + [problem("register", "SAME_TWICE", "one proposal is listed as "
                               + " and as ".join(row["markup_id"] for row in same))
                       for same in names.values() if len(same) > 1 and any(row is other for row in same for other in rows)]


def copy_refusals(source, target, register, rows, by_hand):
    """Is the target a working copy of the source, another file that shows the same drawing, without old versions in it?"""
    if not target.is_file():
        return [problem("document", "NO_COPY", "the working copy does not exist; copy the source PDF first")]
    if target.samefile(source):  # also under another name, as a link
        return [problem("document", "IS_THE_SOURCE", "the target is the source PDF itself; markups go into a copy")]
    found = [] if file_hash(target) == file_hash(source) else [
        problem("document", "WRONG_CONTENT", f"the working copy: {text}")
        for text in same_sheets(source, target, {row["page_index"] for row in rows})]
    # A row that was sent back vouches for no markup, and one that is drawn now only for its new geometry.
    valid = [row for row in register["markups"] if status_of(row) != "REJECTED-REWORK"]
    known = {row["markup_id"] for row in valid if row not in rows} | {
        operation_id(row) for row in valid if points(part(row, "geometry"))}
    drawn, saved = {operation_id(row) for row in rows}, read_saved(target)
    for mark in saved["markups"] + saved["grouped_or_replies"]:
        name = operation_in(mark["subject"])
        if name in drawn and (by_hand or mark not in saved["markups"]):
            found.append(problem("document", "ALREADY_IN_COPY", f"{name} is in the working copy already; read it back, or start "
                                 "from a fresh copy"))
        elif mark["looks_measured"] and not known & {name, mark["native_id"]}:
            found += [problem("document", kind, f"the working copy has {name or mark['subject']!r}, {why} {row['plan_id']}; a person "
                              "removes it, or start from a fresh copy")
                      for row in rows for kind, why in [taken_for(mark, row)] if kind]
    return found


def taken_for(mark, row):
    """(kind, words) if this measurement stands for the row already, whatever its subject looks like; or (None, None)."""
    if carries_plan_id(mark["subject"], row["plan_id"]):
        return "OLD_VERSION", "a measurement with the plan id"
    if mark["page_index"] == row["page_index"] and mark["measurement_type"] in (None, row["measurement_type"]) and same_shape(
            mark["points"], points(row["geometry"]), row["measurement_type"] == "Area", ONE_SPOT):
        return "ALREADY_IN_COPY", "a measurement in the place of"
    return None, None


def carries_plan_id(subject, plan_id):
    """SCOPE | plan id | description. In a subject of another form the plan id counts wherever it stands as a word."""
    parts = [text.strip() for text in without_operation(subject).split("|")]
    if len(parts) > 1:
        return parts[1] == plan_id
    return re.search(rf"(?<![\w-]){re.escape(plan_id)}(?![\w-]|\.\d)", subject) is not None


def preflight(register, source_pdf, revision, target, transport=None, markups=None):
    """Everything that has to be right before a payload is worth reading. Writes nothing, changes nothing."""
    from verify_source_register import verify_pdf_source
    errors = validate(register)[0]
    if errors:
        raise Refused([problem("register", "MALFORMED", text) for text in errors])
    (rows, left), source, target = chosen(register, markups), Path(source_pdf), Path(target)
    found = verify_pdf_source(register, source, revision)
    report = {"result": "REFUSED", "refusals": [], "to_draw": [row["markup_id"] for row in rows], "left_out": left,
              "source_sha256": found["source_sha256_actual"], "host": None}
    if not rows:
        report["refusals"] = [problem("register", "NOTHING_TO_DRAW", "no row with the status AI_PROPOSED")]
        return report
    refusals = [problem("source", "MISMATCH", text) for text in found["unresolved"]]
    refusals += register_refusals(register, rows, {match["row"]: match["cropbox"] for match in found["matched"]})
    refusals = refusals or copy_refusals(source, target, register, rows, transport is None)
    if transport is not None and not refusals:
        report["host"] = describe(transport)
        refusals = capability_refusals(report["host"], rows) \
            or document_refusals(transport, target, not_saved_yet(target, read_journal(target))) \
            or scale_refusals(transport, rows)
    return {**report, "result": "REFUSED" if refusals else "READY", "refusals": refusals}


def make_plan(register, source_pdf, revision, target, transport=None, markups=None):
    """The payload and everything the later steps compare with. Raises Refused if the preflight finds anything.

    Without a transport it is a plan for a person, or for an agent that has its own connection.
    """
    report = preflight(register, source_pdf, revision, target, transport, markups)
    if report["refusals"]:
        raise Refused(report["refusals"])
    operations = [{"operation_id": operation_id(row), "rests_on": digest(row, "MEASURED", second_number=False),
                   **{key: row[key] for key in ("markup_id", "plan_id", "page_index", "page_label", "do_not_sum",
                                                "measurement_type", "unit")},
                   "points": points(row["geometry"]), "ratio": row["scale"]["resolved"]["ratio"],
                   "expected_quantity": drawn_quantity(row), "payload": payload_of(row)}
                  for row in register["markups"] if row["markup_id"] in report["to_draw"]]
    plan = {"schema_version": 1, "kind": "bridge plan", "source_pdf": str(Path(source_pdf).resolve()),
            "source_sha256": report["source_sha256"], "source_revision": revision, "target_pdf": str(Path(target).resolve()),
            "target_sha256": file_hash(target), "target_markups": others_on_disk(target, operations), "host": report["host"],
            "operations": operations, "left_out": report["left_out"]}
    return {**plan, "digest": fingerprint(plan)}


def checked_plan(plan):
    """The plan, or Refused if it was edited or is something else."""
    if not isinstance(plan, dict) or plan.get("kind") != "bridge plan" or plan.get("schema_version") != 1:
        raise Refused([problem("plan", "NO_PLAN", "expected a plan made by the payload step")])
    if plan.get("digest") != fingerprint({key: value for key, value in plan.items() if key != "digest"}):
        raise Refused([problem("plan", "EDITED", "the plan is not the one that was made; make a new one")])
    return plan


def approve(plan, by, reference, at=None):
    """The record that somebody let this exact payload be written into this exact file by this host."""
    if not good_text(by) or not good_text(reference):
        raise Refused([problem("approval", "INCOMPLETE", "who approves and under which reference are required")])
    made = {"schema_version": 1, "kind": "approval to write", "plan_digest": checked_plan(plan)["digest"], "by": by,
            "reference": reference, "at": at or now_text(), "authenticated": False,
            "note": "approval to write proposals into a copy, not a review of any quantity"}
    return {**made, "digest": fingerprint(made)}


def approval_refusals(plan, approval):
    if not isinstance(approval, dict) or approval.get("kind") != "approval to write":
        return [problem("approval", "MISSING", "nobody approved this write")]
    when = moment(approval.get("at"))
    if not good_text(approval.get("by")) or not good_text(approval.get("reference")) or when is None:
        return [problem("approval", "INCOMPLETE", "who, when and the reference are required")]
    if when > datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1):
        return [problem("approval", "FUTURE", "the approval is dated in the future")]
    if approval.get("plan_digest") != plan["digest"]:
        return [problem("approval", "OTHER_PLAN", "the approval is for another payload, file or host; ask again")]
    if approval.get("authenticated") is not False or \
            approval.get("digest") != fingerprint({key: value for key, value in approval.items() if key != "digest"}):
        return [problem("approval", "EDITED", "the approval is not the one that was given; ask again")]
    return []


def checklist(plan):
    """The same plan as steps for a person who draws or sends it by hand."""
    lines = [f"Working copy: {checked_plan(plan)['target_pdf']}", f"Revision: {plan['source_revision']}",
             "Never open the source PDF for this. Check the scale of the page before the first markup.", ""]
    for number, op in enumerate(plan["operations"], 1):
        lines += [f"{number}. Page {op['page_index'] + 1} (label {op['page_label']}), scale 1:{op['ratio']}, native "
                  f"{op['measurement_type'].lower()} measurement",
                  f"   subject: {op['payload']['properties']['subject']}",
                  f"   points, PDF user space, y up: {op['payload']['shape']['path']}",
                  f"   expected: about {op['expected_quantity']:.2f} {op['unit']}"
                  + (", a check that is not summed" if op["do_not_sum"] else "")]
    return "\n".join([*lines, "", "Do not type a quantity; the program computes it. Save the copy, then run the readback.", ""])


# --- the journal ------------------------------------------------------------------------------------------------


def journal_path(target):
    """One journal for one working copy, always in the same place, so a retry cannot forget it."""
    return Path(f"{Path(target).resolve()}.journal.jsonl")


def read_journal(target):
    """Entries of the journal. A line that a crash cut off is left out; anything else that does not fit is refused."""
    path, entries = journal_path(target), []
    lines = [line for line in path.read_bytes().split(b"\n") if line.strip()] if path.exists() else []
    for number, line in enumerate(lines, 1):
        try:
            entry = json.loads(line.decode("utf-8"))
        except ValueError:
            if number < len(lines) and b'{"event": "the line above was cut off"' not in lines[number]:
                raise Refused([problem("journal", "DAMAGED", f"line {number} of the journal cannot be read")]) from None
            continue
        if not isinstance(entry, dict) or entry.get("previous") != (fingerprint(entries[-1]) if entries else None):
            raise Refused([problem("journal", "EDITED", f"line {number} of the journal does not follow the one before it")])
        if not isinstance(entry.get("event"), str) or not isinstance(entry.get("operations", {}), dict) \
                or entry["event"] == "sending" and not isinstance(entry.get("plan"), str):
            raise Refused([problem("journal", "DAMAGED", f"line {number} of the journal is not one of this bridge")])
        entries.append(entry)
    return entries


class Journal:
    """Append-only record of one working copy. Only one run at a time may hold it."""

    def __init__(self, target):
        self.path, self.lock, self.target = journal_path(target), Path(f"{target}.lock"), target

    def __enter__(self):
        try:
            os.close(os.open(self.lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            raise Refused([problem("journal", "ANOTHER_RUN", "another run is writing, or one broke off. If none is running, "
                                   f"delete {self.lock.name} by hand and start again")]) from None
        try:
            self.entries = read_journal(self.target)
            if self.path.exists() and not self.path.read_bytes().endswith(b"\n"):
                with open(self.path, "ab") as file:
                    file.write(b"\n")
                self.add("the line above was cut off")
        except BaseException:
            self.lock.unlink()
            raise
        return self

    def __exit__(self, *_):
        self.lock.unlink(missing_ok=True)  # somebody may have deleted it; what was written must still be reported

    def add(self, event, **fields):
        entry = {"event": event, "at": now_text(), **fields, "previous": fingerprint(self.entries[-1]) if self.entries else None}
        with open(self.path, "ab") as file:
            file.write(json.dumps(entry, ensure_ascii=False).encode("utf-8") + b"\n")
            file.flush()
            os.fsync(file.fileno())
        self.entries.append(entry)


def last_words(entries):
    """{operation id: (last event, native id)}: "sending" without a later word is a call that nobody heard back from."""
    return {name: (entry["event"], native_id) for entry in entries for name, native_id in entry.get("operations", {}).items()}


def on_disk(target):
    """{operation id: native id} of the markups in the saved file."""
    return {operation_in(mark["subject"]): mark["native_id"] for mark in read_saved(target)["markups"]}


def others_on_disk(target, operations):
    """Native ids of everything in the saved file that is not one of these operations; without an id, its subject."""
    names, saved = {op["operation_id"] for op in operations}, read_saved(target)
    return sorted(mark["native_id"] or NO_ID + mark["subject"] for mark in saved["markups"] + saved["grouped_or_replies"]
                  if operation_in(mark["subject"]) not in names)


def not_saved_yet(target, entries):
    """Was anything sent that the file on disk does not show? Then changes that are not saved may be ours."""
    saved = on_disk(target)
    return any(event != "found" or saved.get(name) != native_id for name, (event, native_id) in last_words(entries).items())


# --- write ------------------------------------------------------------------------------------------------------


def page_count(path):
    import fitz
    with fitz.open(path) as doc:
        return len(doc)


def look_up(transport, plan, sent=(), everywhere=False):
    """({operation id: [native ids]}, {every id on the planned pages: subject}) of the document in front, or Refused.

    What was sent and is not on its page is looked for on all the others: a host that puts it on the wrong page
    must not get it a second time. everywhere: the ids of all pages, not only of the planned ones.
    """
    found, seen = {op["operation_id"]: [] for op in plan["operations"]}, {}
    planned = sorted({op["page_index"] for op in plan["operations"]})
    for page in planned + [index for index in range(page_count(plan["target_pdf"])) if index not in planned]:
        if page not in planned and not everywhere and all(found[name] for name in sent):
            break
        listed = asked(transport.list_markups, page)
        if not isinstance(listed, list) or not all(
                isinstance(mark, dict) and good_text(mark.get("id")) and isinstance(mark.get("subject"), str) for mark in listed):
            raise Refused([problem("connector", "MALFORMED_ANSWER", "the list of markups cannot be read")])
        seen |= {mark["id"]: mark["subject"] for mark in listed if everywhere or page in planned}
        for mark in listed:
            if operation_in(mark["subject"]) in found:
                found[operation_in(mark["subject"])].append(mark["id"])
    return found, seen


def state(name, native_id=None, reason=None):
    return {"state": name, "native_id": native_id, "reason": reason}


def twice(ids):
    return state("DUPLICATE", None, f"{len(ids)} markups carry this operation id; a person removes what is too much")


def nameless(what):
    return state("WRONG_ID", None, f"no markup carries this operation id, but {what}; a person looks, it is not sent again")


def other_id(answered, native_id):
    return state("WRONG_ID", None, f"the host answered {answered}, the document has {native_id}; a person looks, and a fresh "
                 "working copy starts again")


def settle(transport, plan, journal, names, reason, seen, ids):
    """After a call, ask the document what is there. If it cannot be asked, the operations stay UNKNOWN.

    seen: the ids that were on these pages before the call; ids: the ids that the host answered, or None.
    """
    try:
        found, now = look_up(transport, plan, names)
    except Exception as exc:  # whatever it is, the markups may be there
        return {name: state("UNKNOWN", None, f"{reason}; reading the document failed too: {exc}") for name in names}
    there = {name: found[name][0] for name in names if len(found[name]) == 1}
    missing = [name for name in names if not found[name]]
    strangers = sorted(set(now) - set(seen) - {native_id for listed in found.values() for native_id in listed})
    what = f"the host answered {', '.join(ids)}" if ids else f"{', '.join(strangers)} appeared without one" if strangers else None
    answered = dict(zip(names, ids or []))
    other = {name: native_id for name, native_id in there.items() if answered.get(name, native_id) != native_id}
    for event, group in (("found", {name: there[name] for name in there if name not in other}), ("other id", other)):
        if group:
            journal.add(event, operations=group)
    if missing:
        journal.add("without its id" if what else "not there", operations=dict.fromkeys(missing), reason=what or reason)
    return {name: other_id(answered[name], there[name]) if name in other else state("WRITTEN", there[name]) if name in there
            else twice(found[name]) if name not in missing else nameless(what) if what
            else state("NOT_WRITTEN", None, reason) for name in names}


def send(transport, plan, journal, batch, seen):
    """One call. The state of every operation in it comes from the document, never from the answer alone."""
    names, ids, reason = [op["operation_id"] for op in batch], None, None
    journal.add("sending", operations=dict.fromkeys(names), plan=plan["digest"])
    try:
        ids = transport.add_markups(copy.deepcopy([op["payload"] for op in batch]))
        if not isinstance(ids, list) or len(ids) != len(names) or not all(map(good_text, ids)) or len(set(ids)) != len(ids):
            ids, reason = None, "the answer of the host does not name one new id for each markup"
    except Exception as exc:  # also a broken connection: the call may have taken effect
        fault = classify(exc)
        reason = f"{fault['about']}/{fault['kind']}: {fault['text']}"
    return settle(transport, plan, journal, names, reason, seen, ids)


def still_ours(plan, journal, target):
    """Is the file the approved one, or that one plus what this bridge wrote into it under the same plan?"""
    if not target.is_file():
        return False
    if file_hash(target) == plan["target_sha256"]:
        return True
    sent = [entry["plan"] for entry in journal.entries if entry["event"] == "sending"]
    if plan["digest"] not in sent or set(sent[sent.index(plan["digest"]):]) != {plan["digest"]}:
        return False
    saved, names = on_disk(target), {op["operation_id"] for op in plan["operations"]}
    ours = {name: native_id for name, (event, native_id) in last_words(journal.entries).items()
            if event == "found" and name in names}
    return ours.items() <= saved.items() and others_on_disk(target, plan["operations"]) == plan["target_markups"] \
        and not same_sheets(plan["source_pdf"], target, {op["page_index"] for op in plan["operations"]})


def not_in_file(seen, in_file, ours):
    """Ids in the document that the approved file has not. A markup that has no id in the file is known by its subject."""
    nameless, new = [text for text in in_file if text.startswith(NO_ID)], []
    for native_id in sorted(set(seen) - set(in_file) - ours):
        if NO_ID + seen[native_id] in nameless:
            nameless.remove(NO_ID + seen[native_id])
        else:
            new.append(native_id)
    return new


def write(plan, approval, transport, batch_size=BATCH):
    """Send what is not there yet, once, and save. Reports what is in the document, not what was sent.

    State of an operation: WRITTEN; ALREADY_THERE; NOT_WRITTEN (looked, it is not there); UNKNOWN (sent, and the
    document cannot be read); LOST (was there and is gone); DUPLICATE; WRONG_ID (also if it may be there without
    its operation id); NOT_SENT.
    """
    if not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("a batch has at least one markup")
    refusals = approval_refusals(checked_plan(plan), approval)
    if plan["host"] is None:
        refusals.append(problem("plan", "NO_HOST", "the plan was made for a person; no host was looked at"))
    if refusals:
        raise Refused(refusals)
    target, operations = Path(plan["target_pdf"]), plan["operations"]
    if not Path(plan["source_pdf"]).is_file() or file_hash(plan["source_pdf"]) != plan["source_sha256"]:
        raise Refused([problem("source", "MISMATCH", "the source PDF is gone or is another file now")])
    if target.is_file() and target.samefile(plan["source_pdf"]):
        raise Refused([problem("document", "IS_THE_SOURCE", "the target is the source PDF itself; markups go into a copy")])
    with Journal(target) as journal:
        if describe(transport) != plan["host"]:
            raise Refused([problem("approval", "HOST_CHANGED", "the host, or what it can do, is not what was approved")])
        if not still_ours(plan, journal, target):
            raise Refused([problem("approval", "FILE_CHANGED", "the working copy changed since the approval, and not only by "
                                   "this bridge; make a new plan")])
        rows = [{"markup_id": op["markup_id"], "page_index": op["page_index"], "geometry": {"points": op["points"]},
                 "scale": {"resolved": {"ratio": op["ratio"]}}} for op in operations]
        unsaved = not_saved_yet(target, journal.entries)  # then something of an earlier plan may be on any page
        refusals = document_refusals(transport, target, unsaved) \
            or scale_refusals(transport, rows)
        if refusals:
            raise Refused(refusals)
        words = last_words(journal.entries)
        there, seen = look_up(transport, plan, [op["operation_id"] for op in operations if op["operation_id"] in words], unsaved)
        before, states, waiting = file_hash(target), {}, []
        new = not_in_file(seen, plan["target_markups"], {native_id for listed in there.values() for native_id in listed})
        unsettled = {name for name, ids in there.items() if not ids and words.get(name, ("",))[0] in ("sending", "not there", "without its id")}
        if new and not unsettled:
            raise Refused([problem("document", "UNSAVED", f"the document has markups that the approved file has not: {', '.join(new)}")])
        for op in operations:
            name = op["operation_id"]
            event, native_id = words.get(name, (None, None))
            if len(there[name]) > 1:
                states[name] = twice(there[name])
            elif there[name] and event == "found" and native_id != there[name][0]:
                states[name] = state("WRONG_ID", None, f"it was {native_id} before, now it is {there[name][0]}")
            elif there[name] and event == "other id":
                states[name] = other_id("another id when it was drawn", there[name][0])
            elif there[name]:
                states[name] = state("ALREADY_THERE", there[name][0])
                if event != "found":
                    journal.add("found", operations={name: there[name][0]})
            elif event in ("found", "other id"):
                states[name] = state("LOST", None, "it was in the document before and is gone; a person decides, and a fresh "
                                     "working copy starts again")
            elif event == "without its id":
                states[name] = nameless("an earlier call may have drawn it without one")
            elif new and name in unsettled:
                states[name] = nameless(f"{', '.join(new)} appeared since it was sent")
            else:
                waiting.append(op)
        while waiting and all(entry["state"] in DONE for entry in states.values()):
            states.update(send(transport, plan, journal, waiting[:batch_size], seen))
            waiting = waiting[batch_size:]
        states.update({op["operation_id"]: state("NOT_SENT", None, "another one has to be settled first") for op in waiting})
        return finish(plan, approval, transport, journal, before, states)


def finish(plan, approval, transport, journal, before, states):
    """Save if the file lacks something, look whether it is there now, and say plainly if a person still has to save."""
    target, problems = Path(plan["target_pdf"]), []
    present = {name: entry["native_id"] for name, entry in states.items() if entry["state"] in DONE}
    missing = set(present.items())
    try:
        missing -= on_disk(target).items()
        if missing:
            said = transport.save()
            missing -= on_disk(target).items()
            if said is True and missing:
                problems.append(problem("document", "NOT_SAVED", "the host says it saved, but the file on disk lacks a markup"))
            if file_hash(target) != before:
                journal.add("saved", sha256=file_hash(target))
    except Exception as exc:  # the markups are drawn; this report must not get lost
        problems.append(classify(exc))
    saved = bool(present) and not missing
    complete = saved and not problems and len(present) == len(states)
    return {"schema_version": 1, "kind": "bridge write", "plan_digest": plan["digest"], "host": plan["host"],
            "stand_in": plan["host"]["stand_in"], "approval": approval, "result": "WRITTEN" if complete else "OPEN",
            "operations": states, "saved": saved, "person_has_to_save": bool(missing), "problems": problems, "status_moved": False}


# --- read back and reconcile ------------------------------------------------------------------------------------


def near(p, a, b, within):
    """[from, to] in 0..1: the part of the side a-b that lies within this distance of p, or None."""
    length = math.dist(a, b)
    if not length:
        return [0, 1] if math.dist(p, a) <= within else None
    along = ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / length
    off = math.dist(p, a) ** 2 - along ** 2
    if off > within ** 2:
        return None
    half = math.sqrt(within ** 2 - max(0, off))
    start, end = max(0, (along - half) / length), min(1, (along + half) / length)
    return [start, end] if start <= end else None


def side_by_side(a, b, within):
    """Can two people walk along the two paths, from start to end and never back, and stay within this distance?

    That is the Frechet distance. at_a[j]: where the second one can be on side j of b while the first one stands at
    the corner of a that was reached last. at_b[j]: where the first one can be on this side of a, the second at corner j.
    """
    if math.dist(a[0], b[0]) > within or math.dist(a[-1], b[-1]) > within:
        return False

    def reach(p, side, straight, across):
        free = near(p, *side, within)
        if free is None or straight is None and across is None:
            return None
        start = free[0] if across is not None else max(free[0], straight[0])
        return [start, free[1]] if start <= free[1] else None

    sides, at_a, open_so_far = list(zip(b, b[1:])), [], True
    for side in sides:
        free = near(a[0], *side, within) if open_so_far else None
        at_a.append(free if free and free[0] == 0 else None)
        open_so_far = bool(at_a[-1]) and free[1] == 1
    start_open = True
    for p, q in zip(a, a[1:]):
        free = near(b[0], p, q, within) if start_open else None
        at_b = free if free and free[0] == 0 else None
        start_open, following = bool(at_b) and free[1] == 1, []
        for side, here in zip(sides, at_a):
            following.append(reach(q, side, here, at_b))
            at_b = reach(side[1], (p, q), at_b, here)
        at_a = following
    return at_a[-1] is not None and at_a[-1][1] == 1


def same_shape(a, b, closed, within):
    """Do two shapes lie on each other all the way, whichever end or corner they start from and with whatever extra clicks?"""
    if min(len(a), len(b)) < (3 if closed else 2):
        return False
    if not closed:
        return side_by_side(a, b, within) or side_by_side(a, b[::-1], within)
    a = [*a, a[0]]
    for ring in (b, b[::-1]):
        for i, (p, q) in enumerate(zip(ring, ring[1:] + ring[:1])):
            free = near(a[0], p, q, within)
            if free:
                part = sum(free) / 2  # the spot of this side that is closest to the first corner
                start = [p[0] + part * (q[0] - p[0]), p[1] + part * (q[1] - p[1])]
                if side_by_side(a, [start, *ring[i + 1:], *ring[:i + 1], start], within):
                    return True
    return False


def find_saved(op, marks, grouped, by_hand):
    """(markup, how it was found, problems) for one operation in the saved file."""
    named = [mark for mark in marks + grouped if operation_in(mark["subject"]) == op["operation_id"]]
    if len(named) == 1 and not any(named[0] is mark for mark in marks):
        return None, None, ["it is grouped with another markup or a reply to it; take it out of the group and save again"]
    if named:
        return (named[0], "operation id", []) if len(named) == 1 else \
            (None, None, [f"{len(named)} markups in the saved file carry this operation id"])
    if not by_hand:
        return None, None, ["it is not in the saved file"]
    carry = [mark for mark in marks if mark["looks_measured"]
             and [text.strip() for text in mark["subject"].split("|")][1:2] == [op["plan_id"]]]
    return (carry[0], "plan id", []) if len(carry) == 1 else \
        (None, None, [f"{len(carry)} measurements in the saved file carry the plan id {op['plan_id']}; one is needed"])


def mark_problems(op, mark, how, answered_id):
    """Everything in which the saved markup is not the one that was planned."""
    by_plan, wanted = how == "plan id", op["payload"]["properties"]["subject"]
    wanted = without_operation(wanted) if by_plan else wanted
    problems = [f"saved file: {text}" for text in [*mark["problems"], *filter(None, [mark["not_measured"]])]]
    if mark["subject"].split() != wanted.split():
        problems.append(f"the subject in the saved file is {mark['subject']!r}, not {wanted!r}")
    if bool(not_summed(mark["subject"])) != op["do_not_sum"]:
        problems.append("the saved subject and the plan do not agree on whether this is a quantity")
    if answered_id is not None and mark["native_id"] != answered_id:
        problems.append(f"the document had it as {answered_id}, the saved file as {mark['native_id']}")
    if mark["page_index"] != op["page_index"]:
        problems.append(f"it is on page {mark['page_index'] + 1}, not on page {op['page_index'] + 1}")
    if (mark["measurement_type"], mark["unit"]) != (op["measurement_type"], op["unit"]):
        problems.append(f"it is {mark['measurement_type']} in {mark['unit']}, not {op['measurement_type']} in {op['unit']}")
    if not same_shape(mark["points"], op["points"], op["measurement_type"] == "Area", ONE_SPOT if by_plan else SAME_POINT):
        problems.append("its points are not the planned ones")
    if mark["ratio"] is None or not abs(mark["ratio"] - op["ratio"]) <= TOLERANCE * op["ratio"]:
        problems.append(f"it was measured at 1:{mark['ratio']}, the register tested 1:{op['ratio']}")
    if mark["quantity"] is None:
        problems.append("no quantity could be read")
    elif differs(mark["quantity"], op["expected_quantity"], op["measurement_type"]):
        problems.append(f"its quantity is {mark['quantity']} {mark['unit']}, the planned geometry gives "
                        f"{op['expected_quantity']:.2f} {op['unit']}")
    return problems


def readback_refusals(plan, report, written, approval):
    """Why nothing in this file can be read back for this plan."""
    if written is not None and not (
            isinstance(written, dict) and written.get("plan_digest") == plan["digest"]
            and isinstance(written.get("operations"), dict) and set(written["operations"]) == {op["operation_id"] for op in plan["operations"]}
            and all(isinstance(entry, dict) and set(entry) == {"state", "native_id", "reason"}
                    for entry in written["operations"].values())):
        return [problem("plan", "OTHER_PLAN", "the result of the write belongs to another plan")]
    if (plan["host"] is None) != (written is None):
        return [problem("plan", "NOT_WRITTEN", "this plan was made for a host; its write comes first" if plan["host"] else
                        "this plan was made for a person, so there is no write to go with it")]
    if written is not None or approval is not None:
        refusals = approval_refusals(plan, written.get("approval") if written else approval)
        if refusals:
            return refusals
    if not Path(plan["source_pdf"]).is_file() or file_hash(plan["source_pdf"]) != plan["source_sha256"]:
        return [problem("source", "MISMATCH", "the source PDF is gone or is another file now")]
    something_new = written is None or any(entry["state"] != "ALREADY_THERE" for entry in written["operations"].values())
    if report["file_sha256"] == plan["source_sha256"] or something_new and report["file_sha256"] == plan["target_sha256"]:
        return [problem("document", "NOT_SAVED", "this file is as it was before the write; nothing can be read back from it")]
    return []


def read_back(plan, saved_pdf, written=None, host=None, approval=None):
    """Compare the SAVED file with the plan. Returns the receipt; it moves no status by itself.

    written: the result of write(), or None if a person or an agent did it outside of this tool.
    host: what somebody says about the program that saved it, {host, host_version, created_by}. If created_by is
    "MCP", a program wrote the markups, and that needs the approval of this plan as well.
    """
    operations, report = checked_plan(plan)["operations"], read_saved(saved_pdf)
    if written is None and (host or {}).get("created_by") == "MCP" and approval is None:
        raise Refused(approval_refusals(plan, None))
    refusals = readback_refusals(plan, report, written, approval) or [
        problem("document", "OTHER_DRAWING", f"the saved file: {text}")
        for text in same_sheets(plan["source_pdf"], saved_pdf, {op["page_index"] for op in operations})]
    if refusals:
        raise Refused(refusals)
    if written is None and (host or {}).get("created_by") not in ("GUI", "MCP"):
        raise Refused([problem("receipt", "WHO_DREW", "say who drew it: GUI for a person in the program, MCP for an agent")])
    target, results, used = Path(plan["target_pdf"]), [], {}
    elsewhere = (written or approval) and not (target.is_file() and file_hash(target) == report["file_sha256"])
    for op in operations:
        name = op["operation_id"]
        wrote = written["operations"][name] if written else state("BY_HAND")
        mark, how, problems = find_saved(op, report["markups"], report["grouped_or_replies"], by_hand=written is None)
        if mark:
            problems = mark_problems(op, mark, how, wrote["native_id"])
            if id(mark) in used:
                problems.append(f"the same markup was already taken for {used[id(mark)]}")
            used[id(mark)] = name
        if wrote["state"] not in (*DONE, "BY_HAND"):
            problems.append(f"write: {wrote['state']}, {wrote['reason']}")
        if elsewhere:
            problems.append(f"the approval was for {Path(plan['target_pdf']).name}, and this is another file")
        results.append({
            **{key: op[key] for key in ("operation_id", "markup_id", "plan_id", "expected_quantity", "unit", "rests_on")},
            "state": "OPEN" if problems else "RECONCILED", "found_by": how, "problems": problems,
            "saved_subject": mark and mark["subject"], "saved_ratio": mark and mark["ratio"],
            "native_readback": mark and {
                "saved_pdf_sha256": report["file_sha256"], "source_pdf_sha256": plan["source_sha256"],
                "native_markup_id": mark["native_id"], **{key: mark[key] for key in ("measurement_type", "unit", "quantity",
                                                                                    "points")}}})
    marks = report["markups"] + report["grouped_or_replies"]
    stand_in = AUTHOR in report["producer"] or any(mark["author"] == AUTHOR for mark in marks) \
        or bool(plan["host"] and plan["host"]["stand_in"])
    return {"schema_version": 1, "kind": "bridge receipt", "plan_digest": plan["digest"], "at": now_text(),
            "result": "RECONCILED" if all(result["state"] == "RECONCILED" for result in results) else "OPEN",
            "route": "bridge" if written else "by hand", "stand_in": stand_in, "host": plan["host"] if written else host,
            "host_authenticated": False, "approval": written["approval"] if written else approval,
            "source_sha256": plan["source_sha256"], "source_revision": plan["source_revision"], "saved_pdf_sha256": report["file_sha256"], "operations": results,
            "measurements_not_in_the_plan": [{key: mark[key] for key in LISTED} for mark in marks
                                             if mark["looks_measured"] and id(mark) not in used],
            "warning": "SIMULATED: no program measured this" if stand_in else "NOT APPROVED / NOT FOR BID"}


def record(register, receipt, by, at=None):
    """Take a receipt into the register: (new register, [native ids recorded as MEASURED], [{markup_id, why}]).

    Whether a row is MEASURED is decided by markup_register.add_event. A simulated number is never recorded, and
    neither is one from a program whose exact version nobody wrote down.
    """
    if not isinstance(receipt, dict) or receipt.get("kind") != "bridge receipt":
        raise Refused([problem("receipt", "MISSING", "expected a receipt made by the readback step")])
    needed = {"markup_id", "state", "problems", "rests_on", "native_readback", "saved_subject"}
    if not {"operations", "host", "route", "stand_in"} <= set(receipt) or not all(needed <= set(item) for item in receipt["operations"]):
        raise Refused([problem("receipt", "INCOMPLETE", "a field of the receipt is missing")])
    errors = validate(register)[0]
    if errors:
        raise Refused([problem("register", "MALFORMED", text) for text in errors])
    register, at, recorded, still_open = copy.deepcopy(register), at or now_text(), {}, []
    places = {row["markup_id"]: index for index, row in enumerate(register["markups"])}
    version = (receipt["host"] or {}).get("host_version")
    created_by = "MCP" if receipt["route"] == "bridge" else receipt["host"]["created_by"]
    for result in receipt["operations"]:
        name, why = result["markup_id"], list(result["problems"])
        if result["state"] != "RECONCILED" and not why:
            why.append("the receipt says OPEN and gives no reason; it was edited")
        if receipt["stand_in"]:
            why.append("simulated by the stand-in; a simulated number moves no status")
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            why.append("the exact version of the program that saved the file is not recorded, like 21.10")
        if name not in places:
            why.append("the register has no such row any more")
        elif not why:
            row, readback = copy.deepcopy(register["markups"][places[name]]), copy.deepcopy(result["native_readback"])
            if status_of(row) != "AI_PROPOSED" or digest(row, "MEASURED", second_number=False) != result["rests_on"]:
                why.append("the row changed since the payload was made; make a new one")
            else:
                row.update(markup_id=readback["native_markup_id"], subject=result["saved_subject"], native_readback=readback,
                           geometry={"points": copy.deepcopy(readback["points"])}, computed_quantity=readback["quantity"],
                           created_by=created_by)
                try:
                    register["markups"][places[name]] = add_event(row, "MEASURED", by, at)
                    recorded[places[name]] = readback["native_markup_id"]
                except ValueError as exc:
                    why.append(str(exc))
        if why:
            still_open.append({"markup_id": name, "why": "; ".join(why)})
    errors = validate(register)[0] + [text for index, text in two_ratios(register["markups"]).items() if index in recorded]
    if errors:
        raise Refused([problem("register", "MALFORMED", text) for text in dict.fromkeys(errors)])
    return register, list(recorded.values()), still_open


def beside_the_plan(register, receipt):
    """(measurements that no row knows, [{markup_id, why}] of the rows measured before that the file shows differently now)."""
    before, unknown, changed = {row["markup_id"]: row for row in register["markups"] if status_of(row) in WITH_QUANTITY}, [], []
    for mark in receipt["measurements_not_in_the_plan"]:
        row = before.get(mark["native_id"])
        if row is None:
            unknown.append(mark)
        elif len(mark["problems"]) > (mark["measurement_type"] in UNSEEN) or any(  # the reader objects to each of these once
                mark[key] != value for key, value in (("quantity", row.get("computed_quantity")), *((key, row[key]) for key in (
                    "subject", "page_index", "measurement_type", "unit")))) \
                or not same_path(mark["points"], points(part(row, "geometry")), SAME_POINT):
            changed.append({"markup_id": row["markup_id"], "why": "; ".join([
                f"changed since it was measured: the register has {row.get('computed_quantity')} {row['unit']}, the saved file now has "
                f"{mark['quantity']} {mark['unit']}, or it is another path, page or subject", *mark["problems"]])})
    return unknown, changed


# --- command line -----------------------------------------------------------------------------------------------


def save_new(path, value):
    """New files only: an earlier step is never overwritten."""
    data = (value if isinstance(value, str) else json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    with open(path, "xb") as target:
        target.write(data)


@contextlib.contextmanager
def connected(stand_in, target):
    if not stand_in:
        yield None
        return
    from revu_stand_in import StandIn
    with StandIn(target) as host:
        yield host


def parser():
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = top.add_subparsers(dest="command", required=True)

    def command(name, text, *inputs):
        added = commands.add_parser(name, help=text)
        for argument in inputs:
            added.add_argument(argument)
        return added

    for name, text in (("preflight", "check register, source, copy and scale; writes nothing"),
                       ("payload", "make the plan: the payload and what the later steps compare with")):
        made = command(name, text, "register")
        made.add_argument("--pdf", required=True, help="the source PDF; it is never changed")
        made.add_argument("--revision", required=True, help="the revision in force")
        made.add_argument("--target", required=True, help="the working copy that gets the markups")
        made.add_argument("--markup", nargs="+", help="only these rows; otherwise every row that is AI_PROPOSED")
        made.add_argument("--stand-in", action="store_true", help="plan for the stand-in, which is not Revu")
    made.add_argument("--out", required=True)
    made.add_argument("--checklist", help="also write the steps for a person into this new file")
    made = command("approve", "record that this exact plan may be written into the copy", "plan")
    made.add_argument("--by", required=True)
    made.add_argument("--ref", required=True)
    made.add_argument("--out", required=True)
    made = command("write", "write an approved plan; here only the stand-in can do that", "plan", "approval")
    made.add_argument("--stand-in", action="store_true", required=True)
    made.add_argument("--out", required=True)
    made = command("readback", "compare the saved file with the plan and take it into a new register", "plan", "register")
    made.add_argument("--saved", required=True, help="the PDF as it was saved after the write")
    made.add_argument("--written", help="the result of the write command, if there was one")
    made.add_argument("--by", required=True, help="who records this")
    made.add_argument("--host-version", help="exact version of the program that saved the file, like 21.10; without it no status moves")
    made.add_argument("--created-by", choices=("GUI", "MCP"),
                      help="without --written: GUI if a person drew it, MCP if an agent sent the payload; that needs --approval")
    made.add_argument("--approval", help="the approval to write, if the payload was sent by an agent")
    made.add_argument("--receipt", required=True, help="new file for the receipt")
    made.add_argument("--out", required=True, help="new file for the register")
    return top


def run(args):
    """(report, exit code) of one command."""
    if args.command in ("preflight", "payload"):
        make = preflight if args.command == "preflight" else make_plan
        with connected(args.stand_in, args.target) as host:
            made = make(load_json(args.register), args.pdf, args.revision, args.target, host, args.markup)
        if args.command == "preflight":
            return made, 0 if made["result"] == "READY" else 2
        save_new(args.out, made)
        if args.checklist:
            save_new(args.checklist, checklist(made))
        return {"result": "PLANNED", "status": "AI_PROPOSED", "digest": made["digest"], "left_out": made["left_out"],
                "markups": [op["payload"] for op in made["operations"]]}, 0
    plan = checked_plan(load_json(args.plan))
    if args.command == "approve":
        if not (plan["host"] and plan["host"]["stand_in"]) and not typed_again(
                args.ref, f"let {len(plan['operations'])} markup(s) be written"):
            raise Refused([problem("approval", "NOT_TYPED", "an approval for the real program is typed at a terminal")])
        made = approve(plan, args.by, args.ref)
        save_new(args.out, made)
        return made, 0
    if args.command == "write":
        with connected(True, plan["target_pdf"]) as host:
            made = write(plan, load_json(args.approval), host)
        save_new(args.out, made)
        return made, 0 if made["result"] == "WRITTEN" else 1
    receipt = read_back(plan, args.saved, load_json(args.written) if args.written else None,
                        {"host": f"as typed in by {args.by}", "host_version": args.host_version, "created_by": args.created_by},
                        load_json(args.approval) if args.approval else None)
    before = load_json(args.register)
    register, recorded, still_open = record(before, receipt, args.by)
    save_new(args.receipt, receipt)
    save_new(args.out, register)
    extra, changed = beside_the_plan(before, receipt)
    still_open += changed + [{"markup_id": row["markup_id"], "why": f"recorded, and still open: {text.split(': ', 1)[1]}"}
                             for index, row in enumerate(register["markups"]) if row["markup_id"] in recorded
                             for text in validate(register)[1] if text.startswith(f"markups[{index}]: ")]
    return {"result": receipt["result"], "stand_in": receipt["stand_in"], "measured": recorded, "open": still_open,
            "measurements_not_in_the_plan": extra, "warning": receipt["warning"]}, 1 if still_open or extra else 0


def main(argv=None):
    args = parser().parse_args(argv)
    utf8_output()
    try:
        new = [Path(value).absolute() for name in ("out", "receipt", "checklist") for value in [getattr(args, name, None)] if value]
        for path in new:  # before anything is written, not after
            if path.exists() or new.count(path) > 1 or not path.parent.is_dir():
                raise ValueError(f"{path.name}: every step makes a new file of its own, in a folder that is there")
        report, code = run(args)
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        print(f"REFUSED: {exc}")
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
