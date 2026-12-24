#!/usr/bin/env python3
"""Put proposals into a version 2 register, each one once (offline).

    python tools/register_proposals.py proposals.json --by NAME [--register register-1.json] [--out register-2.json]

Without --out this is a dry run: it shows what would be added and writes nothing.
proposals.json: {"schema_version": 2, "proposals": [...]}, rows as in docs/markup-register-v2.md but without a
quantity, a readback, a look at the image or events. A row without markup_id gets a provisional one that starts
with PROPOSAL-; the id of the real markup takes its place when it is there.

The same proposal a second time changes nothing. The same plan id with another geometry, or with another value in
any field, is a conflict: it is shown, and then nothing at all is written. The result is always a new file, and it
appears under its name only when it is complete.

It cannot tell whether a proposal lies on the right feature, or whether one plan row should have been two.

Exit codes: 0 added or already there, 1 conflict, 2 malformed or refused.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from markup_register import (SAME_POINT, VERSION, add_event, changed_values, part, points, proposal_key, same_path,
                             validate)
from validate_evidence_register import load_json, utf8_output

NOT_YET = {"computed_quantity", "native_readback", "location_check"}  # a proposal has none of this
OWN_WORDS = ("markup_id", "geometry", "note", "created_by")  # may differ between a proposal and the row it became


def write_new(path, text):
    """Write a new file that appears under its name only when it is complete. An existing file is never touched."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path.name} already exists; every step writes a new file")
    handle, part_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".part", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as target:
            target.write(text.encode("utf-8"))
            target.flush()
            os.fsync(target.fileno())
        try:
            os.link(part_name, path)  # refuses an existing name on every system; a rename does not
        except FileExistsError:
            raise
        except OSError:  # a drive without links
            if path.exists():
                raise FileExistsError(f"{path.name} already exists; every step writes a new file") from None
            os.rename(part_name, path)
    finally:
        if os.path.exists(part_name):
            os.unlink(part_name)


def json_name(path):
    """The name for a new file. The steps after this one look at *.json only and would not see another ending."""
    if path and Path(path).suffix != ".json":
        raise ValueError(f"{Path(path).name}: the name of the new file must end in .json")
    return path


def as_text(value):
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def same_shape(kind, a, b, within=SAME_POINT):
    """The same spots or the same path, from whichever end, corner or direction it was drawn."""
    if len(a) != len(b) or not a:
        return False
    if kind == "Length":
        return same_path(a, b, within)
    if kind == "Count":
        left = list(b)
        for spot in a:
            near = min(left, key=lambda other: math.dist(spot, other))
            if math.dist(spot, near) > within:
                return False
            left.remove(near)
        return True
    return any(all(math.dist(p, q) <= within for p, q in zip(a, ring[i:] + ring[:i]))
               for ring in (b, b[::-1]) for i, corner in enumerate(ring) if math.dist(a[0], corner) <= within)


def proposal_errors(proposal):
    """A proposal says what is to be measured. Anything that sounds like a result is refused."""
    if not isinstance(proposal, dict):
        return ["expected an object"]
    errors = [f"a proposal has no {name}" for name in sorted(NOT_YET & set(proposal)) if proposal[name] is not None]
    if proposal.get("events"):
        errors.append("a proposal has no events; its history starts in the register")
    if not isinstance(proposal.get("source_sha256"), str) or not points(part(proposal, "geometry")):
        errors.append("source_sha256 and the points of the geometry are needed")
    return errors


def new_row(proposal, by, at):
    """The proposal as a register row with its first event, or ValueError."""
    row = {key: copy.deepcopy(value) for key, value in proposal.items() if key not in NOT_YET}
    if row.get("markup_id") is None:
        row["markup_id"] = "PROPOSAL-" + proposal_key(row)[:16]
    row["events"] = []
    return add_event(row, "AI_PROPOSED", by, at)


def plan_name(row):
    """S-M1 and s-m1 are one plan row."""
    return " ".join(str(row.get("plan_id")).split()).casefold()


def disagreement(proposal, row):
    """Why this row is not the one that the proposal made, or an empty list if it is."""
    what = ("measurement_type", "unit", "do_not_sum", "page_index", "page_label", "depth_m")
    shape = [part(item, "geometry").get("points") for item in (proposal, row)]
    texts = [] if same_shape(row["measurement_type"], *map(points, (part(proposal, "geometry"), part(row, "geometry")))) \
        else [f"geometry is another one: {len(shape[0] or [])} points proposed, {len(shape[1] or [])} in the register"]
    asked = {key: value for key, value in proposal.items() if key not in OWN_WORDS and key != "events"}
    asked["source_sha256"] = asked["source_sha256"].lower()
    texts += changed_values(asked, dict(row, source_sha256=row["source_sha256"].lower()))
    return sorted(texts, key=lambda text: not text.startswith(("geometry", *what)))


def add_proposals(register, proposals, by, at):
    """Return (register, report). With a conflict the register comes back as it was.

    register may be None for a new one. report: result ADDED, NOTHING_TO_ADD or CONFLICT, and the plan ids
    under added, unchanged and conflicts, with notes for a person.
    """
    register = copy.deepcopy(register) if register is not None else {"schema_version": VERSION, "markups": []}
    errors = validate(register)[0]
    if not isinstance(proposals, list) or not proposals:
        errors.append("proposals: expected a list with at least one row")
        proposals = []
    errors += [f"proposals[{number}]: {text}" for number, proposal in enumerate(proposals)
               for text in proposal_errors(proposal)]
    if errors:
        raise ValueError("; ".join(errors))
    before, rows = copy.deepcopy(register), register["markups"]
    report = {"result": "NOTHING_TO_ADD", "added": [], "unchanged": [], "conflicts": [], "notes": []}
    for number, proposal in enumerate(proposals):
        row = new_row(proposal, by, at)
        twins = [other for other in rows if plan_name(other) == plan_name(row)]
        against = [disagreement(proposal, other) for other in twins]
        if [] in against:
            report["unchanged"].append(row["plan_id"])
        elif twins:
            report["conflicts"] += [f"proposals[{number}]: {row['plan_id']} is already in the register as "
                                    f"{other['markup_id']}; proposal against register: {'; '.join(texts)}"
                                    for other, texts in zip(twins, against)]
        else:
            report["notes"] += [f"{row['plan_id']} has the same geometry as {other['plan_id']}" for other in rows
                                if other["page_index"] == row["page_index"]
                                and other["measurement_type"] == row["measurement_type"]
                                and same_shape(row["measurement_type"], points(part(row, "geometry")),
                                               points(part(other, "geometry")))]
            rows.append(row)
            report["added"].append(row["plan_id"])
    errors = validate(register)[0]  # one source, no id twice
    if errors:
        raise ValueError("; ".join(errors))
    if report["conflicts"]:
        report.update(result="CONFLICT", added=[])
        return before, report
    if report["added"]:
        report["result"] = "ADDED"
        return register, report
    return before, report


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_proposals(path):
    data = load_json(path)
    if not isinstance(data, dict) or data.get("schema_version") != VERSION or set(data) != {"schema_version", "proposals"}:
        raise ValueError('expected {"schema_version": 2, "proposals": [...]}')
    return data["proposals"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("proposals")
    parser.add_argument("--register", help="the register so far; without it a new one is started")
    parser.add_argument("--by", required=True, help="who records this")
    parser.add_argument("--out", help="new file for the register; without it nothing is written")
    args = parser.parse_args(argv)
    utf8_output()
    try:
        json_name(args.out)
        register, report = add_proposals(load_json(args.register) if args.register else None,
                                         load_proposals(args.proposals), args.by, now())
        report["written_to"] = None
        if report["result"] == "ADDED" and args.out:
            write_new(args.out, as_text(register))
            report["written_to"] = Path(args.out).name
        print(as_text(report), end="")
        return 1 if report["result"] == "CONFLICT" else 0
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        print(f"REFUSED: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
