# Choosing a whole line from the drawing

`tools/target_paths.py` takes one line out of a saved vector PDF: several segments, curves, or a stretch of a longer line. `tools/target_vectors.py` does the same for a single straight line.

A person says which line, by giving points on it. The tool reads the exact geometry, or refuses and shows what else is there. It does not know what a line means.

```bash
# every line within 20 pt of a point, with style, length and the texts beside it
python tools/target_paths.py examples/synthetic_sheet.pdf --near "870,1048" --list

# run S-M2 of the synthetic sheet: from station 0+084.00 over the bend to 0+150.00, a part of the dashed duct line
python tools/target_paths.py examples/synthetic_sheet.pdf --near "686.22,1024 1054.41,1084.78" --part \
    --views examples/views_synthetic.json --preview-png preview.png
# exits 0: length_m 65.9996; the stations printed on the sheet give 66.00 m
```

The preview shows the chosen line in red and the lines that pass the same points in orange. Somebody has to look at it.

## Points and frames

The first point is the start, the last one the end, and points between them say which way to go. Each may lie up to `--tolerance` off the line (1 pt; at most 5, and at most a tenth of the distance between two points). The result says how far off each one was. Without `--part` the first and the last point have to be the ends of the line. With it, the stretch between them is taken, and a point within the tolerance of an end means that end.

Everything is in PDF user space: points, y counted up, as in the [register](markup-register-v2.md). `tools/vector_readback.py` counts y down from the top of the visible page; `--frame reader` accepts that. If the points fit a line only in the other frame, the refusal says so. If they happen to lie on *another* line there, nobody notices, except whoever looks at the preview. Write `--near="-50,20 ..."` with the equals sign if the first number is negative.

## What is joined, and what is refused

The segments of one drawing object follow each other as the file says. Two objects are joined where two free ends of the same style (colour, width, dashes, layer) meet within 0.05 pt and no third line of that style touches the place.

Refused, each with a list of the lines nearby, their style and the reason:

- no line through the points, or more than one: a duplicate on top, a parallel existing service, a leader, the edge of a restoration area, a curve and its chord. A point between can decide it;
- a way that would have to turn at a branch or change its style;
- a closed outline, a line that comes past one of the points twice, and one that runs back over itself;
- a line that is transparent, cut off by a clip or by the page, only the edge of a filled area, blank near one of its ends, or blank for more than 72 pt. A shorter blank, such as a label, is allowed and listed under `covered`;
- a page that is a scan or a flattened picture. There is no geometry to read in it. Measure by hand in the PDF tool.

A curve becomes short lines that stay within 0.02 pt of it. `curves_shorten_by_at_most_pt` is a limit for the length that this loses.

## Views and scales

One sheet can carry a plan at 1:500, a detail at 1:50 and a profile with two scales. `--views` takes a list of views; each is the `scale` object of the register plus its page. See [examples/views_synthetic.json](../examples/views_synthetic.json).

A length is given only if the whole line lies in exactly one view, that view passes the scale test of the register, and nothing printed speaks against it. Otherwise `length_m` is `null` and `blocked` has every reason:

- no view, two views, or a line that leaves its view;
- a scale that is not resolved or not verified, or a known length that comes out wrong;
- `NTS` or `NOT TO SCALE` in the view or within 72 pt of it, a printed ratio other than the given one, two different ratios as in a profile, or a scale note that the tool cannot read;
- no scale printed at this view, and only other scales elsewhere on the sheet.

`1:3` can also be a slope. A ratio counts as a scale if the text says "scale", if the text is nothing but the ratio, or from 1:50 on. The others are listed as "maybe a slope" and block nothing.

The length is computed from the drawing. It is a preview, not a measurement, and `proposed_row()` leaves it out: a new register row gets the geometry, the scale if nothing speaks against it, and a placeholder id. It can be recorded as `AI_PROPOSED` and cannot become `MEASURED` without a readback from the PDF tool.

## Tested, and not tested

`tests/test_target_paths.py` writes drawings as PDF operators, saves them and reads them back. The expected values are the numbers in those operators, the printed stations of the synthetic sheet, the points of the markups that the PDF tool saved in `examples/synthetic_sheet_marked.pdf`, and a separate integration for the curves. Rotated, cropped and shifted pages are covered, in all 36 combinations.

Not tested: any real drawing. How often real CAD exports hit one of the refusals is unknown.

## Limits

- **A wrong line that shows and fits the points is accepted.** The texts nearby and the preview are there for a person to notice it.
- **A profile without a printed note.** If it is given as an ordinary view and its scale is tested along the stations only, a sloping line gets a wrong length. The same goes for text that was exported as outlines: the tool then finds no scale notes. `printed_scale_agrees` is `false` in both cases.
- **Dashes that the CAD program wrote as separate short lines** are not joined, nor is a line that is broken at a symbol. Give the ends of the pieces, or measure by hand.
- **Lines only.** No areas, no closed outlines, no line that was exported as a thin filled shape.
- A white line under or over another one counts as a second line. A covered line with new paint right on top of it, such as a hatch, is not noticed, as in the [reader](vector-readback.md).
- A page with a `UserUnit` is refused. A line longer than 20,000 pt is refused even if a part of it shows.
