# Markup register, version 2

The record of every markup, kept outside the PDF. The markup tool may replace the comment of a measurement with its own text, so nothing that has to survive can live there.

Start with the example, [examples/markup_register_synthetic.json](../examples/markup_register_synthetic.json). It holds two runs of the synthetic sheet, and every value in it comes from the PDFs in `examples/`:

```bash
python tools/markup_register.py check examples/markup_register_synthetic.json --pdf examples/synthetic_sheet.pdf --revision A
```

Run `S-M2` is `QA_CHECKED` with 66.00 m. Run `S-M1` stays at `MEASURED`: the tool gave 73.40 m, the schedule prints 75.0 m, and the register does not accept the next step while the two disagree.

## What changed since version 1

| | Version 1 | Version 2 |
|---|---|---|
| Status | a field that anyone can type | the last entry of an event list |
| Scale | two yes/no fields and a text | the ratio and where it was read; separately, a known length measured in the same viewport |
| Readback | yes or no | saved file, markup id, type, quantity and points |
| Evidence changes later | nobody notices | the status is stale until the row is sent back and measured again |

Version 1 files can still be read with `tools/validate_evidence_register.py`. New registers use version 2.

## A row

One register file belongs to one source PDF and revision. A new revision starts a new file, and the old one is kept.

Always there:

| Field | Content |
|---|---|
| `source_sha256`, `page_index`, `markup_id` | Together they identify the markup: hash of the untouched source PDF, page counted from zero, the id the PDF tool gave it |
| `source_revision`, `page_label` | Revision of the drawing; label of the page in the PDF, or its number if it has none |
| `plan_id`, `subject` | See the [traceability contract](traceability-contract.md) |
| `measurement_type`, `unit` | `Length` m, `Area` m2, `Volume` m3, `Count` ea |
| `do_not_sum` | `true` for check geometry only, together with `QA CHECK - DO NOT SUM` in the subject |
| `events` | The history. A new row starts with `[]` |

Added as the evidence appears:

| Field | Content |
|---|---|
| `geometry` | `points` of the markup. Geometry, readback and box use the same page coordinates, in points |
| `scale` | `resolved`: `ratio` (500 for 1:500) and `read_from`. `verified`: `basis`, `known_m`, `measured_m`. `viewport` and `box`: where on the sheet that was tested |
| `computed_quantity`, `depth_m` | The quantity from the tool; the depth, for a volume only |
| `native_readback` | From the saved file: `saved_pdf_sha256`, `source_pdf_sha256`, `native_markup_id`, `measurement_type`, `unit`, `quantity`, `points` |
| `location_check` | `image_sha256` of the rendered markup, `on_intended_feature`, `checked_by` |
| `independent_evidence` | `kind` (`printed_dimension`, `schedule` or `vector_geometry`), `ref`, `value` |
| `bid_item_id`, `station`, `created_by`, `note` | Optional |

A field with any other name is refused, so a typing error cannot hide a missing value.

## What each status needs

| Status | Needs |
|---|---|
| `AI_PROPOSED` | The row itself |
| `MEASURED` | The same geometry, type and quantity read back from a saved file that is not the source, and a quantity that follows from that geometry within 1 percent. For a length, area or volume also a resolved **and** verified scale, with the markup inside the box where the scale was tested |
| `QA_CHECKED` | Also a rendered image that somebody looked at, and independent evidence that agrees within 1 percent (for a count, exactly). Never for a `DO NOT SUM` row |
| `ESTIMATOR_REVIEWED`, `APPROVED` | Also a person's decision: reviewer, reference and date |
| `REJECTED-REWORK` | A reason. Possible from every state; after `APPROVED` only by a person |

`SCALE_RESOLVED` and `SCALE_VERIFIED` are different statements. The first says which ratio is in use. The second says that somebody measured a known length at this spot and got it right.

## Commands

```bash
# record a step for one or more markups; the result goes to a new file, the old one is never changed
python tools/markup_register.py event register-1.json --markup ID1 ID2 --to MEASURED --by agent --out register-2.json

# report every row; with --since, nothing recorded in the older file may have changed or gone
python tools/markup_register.py check register-2.json --since register-1.json
```

If one of the markups in an `event` call lacks evidence, nothing is recorded for any of them.

`check` exits with 0 if every row has the evidence for its status, 1 if something is open or rests on a person's decision, and 2 if the file is malformed or its history does not hold together.

## What it cannot show

- **Who wrote it.** The register is a text file. Names in it are not proof, `reviewer_authenticated` is always `false`, and no quantity is ever reported as approved. The `event` command takes a person's decision only at a terminal and asks for the reference again. That stops a script, not a person who edits the file.
- **A rewritten history.** Changing an old event breaks the link to the next one. Cutting off the end, or rewriting everything consistently, leaves no trace in the file itself. Keep the older files and use `--since`.
- **That the readback came from Revu.** Whoever writes the row fills it in. Binding it to a real session is [#5](https://github.com/taiduc1302/civil-takeoff-markups-mcp/issues/5).
- **That the markup is on the right feature.** Somebody has to look at the image.
- **Some shapes.** Cut-outs, arcs and different scales in x and y do not fit one list of points and one ratio, so such a markup stays at `AI_PROPOSED`. Split the area, or follow the arc with short lines. The area of an outline that crosses itself is wrong here and can be equally wrong in the tool.
- **Double counting.** Two markups over the same line are not detected. That belongs to [#6](https://github.com/taiduc1302/civil-takeoff-markups-mcp/issues/6), as does the quantity preview, which still reads version 1 only.
