# Markup register, version 2

The record of every markup, kept outside the PDF. The markup tool may replace the comment of a measurement with its own text, so nothing that has to survive can live there.

Start with the example, [examples/markup_register_synthetic.json](../examples/markup_register_synthetic.json). It holds two runs of the synthetic sheet, and every value in it comes from the PDFs in `examples/`:

```bash
python tools/markup_register.py check examples/markup_register_synthetic.json --pdf examples/synthetic_sheet.pdf --revision A
# exits 1: S-M1 is open
```

Run `S-M2` is `QA_CHECKED` with 66.00 m. Run `S-M1` stays at `MEASURED` and is open: the tool gave 73.40 m, the schedule prints 75.0 m. The report shows `CHECK` with both numbers and no measured quantity for this run, and the register does not accept the next step while the two disagree.

## What changed since version 1

| | Version 1 | Version 2 |
|---|---|---|
| Status | a field | the last entry of an event list, where every step names what it rests on |
| Scale | two yes/no fields and a text | the ratio and where it was read; separately, the two ends of a known length, which is measured with that ratio at every check |
| Readback | yes or no | saved file, markup id, type, quantity and points |
| Evidence changes later | nobody notices | from `MEASURED` on, the status is stale until the row is sent back and measured again |

Version 1 files can still be read with `tools/validate_evidence_register.py`. New registers use version 2.

## A row

One register file belongs to one source PDF and revision; a row that names another one is refused. A new revision starts a new file, and the old one is kept. `tools/revision_lineage.py` keeps them in order ([notes](revision-lineage.md)).

Always there:

| Field | Content |
|---|---|
| `source_sha256`, `source_revision` | Hash of the untouched source PDF; revision of the drawing. The same in every row |
| `markup_id` | The id the PDF tool gave the markup. Each one only once in a file |
| `page_index`, `page_label` | Page counted from zero; label of the page in the PDF, or its number if it has none |
| `plan_id`, `subject` | See the [traceability contract](traceability-contract.md) |
| `measurement_type`, `unit` | `Length` m, `Area` m2, `Volume` m3, `Count` ea |
| `do_not_sum` | `true` for a markup that is not a quantity. The subject has to say so too: `QA CHECK - DO NOT SUM`, `NOT COUNTED`, `SUPERSEDED`, or `REFERENCE` as its first word. One without the other is refused |
| `events` | The history. A new row starts with `[]` |

Added as the evidence appears:

| Field | Content |
|---|---|
| `geometry` | `points` of the markup |
| `scale` | `resolved`: `ratio` (500 for 1:500) and `read_from`. `verified`: `basis`, `known_m` and `points`, the two ends of that known length. `viewport` and `box`: where on the sheet that was tested |
| `computed_quantity`, `depth_m` | The quantity from the tool; the depth, for a volume only |
| `native_readback` | From the saved file: `saved_pdf_sha256`, `source_pdf_sha256`, `native_markup_id`, `measurement_type`, `unit`, `quantity`, `points` |
| `location_check` | `image_sha256` of the rendered markup, `on_intended_feature`, `checked_by` |
| `independent_evidence` | `kind` (`printed_dimension`, `schedule` or `vector_geometry`), `ref`, `value` |
| `bid_item_id`, `station`, `created_by`, `note` | Optional, text only. The tool does not judge what they say |

All coordinates are PDF user space, as in the markups of the file: points, y up. `tools/vector_readback.py` counts y down from the top of the visible page; on a page that starts at 0, 0 the other value is `page height - y`.

A field with any other name is refused, in the row and in every object inside it, and so is a list or an object where one value belongs. A typing error cannot hide a missing value, and there is no field for a cut-out that nobody subtracts.

## What each status needs

| Status | Needs |
|---|---|
| `AI_PROPOSED` | The row itself |
| `MEASURED` | The same geometry, type and quantity read back from a saved file that is not the source, and a quantity that agrees with that geometry. No spot counted twice, no path that runs over itself. For a length, area or volume also a resolved **and** verified scale, with the markup and the known length inside the box where the scale was tested, and the same ratio in every row of that viewport |
| `QA_CHECKED` | Also a rendered image that somebody looked at, and independent evidence that agrees. Never for a `do_not_sum` row |
| `ESTIMATOR_REVIEWED`, `APPROVED` | Also a person's decision: reviewer, reference and date |
| `REJECTED-REWORK` | A reason. Possible from every state; after `APPROVED` only by a person. The row is open until something in it has changed and it is recorded again. If its geometry is still the one that was sent back, from whichever end, or for a closed line from whichever corner, and with whatever extra clicks it was drawn, and for a count in whatever order, it stays open, with the reason, until a person's decision on that geometry is recorded; one on another line does not settle it |

Two quantities agree if they differ by no more than 1 percent, and for a length by no more than one metre. Counts have to be equal. If the independent evidence says something else, the row is open at **every** status, with `CHECK` and both numbers. Taking that number out or exchanging it after `MEASURED` was recorded makes the status stale. Once a person has decided, the evidence that the decision rests on takes the place of the other one. The row is sent back with the reason, measured again, and stays open until that decision is recorded.

`SCALE_RESOLVED` and `SCALE_VERIFIED` are different statements. The first says which ratio is in use. The second says that a known length at this spot comes out right with this ratio, within 1 percent. It is not a field: the tool computes it from the two ends, so another ratio needs another test.

The known length is a printed dimension or the scale bar, not the markup itself: with its own ends and its own length, a markup comes out right at every ratio. It is at least 50 pt long on paper. Picking its two ends by hand is about half a point off in all, and on a shorter length that alone is more than 1 percent. A 25 m scale bar at 1:1000 has 71 pt. If two rows give different ratios for one viewport, known by its name or its box, every row of that viewport is open until the wrong one is sent back.

Every event stores the geometry of that moment and a digest of the evidence it was recorded on. If the evidence has changed since the row was last `MEASURED`, or since any step after that, the row is open and shows no quantity. A proposal can still change without a word.

`location_checked_by` in the report names who looked at the image. An agent that looked can take a row to `QA_CHECKED`. That is not a person's review.

## Commands

```bash
# record a step for one or more markups; the result goes to a new file, the old one is never changed
python tools/markup_register.py event register-1.json --markup ID1 ID2 --to MEASURED --by agent --out register-2.json

# report every row; with --since also every value of the older file that has changed or is gone.
# An older file without rows is an open point: nothing was compared
python tools/markup_register.py check register-2.json --since register-1.json
```

If one of the markups in an `event` call lacks evidence, nothing is recorded for any of them.

`check` exits with 0 if every row has the evidence for its status, 1 if something is open or rests on a person's decision, and 2 if the file is malformed or its history does not hold together. A measured quantity is shown only for a row about which nothing is open.

## What it cannot show

- **Whether it is true, and who wrote it.** The register is a text file. The check finds the mistakes of an honest person or agent in a hurry; false values that somebody types into it pass. Names in it are not proof, `reviewer_authenticated` is always `false`, and no quantity is ever reported as approved. The `event` command takes a person's decision only at a terminal and asks for the reference again. That stops a simple script, not a program that opens a terminal of its own, and not a person who edits the file.
- **A rewritten history.** Changing an old event breaks the link to the next one. Cutting off the end, or rewriting everything consistently, leaves no trace in the file itself. Neither does a second number that is taken out before the row is measured, or that came and went after its last step. Keep the older files and use `--since`.
- **That the readback came from Revu.** Whoever writes the row fills it in. Binding it to a real session is [#5](https://github.com/taiduc1302/civil-takeoff-markups-mcp/issues/5).
- **That the known length is real.** Its length, its two ends and the basis are typed in. The tool computes whether they fit the ratio and, with `--pdf`, whether they are on the sheet. It does not compare them with the drawing.
- **That the second number is independent.** `vector_geometry` proves nothing for a markup that was placed from the same vectors.
- **That the markup is on the right feature.** Somebody has to look at the image. If a row is sent back and the same wrong line is drawn again more than 1 pt beside the first one, or longer or shorter, or a count with one symbol more or less, that is another geometry to the tool.
- **Some shapes.** Arcs, cut-outs and different scales in x and y do not fit one list of points and one ratio. Follow an arc with short lines. Split an area with a cut-out, or lead its outline to the cut-out, round it the other way and back along the same line. The area of an outline that crosses itself is wrong here and can be equally wrong in the tool, so such a row does not become `MEASURED`.
- **All double counting.** Two clicks on one symbol, or a path that runs back over itself, are noticed when they are less than 1 pt apart, and 1 percent of a path is let through. Two markups over the same line, and one markup listed twice under an id in capitals and in small letters, are not noticed here. `tools/quantity_export.py` looks for both before it adds anything up ([notes](revision-lineage.md)).
