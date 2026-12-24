#!/usr/bin/env python3
"""Totals of a version 2 register, and an export that can be checked without the drawing (offline).

    python tools/quantity_export.py total register.json --lineage lineage.json [--dropped PLAN_ID ...]
    python tools/quantity_export.py export register.json --lineage lineage.json --out export.json [--dropped PLAN_ID ...]
    python tools/quantity_export.py verify export.json [--sha256 HASH]

There is a total only if every row that counts has nothing open, belongs to the current revision of the lineage and
is at least QA_CHECKED. One row with a gap blocks all totals, and so does a plan row that counted on an earlier
revision and does not count now; --dropped says that it is no longer on the drawing. Two markups that lie on each
other under one bid item block too; under two bid items they are a note, because a pipe and its trench may share a
line. A reader of the totals has to look at the notes and the exclusions as well.

The export holds geometry, scale, readback, evidence, decisions, source, totals, exclusions and open points as
separate parts, with the SHA-256 of each in a manifest. verify needs neither the drawing nor PyMuPDF. It works the
totals out again from the parts. A hash shows that something was changed, not who wrote it: whoever writes all parts
and the manifest anew leaves no trace, unless the hash of the file came to you another way (--sha256).

Nothing here is approved, authorized for a bid or compared with a BAX export.

Exit codes: 0 totals, or an intact export with totals; 1 blocked; 2 malformed, refused or changed.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import math
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from markup_register import (IDENTITY, ONE_SPOT, TOLERANCE, VERSION, check, evidence_gaps, fingerprint, lies_on, moment, part,
                             plain, points, proposal_key, review_errors, row_errors, sent_back, status_of, two_ratios)
from qa_state_transitions import HUMAN_ONLY_STATES, check_transition
from reconcile_quantity_preview import ELIGIBLE_FOR_PREVIEW, good_hash, good_text, not_summed
from register_proposals import as_text, json_name, same_shape, write_new
from revision_lineage import (current, earlier, files_read_before, load_registers, newest, not_attached, not_from, sha256,
                              still_sent_back)
from validate_evidence_register import load_json, utf8_output

CONTRACT = {"name": "civil-takeoff-quantity-export", "version": 1}
STATEMENT = {"warning": "NOT APPROVED / NOT FOR BID", "commercial_handoff_authorized": False, "bax_reconciled": False,
             "reviewer_authenticated": False, "native_receipt_authenticated": False, "partial_totals_released": False}
CROSSING = 5  # points: a shorter common stretch is taken for a crossing or a joint, not for a line measured twice
# Fail closed: ordinary text such as 1/2, m/s, N/E or a web address passes; what else starts like a path does not.
ABSOLUTE_PATH = re.compile(r"""
    (?<![A-Za-z]) [A-Za-z]: (?: / | [^\\/\n]*\\ )              # C:\x  C:/x  W:x\y
    | \\\\ | \\ [^\\/:*?"<>|\n]+ \\                         # \\server\share  \Users\name\x
    | (?<![\w.:/)\]}%]) //? [\w.-]+ /                      # /home/name  /c/Users  //server/share
    | \b (?: file | smb | afp | nfs | cifs ) :/
    | (?<![\w/]) ~ (?: [A-Za-z_][\w.-]* )? [\\/]            # ~/x  ~name/x
    | % [A-Za-z_]\w* % [\\/]                                # %USERPROFILE%\x
    | \$ \{? (?:env:)? [A-Za-z_]\w+ \}? [\\/]               # $HOME/x  ${HOME}/x  $env:TEMP\x
    """, re.I | re.X)


# ---- two markups over the same thing ----

def stretch(p, q, a, b, reach):
    """From where to where the line p-q is within reach of the line a-b, along p-q; None if nowhere."""
    length, other = math.dist(p, q), math.dist(a, b)
    if not length:
        return None
    ux, uy = (q[0] - p[0]) / length, (q[1] - p[1]) / length
    found = []
    for x, y in (a, b):  # the round ends
        along, off = (x - p[0]) * ux + (y - p[1]) * uy, (x - p[0]) * uy - (y - p[1]) * ux
        if abs(off) < reach:
            half = math.sqrt(reach * reach - off * off)
            found.append((along - half, along + half))
    if other:  # and the straight part between them
        vx, vy = (b[0] - a[0]) / other, (b[1] - a[1]) / other
        low, high = -math.inf, math.inf
        for value, slope, least, most in (((p[0] - a[0]) * vx + (p[1] - a[1]) * vy, ux * vx + uy * vy, 0, other),
                                          ((p[0] - a[0]) * vy - (p[1] - a[1]) * vx, ux * vy - uy * vx, -reach, reach)):
            if abs(slope) < 1e-12:
                if not least <= value <= most:
                    low, high = 1, 0
            else:
                ends = sorted(((least - value) / slope, (most - value) / slope))
                low, high = max(low, ends[0]), min(high, ends[1])
        if low <= high:
            found.append((low, high))
    if not found:
        return None
    start, end = max(0, min(low for low, _ in found)), min(length, max(high for _, high in found))
    return (start, end) if start < end else None


def path_length(pts):
    return sum(math.dist(p, q) for p, q in zip(pts, pts[1:]))


def longest_crossing(p, q, c, d):
    """How long two lines that cross can stay within ONE_SPOT of each other. Under 10 degrees they count as side by side."""
    area = abs((q[0] - p[0]) * (d[1] - c[1]) - (q[1] - p[1]) * (d[0] - c[0]))
    sine = area / (math.dist(p, q) * math.dist(c, d) or 1)
    return max(CROSSING, 2 * ONE_SPOT / sine) if sine > math.sin(math.radians(10)) else CROSSING


def length_on(a, b):
    """Length of the path a that runs along the path b, in points."""
    stretches, done, whole = [], 0, path_length(a)  # (from, to, the longest stretch that two crossing lines can share)
    for p, q in zip(a, a[1:]):
        for c, d in zip(b, b[1:]):
            if min(c[0], d[0]) <= max(p[0], q[0]) + ONE_SPOT and max(c[0], d[0]) >= min(p[0], q[0]) - ONE_SPOT \
                    and min(c[1], d[1]) <= max(p[1], q[1]) + ONE_SPOT and max(c[1], d[1]) >= min(p[1], q[1]) - ONE_SPOT:
                found = stretch(p, q, c, d, ONE_SPOT)
                if found:
                    stretches.append((done + found[0], done + found[1], longest_crossing(p, q, c, d)))
        done += math.dist(p, q)
    joined = []
    for start, end, limit in sorted(stretches):
        if joined and start <= joined[-1][1] + 1e-6:
            joined[-1][1:] = max(joined[-1][1], end), max(joined[-1][2], limit)
        else:
            joined.append([start, end, limit])
    return sum(end - start for start, end, limit in joined if end - start > min(limit + 1e-6, whole * 0.9))


def crossings(ring, x):
    """Where the outline crosses the upright line at x, from low to high."""
    found = []
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        if min(ax, bx) < x < max(ax, bx):
            found.append(ay + (by - ay) * (x - ax) / (bx - ax))
    return sorted(found)


def area_on(a, b):
    """Common area of two outlines in square points: exact, slab by slab between all corners and crossings."""
    edges = [(p, q) for ring in (a, b) for p, q in zip(ring, ring[1:] + ring[:1])]
    cuts = {p[0] for p, _ in edges}
    for number, (p, q) in enumerate(edges):
        for r, s in edges[:number]:
            across = (q[0] - p[0]) * (s[1] - r[1]) - (q[1] - p[1]) * (s[0] - r[0])
            if across:
                share = ((r[0] - p[0]) * (s[1] - r[1]) - (r[1] - p[1]) * (s[0] - r[0])) / across
                if 0 <= share <= 1:
                    cuts.add(p[0] + share * (q[0] - p[0]))
    cuts, total = sorted(cuts), 0
    for left, right in zip(cuts, cuts[1:]):
        ones, others = (crossings(ring, (left + right) / 2) for ring in (a, b))
        total += (right - left) * sum(max(0, min(high, top) - max(low, bottom))
                                      for low, high in zip(ones[::2], ones[1::2])
                                      for bottom, top in zip(others[::2], others[1::2]))
    return total


def on_each_other(one, other):
    """Share of the smaller markup that lies on the other one, or 0 if it is within the tolerance. No spot may be shared."""
    kind, (a, b) = one["measurement_type"], (points(part(row, "geometry")) for row in (one, other))
    if one["page_index"] != other["page_index"] or not a or not b or "Count" in (kind, other["measurement_type"]) \
            and kind != other["measurement_type"]:
        return 0
    boxes = [(min(p[0] for p in pts) - ONE_SPOT, min(p[1] for p in pts) - ONE_SPOT,
              max(p[0] for p in pts) + ONE_SPOT, max(p[1] for p in pts) + ONE_SPOT) for pts in (a, b)]
    if any(boxes[0][i] > boxes[1][i + 2] or boxes[1][i] > boxes[0][i + 2] for i in (0, 1)):
        return 0
    if kind == "Count":
        return min(1, sum(any(math.dist(p, q) < ONE_SPOT for q in b) for p in a) / min(len(a), len(b)))
    flat = [row["measurement_type"] != "Length" for row in (one, other)]
    if flat[0] != flat[1]:
        return 0  # a line along or inside an area is another thing
    if flat[0]:
        sizes = [abs(sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(pts, pts[1:] + pts[:1]))) / 2 for pts in (a, b)]
        common = area_on(a, b)
    else:
        shorter, longer = sorted((a, b), key=path_length)
        sizes, common = [path_length(shorter)], length_on(shorter, longer)
    share = common / min(sizes) if min(sizes) else 1
    return min(share, 1) if share > TOLERANCE else 0


# ---- totals ----

def alike(text):
    """Capitals, width and spacing do not make another name."""
    return " ".join(unicodedata.normalize("NFKC", str(text)).split()).casefold()


def cross_problems(rows):
    """{index: [problems]} and notes between rows that count. Each row alone was judged before."""
    problems, notes, names = defaultdict(list), [], defaultdict(dict)
    for index, row in rows.items():
        for key, words in (("markup_id", "duplicate markup id"), ("plan_id", "plan row measured twice")):
            first = names[key].setdefault(alike(row[key]), index)
            if first != index:
                problems[index].append(f"{words}: {rows[first][key]} and {row[key]}")
        item = names["bid_item"].setdefault(alike(row["bid_item_id"]), index)
        if rows[item]["bid_item_id"] != row["bid_item_id"]:
            problems[index].append(f"bid item {row['bid_item_id']!r} is spelled {rows[item]['bid_item_id']!r} elsewhere")
        if rows[item]["unit"] != row["unit"]:
            problems[index].append(f"mixed units in bid item {row['bid_item_id']}: {rows[item]['unit']} and {row['unit']}")
        first = names["key"].setdefault(proposal_key(row), index)
        if first != index:
            problems[index].append(f"the same proposal as {rows[first]['markup_id']}")
    order = list(rows)
    for number, index in enumerate(order):
        for other in order[:number]:
            share = on_each_other(rows[index], rows[other])
            if share:
                text = f"{share:.0%} of {rows[other]['plan_id']} and {rows[index]['plan_id']} lie on each other"
                if alike(rows[index]["bid_item_id"]) == alike(rows[other]["bid_item_id"]):
                    problems[index].append(text + "; one bid item would count that twice")
                else:
                    notes.append(f"{text}, in bid items {rows[other]['bid_item_id']} and {rows[index]['bid_item_id']}")
    return problems, notes


def judge(rows, source):
    """Everything that this tool adds to markup_register.check: (open points, notes, excluded, indexes that count)."""
    gaps, counted, excluded = [], {}, []
    for index, row in enumerate(rows):
        where, status = f"markups[{index}]: ", status_of(row)
        if row["do_not_sum"]:
            excluded.append({"markup_id": row["markup_id"], "plan_id": row["plan_id"], "status": status,
                             "label": not_summed(row["subject"])})
            continue
        problems = not_from(row, source)
        if status not in ELIGIBLE_FOR_PREVIEW:
            problems.append(f"{status} is not QA_CHECKED")
        if not good_text(row.get("bid_item_id")) or row["bid_item_id"] != row["bid_item_id"].strip():
            problems.append("no bid item, or one with padding")
        elif points(part(row, "geometry")):
            counted[index] = row
        gaps += [where + text for text in problems]
    problems, notes = cross_problems(counted)
    gaps += [f"markups[{index}]: {text}" for index in sorted(problems) for text in problems[index]]
    saved = {part(row, "native_readback").get("saved_pdf_sha256") for row in counted.values()}
    if len(saved) > 1:
        notes.append(f"the readbacks come from {len(saved)} saved files; a markup changed in the last one is not noticed here")
    if not counted:
        gaps.append("no row counts; there is nothing to total")
    return gaps, notes, excluded, counted


def left_behind(register, before, dropped):
    """(open points, notes, dropped rows): plan rows that counted on an earlier revision and do not count here."""
    def names(rows):
        return Counter(alike(row["plan_id"]) for row in rows if not row["do_not_sum"])
    here, times = names(register["markups"]), Counter()
    gaps, notes, missing = [], [], {}
    for revision, older in before:
        if older is None:
            gaps.append(f"the register of revision {revision} is missing, so what was measured on it is not known")
            continue
        if not older:
            notes.append(f"revision {revision} never had a register; whether something was measured on it is not known here")
        there = names(older.get("markups", ()))
        for row in older.get("markups", ()):
            name = alike(row["plan_id"])
            if not row["do_not_sum"] and there[name] > here[name]:
                missing[name], times[name] = {"plan_id": row["plan_id"], "last_on_revision": revision}, there[name]
    said = {alike(name) for name in dropped}
    if said - set(missing):
        raise ValueError(f"nothing of that name is missing: {', '.join(sorted(said - set(missing)))}")
    gaps += [f"{item['plan_id']} was in the register of revision {item['last_on_revision']} and does not count in this one; "
             "measure it again, or name it as dropped" if not here[name] else
             f"{item['plan_id']} was there {times[name]} times in the register of revision {item['last_on_revision']} and counts "
             f"{here[name]} time in this one; measure the others under names of their own, then name it as dropped"
             for name, item in missing.items() if name not in said]
    return gaps, notes, [missing[name] for name in sorted(said)]


def read_back_before(rows, source, before, read_before=()):
    """{index: problem} of rows whose readback comes from a file of an earlier revision, whatever the row says."""
    old = {str(digest).lower() for _, older in before for row in (older or {}).get("markups", ())
           if row["source_sha256"].lower() != source["sha256"].lower()
           for digest in (row["source_sha256"], part(row, "native_readback").get("saved_pdf_sha256")) if digest}
    old |= set(read_before)
    return {index: "read back from a file of an earlier revision; read it again from the current one"
            for index, row in rows.items() if str(part(row, "native_readback").get("saved_pdf_sha256")).lower() in old}


def sent_back_before(rows, before, dropped=()):
    """({index: open points}, notes): rows whose plan row was sent back on an earlier revision.

    The same line again is open until a person decides on it, as it would be on one revision. Another line is a note, if
    the row had not been corrected before the revision ended and no person has decided on any line of it since. So is a
    row on the line of a dropped one: a new name for it, or what the line really is. Not if the row lay on that line beside
    it on that revision already and was not sent back there: then the dropped one was a duplicate.
    """
    def settled(item, then):
        return any(lies_on(dict(item, geometry=event["geometry"]), then) for event in item["events"] if event["to"] in HUMAN_ONLY_STATES)
    names = {alike(name) for name in dropped}
    gone = [(revision, older["markups"], other, sent_back(other)) for revision, older in before
            for other in (older or {}).get("markups", ()) if alike(other["plan_id"]) in names]

    def was_beside(row, there, then):
        return any(alike(twin["plan_id"]) == alike(row["plan_id"]) and twin["page_label"] == row["page_label"] and not twin["do_not_sum"]
                   and lies_on(twin, then) and not still_sent_back(twin) for twin in there)
    gaps, notes = defaultdict(list), []
    for index, row in enumerate(rows):
        if row["do_not_sum"]:
            continue
        found = []
        for revision, older in before:
            for other in (older or {}).get("markups", ()):
                if alike(other["plan_id"]) == alike(row["plan_id"]):
                    decided = any(event["to"] in HUMAN_ONLY_STATES for event in other["events"])
                    found = [(*item, then, tell and not decided) for *item, then, tell in found if not settled(other, then)]
                    found += [(revision, other, reason, then, bool(still_sent_back(other))) for reason, then in sent_back(other)]
        decided = any(event["to"] in HUMAN_ONLY_STATES for event in row["events"])
        for revision, other, reason, then, tell in [item for item in found if not settled(row, item[3])]:
            words = f"on revision {revision} it was sent back: {reason}; "
            if lies_on(row, then):  # also if an area is a volume now
                gaps[index].append(words + "this is still that line, a person has to confirm it")
            elif tell and not decided:
                notes.append(f"{row['plan_id']}: {words}this is another line; look whether that was the reason")
        notes += [f"{row['plan_id']}: {other['plan_id']}, which was named as dropped, was this line on revision {revision}, and there it "
                  f"was sent back: {reason}; look whether that still holds"
                  for revision, there, other, reasons in gone if other["page_label"] == row["page_label"]
                  for reason, then in reasons if lies_on(row, then) and not settled(row, then) and not was_beside(row, there, then)]
    return gaps, notes


def add_up(rows):
    items = defaultdict(list)
    for row in rows:
        items[row["bid_item_id"]].append(row)
    return [{"bid_item_id": item, "unit": found[0]["unit"],
             "quantity": plain(round(math.fsum(row["computed_quantity"] for row in found), 6)),
             "markup_ids": sorted(row["markup_id"] for row in found), "plan_ids": sorted(row["plan_id"] for row in found)}
            for item, found in sorted(items.items())]


def total_quantities(register, source, before, dropped=(), read_before=((), ())):
    """Totals per bid item, or none at all.

    source: the revision in force, from revision_lineage.current(); before: from revision_lineage.earlier(),
    () only if there was none; dropped: plan ids that are no longer on the drawing; read_before: from
    revision_lineage.files_read_before(). result: TOTALS, BLOCKED or MALFORMED.
    """
    report = check(register)
    found = {"schema_version": VERSION, "result": "MALFORMED", "source_revision": source["revision"],
             "source_sha256": source["sha256"].lower(), "totals": [], "excluded": [], "dropped": [], "errors": report["errors"],
             "open": [], "open_in_excluded": [], "unconfirmed_decisions": report["unconfirmed_decisions"], "notes": [],
             **STATEMENT}
    if report["errors"]:
        return found
    rows = register["markups"]
    aside = tuple(f"markups[{index}]: " for index, row in enumerate(rows) if row["do_not_sum"])
    gaps, found["notes"], found["excluded"], counted = judge(rows, source)
    for text in report["open"]:
        found["open_in_excluded" if text.startswith(aside) else "open"].append(text)
    behind, unknown, found["dropped"] = left_behind(register, before, dropped)
    again = [f"markups[{index}]: {text}" for index, text in read_back_before(counted, source, before, read_before[0]).items()]
    returned, others = sent_back_before(rows, before, [item["plan_id"] for item in found["dropped"]])
    again += [f"markups[{index}]: {text}" for index, texts in returned.items() for text in texts]
    found["open"] += gaps + again + behind + list(read_before[1])
    found["notes"] += unknown + others
    found["result"] = "BLOCKED" if found["open"] else "TOTALS"
    found["totals"] = [] if found["open"] else add_up(counted.values())
    return found


# ---- export ----

MEASUREMENT = (*(key for key in IDENTITY if key not in ("source_sha256", "source_revision")), "depth_m", "bid_item_id", "station")
PARTS = ("statement", "source", "measurements", "geometry", "scale", "readback", "independent_evidence", "location_check",
         "review", "totals", "excluded", "open")


def withheld(values, name):
    """A person's name does not travel; that there was one does."""
    return dict(values, **{name: "withheld" if good_text(values.get(name)) else None}) if values else None


def texts_in(value):
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (*texts_in(key), *texts_in(item))]
    if isinstance(value, list):
        return [text for item in value for text in texts_in(item)]
    return [value] if isinstance(value, str) else []


def without_reasons(texts, rows):
    """An open point quotes why a row was sent back. That is free text, and it stays in the register."""
    reasons = {event["reason"] for row in rows for event in row["events"] if event.get("reason")}
    for reason in sorted(reasons, key=len, reverse=True):
        texts = [text.replace(f"sent back: {reason}", "sent back: (reason in the register)") for text in texts]
    return texts


def decision(event):
    review = event.get("review")
    return {"to": event["to"], "at": event["at"], "evidence": event["evidence"],
            "review": {"reviewer": "withheld", "decision_ref": review["decision_ref"], "decided_on": review["decided_on"]}
            if review else None}


def build_export(register, register_sha256, lineage, registers, dropped=(), read_before=((), ())):
    """The export of one register as an object. Remarks, reasons and names of people stay in the register.

    registers: {revision: register} from revision_lineage.load_registers(); read_before: from files_read_before().
    """
    source = current(lineage)
    report = total_quantities(register, source, earlier(lineage, registers), dropped, read_before)
    if report["errors"]:
        raise ValueError("; ".join(report["errors"]))
    if source["register_sha256"] != register_sha256.lower():
        raise ValueError("this is not the register that the lineage names for the current revision; attach it first")
    rows = register["markups"]

    def by_id(make):
        return {row["markup_id"]: make(row) for row in rows}
    parts = {
        "statement": {"result": report["result"], **STATEMENT},
        "source": {"revision": source["revision"], "pdf_sha256": source["sha256"], "register_sha256": register_sha256.lower(),
                   "lineage": [{"revision": entry["revision"], "pdf_sha256": entry["pdf_sha256"],
                                "register_sha256": [item["sha256"] for item in entry["registers"]],
                                "sheets": [{key: sheet[key] for key in ("index", "label", "digest")}
                                           for sheet in entry["sheets"]]} for entry in lineage["revisions"]]},
        "measurements": [{**{key: row.get(key) for key in MEASUREMENT}, "status": status_of(row)} for row in rows],
        "geometry": by_id(lambda row: row.get("geometry")),
        "scale": by_id(lambda row: row.get("scale")),
        "readback": by_id(lambda row: {"computed_quantity": row.get("computed_quantity"), "native": row.get("native_readback")}),
        "independent_evidence": by_id(lambda row: row.get("independent_evidence")),
        "location_check": by_id(lambda row: withheld(row.get("location_check"), "checked_by")),
        "review": by_id(lambda row: [decision(event) for event in row["events"]]),
        "totals": report["totals"],
        "excluded": {"rows": report["excluded"], "dropped": report["dropped"]},
        "open": {key: without_reasons(report[key], [*rows, *(row for older in registers.values() for row in older["markups"])])
                 for key in ("open", "open_in_excluded", "notes")}
                | {"unconfirmed_decisions": len(report["unconfirmed_decisions"])}}
    parts = plain(copy.deepcopy(parts))
    paths = [text for text in texts_in(parts) if ABSOLUTE_PATH.search(text)]
    if paths:
        raise ValueError(f"{len(paths)} text(s) hold what looks like a path of this computer, the first is {paths[0]!r}; "
                         "correct the register: write a file name without its folder, and no slash at the start of a word")
    return {"manifest": {"contract": CONTRACT, "sha256": {name: fingerprint(parts[name]) for name in PARTS}}, "parts": parts}


def rebuilt(parts):
    """The rows of the export in the form of the register, with the last status as their only event."""
    rows = []
    for item in parts["measurements"]:
        name = item["markup_id"]
        row = {key: value for key, value in item.items() if key != "status" and value is not None}
        row.update(source_sha256=parts["source"]["pdf_sha256"], source_revision=parts["source"]["revision"],
                   geometry=parts["geometry"][name], scale=parts["scale"][name],
                   computed_quantity=parts["readback"][name]["computed_quantity"],
                   native_readback=parts["readback"][name]["native"],
                   independent_evidence=parts["independent_evidence"][name], location_check=parts["location_check"][name])
        if (parts["review"][name][-1]["to"] if parts["review"][name] else None) != item["status"]:
            raise ValueError(f"{name}: the status is not the last recorded step")
        rows.append(dict(row, events=[]))
    return rows


def alike_in_json(one, other):
    """For Python 0 is False and 1 is True. In a file they are not."""
    return fingerprint(one) == fingerprint(other)


def step_problems(steps):
    """What is wrong with the recorded steps of one row. Links, reasons and names of the register are not in the export."""
    problems, last = [], None
    for step in steps:
        if set(step) != {"to", "at", "evidence", "review"} or not good_hash(step["evidence"]) or moment(step["at"]) is None:
            return problems + ["malformed step"]
        review = step["review"]
        if last is None and step["to"] != "AI_PROPOSED":
            problems.append("a history starts with AI_PROPOSED")
        elif last:
            problems += check_transition(last["to"], step["to"], "human" if review is not None else "automation")
            if moment(step["at"]) < moment(last["at"]):
                problems.append("a step is dated before the one it follows")
        if review is not None:
            problems += review_errors(review, moment(step["at"]), moment(last["at"]) if last else None)
            if review["reviewer"] != "withheld":
                problems.append("the name of a person does not belong in an export")
        last = step
    return problems


def shape_problems(parts):
    """Fields that this tool never writes, or that are missing. A remark such as "approved" could travel in them."""
    source, opened, gone = parts["source"], parts["open"], parts["excluded"].get("dropped")
    entries, before = source["lineage"], {entry["revision"] for entry in source["lineage"][:-1]}
    wrong = {
        "source": set(source) != {"revision", "pdf_sha256", "register_sha256", "lineage"} or any(
            set(entry) != {"revision", "pdf_sha256", "register_sha256", "sheets"} or not good_hash(entry["pdf_sha256"])
            or not all(map(good_hash, entry["register_sha256"]))
            or any(set(sheet) != {"index", "label", "digest"} for sheet in entry["sheets"]) for entry in entries),
        "measurements": any(set(item) != {*MEASUREMENT, "status"} for item in parts["measurements"]),
        "readback": any(set(item) != {"computed_quantity", "native"} for item in parts["readback"].values()),
        "excluded": set(parts["excluded"]) != {"rows", "dropped"} or not isinstance(gone, list) or any(
            set(item) != {"plan_id", "last_on_revision"} or not good_text(item["plan_id"])
            or item["last_on_revision"] not in before for item in gone),
        "open": set(opened) != {"open", "open_in_excluded", "notes", "unconfirmed_decisions"}
        or type(opened["unconfirmed_decisions"]) is not int or not all(
            isinstance(opened[key], list) and all(map(good_text, opened[key])) for key in ("open", "open_in_excluded", "notes"))}
    problems = [f"{name}: missing, unknown or malformed field" for name, is_wrong in wrong.items() if is_wrong]
    problems += [f"{name}: {text}" for name, steps in parts["review"].items() for text in step_problems(steps)]
    return problems + [f"{name}: the name of a person does not belong in an export"
                       for name, look in parts["location_check"].items() if look and look.get("checked_by") not in (None, "withheld")]


def content_problems(parts):
    """Does what the parts say fit together? Works everything out again that can be worked out without the drawing."""
    problems = shape_problems(parts)
    if problems:
        return problems
    rows = rebuilt(parts)
    names = {row["markup_id"] for row in rows}
    problems = [f"{name}: another set of markups than in measurements" for name in
                ("geometry", "scale", "readback", "independent_evidence", "location_check", "review") if set(parts[name]) != names]
    if len(names) != len(rows):
        problems.append("measurements: one markup id is there twice")
    problems += [f"{row['markup_id']}: {text}" for row in rows for text in row_errors(row)]
    last = parts["source"]["lineage"][-1]
    if (last["revision"], last["pdf_sha256"].lower()) != (parts["source"]["revision"], parts["source"]["pdf_sha256"].lower()) \
            or parts["source"]["register_sha256"] not in last["register_sha256"][-1:]:
        problems.append("source: not the last revision of its own lineage")
    result, opened = parts["statement"].get("result"), parts["open"].get("open")
    if not alike_in_json(parts["statement"], {"result": result, **STATEMENT}):
        problems.append("statement: claims more than this tool ever says")
    if problems:
        return problems
    for row, item in zip(rows, parts["measurements"]):
        row["events"] = [{"to": item["status"]}] if item["status"] else []  # enough for the rules below
    gaps, notes, excluded, counted = judge(rows, {"revision": last["revision"], "sha256": last["pdf_sha256"],
                                              "labels": [sheet["label"] for sheet in last["sheets"]]})
    clash = two_ratios(rows)
    for index, row in counted.items():
        gaps += [f"{row['markup_id']}: {text}" for text in evidence_gaps(row, status_of(row))]
        gaps += [f"{row['markup_id']}: {clash[index]}"] if index in clash else []
    if not alike_in_json(excluded, parts["excluded"]["rows"]):
        problems.append("excluded: not the rows that are marked as no quantity")
    if not set(notes) <= set(parts["open"]["notes"]):
        problems.append("open: a note is gone: " + "; ".join(sorted(set(notes) - set(parts["open"]["notes"]))[:5]))
    decided = sum(status_of(row) in HUMAN_ONLY_STATES for row in rows)
    if decided != parts["open"]["unconfirmed_decisions"]:
        problems.append(f"open: {decided} decisions of a person in the steps, {parts['open']['unconfirmed_decisions']} mentioned")
    if result == "TOTALS" and (gaps or opened):
        problems.append("there are totals although something is open: " + "; ".join([*gaps, *(opened or [])][:5]))
    elif result == "TOTALS" and not alike_in_json(add_up(counted.values()), parts["totals"]):
        problems.append("totals: do not follow from the measurements")
    elif result == "BLOCKED" and (parts["totals"] or not opened):
        problems.append("blocked, but with totals or without a reason")
    elif result not in ("TOTALS", "BLOCKED"):
        problems.append("statement: unknown result")
    return problems


def verify_export(export):
    """{"result": INTACT, BLOCKED or CHANGED, "problems", "totals", ...} without the drawing."""
    problems = []
    if not isinstance(export, dict) or set(export) != {"manifest", "parts"} or not isinstance(export["parts"], dict) \
            or not isinstance(export["manifest"], dict) or not isinstance(export["manifest"].get("sha256"), dict):
        problems.append("expected an object with a manifest and parts")
    elif not alike_in_json(export["manifest"].get("contract"), CONTRACT) \
            or set(export["manifest"]) != {"contract", "sha256"}:
        problems.append(f"manifest: expected contract {CONTRACT['name']}, version {CONTRACT['version']}")
    else:
        parts, hashes = export["parts"], export["manifest"]["sha256"]
        for words, names in (("missing part", set(PARTS) - set(parts)), ("unknown part", set(parts) - set(PARTS)),
                             ("no hash for", set(PARTS) - set(hashes)), ("hash without a part", set(hashes) - set(PARTS))):
            problems += [f"{words}: {name}" for name in sorted(map(str, names))]
        problems += [f"changed part: {name}" for name in PARTS if name in parts and name in hashes
                     and fingerprint(parts[name]) != hashes[name]]
        if not problems:
            try:
                problems = content_problems(parts)
            except (KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
                problems = [f"the parts are malformed: {type(exc).__name__} {exc}"]
    good = not problems
    return {"contract": CONTRACT, "result": "CHANGED" if problems else
            "BLOCKED" if export["parts"]["statement"]["result"] == "BLOCKED" else "INTACT", "problems": problems,
            "revision": export["parts"]["source"]["revision"] if good else None,
            "totals": export["parts"]["totals"] if good else [], "excluded": export["parts"]["excluded"] if good else {},
            "open": export["parts"]["open"] if good else {}, "drawing_needed": False, "signed": False, **STATEMENT}


# ---- commands ----

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, words in (("total", "show the totals, or why there are none"), ("export", "write the checkable export")):
        command = commands.add_parser(name, help=words)
        command.add_argument("register")
        command.add_argument("--lineage", required=True, help="says which revision and which register are in force")
        command.add_argument("--dropped", nargs="+", default=[], metavar="PLAN_ID", help="no longer on the drawing")
    command.add_argument("--out", required=True, help="new file")
    look = commands.add_parser("verify", help="check an export; needs no drawing")
    look.add_argument("export")
    look.add_argument("--sha256", help="hash of the whole file, if you got it another way than the file")
    args = parser.parse_args(argv)
    utf8_output()
    try:
        if args.command == "verify":
            if args.sha256 and (not good_hash(args.sha256) or sha256(args.export) != args.sha256.lower()):
                raise ValueError("this is not the file with that hash")
            report = verify_export(load_json(args.export))
            print(as_text(report), end="")
            return {"INTACT": 0, "BLOCKED": 1}.get(report["result"], 2)
        json_name(getattr(args, "out", None))
        lineage = newest(args.lineage)
        folder = Path(args.lineage).resolve().parent
        registers, errors, _ = load_registers(lineage, folder)
        if errors:
            raise ValueError("; ".join(errors))
        read_before = files_read_before(lineage, folder)
        content = Path(args.register).read_bytes()
        register, digest = load_json(args.register), hashlib.sha256(content).hexdigest()
        if digest != current(lineage)["register_sha256"]:
            raise ValueError("this is not the register that the lineage names for the current revision; attach it first")
        if args.command == "total":
            report = total_quantities(register, current(lineage), earlier(lineage, registers), args.dropped, read_before)
        else:
            export = build_export(register, digest, lineage, registers, args.dropped, read_before)
            check_again = verify_export(export)
            if check_again["result"] == "CHANGED":
                raise ValueError("the export does not pass its own check: " + "; ".join(check_again["problems"]))
            write_new(args.out, as_text(export))
            report = {**export["parts"]["statement"], "totals": export["parts"]["totals"], "open": export["parts"]["open"],
                      "notes": [], "written_to": Path(args.out).name, "file_sha256": sha256(args.out)}
        report["notes"] += not_attached(lineage, registers, folder)
        print(as_text(report), end="")
        return {"TOTALS": 0, "BLOCKED": 1}.get(report["result"], 2)
    except (OSError, UnicodeError, ValueError, RuntimeError, ImportError) as exc:
        print(f"REFUSED: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
