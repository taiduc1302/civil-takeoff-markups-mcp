# Quantity reconciliation: preview only, not BAX or approved estimate

Date: 2026-11-17 | Issue #6 | Offline partial milestone only

## Problem

Even a plausible list of quantities cannot be totaled when it includes stale drawing revisions, duplicate markups, mixed units, QA-only geometry, unsupported measurement intentions, unverified scale/feature evidence or incomplete native saved-readback. A silently partial total is worse than a visible refusal.

## Implementation

New tools/reconcile_quantity_preview.py returns a deterministic JSON **NOT FOR BID** preview from a synthetic external evidence register plus a *declared* current single-source PDF hash/revision. Uses no Bluebeam/Open PDF Studio runtime and NEVER authorizes a commercial update.

Acceptance rules:
- Every non-QA row must match declared current PDF hash and revision; status at least QA_CHECKED in the provided register; length/area/volume/count unit matches its type; scale and independent visual evidence fields present.
- Every row requires stable plan + markup ID, bid-item mapping, finite numeric quantity above zero, and a structured native receipt with matching ID/source/quantity/units and a saved-output SHA.
- An old boolean native_readback=true does not count.
- Duplicated contributions, mixed units under one bid item, missing mapping, stale revisions or one invalid non-QA row block the ENTIRE preview. No partial totals.
- Rows with do_not_sum=true are explicitly listed in excluded, never added. A subject that says DO NOT SUM, QA CHECK, NOT COUNTED or SUPERSEDED, or that starts with REFERENCE, blocks beside do_not_sum=false: the words can also belong to a real quantity ("fittings not counted").
- A matching paper receipt and a human_review name are NOT authenticated evidence. Results always explicitly set native_receipt_authenticated=false, human_review_authenticated=false and commercial_handoff_authorized=false. Never auto-approve, print a ready-for-bid verdict or update BAX.

## Run

    python -m unittest discover -s tests -p test_quantity_preview.py -v
    python tools/reconcile_quantity_preview.py synthetic_register.json synthetic_current_source.json

Current source JSON has keys: sha256 (64 hex digits), revision (nonempty string). The register is schema_version=1 and uses docs/evidence-register-v1.md fields plus bid_item_id, do_not_sum, and a structured native_readback object (saved_pdf_sha256, source_pdf_sha256, native_markup_id, measurement_type, unit, quantity). measurement_type is the type the host reported for the saved markup; a drawn circle has none, so it cannot stand in for a Count. All values in tests are synthetic; **do not copy proprietary drawings/codebooks into this repository**.

## Test evidence

Linux / Python 3.13, 11 local offline tests PASS, 0 FAIL. Covered positive preview aggregation, QA-only exclusion, stale hash/revision, duplicate ID, unmapped bid item, mixed units, insufficient location evidence, boolean-only receipt, forged APPROVED metadata, NaN/Inf/negative numbers, inconsistent numeric receipt and malformed identity/flags without crashing.

This is not a full end-to-end test on the exact GitHub tree. The container cannot resolve GitHub to clone the repo, so the complete repository regression remains NOT RUN. No Windows/Revu/OPS/HeavyBid native tests, no cost data or actual approved human signatures.

## Update 2026-12-23: full suite on the exact branch

Windows 11, Python 3.14.6, `python -m unittest discover -s tests -v`:

- `97a1738ed`, the head described above: 62 run, OK. This closes the gap stated in the previous paragraph.
- after the fixes below: 74 run, OK.

The preview is now a second gate behind the version 1 register validator: a register the validator rejects, or a contributing row with an evidence gap, is not totalled. The original test rows were not valid version 1 rows.

Defects found by trying to get a wrong total released, each fixed with a regression test:

- One native markup listed under two plan ids was counted twice. A markup id now contributes once.
- An `APPROVED` or `ESTIMATOR_REVIEWED` row without any recorded human decision was totalled.
- QA-only rows were counted when the label was written with a double space, an underscore, or only as `QA CHECK`.
- A trailing space or another letter case split one bid item in two, which also hid mixed units; padded markup ids hid a duplicate.
- A zero quantity, a count without a native count behind it, a "saved" file identical to the source, and receipts from different saved files were accepted.
- An empty or QA-only register returned `PREVIEW_ONLY`, exit 0. It now blocks.

A second AI session that had not written the code reviewed it the same day and found three more, each fixed with a regression test:

- A file that gives `do_not_sum` twice, first true and then false, turned 99 m of check geometry into quantity: JSON keeps the last value. A key given twice is now refused in both input files, exit 2.
- A label inside a `subject` that is not text (a list, an object) went unread and the row was added. Such a row now blocks.
- A markup relabelled `NOT COUNTED` or `SUPERSEDED`, as `docs/field-lessons.md` advises, was still added.

A third AI session found that the first fix of the last point dropped a real quantity: a pipe of 40 m whose subject only mentions "fittings not counted" was left out, and the total said 10 m instead of 50. The label and `do_not_sum` now have to agree. One without the flag blocks the preview, and a person or agent corrects the row. The same review found that `REFERENCE - counted on sheet ...`, which `docs/field-lessons.md` advises for copies on other sheets, was still added. It is a label now, as the first word only.

Known gap: two different markups drawn over the same line are two contributions here, because a version 1 row carries no geometry.

## Follow-up

Complete #3 source verification and #4 independent line targeting, #5 real native versioned readback, #6 actual A/B/C lineage and governed BAX reconcile, and #7 operator UX. This tool deliberately does not produce an importable BAX or executable price update.
