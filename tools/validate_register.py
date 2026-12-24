#!/usr/bin/env python3
"""
Read an OLD Bluebeam markup Comment string (compatibility only).

A Comment is no place for the record: the host overwrites it with the measured
value. The record is the external register, see tools/markup_register.py and
docs/traceability-contract.md. This reads strings that were written before it.

Usage:
    python tools/validate_register.py --legacy-comment "PLAN_ID=S-M1;SHEET=C-101;SOURCE=SYN-U-0002 rev A;BIDITEM=33.01;STA=0+005.00-0+078.40;STATUS=MEASURED;SCALE_VERIFIED=Y (page-level);CREATED_BY=MCP;NOTE=reconciled against printed schedule"

Exits 0 if the string is complete and unambiguous, which is not evidence for any
of it; exits 1 and lists the problems otherwise; exits 2 without --legacy-comment.

This script is deliberately dependency-free (stdlib only) so it can run in
any environment (any agent sandbox or CI) without a
package install step.
"""
import re
import sys

from validate_evidence_register import utf8_output

REQUIRED_FIELDS = [
    "PLAN_ID",
    "SHEET",
    "SOURCE",
    "BIDITEM",
    "STA",
    "STATUS",
    "SCALE_VERIFIED",
    "CREATED_BY",
]

LEGAL_STATES = {
    "AI_PROPOSED",
    "MEASURED",
    "QA_CHECKED",
    "ESTIMATOR_REVIEWED",
    "APPROVED",
    "REJECTED-REWORK",
}

LEGAL_CREATED_BY = {"MCP", "GUI"}

# States that a string may name only when its scale was verified, and states that
# rest on a person's decision, which a string cannot show at all.
NEEDS_SCALE = {"MEASURED", "QA_CHECKED"}
NEEDS_PERSON = {"ESTIMATOR_REVIEWED", "APPROVED"}


def parse_comment(comment: str) -> dict:
    """Parse a `KEY=value;KEY=value;...` comment string into a dict.

    Values are allowed to contain '=' (e.g. a NOTE with an equation in it);
    only the first '=' in each ';'-separated segment is treated as the
    delimiter. Trailing/leading whitespace around keys/values is stripped.
    """
    fields = {}
    for segment in comment.split(";"):
        segment = segment.strip()
        if not segment:
            continue
        if "=" not in segment:
            continue
        key, _, value = segment.partition("=")
        fields[key.strip().upper()] = value.strip()
    return fields


def validate(comment: str) -> list:
    """Return a list of human-readable problems; empty list means valid."""
    problems = []
    fields = parse_comment(comment)

    segments = [segment for segment in comment.split(";") if segment.strip()]
    keys = [segment.partition("=")[0].strip().upper() for segment in segments if "=" in segment]
    for key in sorted({key for key in keys if keys.count(key) > 1}):
        problems.append(f"{key} is given more than once")
    if len(keys) != len(segments):
        problems.append("text without KEY= between two semicolons")

    for req in REQUIRED_FIELDS:
        if req not in fields or fields[req] == "":
            problems.append(f"missing or empty required field: {req}")

    status = fields.get("STATUS", "")
    if status and status not in LEGAL_STATES:
        problems.append(
            f"STATUS '{status}' is not a legal state - must be one of {sorted(LEGAL_STATES)}"
        )

    created_by = fields.get("CREATED_BY", "")
    if created_by and created_by not in LEGAL_CREATED_BY:
        problems.append(
            f"CREATED_BY '{created_by}' must be one of {sorted(LEGAL_CREATED_BY)}"
        )

    scale_verified = fields.get("SCALE_VERIFIED", "")
    answer = re.match(r"(Y|YES|N|NO)(?![A-Z0-9])", scale_verified.upper())
    if scale_verified and not answer:
        problems.append(
            f"SCALE_VERIFIED '{scale_verified}' should start with Y or N (with a basis, e.g. 'Y (page-level)')"
        )
    if answer and answer.group(1).startswith("N") and status in NEEDS_SCALE:
        problems.append(f"STATUS {status} but the scale is not verified; only a count may do without one, "
                        "and a string cannot show that it is a count")
    if status in NEEDS_PERSON:
        problems.append(f"STATUS {status} is a person's decision; a comment string cannot show it")

    return problems


def main() -> int:
    utf8_output()
    if len(sys.argv) != 3 or sys.argv[1] != "--legacy-comment":
        print(__doc__)
        return 2

    comment = sys.argv[2]
    problems = validate(comment)

    if not problems:
        print("COMPLETE (legacy comment string). This is not evidence; the external register is the record.")
        return 0

    print("INVALID")
    for p in problems:
        print(f"  - {p}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
