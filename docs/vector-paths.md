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

If something speaks against that line, and more than two points were given and all lie within 0.2 pt of one line, that line is taken as it is and the other one becomes a doubt. A PDF tool that snaps to the drawing gives such points, so use them if you can.

Everything is in PDF user space: points, y counted up, as in the [register](markup-register-v2.md). `tools/vector_readback.py` counts y down from the top of the visible page; `--frame reader` accepts that. If the points fit a line only in the other frame, the refusal says so. If they happen to lie on *another* line there, nobody notices, except whoever looks at the preview. Write `--near="-50,20 ..."` with the equals sign if the first number is negative.

## What is joined

The segments of one drawing object follow each other as the file says, up to where the pen was lifted. From there, and from one object to the next, two lines are joined where two free ends of the same style (colour, width, dashes, layer, opacity) meet within 0.05 pt and no third line of that style touches the place.

- **A strip of filled triangles counts as its middle line, if the triangles are outlined too** (`B` in the file). CAD programs store a pavement marking that way, and other lines with a width of their own. A strip that is only filled (`f`) is refused as the edge of a filled area, with or without a point between. The strip is up to 10 pt wide, at least three times as long, about as wide everywhere, and its triangles stand in one drawing object. `filled_width_pt` gives the width.
- **What the file draws several times counts once**: in one style and place, and also where two lines nowhere lie more than 0.1 pt apart. The one on top is taken, `runs_along` names the others.
- **If no line fits in one piece, it is put together from lines of one style.** The way goes straight on, within 5 degrees, where more of them meet; only if that does not lead to the next point may it turn there by up to 50 degrees. It also goes straight on over a gap of up to 25 pt, such as a letter, a symbol or the space between two dashes, and the gap counts in the length. At a point that you give it may turn into any line of its style that begins there, also from the side of a longer one. A way between two points that is longer than 1.6 times the straight distance and 20 pt more is not taken. A way ends where it first comes to the last point: if the stroke then draws the circle of a manhole and comes back, that does not count. Because the line goes on there, this needs `--part`.

## What is refused

Each refusal has a list of the lines nearby, their style and the reason:

- no line through the points. If a way was begun, the refusal names up to three places where it ended, how far before the next point, and why. If the wanted line turns there, give that place as a point;
- more than one line or way through the points, if their lengths differ by more than 0.5 %. The refusal gives the lengths. A point between can decide it;
- **with only a start and an end, everything under Doubts.** A point between turns such a refusal into an answer with a doubt. What stops the line in any case is said first;
- a closed outline, unless you ask for a part of it and give a point between, which says which way round;
- a line that comes past one of the points twice, and one that runs back over itself;
- a line that comes back to where it was and goes on, for example once around a manhole, unless a point that you give lies on the loop. The loop would count in the length;
- two ways from one point that you give to the next: the line is longer there than the straight way, and other lines, one of them in its style, lead from the one point to the other too, or cut a detour of the line short. A point between the two decides it, for either way;
- a line that is transparent, cut off by a clip or by the page, only the edge of a filled area, blank near one of its ends, or blank for more than 72 pt. A shorter blank, such as a label, is allowed and listed under `covered`;
- a page that is a scan or a flattened picture. There is no geometry to read in it. Measure by hand in the PDF tool;
- a damaged file, or a page that could not be read completely. The missing part may hold the wanted line or a second one.

A refusal also names the layers that are switched off and counts the saved markups, because neither is read.

## Doubts

With a point between the start and the end, a line is given although something speaks for another one, and `doubts` says what. `takeoff.py candidates` shows each doubt as "to check", and it stands in the `note` of the register row until a person has looked. A doubt is not an error: on the real sheets below, most of the right answers had one. It is what to look at in the preview.

- **"The line is 31% longer than the way over the points"** always stands first, and it is the one to take seriously: on real sheets it stood on three of the four wrong lines that were found and on no right one, while the doubts below stand on most right ones. It is told if the line is more than 5 % longer or 3 % shorter than the straight way from point to point (and by more than twice the tolerance), or more than 10 % longer between two of the points, which are then named. A curve or a bend without a point of its own does that too; half a circle with one point in its middle is 11 % longer. Give the corners, and it goes away. If it is less, `takeoff.py candidates` prints the number behind the line. `from_point_to_point` has both lengths for each stretch.
- **"Is it the line you mean?"** The number is the length of the line that was given; the question is whether that is the right one. `takeoff.py` names its colour, width and layer. Behind the question stands what else is there:
  - more lines come past all points, and their lengths differ by 0.5 % at most. The one nearest to the points was given;
  - another line lies nearer to one of the points. It may be the wanted one, drawn in pieces;
  - others that meet end to end come past all points as well, of whatever style, for example between the same two manholes. Lines of two styles that touch only at the side do not count here if one of them runs on beyond the first or the last point: a main and a property line pass both ends of a lateral, and the next lateral joins them;
  - others run along it for half of the way, of one style or several. The wanted line may be drawn in pieces there, because a lateral joins it or because its dashes are separate strokes.
- **"It is put together"** from several lines of its style: how many, at how many places more of them meet, the sharpest turn there, and how many gaps are counted in the length.
- **"It is not the only way"**: other lines leave it at one place and come back to it at another, and one of them that touches it has its style. The doubt gives up to three such stretches; a point in there that only the wanted way passes decides it.
- **"It lies within 0.2 pt of every point, so it was taken"**, and what else fits within the tolerance.

For the last one these rules hold. The other lines may have another style in between, as in a main that changes its width at a lateral. The drawing program may have written either way as one stroke, so that decides nothing. Lines touch where an end or a corner of one lies on the other, within 0.05 pt; elsewhere they only cross. A line within the tolerance of the first or the last point counts as touching the chosen one there. A way may change its style where two lines meet end to end or run on along each other, and once where one of them ends or turns at the side of the other. If it does that more than once, as over two laterals and the property line they end on, it is not followed. If one of the lines runs on beyond the place where it touches the chosen one, that is a second time.

A hatch and a symbol are no other way. The lines of a hatch, three or more straight ones of one other style and direction that end on the wanted line, are not followed to the side of another line. A closed outline of up to 20 pt, such as the diamond of a valve or a basin with one side on the line, is taken for a symbol, and so are several that touch each other. If nothing else hangs on them, they are neither told as a doubt nor listed. If the main runs on there or a lead joins, they are not either: between two places at one symbol there is no other way, as long as the wanted line stays inside it between them.

`other_ways` lists what leaves the chosen line and comes back to it, with both places. `undecided` is true if it is told as a doubt. The others have another style where they touch the line, run on beyond the place, belong to a hatch, or a point that was given lies between the two places. One of them may still be the way you meant. `lines` and `length_pt` count everything that hangs together there, side branches too.

A curve becomes short lines that stay within 0.02 pt of it. `curves_shorten_by_at_most_pt` is a limit for the length that this loses.

## Views and scales

One sheet can carry a plan at 1:500, a detail at 1:50 and a profile with two scales. `--views` takes a list of views; each is the `scale` object of the register plus the page and the SHA-256 of the PDF on which the scale was read and tested. A new issue of the sheet has another SHA-256: read and test its scale again. See [examples/views_synthetic.json](../examples/views_synthetic.json).

A length is given only if the whole line lies in exactly one view, that view passes the scale test of the register, and nothing printed speaks against it. Otherwise `length_m` is `null` and `blocked` has every reason:

- views of another file, also only one of them, unless the list has a view of that name and page for this file too: a detail that nobody renewed may still lie there. Then no view, two views, or a line that leaves its view;
- a scale that is not resolved or not verified, or a known length that comes out wrong;
- `NTS` or `NOT TO SCALE` in the view or within 72 pt of it, also over several lines, a printed ratio other than the given one, two different ratios as in a profile (also in a short form such as `1:500/100`, `1:500 & 100`, `1"=40'/4'` or `1"=40'/4`; a date, a year, `3 OF 5`, a number that no scale has, such as the sheet number in `1:500 | 101`, or one more than a hundred times apart is none, but the sheet number in `1:100/2` or `1:500 | 100` cannot be told from one), a ratio that is said to be the one across or the one up (`1:500H/100V`, `HORIZ. 1:500`, `1:500 @ A1 (H)`, `HORIZONTAL SCALE` alone; `HORIZ. & VERT. 1:500` is one scale for both, and in `HORIZONTAL CONTROL PLAN 1:500` the word belongs to the plan), a note about exaggeration, or a scale note that the tool cannot read;
- no scale printed at this view, and elsewhere on the sheet only other scales, a note about a profile (two scales, one direction, exaggeration), or an `NTS` while the given ratio is printed nowhere. It may be the note of this view. If it belongs to another one, list that view too; its name, page and box are enough. So a plan with only a scale bar gets no length as long as a key plan `N.T.S.` on the sheet is not listed. A note belongs to the view it stands at, unless it prints another ratio than that view has: then it speaks against every view without a note of its own.

`printed_scale` says where the sheet prints the given ratio: at this view, elsewhere on the sheet, only at another view, or nowhere. With "nowhere on the sheet" the length rests on the known length alone.

`1:3` can also be a slope. A ratio below 1:50 is listed as "maybe a slope" and blocks nothing only if its text is a word such as slope, batter or taper, alone or with words such as max, typ, side, of or a percentage. `TAPERED INLET 1:20` is the title of a detail. A ratio steeper than 1:5 right beside the word, as in `DITCH SIDE SLOPES 1:3`, `SLOPE OF 1:3` or `1:3 BACKSLOPE TO DITCH`, is a slope whatever else the text says, unless it has a word such as detail, section or scale. A detail with the title `CUT SLOPE` and the scale 1:2 would be taken for one. Every other ratio, and every `1/2" = 1'-0"`, counts as a scale.

**The known length is typed in.** The tool checks that it fits the ratio. It does not check that a scale bar or a dimension is drawn between its two points; `basis` says what a person has to look at.

The length is computed from the drawing. It is a preview, not a measurement, and `proposed_row()` leaves it out: a new register row gets the geometry, the scale if nothing speaks against it, and a placeholder id. It can be recorded as `AI_PROPOSED` and cannot become `MEASURED` without a readback from the PDF tool.

## Tested, and not tested

`tests/test_target_paths.py` writes drawings as PDF operators, saves them and reads them back. The expected values are the numbers in those operators, the printed stations of the synthetic sheet, the points of the markups that the PDF tool saved in `examples/synthetic_sheet_marked.pdf`, and a separate integration for the curves. Rotated, cropped and shifted pages are covered, in all 36 combinations.

**On real drawings.** On 14 plan sheets of one project, 203 lines that people had measured in the PDF tool were asked for again: by their ends and corners, each 1 to 3 pt beside the line as a hand does it, and with up to two points more where a refusal asked for one. The first 7 sheets, with 141,000 to 222,000 lines and shapes each, were used while the tool was repaired; the other 7 only at the end, where they set one threshold of the doubt about the length.

- On the first 7 sheets 95 of 112 lines were given. Two of them were the wrong line, 5.9 pt longer and 7.1 pt shorter than the person's. The second one has the doubt about the way over the points, the first one, 2 % off, has only doubts that nearly all right ones have too. On the other 7 sheets 75 of 91 were given, and none was the wrong line. The lengths were 0.3 % off at the median, and at most 1.7 % in nine of ten cases: the ends were clicked, not snapped.
- Two wrong lines were found on those other sheets before, with other clicks: 31 % too long, once around the end of the line and back, and 8 % too long, over the wrong one of two cross pieces. The first one comes out right now, the second one is refused and asks for a point between the two corners.
- 33 were refused to the end: whole closed outlines, lines in many pieces with a corner in each, dashes made of separate triangles, and places where several lines fit within the tolerance.
- With the points of the markups themselves, 162 were given: 118 the same line, 31 of the same length up to 1 pt beside it, and 13 another way, most of which ran 0.6 to 1 pt beside the person's points and were about 1 % shorter or longer. 41 were refused, most of them because no drawn line comes past all the points.
- A line took 2 seconds at the median and 57 at most on a busy machine, all its questions together, after the page had been read once.

That is one project from one CAD program. On other drawings the numbers will be others.

## Limits

- **A wrong line that shows and fits the points is accepted.** The texts nearby and the preview are there for a person to notice it.
- **A profile without a printed note.** If it is given as an ordinary view and its scale is tested along the stations only, a sloping line gets a wrong length. The same goes for text that was exported as outlines: the tool then finds no scale notes. `printed_scale_agrees` is `false` in both cases, unless the title block gives the tested ratio without a word about the other direction. It is also `true`, and the length wrong, if the second scale is printed as a bare number that has no word for its direction and does not stand behind `/`, `\`, `|`, `&`, `+` or `AND`, as in `1:500, 100`, or if the word for the direction is a text of its own without the word scale.
- **An inset inside a plan.** The boxes of two views must not overlap under the line, so a detail in the middle of a plan can only be left out: its printed scale blocks the plan. Draw the box of the plan around it, or measure by hand.
- **A page with more than 300,000 lines and shapes** is refused. `--max-items` allows up to 1,000,000; that takes minutes and some GB of memory.
- **A line in pieces is put together only if nothing fits in one piece.** If another line leads from the same start to the same end, that one is taken. The broken one is told as a doubt where it runs along it, and stands under `not_taken`.
- **Dashes in a tight curve** and gaps of more than 25 pt are not bridged: give a point at each end of the gap, or measure by hand. A gap that belongs to no line, such as the space between two runs of one style in one direction, is bridged, counted and told.
- **A hatch of which only one or two lines end on the wanted line** cannot be told from a way. Beside another line in the style of the wanted one that ends on it, such as the edge of a side street, it is a doubt. The same goes for a hatch in the style of the wanted line.
- **Lines that almost touch** are not followed as another way: a gap of more than 0.05 pt ends it, except within the tolerance of the first and the last point. When a line is put together, ends within 0.3 pt touch.
- **Lines only.** No areas, no whole closed outlines. A filled shape is a line only if it is one of the strips above. A marking whose triangles stand in several drawing objects, one that is filled without an outline, or one that is a single filled outline, is not found as a line.
- A white line under or over another one counts as a second line. A covered line with new paint right on top of it, such as a hatch, is not noticed, as in the [reader](vector-readback.md).
- A page with a `UserUnit` is refused. A line longer than 20,000 pt is refused even if a part of it shows.
