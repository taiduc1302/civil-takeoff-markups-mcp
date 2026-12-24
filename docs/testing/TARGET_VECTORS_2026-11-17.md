# Conservative vector feature selection / preview (issue #4)

Date: 2026-11-17. Status: offline synthetic proof, NOT native takeoff, NOT engineering/scale/semantic approval.

## Why

Existing tools/vector_readback.py reads actual saved PDF vector objects. It intentionally cannot decide which nearby object (leader, existing pipe, proposed pipe, curb line) is intended. This new narrow layer never guesses: the estimator's **two explicit source anchors** must match exactly ONE line within a tightly bounded tolerance. Zero or multiple matches fail closed.

## What changed

- tools/target_vectors.py calls the existing read-only vector reader in its CLI, selects only literal line segments using both endpoints (orientation-independent), and hashes the selected geometry with source hash/page.
- Refuses wrong/ambiguous/overlapping lines, coordinate-frame mismatch, invalid anchors and tolerance >5 PDF points.
- Can render a red **PNG preview** by applying a temporary in-memory PyMuPDF line annotation. It never saves/modifies the original PDF. Output must be a new PNG.
- All outputs explicitly keep status AI_PROPOSED, feature_targeting_verified=false, visual_location_checked=false, scale_verified=false and quantity_eligible_for_handoff=false. This is NOT a native Bluebeam/Open PDF Studio measurement.

## Reproduction

    python -m unittest discover -s tests -p test_target_vectors.py -v
    python tools/target_vectors.py SYNTHETIC_SOURCE.pdf 0 20 20 120 20 --tolerance 1 --preview-png /tmp/new_synthetic_overlay.png

Coordinates are PyMuPDF unrotated, Y-down PDF points. Paths from Bluebeam's MCP write grammar or Open PDF Studio app points must NOT be silently substituted. A manual point selection alone is not proof that the correct design feature has been selected.

## Test evidence

Linux / Python 3.13 / PyMuPDF 1.26.7: 6 PASS, 0 FAIL. Test PDF was generated and saved with two competing horizontal line features. Tested unique reverse-order selection, zero candidate, duplicate/ambiguous candidate refusal, nonfinite endpoints, invalid coordinate frame/tolerance, PNG generation with exact source-byte integrity, changed hash refusal and rotated-page preview still pending QA.

Full exact-branch repository suite NOT RUN because GitHub shell clone could not resolve the host in this environment. No Windows, Revu native, Open PDF Studio native, Bluebeam BAX or estimator acceptance was performed.

## Update 2026-12-23: full suite on the exact branch

Windows 11, Python 3.14.6, PyMuPDF 1.28.0, `python -m unittest discover -s tests -v`:

- `83176fcd6`, the head described above: 57 run, OK. This closes the gap stated in the previous paragraph.
- after the fixes below: 66 run, OK.

Defects found by trying to get a wrong line accepted, each fixed with a regression test:

- With a short anchor, a line drawn across it was accepted: both of its ends lay within the tolerance. The tolerance may now be at most a tenth of the anchor length.
- A line outside the CropBox was accepted. It is in the file but never on the sheet, and the preview then showed no overlay at all. Both ends must now be inside `visible_rect`, a new field of the reader's report in the coordinates of the vectors.
- An edge of a closed rectangle, quad or curve between the same ends did not count as ambiguity, because such a shape is stored as one item. It now blocks the selection.
- The preview drew whatever coordinates the selection record carried. It now reads the PDF again and draws only the line that was hashed at selection.
- The rotated-page test read its geometry from the unrotated file. The overlay is now compared with the drawn line by pixels for four rotations, with and without a crop and a moved MediaBox (16 combinations); it was already correct in all of them.
- `vector_readback.py` reported the CropBox with y measured from the top. MediaBox and CropBox are now both as stored in the file.

A second AI session that had not written the code reviewed it the same day and found that a line that never shows on the sheet was still selected: clipped away in part or as a whole, transparent, or not drawn at all. Such lines, and white ones on white paper, are now marked by the reader and refused here. Checking that fix turned up one more: on a PDF with saved markups the reader took their outlines and captions for lines and text of the sheet, so a markup could be selected as evidence for itself. Saved markups are now left out.

A third AI session then looked at the fixes and found ways around two of them. A line with its last 70 of 100 pt painted over was selected in full, and so was a transparent one that lies on a visible line. A stroke painted with a pattern anywhere on the page could make up for a clip that is missing from PyMuPDF's list, and a line that was cut off passed again. A line now has to show near both of its ends, a transparent one is always refused, and both kinds of clip are counted. Two smaller points went with it: a long dashed line could be taken for blank, and text that does not show was not marked.

On `examples/synthetic_sheet.pdf` (589 lines, 38 other vector items) the proposed duct is selected, and its length agrees with the scale and the bend station printed on the sheet to within 0.01 m. An anchor placed midway between the duct and the curb is refused.

Limits that remain: the reader does not report colour or line type, so an existing utility drawn like a proposed one is a valid candidate. A line counts as shown when a quarter of it does, and a quarter of its last 10 pt at either end, because a label may cover the middle and a symbol the very tip; in a dashed line only the dashes count. A covered line that lies on a hatch or a filled area is not noticed. Lines inside a polygonal viewport, and all lines on a page with a soft mask or an empty clip, are refused, because the reader cannot tell what a clip leaves of them there. How often that happens on real CAD exports has not been measured. Page boxes are in user units; the vectors already include a page's `/UserUnit`.

## Remaining issue #4 acceptance

- Extract and join polylines, curves, rectangles and boundaries, not just individual two-point strokes.
- CAD viewports/multi-scale, nonzero CropBox, rotation coordinate transforms, dimension checks and correct feature semantics need independent tests.
- Add UI overlay with human visual review evidence and explicit feature classifications (proposed / existing / leader / restoration).
- Scanned or flattened PDFs require manual GUI fallback. Never assert perfect vector semantics or automatically promote to QA_CHECKED.
