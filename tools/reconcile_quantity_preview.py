#!/usr/bin/env python3
"""Deterministic, fail-closed synthetic quantity preview; NEVER a BAX handoff.

External metadata are not authenticated native readback or human approval.
The algorithm never permits partial totals if any non-QA line is unresolved.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from collections import defaultdict

from validate_evidence_register import load_json, utf8_output, validate

HASH = re.compile(r"[a-fA-F0-9]{64}\Z")
TYPES = {"Length": "m", "Area": "m2", "Volume": "m3", "Count": "ea"}
ELIGIBLE_FOR_PREVIEW = {"QA_CHECKED", "ESTIMATOR_REVIEWED", "APPROVED"}
# Words in a subject that say a markup is no quantity, as letters() writes them; do_not_sum has to say so too.
NOT_SUMMED = {"DONOTSUM": "DO NOT SUM", "NOTCOUNTED": "NOT COUNTED", "SUPERSEDED": "SUPERSEDED"}
REFERENCE = re.compile(r"[\W_]*REFERENCE(?![^\W_])", re.I)  # as the first word only; later it is part of a description


def good_hash(value):
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def good_text(value):
    return isinstance(value, str) and bool(value.strip())


def good_id(value):
    """Text without padding: "L-1 " and "L-1" would otherwise be two markups."""
    return good_text(value) and value == value.strip()


def letters(value):
    """Upper-case letters and digits only, so spacing or punctuation cannot hide a label."""
    return re.sub(r"[\W_]+", "", value).upper() if isinstance(value, str) else ""


def not_summed(subject):
    """The label in this subject that says the markup is no quantity, or None."""
    if isinstance(subject, str) and REFERENCE.match(subject):
        return "REFERENCE"
    return next((shown for plain, shown in NOT_SUMMED.items() if plain in letters(subject)), None)


def good_quantity(value):
    """Finite and above zero: a measured line of zero length was not measured."""
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0
    except (OverflowError, TypeError, ValueError):
        return False


def same_hash(a, b):
    return good_hash(a) and good_hash(b) and a.lower() == b.lower()


def receipt_problems(row):
    """Reasons why the structured saved readback does not support this row."""
    receipt = row.get("native_readback")
    if not isinstance(receipt, dict):
        return ["structured saved native readback absent"]
    problems = []
    if not good_hash(receipt.get("saved_pdf_sha256")):
        problems.append("native receipt has no saved-file hash")
    elif same_hash(receipt["saved_pdf_sha256"], row.get("source_sha256")):
        problems.append("native receipt names the untouched source as the saved file")
    # A circle drawn as a count marker has no native measurement type to report.
    if receipt.get("measurement_type") != row.get("measurement_type"):
        problems.append("native receipt does not show a native measurement of this type")
    quantity, read = row.get("computed_quantity"), receipt.get("quantity")
    if (receipt.get("native_markup_id") != row.get("markup_id")
            or not same_hash(receipt.get("source_pdf_sha256"), row.get("source_sha256"))
            or receipt.get("unit") != row.get("unit")
            or not good_quantity(read)
            or (good_quantity(quantity) and not math.isclose(float(read), float(quantity), rel_tol=1e-9, abs_tol=1e-6))):
        problems.append("native receipt fields/quantity mismatch")
    return problems


def preview_quantities(register, source_control):
    """Return preview totals only if EVERY non-QA row survives all offline gates.

    No status or result here is authorization for commercial output. One active
    source PDF/revision per preview; multi-source reconciliation is a separate task.
    """
    if not isinstance(register, dict) or register.get("schema_version") != 1 or not isinstance(register.get("markups"), list):
        raise ValueError("expected v1 evidence register with markups array")
    if not isinstance(source_control, dict) or not good_hash(source_control.get("sha256")) or not good_text(source_control.get("revision")):
        raise ValueError("controlled source hash and revision required")
    rows = register["markups"]
    # The register contract comes first: structure, duplicates, scale, location,
    # independent evidence and human decisions are judged there, not twice.
    structural, gaps = validate(register)
    errors, excluded = list(structural), []
    seen, spellings, saved_files = set(), {}, set()
    buckets = defaultdict(list)
    units_by_item = defaultdict(set)
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue  # already reported as a structural error
        label = f"row {idx} ({row.get('markup_id', 'no-id')})"
        says = not_summed(row.get("subject"))
        if row.get("do_not_sum") is True:
            excluded.append(f"{label}: {says or 'do_not_sum'} excluded")
            continue
        prefix = f"markups[{idx}]: "
        problems = [gap[len(prefix):] for gap in gaps if gap.startswith(prefix)]
        if not isinstance(row.get("do_not_sum"), bool):
            problems.append("do_not_sum must be explicit boolean")
        elif says or "QACHECK" in letters(row.get("subject")):  # the words can also be part of a real quantity
            problems.append(f"subject says {says or 'QA CHECK'} but do_not_sum is false")
        if not isinstance(row.get("subject", ""), str):
            problems.append("subject must be text; a label inside anything else would go unread")
        # One native markup is one contribution, whatever plan row or page it is
        # listed under: the same line under two plan ids is still one length.
        markup_id = row.get("markup_id")
        if not good_id(markup_id) or not good_id(row.get("plan_id")):
            problems.append("missing or padded contribution identity")
        elif markup_id in seen:
            problems.append("duplicate contribution")
        else:
            seen.add(markup_id)
        if not same_hash(row.get("source_sha256"), source_control["sha256"]) or row.get("source_revision") != source_control["revision"]:
            problems.append("stale or mismatched source revision/hash")
        if not isinstance(row.get("status"), str) or row["status"] not in ELIGIBLE_FOR_PREVIEW:
            problems.append("not QA_CHECKED or recorded human review")
        kind, unit = row.get("measurement_type"), row.get("unit")
        if not isinstance(kind, str) or kind not in TYPES or TYPES[kind] != unit:
            problems.append("incompatible measurement type/unit")
        bid_item = row.get("bid_item_id")
        if not good_text(bid_item):
            problems.append("bid-item mapping unresolved")
        elif spellings.setdefault(" ".join(bid_item.split()).casefold(), bid_item) != bid_item:
            problems.append("bid-item mapping unresolved: the same item is spelled another way elsewhere")
        quantity = row.get("computed_quantity")
        if not good_quantity(quantity):
            problems.append("invalid computed quantity")
        problems += receipt_problems(row)
        if problems:
            errors.append(f"{label}: " + "; ".join(problems))
            continue
        units_by_item[bid_item].add(unit)
        buckets[bid_item].append((unit, float(quantity), str(row["markup_id"])))
        saved_files.add(row["native_readback"]["saved_pdf_sha256"].lower())
    for item, units in units_by_item.items():
        if len(units) != 1:
            errors.append(f"bid item {item}: mixed units {sorted(units)}")
    if len(saved_files) > 1:
        errors.append(f"receipts come from {len(saved_files)} different saved files; read every markup back from one")
    if not errors and not buckets:
        errors.append("no contributing rows; there is nothing to total")
    totals = []
    if not errors:
        for item in sorted(buckets):
            values = buckets[item]
            totals.append({"bid_item_id": item, "unit": values[0][0],
                           "quantity": round(math.fsum(v[1] for v in values), 6),
                           "source_markup_ids": sorted(v[2] for v in values)})
    canonical = json.dumps({"register": register, "source_control": source_control}, sort_keys=True, separators=(",", ":"), allow_nan=True)
    return {"schema_version": 1, "source_register_digest": hashlib.sha256(canonical.encode()).hexdigest(),
            "result": "BLOCKED" if errors else "PREVIEW_ONLY", "preview_totals": totals,
            "unresolved": errors, "excluded": excluded,
            "partial_totals_released": False, "native_receipt_authenticated": False,
            "human_review_authenticated": False, "commercial_handoff_authorized": False,
            "warning": "NOT FOR BID / NOT BAX / NOT APPROVED"}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    utf8_output()
    if len(argv) != 2:
        print("Usage: python tools/reconcile_quantity_preview.py register.json current_source.json")
        return 2
    try:
        report = preview_quantities(load_json(argv[0]), load_json(argv[1]))
        print(json.dumps(report, indent=2))
        return 1 if report["result"] == "BLOCKED" else 0
    except (OSError, ValueError, TypeError) as exc:
        print(f"INVALID: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
