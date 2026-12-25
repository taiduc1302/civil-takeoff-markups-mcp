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

The segments of one drawing object follow each other as the file says, up to where the pen was lifted. From there, and from one object to the next, two lines are joined where two free ends of the same style (colour, width, dashes, layer, opacity) meet within 0.05 pt and no third line of that style touches the place.

Refused, each with a list of the lines nearby, their style and the reason:

- no line through the points, or more than one: a duplicate on top, a parallel existing service, a leader, the edge of a restoration area, a curve and its chord. A point between can decide it;
- a line that fits while another one lies nearer to one of the points, or while other lines, of one style or several, run along it for half of the way. They may be the wanted line, drawn in pieces because a lateral joins there or because its dashes are separate strokes;
- a line that fits while others that touch each other, of whatever style, come past all points as well, for example between the same two manholes. A point between can decide it. Lines of two styles that touch only at the side do not count here if one of them runs on beyond the first or the last point: a main and a property line pass both ends of a lateral, and the next lateral joins them;
- a way that would have to turn at a branch or change its style;
- a line that fits, but is not the only way: other lines, in one piece or several, leave it at one place and come back to it at another, and one of them that touches it has its style. The others may have another one, as in a main that changes its width at a lateral. The drawing program may have written either way as one stroke, so that decides nothing. A point between the two places decides, if only the wanted way passes it. Lines touch where an end or a corner of one lies on the other, within 0.05 pt; elsewhere they only cross. A line within the tolerance of the first or the last point counts as touching the chosen one there. A way may change its style where two lines meet end to end or run on along each other, and once where one of them ends or turns at the side of the other. If it does that more than once, as over two laterals and the property line they end on, it is not followed. If one of the lines runs on beyond the place where it touches the chosen one, that is a second time: such a way is listed and not refused. What goes on behind the first or the last point in the wanted line itself does not count as touching it there. The lines of a hatch are not followed to the side of another line either: three or more straight ones of one other style and direction that end on the wanted line. A way that begins with one of them, for example to the very corner of a patch, is listed and not refused. A closed outline of up to 20 pt, such as the diamond of a valve or a basin with one side on the line, is taken for a symbol, and so are several that touch each other. If nothing else hangs on them, they are neither refused nor listed. If the main runs on there or a lead joins, they are not either: between two places at one symbol there is no other way, as long as the wanted line stays inside it between them;
- a closed outline, a line that comes past one of the points twice, and one that runs back over itself;
- a line that is transparent, cut off by a clip or by the page, only the edge of a filled area, blank near one of its ends, or blank for more than 72 pt. A shorter blank, such as a label, is allowed and listed under `covered`;
- a page that is a scan or a flattened picture. There is no geometry to read in it. Measure by hand in the PDF tool;
- a damaged file, or a page that could not be read completely. The missing part may hold the wanted line or a second one.

A refusal also names the layers that are switched off and counts the saved markups, because neither is read. `other_ways` in the result lists lines that leave the chosen one and come back to it, with both places. Where they touch it they have another style, run on beyond the place or belong to a hatch, or a point that was given lies between the two places, so they do not stop it. One of them may still be the way you meant. `lines` and `length_pt` count everything that hangs together there, side branches too.

A curve becomes short lines that stay within 0.02 pt of it. `curves_shorten_by_at_most_pt` is a limit for the length that this loses.

## Views and scales

One sheet can carry a plan at 1:500, a detail at 1:50 and a profile with two scales. `--views` takes a list of views; each is the `scale` object of the register plus the page and the SHA-256 of the PDF on which the scale was read and tested. A new issue of the sheet has another SHA-256: read and test its scale again. See [examples/views_synthetic.json](../examples/views_synthetic.json).

A length is given only if the whole line lies in exactly one view, that view passes the scale test of the register, and nothing printed speaks against it. Otherwise `length_m` is `null` and `blocked` has every reason:

- views of another file, also only one of them, unless the list has a view of that name and page for this file too: a detail that nobody renewed may still lie there. Then no view, two views, or a line that leaves its view;
- a scale that is not resolved or not verified, or a known length that comes out wrong;
- `NTS` or `NOT TO SCALE` in the view or within 72 pt of it, also over several lines, a printed ratio other than the given one, two different ratios as in a profile (also in a short form such as `1:500/100`, `1:500 & 100`, `1"=40'/4'` or `1"=40'/4`; a date, a year, `3 OF 5`, a number that no scale has, such as the sheet number in `1:500 | 101`, or one more than a hundred times apart is none, but the sheet number in `1:100/2` or `1:500 | 100` cannot be told from one), a ratio that is said to be the one across or the one up (`1:500H/100V`, `HORIZ. 1:500`, `1:500 @ A1 (H)`, `HORIZONTAL SCALE` alone; `HORIZ. & VERT. 1:500` is one scale for both, and in `HORIZONTAL CONTROL PLAN 1:500` the word belongs to the plan), a note about exaggeration, or a scale note that the tool cannot read;
- no scale printed at this view, and elsewhere on the sheet only other scales, a note about a profile (two scales, one direction, exaggeration), or an `NTS` while the given ratio is printed nowhere. It may be the note of this view. If it belongs to another one, list that view too. A note belongs to the view it stands at, unless it prints another ratio than that view has: then it speaks against every view without a note of its own.

`printed_scale` says where the sheet prints the given ratio: at this view, elsewhere on the sheet, only at another view, or nowhere. With "nowhere on the sheet" the length rests on the known length alone.

`1:3` can also be a slope. A ratio below 1:50 is listed as "maybe a slope" and blocks nothing only if its text is a word such as slope, batter or taper, alone or with words such as max, typ, side, of or a percentage. `TAPERED INLET 1:20` is the title of a detail. A ratio steeper than 1:5 right beside the word, as in `DITCH SIDE SLOPES 1:3`, `SLOPE OF 1:3` or `1:3 BACKSLOPE TO DITCH`, is a slope whatever else the text says, unless it has a word such as detail, section or scale. A detail with the title `CUT SLOPE` and the scale 1:2 would be taken for one. Every other ratio, and every `1/2" = 1'-0"`, counts as a scale.

**The known length is typed in.** The tool checks that it fits the ratio. It does not check that a scale bar or a dimension is drawn between its two points; `basis` says what a person has to look at.

The length is computed from the drawing. It is a preview, not a measurement, and `proposed_row()` leaves it out: a new register row gets the geometry, the scale if nothing speaks against it, and a placeholder id. It can be recorded as `AI_PROPOSED` and cannot become `MEASURED` without a readback from the PDF tool.

## Tested, and not tested

`tests/test_target_paths.py` writes drawings as PDF operators, saves them and reads them back. The expected values are the numbers in those operators, the printed stations of the synthetic sheet, the points of the markups that the PDF tool saved in `examples/synthetic_sheet_marked.pdf`, and a separate integration for the curves. Rotated, cropped and shifted pages are covered, in all 36 combinations.

Not tested: any real drawing. How often real CAD exports hit one of the refusals is unknown.

## Limits

- **A wrong line that shows and fits the points is accepted.** The texts nearby and the preview are there for a person to notice it.
- **A profile without a printed note.** If it is given as an ordinary view and its scale is tested along the stations only, a sloping line gets a wrong length. The same goes for text that was exported as outlines: the tool then finds no scale notes. `printed_scale_agrees` is `false` in both cases, unless the title block gives the tested ratio without a word about the other direction. It is also `true`, and the length wrong, if the second scale is printed as a bare number that has no word for its direction and does not stand behind `/`, `\`, `|`, `&`, `+` or `AND`, as in `1:500, 100`, or if the word for the direction is a text of its own without the word scale.
- **An inset inside a plan.** The boxes of two views must not overlap under the line, so a detail in the middle of a plan can only be left out: its printed scale blocks the plan. Draw the box of the plan around it, or measure by hand.
- **A page with more than 300,000 lines and shapes** is refused. `--max-items` allows up to 1,000,000; that takes minutes and some GB of memory.
- **Dashes that the CAD program wrote as separate short lines** are not joined, nor is a line that is broken at a symbol. Give the ends of the pieces, or measure by hand. If another line leads from the same start to the same end by another way, it is taken, and the broken one stands only under `not_taken`.
- **A hatch of which only one or two lines end on the wanted line** cannot be told from a way. Beside another line in the style of the wanted one that ends on it, such as the edge of a side street, it is refused. Give a point between the last of them and that line. The same goes for a hatch in the style of the wanted line.
- **Lines that almost touch** are not followed as another way: a gap of more than 0.05 pt ends it, except within the tolerance of the first and the last point.
- **Lines only.** No areas, no closed outlines, no line that was exported as a thin filled shape.
- A white line under or over another one counts as a second line. A covered line with new paint right on top of it, such as a hatch, is not noticed, as in the [reader](vector-readback.md).
- A page with a `UserUnit` is refused. A line longer than 20,000 pt is refused even if a part of it shows.
