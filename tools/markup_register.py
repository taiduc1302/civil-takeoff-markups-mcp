#!/usr/bin/env python3
"""The external markup register, schema version 2 (offline).

    python tools/markup_register.py check register.json [--since older.json] [--pdf sheet.pdf --revision A]
    python tools/markup_register.py event register.json --markup ID [ID ...] --to MEASURED --by NAME --out new.json

The status of a markup is the last entry of its event list; there is no status field.
Each event stores a digest of the evidence it was recorded on. If the scale, the source,
the geometry or the quantity of a MEASURED row changes later, its status is stale. One
register belongs to one source PDF and revision. Coordinates are in PDF user space:
points, y up.

This finds records that are incomplete, out of date or contradict themselves. It cannot
tell whether what somebody typed into the file is true: who wrote it, whether a readback
came from Revu, whether a markup lies on the right feature. It never reports a quantity
as approved.

Exit codes: 0 every row has the evidence for its status, 1 something is open or a
person has to confirm it, 2 malformed or refused.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from qa_state_transitions import HUMAN_ONLY_STATES, STATES, check_transition
from reconcile_quantity_preview import (NOT_SUMMED, TYPES, good_hash, good_id, good_quantity, good_text, letters,
                                        not_summed, receipt_problems)
from validate_evidence_register import load_json, utf8_output

VERSION = 2
TEXT = ("subject", "page_label", "source_revision")
IDENTITY = ("markup_id", "plan_id", *TEXT, "source_sha256", "page_index", "measurement_type", "unit", "do_not_sum")
REMARKS = ("bid_item_id", "station", "created_by", "note")
OPTIONAL = {*REMARKS, "geometry", "depth_m", "scale", "native_readback", "computed_quantity", "location_check",
            "independent_evidence"}
# The objects inside a row and all their fields. Another name is refused here too: a cut-out that
# nobody subtracts must not travel along with the quantity.
INSIDE = {"geometry": {"points"}, "scale": {"viewport", "box", "resolved", "verified"},
          "scale.resolved": {"ratio", "read_from"}, "scale.verified": {"basis", "known_m", "points"},
          "native_readback": {"saved_pdf_sha256", "source_pdf_sha256", "native_markup_id", "measurement_type", "unit",
                              "quantity", "points"},
          "location_check": {"image_sha256", "on_intended_feature", "checked_by"},
          "independent_evidence": {"kind", "ref", "value"}}
SEVERAL = {"points", "box", "resolved", "verified"}  # of all these fields, the ones that hold more than a single value
# What an event rests on. A change in one of these fields makes a recorded status stale. MEASURED also
# rests on a second number that is already there: see digest().
PROPOSED_ON = (*IDENTITY, "geometry", "depth_m")
MEASURED_ON = (*PROPOSED_ON, "scale", "native_readback", "computed_quantity")
CHECKED_ON = (*MEASURED_ON, "location_check", "independent_evidence")
DECIDED_ON = (*CHECKED_ON, "bid_item_id")
RESTS_ON = {"AI_PROPOSED": PROPOSED_ON, "MEASURED": MEASURED_ON, "QA_CHECKED": CHECKED_ON,
            "ESTIMATOR_REVIEWED": DECIDED_ON, "APPROVED": DECIDED_ON, "REJECTED-REWORK": (*DECIDED_ON, "station")}
WITH_QUANTITY = ("MEASURED", "QA_CHECKED", "ESTIMATOR_REVIEWED", "APPROVED")
EVENT_KEYS = {"to", "at", "by", "geometry", "evidence", "previous"}
EVIDENCE_KINDS = ("printed_dimension", "schedule", "vector_geometry")
TOLERANCE = 0.01  # of the quantity: catches a print at 97 percent, allows for picking and rounding
RUN_TOLERANCE = 1  # metre: the most that a run may differ, however long it is (docs/method.md)
SAME_POINT = 0.05  # points; saved files round coordinates
ONE_SPOT = 1  # point, 0.35 mm on paper: closer than that, two symbols or two lines cannot be told apart
# Picking the two ends of a known length by hand is about half a point off in all. On less than 50 points
# that alone is more than the tolerance, so a shorter length tests nothing. A 25 m bar at 1:1000 has 71 points.
SHORTEST_KNOWN = 0.5 / TOLERANCE


def plain(value):
    """10.0 and 10 are one number, whichever program saved the file last."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [plain(item) for item in value]
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    return value


def fingerprint(value):
    return hashlib.sha256(json.dumps(plain(value), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def digest(row, status, second_number=True):
    """Digest of everything an event of this kind rests on; None for an unknown state.

    MEASURED needs no second number. But one that is there, and maybe contradicts the markup,
    must not go away again unnoticed.
    """
    if status not in RESTS_ON:
        return None
    fields, value = {key: row.get(key) for key in RESTS_ON[status]}, part(row, "independent_evidence").get("value")
    if status == "MEASURED" and second_number and value is not None:
        fields["second_number"] = value
    return fingerprint(fields)


def status_of(row):
    return row["events"][-1]["to"] if row["events"] else None


def part(row, key):
    value = row.get(key)
    return value if isinstance(value, dict) else {}


def points(geometry):
    """Points of a geometry, or an empty list if any of them is not a finite x, y pair."""
    found = geometry.get("points")
    ok = isinstance(found, list) and all(
        isinstance(p, list) and len(p) == 2 and all(
            isinstance(c, (int, float)) and not isinstance(c, bool) and abs(c) < 1e7 for c in p) for p in found)
    return found if ok else []


def same_path(a, b, within):
    """The same points, whichever end the path was drawn from."""
    return len(a) == len(b) and any(all(math.dist(p, q) <= within for p, q in zip(a, order)) for order in (b, b[::-1]))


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


def proposal_key(row):
    """One key for one intended measurement: source, sheet, plan row, kind and geometry decide it.

    The direction or the corner a shape was drawn from does not matter, nor does the markup id, which the
    PDF tool gives out only later. Compute it from the proposal and keep it: coordinates that come back from
    a saved file are rounded and can give another key.
    """
    kind = row.get("measurement_type")
    pts = [[round(c, 2) for c in p] for p in points(part(row, "geometry"))]
    if not pts:
        raise ValueError("no geometry; a proposal without points has no key")
    if kind == "Count":
        pts.sort()
    elif kind == "Length":
        pts = min(pts, pts[::-1])
    else:
        first = min(pts)
        pts = min(ring[i:] + ring[:i] for ring in (pts, pts[::-1]) for i, p in enumerate(ring) if p == first)
    fields = {key: row.get(key) for key in ("source_revision", "page_index", "page_label", "plan_id", "unit",
                                            "do_not_sum", "depth_m")}
    return fingerprint({**fields, "source_sha256": row["source_sha256"].lower(), "measurement_type": kind, "points": pts})


def differs(a, b, kind):
    """Compare with the reference b: a count exactly, anything else within the tolerance."""
    if kind == "Count":
        return a != b
    allowed = min(TOLERANCE * b, RUN_TOLERANCE if kind == "Length" else math.inf)
    return not abs(a - b) <= allowed < math.inf  # a number too large to compute agrees with nothing


def metres_per_point(row):
    """One point on paper, on the ground."""
    return part(row, "scale")["resolved"]["ratio"] * 0.0254 / 72


def drawn_twice(kind, pts):
    """Is a spot counted twice, or does more than the tolerance of a path lie on another part of it?

    The outline of an area may touch itself in the opposite direction: that is a
    cut-out reached over a bridge, and its area comes out right.
    """
    if kind == "Count":
        return any(math.dist(p, q) < ONE_SPOT for i, p in enumerate(pts) for q in pts[:i])
    steps = [(p, q) for p, q in zip(pts, pts[1:] if kind == "Length" else pts[1:] + pts[:1]) if p != q]
    steps.sort(key=lambda step: min(step[0][0], step[1][0]))  # from left to right, so far ones are not compared
    twice = 0
    for number, step in enumerate(steps, 1):
        reach = max(step[0][0], step[1][0]) + ONE_SPOT
        for other in steps[number:]:
            if min(other[0][0], other[1][0]) > reach:
                break
            (c, d), (a, b) = sorted((step, other), key=lambda ends: math.dist(*ends))  # the shorter one, on the longer
            length = math.dist(a, b)
            x, y = (b[0] - a[0]) / length, (b[1] - a[1]) / length
            start, end = ((p[0] - a[0]) * x + (p[1] - a[1]) * y for p in (c, d))
            beside = max(abs((p[1] - a[1]) * x - (p[0] - a[0]) * y) for p in (c, d))
            if beside < ONE_SPOT and (kind == "Length" or end > start):
                twice += max(0, min(length, max(start, end)) - max(0, min(start, end)))
    return twice > TOLERANCE * sum(math.dist(p, q) for p, q in steps)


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


def drawn_quantity(row):
    """The quantity that the geometry itself gives at the resolved ratio, or None."""
    kind, pts = row["measurement_type"], points(part(row, "geometry"))
    if kind == "Count":
        return len(pts) or None
    metres = metres_per_point(row)
    if kind == "Length":
        return sum(math.dist(p, q) for p, q in zip(pts, pts[1:])) * metres
    area = abs(sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(pts, pts[1:] + pts[:1]))) / 2 * metres * metres
    if kind == "Area":
        return area
    return area * row["depth_m"] if good_quantity(row.get("depth_m")) else None


def scale_problems(row):
    """SCALE_RESOLVED says which ratio is in use. SCALE_VERIFIED says that a known length comes out right with it here."""
    scale = part(row, "scale")
    resolved, verified, box = part(scale, "resolved"), part(scale, "verified"), scale.get("box")
    problems = []
    if not good_quantity(resolved.get("ratio")) or not good_text(resolved.get("read_from")):
        problems.append("SCALE_RESOLVED missing: the ratio and where it was read")
    known, ends, pts = verified.get("known_m"), points(verified), points(part(row, "geometry"))
    if not good_text(verified.get("basis")) or not good_quantity(known) or len(ends) != 2:
        problems.append("SCALE_VERIFIED missing: a known length, its two ends on the page, and the basis")
    elif letters(verified["basis"]) == letters(resolved.get("read_from")):
        problems.append("SCALE_VERIFIED missing: the ratio was compared with the place it was read from")
    elif row["measurement_type"] == "Length" and pts and same_path(ends, [pts[0], pts[-1]], ONE_SPOT):
        problems.append("SCALE_VERIFIED missing: the known length is the markup itself; "
                        "use another printed dimension or the scale bar")
    elif math.dist(*ends) < SHORTEST_KNOWN:
        problems.append(f"SCALE_VERIFIED missing: the known length is {math.dist(*ends):.1f} points on paper; "
                        f"under {SHORTEST_KNOWN:.0f} the picking alone can exceed the tolerance")
    elif not problems:
        measured = math.dist(*ends) * metres_per_point(row)
        if not abs(measured - known) <= TOLERANCE * known:
            problems.append(f"scale is wrong: a known {known} m measures {measured:.2f} m at 1:{resolved['ratio']}")
    corners = points({"points": [box[:2], box[2:]]}) if isinstance(box, list) and len(box) == 4 else []
    if not good_text(scale.get("viewport")) or not corners:
        problems.append("the viewport and the box in which the scale was tested are missing")
    else:
        problems += [f"{name} lies outside the box in which the scale was tested"
                     for name, spots in (("geometry", pts), ("the known length", ends))
                     if any(not corners[0][i] <= p[i] <= corners[1][i] for p in spots for i in (0, 1))]
    return problems


def two_ratios(rows):
    """{index: problem} for every row whose viewport, known by its name or its box, has another ratio in another row.

    Only rows that give a quantity: one that was sent back or is not summed may keep the ratio that was wrong.
    """
    viewports, problems = {}, {}
    for index, row in enumerate(rows):
        scale = part(row, "scale")
        ratio, box = part(scale, "resolved").get("ratio"), scale.get("box")
        if status_of(row) in WITH_QUANTITY and row["measurement_type"] != "Count" and not row["do_not_sum"] \
                and good_quantity(ratio):
            for known_by in filter(None, (letters(scale.get("viewport")), box and fingerprint(box))):
                viewports.setdefault((row["page_index"], known_by), []).append((ratio, index))
    for used in viewports.values():
        (low, one), (high, other) = min(used), max(used)
        if high > low * (1 + TOLERANCE):  # a scale that is set by hand is never quite the printed one
            text = (f"SCALE_VERIFIED missing: this viewport is 1:{low} in {rows[one]['markup_id']} "
                    f"and 1:{high} in {rows[other]['markup_id']}; send the wrong one back")
            problems.update((index, text) for _, index in used)
    return problems


def contradiction(row):
    """Both numbers if the markup and the independent evidence disagree. The tool does not choose."""
    unit, quantity, other = row["unit"], row.get("computed_quantity"), part(row, "independent_evidence").get("value")
    if good_quantity(quantity) and good_quantity(other) and differs(quantity, other, row["measurement_type"]):
        return [f"CHECK: independent evidence says {other} {unit}, the markup {quantity} {unit}; a person decides"]
    return []


def evidence_gaps(row, status):
    """What is missing or contradictory before this row can have this status."""
    if status not in WITH_QUANTITY:
        return []
    kind, unit, quantity = row["measurement_type"], row["unit"], row.get("computed_quantity")
    gaps = scale_problems(row) if kind != "Count" else []
    pts, saved = points(part(row, "geometry")), points(part(row, "native_readback"))
    if len(pts) < {"Count": 1, "Length": 2}.get(kind, 3):
        gaps.append("geometry of the markup missing")
    elif not same_path(pts, saved, SAME_POINT):
        gaps.append("geometry read back from the saved file is missing or is not the one recorded")
    if drawn_twice(kind, pts):
        gaps.append("one spot is counted twice" if kind == "Count" else "the path runs twice over the same stretch")
    if kind in ("Area", "Volume") and crosses_itself(pts):
        gaps.append("the outline crosses itself, so its parts count twice or cancel each other")
    gaps += receipt_problems(row)
    if not good_quantity(quantity):
        gaps.append("computed quantity missing")
    elif not gaps:
        drawn = drawn_quantity(row)
        if drawn is None or differs(quantity, drawn, kind):
            gaps.append(f"quantity {quantity} {unit} does not follow from its own geometry and scale"
                        + (f" ({drawn:.2f} {unit})" if drawn is not None else " (volume without depth_m)"))
    if status == "MEASURED":
        return gaps
    look, other = part(row, "location_check"), part(row, "independent_evidence")
    if look.get("on_intended_feature") is not True or not good_hash(look.get("image_sha256")) \
            or not good_text(look.get("checked_by")):
        gaps.append("no rendered image that somebody looked at and found on the intended feature")
    if other.get("kind") not in EVIDENCE_KINDS or not good_text(other.get("ref")) \
            or not good_quantity(other.get("value")):
        gaps.append(f"no independent evidence: kind ({', '.join(EVIDENCE_KINDS)}), ref and value")
    gaps += contradiction(row)
    if row["do_not_sum"]:
        gaps.append("QA-only markup (DO NOT SUM) cannot go beyond MEASURED")
    return gaps


def moment(text):
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None


def event_errors(events):
    """Check that a history is complete in itself: order, links, legal steps, named decisions."""
    if not isinstance(events, list):
        return ["events: expected a list"]
    errors, last = [], None
    for number, event in enumerate(events):
        where = f"events[{number}]: "
        if not isinstance(event, dict) or not EVENT_KEYS <= set(event) <= EVENT_KEYS | {"reason", "review"} \
                or event["to"] not in STATES:
            return errors + [where + "malformed or unknown state"]
        to, when, review = event["to"], moment(event["at"]), event.get("review")
        if event["previous"] != (fingerprint(last) if last else None):
            errors.append(where + "does not follow the event before it; the history was edited")
        if last is None:
            if to != "AI_PROPOSED":
                errors.append(where + "a history starts with AI_PROPOSED")
        else:
            errors += [where + text for text in check_transition(last["to"], to, "human" if review else "automation")]
        if not good_text(event["by"]) or when is None:
            errors.append(where + "by (who recorded it) and at (UTC, like 2026-12-23T20:00:00Z) are required")
        elif last and moment(last["at"]) and when < moment(last["at"]):
            errors.append(where + "is dated before the event it follows")
        elif when > datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1):  # a clock can be a little off
            errors.append(where + "is dated in the future")
        if not good_hash(event["evidence"]):
            errors.append(where + "evidence digest missing")
        if event["geometry"] is not None and set(part(event, "geometry")) != {"points"}:
            errors.append(where + "geometry: expected the points at that time, or null")
        if ("reason" in event or to == "REJECTED-REWORK") and not good_text(event.get("reason")):
            errors.append(where + "REJECTED-REWORK needs a reason, and a reason is text")
        if review is not None:
            errors += [where + text for text in review_errors(review, when, moment(last["at"]) if last else None)]
        last = event
    return errors


def review_errors(review, recorded, evidence_at):
    if not isinstance(review, dict) or set(review) != {"reviewer", "decision_ref", "decided_on"} \
            or not all(good_text(text) for text in review.values()):
        return ["a decision needs reviewer, decision_ref and decided_on"]
    try:
        decided = date.fromisoformat(review["decided_on"])
    except ValueError:
        return ["decided_on is not a date"]
    day = timedelta(days=1)  # a local evening can already be tomorrow in UTC
    if evidence_at and decided < evidence_at.date() - day:
        return ["the decision is older than the evidence it is about"]
    if recorded and decided > recorded.date() + day:
        return ["the decision is dated after it was recorded"]
    return []


def inside_errors(row):
    """Objects inside a row: each one absent or an object, without a field or a list that nobody reads."""
    errors = []
    for path, known in INSIDE.items():
        value = row
        for name in path.split("."):
            value = value.get(name) if isinstance(value, dict) else None
        if isinstance(value, dict):
            errors += [f"unknown field: {path}.{name}" for name in sorted(map(str, set(value) - known))]
            errors += [f"{path}.{name}: expected a single value" for name in sorted(known - SEVERAL)
                       if isinstance(value.get(name), (dict, list))]
        elif value is not None:
            errors.append(f"{path}: expected an object")
    return errors


def row_errors(row):
    """Structure of one row, including its history."""
    if not isinstance(row, dict):
        return ["expected an object"]
    if "status" in row:
        return ["status is not a field; it is the last event"]
    missing, unknown = {*IDENTITY, "events"} - set(row), set(row) - {*IDENTITY, "events"} - OPTIONAL
    if missing or unknown:
        return [f"{word} field: {name}" for word, names in (("missing", missing), ("unknown", unknown))
                for name in sorted(map(str, names))]
    errors = inside_errors(row) + [f"{key}: required text" for key in TEXT if not good_text(row[key])]
    errors += [f"{key}: required text without padding" for key in ("markup_id", "plan_id") if not good_id(row[key])]
    errors += [f"{key}: expected text" for key in REMARKS if not isinstance(row.get(key), (str, type(None)))]
    if not good_hash(row["source_sha256"]):
        errors.append("source_sha256: expected 64 hex digits")
    if type(row["page_index"]) is not int or row["page_index"] < 0:
        errors.append("page_index: expected a zero-based integer")
    kind = row["measurement_type"]
    if not isinstance(kind, str) or kind not in TYPES or row["unit"] != TYPES[kind]:
        errors.append("measurement_type and unit do not belong together: "
                      + ", ".join(f"{name} {unit}" for name, unit in TYPES.items()))
    if not isinstance(row["do_not_sum"], bool):
        errors.append("do_not_sum: expected true or false")
    elif row["do_not_sum"] != bool(not_summed(row["subject"])) \
            or (not row["do_not_sum"] and "QACHECK" in letters(row["subject"])):
        errors.append(f"do_not_sum and the label in the subject ({', '.join(NOT_SUMMED.values())}, or REFERENCE as the "
                      "first word) contradict each other")
    errors += [f"{key}: expected a number above zero" for key, value in (
        ("computed_quantity", row.get("computed_quantity")),
        ("independent_evidence.value", part(row, "independent_evidence").get("value")))
        if value is not None and not good_quantity(value)]
    if row.get("depth_m") is not None and not (kind == "Volume" and good_quantity(row["depth_m"])):
        errors.append("depth_m: a number above zero, and only for a volume")
    scale = part(row, "scale")
    if part(scale, "verified") and not part(scale, "resolved"):
        errors.append("scale is marked verified but not resolved")
    return errors + event_errors(row["events"])


def history_gaps(row):
    """Where the row no longer is what its events were recorded on, or still is what was sent back."""
    events, gaps = row["events"], []
    fits = [event["geometry"] == row.get("geometry")
            and event["evidence"] in (digest(row, event["to"]), digest(row, event["to"], second_number=False))
            for event in events]  # a second number that was added later is no change
    # A row may be corrected before or after it is sent back, so both events around that are compared.
    gaps += [f"the row is the same as when it was sent back: {event['reason']}" for number, event in enumerate(events)
             if event["to"] == "REJECTED-REWORK" and fits[number - 1] and fits[number]]
    for event, fit in zip(reversed(events), reversed(fits)):
        if event["to"] not in WITH_QUANTITY:
            break  # older steps were recorded on evidence that is gone; compare with an older register
        if not fit:
            gaps.append(f"evidence changed after {event['to']} was recorded; send the row back and measure again")
    return gaps


def sent_back(row):
    """[(reason, the points that were sent back)] for every time that no person has decided on that same geometry since.

    A decision on another line says nothing about the one that was sent back. A measured row can be corrected first and sent back then; what was sent back is the geometry that was measured.
    """
    found, last = [], None
    for event in row["events"]:
        if event["to"] in HUMAN_ONLY_STATES:
            found = [(reason, then) for reason, then in found if not lies_on(dict(row, geometry=event["geometry"]), then)]
        elif event["to"] == "REJECTED-REWORK":
            then = last if last["to"] in WITH_QUANTITY else event  # a proposal may change without a new event
            found.append((event["reason"], points(part(then, "geometry"))))
        last = event
    return found


def lies_on(row, then):
    """Is the geometry of the row the one of then, however it was drawn?"""
    pts, kind = points(part(row, "geometry")), row["measurement_type"]
    if not pts or not then:
        return False
    if kind == "Count":  # the order means nothing
        return len(pts) == len(then) and all(any(math.dist(p, q) <= ONE_SPOT for q in others)
                                             for spots, others in ((pts, then), (then, pts)) for p in spots)
    if same_path(pts, then, ONE_SPOT):
        return True
    # A fence around a yard starts at any corner. Both ends of a loop may lie one spot beside where they belong.
    loop = kind != "Length" or all(math.dist(way[0], way[-1]) <= 2 * ONE_SPOT for way in (pts, then))
    return same_shape(pts, then, loop, ONE_SPOT)


def not_moved(row):
    """Why the row was sent back, as long as its geometry is the one of then and no person has decided on it since."""
    return [f"sent back: {reason}; the geometry is still the one that was sent back, a person has to confirm it"
            for reason, then in sent_back(row) if lies_on(row, then)]


def row_gaps(row):
    status = status_of(row)
    if status is None:
        gaps = ["no event yet; record AI_PROPOSED"]
    elif status == "REJECTED-REWORK":
        gaps = [f"sent back: {row['events'][-1]['reason']}"]
    else:
        gaps = evidence_gaps(row, status) + history_gaps(row) + not_moved(row)
    return gaps + [text for text in contradiction(row) if text not in gaps]


def validate(register):
    """Return (structural errors, open points), worded like validate_evidence_register."""
    if not isinstance(register, dict) or register.get("schema_version") != VERSION:
        return ["schema_version: expected 2"], []
    rows, unknown = register.get("markups"), set(register) - {"schema_version", "markups"}
    if unknown:
        return [f"unknown field: {name}" for name in sorted(map(str, unknown))], []
    if not isinstance(rows, list):
        return ["markups: expected a list"], []
    errors, gaps, seen, source = [], [] if rows else ["register has no markup rows; nothing was checked"], set(), None
    for index, row in enumerate(rows):
        where = f"markups[{index}]: "
        problems = row_errors(row)
        if problems:
            errors += [where + text for text in problems]
            continue
        if row["markup_id"] in seen:
            errors.append(where + "duplicate markup id")
        seen.add(row["markup_id"])
        belongs_to = row["source_sha256"].lower(), row["source_revision"]
        source = source or belongs_to
        if belongs_to != source:
            errors.append(where + "another source PDF or revision than the rows above; a new revision starts a new register")
        gaps += [where + text for text in row_gaps(row)]
    if not errors:
        gaps += [f"markups[{index}]: {text}" for index, text in sorted(two_ratios(rows).items())]
    return errors, gaps


def changed_values(old, new, name=""):
    """Every value of the older copy that is another one or gone now. Something added is no change."""
    if isinstance(old, dict) and isinstance(new, dict):
        return [text for key in sorted(old) for text in changed_values(old[key], new.get(key), f"{name}.{key}".strip("."))]
    if old is None or plain(old) == plain(new):
        return []
    texts = [json.dumps(value, ensure_ascii=False) for value in (old, new)]
    return [f"{name} was {texts[0]}, now {texts[1]}" if len("".join(texts)) < 160 else f"{name} is another one now"]


def compare(older, newer):
    """Compare with an older copy: (rows and events that are gone, values that are not the same any more)."""
    places = {row["markup_id"]: index for index, row in enumerate(newer["markups"])}
    errors, gaps = [], [] if older["markups"] else ["older register: it has no markup rows; nothing was compared"]
    for old in older["markups"]:
        name, count = old["markup_id"], len(old["events"])
        if name not in places:
            errors.append(f"{name}: in the older register, gone from this one")
            continue
        row = newer["markups"][places[name]]
        if row["events"][:count] != old["events"]:
            errors.append(f"{name}: events of the older register were changed or removed")
        gaps += [f"markups[{places[name]}]: {text}" for text in changed_values(dict(old, events=None), row)]
    return errors, gaps


def check(register, older=None, source=None):
    """Report on every row. A quantity is given only for a row whose evidence is complete.

    older: an earlier copy of the register; source: (PDF path, revision in force).
    """
    errors, gaps = validate(register)
    if older is not None and not errors:
        errors = [f"older register: {text}" for text in validate(older)[0]]
        if not errors:
            errors, changed = compare(older, register)
            gaps += changed
    off_sheet = set()
    if source and not errors:
        from verify_source_register import verify_pdf_source  # needs PyMuPDF
        found = verify_pdf_source(register, *source)
        gaps += found["unresolved"]
        for match in found["matched"]:
            row, box = register["markups"][match["row"]], match["cropbox"]
            spots = points(part(row, "geometry")) + points(part(part(row, "scale"), "verified"))
            if any(not box[i] - SAME_POINT <= p[i] <= box[i + 2] + SAME_POINT for p in spots for i in (0, 1)):
                off_sheet.add(match["row"])
                gaps.append(f"markups[{match['row']}]: the markup or the known length of its scale lies off the sheet")
    rows, unconfirmed, clash = [], [], {} if errors else two_ratios(register["markups"])
    for index, row in enumerate([] if errors else register["markups"]):
        where, status = f"markups[{index}]: ", status_of(row)
        complete = status in WITH_QUANTITY and not any(gap.startswith(where) for gap in gaps)
        needs_scale = row["measurement_type"] != "Count"
        scale = scale_problems(row) if needs_scale else []
        rows.append({"markup_id": row["markup_id"], "plan_id": row["plan_id"], "status": status,
                     "scale_resolved": not any("RESOLVED" in text for text in scale) if needs_scale else None,
                     "scale_verified": not scale and index not in off_sheet and index not in clash if needs_scale else None,
                     "do_not_sum": row["do_not_sum"], "unit": row["unit"],
                     "location_checked_by": part(row, "location_check").get("checked_by"),
                     "measured_quantity": row["computed_quantity"] if complete and not row["do_not_sum"] else None})
        if status in HUMAN_ONLY_STATES:
            review = row["events"][-1]["review"]
            unconfirmed.append(f"{where}{status} is what the file says {review['reviewer']} decided "
                               f"({review['decision_ref']}); confirm it with that person")
    return {"schema_version": VERSION, "result": "MALFORMED" if errors else
            "REVIEW_REQUIRED" if gaps or unconfirmed else "RECORDED",
            "rows": rows, "errors": errors, "open": gaps, "unconfirmed_decisions": unconfirmed,
            "reviewer_authenticated": False, "native_receipt_authenticated": False,
            "warning": "NOT APPROVED / NOT FOR BID"}


def add_event(row, to, by, at, reason=None, review=None):
    """Return a copy of the row with one more event, or raise ValueError with every reason against it."""
    problems = row_errors(row)
    if not problems:
        row = copy.deepcopy(row)
        event = {"to": to, "at": at, "by": by, "geometry": copy.deepcopy(row.get("geometry")),
                 "evidence": digest(row, to) if isinstance(to, str) else None,
                 "previous": fingerprint(row["events"][-1]) if row["events"] else None}
        event.update({key: value for key, value in (("reason", reason), ("review", review)) if value is not None})
        row["events"].append(event)
        problems = event_errors(row["events"])
        if not problems and to != "REJECTED-REWORK":
            problems = evidence_gaps(row, to) + history_gaps(row)
    if problems:
        raise ValueError(f"{row.get('markup_id') if isinstance(row, dict) else 'row'}: " + "; ".join(problems))
    return row


def typed_again(reference: str, purpose: str) -> bool:
    """Not proof of identity, only a stop for scripts: a decision is typed at a terminal."""
    try:
        return sys.stdin.isatty() and input(f"Type {reference} again to {purpose}: ") == reference
    except EOFError:  # NUL counts as a terminal on Windows and ends at once
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    look = commands.add_parser("check", help="report every row and what is still open")
    look.add_argument("register")
    look.add_argument("--since", help="an older copy of the register: every value of it that changed or is gone is shown")
    look.add_argument("--pdf", help="the source PDF, to compare hash, page and page label")
    look.add_argument("--revision", help="the revision in force, needed with --pdf")
    write = commands.add_parser("event", help="record a status change in a new file")
    write.add_argument("register")
    write.add_argument("--markup", nargs="+", required=True)
    write.add_argument("--to", required=True, choices=STATES)
    write.add_argument("--by", required=True, help="who records this")
    write.add_argument("--out", required=True, help="new file; the register given is never changed")
    write.add_argument("--reason", help="why a row is sent back")
    for name in ("reviewer", "decision-ref", "decided-on"):
        write.add_argument("--" + name, help="only for a decision made by a person")
    args = parser.parse_args(argv)
    utf8_output()
    try:
        register = load_json(args.register)
        if args.command == "check":
            if bool(args.pdf) != bool(args.revision):
                raise ValueError("--pdf and --revision belong together")
            report = check(register, load_json(args.since) if args.since is not None else None,
                           (args.pdf, args.revision) if args.pdf is not None else None)
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return {"RECORDED": 0, "REVIEW_REQUIRED": 1}.get(report["result"], 2)

        errors = validate(register)[0]
        if errors:
            raise ValueError("; ".join(errors))
        review = {"reviewer": args.reviewer, "decision_ref": args.decision_ref, "decided_on": args.decided_on}
        review = review if any(review.values()) else None
        ids = [row["markup_id"] for row in register["markups"]]
        for name in args.markup:
            if name not in ids:
                raise ValueError(f"{name}: no such markup in the register")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for name in dict.fromkeys(args.markup):
            place = ids.index(name)
            register["markups"][place] = add_event(register["markups"][place], args.to, args.by, now,
                                                   args.reason, review)
        clash = {ids[index]: text for index, text in two_ratios(register["markups"]).items() if ids[index] in args.markup}
        if clash:
            raise ValueError("; ".join(f"{name}: {text}" for name, text in clash.items()))
        if review:
            if not typed_again(args.decision_ref, f"record {args.to}"):
                raise ValueError("a person's decision is typed at a terminal; nothing was recorded")
        text = (json.dumps(register, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        with open(args.out, "xb") as target:
            target.write(text)
    except (OSError, UnicodeError, ValueError, RuntimeError, ImportError) as exc:
        print(f"REFUSED: {exc}")
        return 2
    print(f"{args.to} recorded for {len(set(args.markup))} markup(s) in {args.out}"
          + ("; the reviewer's identity is NOT verified" if review else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
