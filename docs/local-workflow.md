# One takeoff in one folder

`tools/takeoff.py` joins the other tools: drawing, lines, register, markups, readback, open points, report. It works offline and needs Python and PyMuPDF. **It has no connection to Revu.** Somebody else draws the markups and saves the file; this tool prepares that step and reads the result.

## Try it from start to report

Run this in the folder of the repository. The drawing is the synthetic sheet, and the marked file next to it was once saved by the real program.

```bash
pip install pymupdf
python tools/takeoff.py start my-job --pdf examples/synthetic_sheet.pdf --revision A
python tools/takeoff.py candidates my-job --plan examples/takeoff_plan_synthetic.json   # exits 1: a contradiction, and a count it cannot do
python tools/takeoff.py propose my-job --by "Your Name"
python tools/takeoff.py dry-run my-job --simulate
python tools/takeoff.py readback my-job --saved examples/synthetic_sheet_marked.pdf --by "Your Name"   # exits 1
python tools/takeoff.py report my-job   # exits 1: nothing is measured
```

What you should see:

- `candidates` finds two duct runs, 73.40 m and 66.00 m, and shows `CHECK` for the first one, because the schedule prints 75.0 m. Open the pictures `candidate-*.png`: the red line is what would be measured.
- `dry-run` draws nothing. `steps-1.txt` is for a person, `bridge-1.json` for an agent that has its own connection. With `--simulate` the stand-in goes through the steps on a copy of its own. It is not Revu, and its numbers move no status.
- `readback` finds the four markups in the saved file with the same numbers and still takes none of them: nobody wrote down which version of the program saved that file.
- `report` shows every row as PROPOSED or NOT PROPOSED and UNVERIFIED, and no total.

To see the later steps, type in an invented version. Nothing in such a job is evidence:

```bash
python tools/takeoff.py readback my-job --saved examples/synthetic_sheet_marked.pdf --by "Your Name" --host-version 0.0 # exits 1: five lines in no plan, and 75.0 against 73.4
python tools/takeoff.py look my-job --plan-id S-M2 --by "Your Name"    # QA_CHECKED
python tools/takeoff.py look my-job --plan-id S-M1 --by "Your Name"    # exits 1: 75.0 against 73.4, a person decides
python tools/takeoff.py report my-job                                  # exits 1, still no total
```

## The takeoff plan

A person decides what is measured. The plan is a JSON file; [examples/takeoff_plan_synthetic.json](../examples/takeoff_plan_synthetic.json) is one to copy.

| Field | Content |
|---|---|
| `scope` | Optional: `decided_by` and `reference`. Taken as typed |
| `views` | Every view with its scale: `viewport`, `source_sha256`, `page_index`, `box`, `resolved`, `verified`, as in the [register](markup-register-v2.md). `source_sha256` is the PDF on which the scale was read and tested; `start` and `revise` print it. After `revise`, renew every view or take it out: one that still names the old file stops every length and area |
| `rows` | One for each measurement: `plan_id`, `subject` (`SCOPE \| plan_id \| description`), `measurement_type`, `page_index` from zero, `do_not_sum`; optional `bid_item_id`, `station`, `note` |
| `near` | For a length: points on the drawn line, its start and its end, and better one or two between, at its corners first. The tool finds the line or refuses; with a point between it also gives a line that something speaks against, and says what. `part: true` takes a stretch of a longer line; `tolerance_pt` is 1 if it is not given |
| `points` | Instead of `near`, the shape itself, for an area or a line that is not on the drawing. Nothing compares it with the drawing |
| `printed` | What the drawing says about this quantity: `kind`, `ref`, `value`. This is the independent evidence |

Under a line that was found, `candidates` also names what may still speak against it and stops nothing: another line that runs along it, other lines that leave it and come back, a stretch that does not show on the sheet, such as one behind a label. What begins with "to check" is a [doubt](vector-paths.md#doubts), for example a line that was put together over a gap, or another one that lies nearer to a point. If the first one says that the line is longer or shorter than the way over the points, look there first: most other doubts stand on right lines as well. It also stands in the note of the row, and `look` shows it again. Look at the picture for these. If no readable scale note on the sheet says the ratio of the view, or only one at another view, that is told as well, also by `adopt`: the number then rests on the known length alone.

All coordinates are PDF user space, y counted up. `python tools/target_paths.py sheet.pdf --near "X,Y" --list` shows the lines near a point ([notes](vector-paths.md)).

A row with neither `near` nor `points`, and every count and volume, is `BY_HAND`: it stays in the report as open.

## The steps

| Command | Adds to the folder | Status afterwards |
|---|---|---|
| `start` | `drawing-1.pdf`, a copy that is never written to, and `lineage-1.json` | |
| `candidates` | `plan-N.json`, `candidates-N.json`, a picture for every line | none; nothing is in the register yet |
| `propose` | `register-N.json` with every row that was found | `AI_PROPOSED` |
| `dry-run` | `work-N.pdf` to draw in, `steps-N.txt`, `bridge-N.json` | the same |
| `readback` | `readback-N.json`, a picture of every saved markup, the next register | `MEASURED`, if the saved file agrees in every point and the version is given. If the row contradicts its printed number, it is recorded all the same, named as still open, and the step exits 1 |
| `look` | the next register | `QA_CHECKED`, if somebody found the markup on the right feature and the independent evidence agrees |
| `send-back` | the next register | `REJECTED-REWORK`, with the reason. Then change the plan and go on with `candidates` |
| `revise` | the next drawing, `compare-N.json` | every quantity of the old revision stops counting |
| `exceptions` | nothing | shows what is open |
| `report` | `report-N.md` and `export-N.json` | |

Files are only added, never changed, so every earlier state is still there. A step that was broken off can be repeated.

**The plan may change on the way.** Change your own file, not the copy in the job, and give it to `candidates --plan`. New rows go through the steps on their own; what was measured before stays. If the new plan says something else about a measured row (subject, page, printed number, line, scale, `do_not_sum`), the report shows it as open: send the row back, or correct the plan. A new `bid_item_id` is taken over by `propose`, because it is no part of the measurement. A row that left the plan and was never in the register is mentioned as a note, and so is a printed number that was taken out of the plan. This also goes for a line that a person drew and `adopt` took over: it may lie 5 pt beside the points of the plan, not more.

**Several files may be read.** What one of them says against a row stays open until that row is read again and agrees, or is sent back. A measurement in no plan stays open until the file is read again, under the same name, without it. A row that is missing in the file of its own name is open; in a file of another name it is a note.

**After `revise` a rejection is not forgotten.** `revise` prints the reason of every row that is still sent back. If the plan leads to the same line again on the new revision, the row stays open until a person has decided on that line, also if a person decided on another line for this row before; another line only gets a note with that reason. If the content of the sheet moved by more than 1 pt, the same line is another one to the tool, so read that note.

**The old files stay old, too.** A file from which a row was once measured on an earlier revision gives no total on this one, also if the row was measured again from another file before the revision changed. For that the tool reads every register of the earlier revisions; if one is missing, there is no total until it is back. A register in the folder that no step knows, for example a copy in which somebody recorded a step of their own, is mentioned as a note, and nothing in it counts.

Everything the tools know is in the folder, and it holds your drawing. **Keep it out of this repository** and out of any public place. Nothing is sent anywhere. The report and the export contain no paths of your computer. The export contains no names; the report names the person to whom the file ascribes a decision. Both contain your subjects and references, and the report also your reasons; read them before you pass them on.

## Without Revu, without a connection, with a scan

- **No connection to the program:** give `steps-N.txt` to a person. They draw into the work copy, save it, and `readback` reads it.
- **No program at all:** the work stops after `dry-run`. The report shows PROPOSED and UNVERIFIED.
- **A scan, a line the tool refuses, or a shape it cannot find:** a person draws it with the subject of the plan row and saves. `takeoff.py adopt JOB --saved FILE --by NAME` takes the shape over as a proposal; then `dry-run`, and `readback` with the same file. Counts and volumes cannot be taken over.
- **An agent with its own connection:** it needs an approval to write first, see [revu-bridge.md](revu-bridge.md). Then `readback ... --created-by MCP --approval approval.json`.

## What the words in the report mean

| Word | Meaning |
|---|---|
| NOT PROPOSED | in the plan, not in the register; the reason is under the open points |
| PROPOSED | a line and a computed quantity. Nobody measured anything |
| MEASURED | the PDF tool gave the number, and it was read from the saved file |
| QA_CHECKED | somebody looked, and other evidence agrees. An agent can do that; it is no review |
| HUMAN REVIEW to confirm | the file says that a person decided, and a script could have written that. Ask that person |
| SENT BACK | wrong, with the reason |
| UNVERIFIED | beside any of them: do not use the number |

Totals appear only if nothing is open: not in the register, not in the plan, and not in the saved file. A person's decision is recorded with `tools/markup_register.py event` at a terminal, with `--out` as the next `register-N.json` in the folder. The report repeats it as one to confirm.

## What was tested, and what was not

`tests/test_takeoff.py` goes the whole way on made-up drawings and on the example, repeats steps, breaks them off in the middle and edits files between them. No live Revu was used, for this tool or for any other in this repository, and there is no version of Revu for which this has been shown to work. What the vendor documents and what was seen once is listed in [revu-bridge.md](revu-bridge.md).

Limits that this tool adds to those of the others:

- The names after `--by`, the version after `--host-version` and the `scope` of the plan are taken as typed.
- `look` records that somebody looked. It cannot know whether anybody did.
- A change that somebody makes in the PDF after the last `readback` is not noticed until the file is read again. If a markup was deleted and the file has another name, there is only a note.
- A file that was read on an earlier revision without any row becoming `MEASURED` from it is not recognised after `revise`. If its sheet is the same on the new revision, it can be read again there and counts. Save a new file from the new drawing.
- One folder is for one drawing set and one person at a time.
- **Rows of one `dry-run` belong into one saved file.** If S-1 is in one file and S-2 in another, one of the two is always missing. Bring the markups together in one file and read that.
- **A row that was sent back blocks the totals of its revision** until it is measured again. If it is not wanted any more, start a new job. If the same line comes back unchanged, for example because only the printed number was misread, a person has to decide on it.
- A new `bid_item_id` is taken over only after the row was measured. While it is PROPOSED, `propose` refuses and writes nothing. For a line that came in through `adopt` it stays open.
- A changed `station`, or another `kind` or `ref` of the printed number, is not noticed after the row was proposed.
- `look` keeps the evidence that was typed in, also a wrong number. Check it before you press enter.
- An area with another view inside its outline is refused; draw the outline around that view. A detail that is not listed under `views` is not noticed.
- A text in the plan that looks like a path of a computer stops only the last step, `report`. Write file names alone.
- If `start` is broken off, remove the folder and begin again. If the newest register is deleted, put it back before the next step.
- A `readback-N.json` that was removed is noticed by the gap in the numbers or by its pictures, and then no total appears until it is back. If it was the last one and its pictures are gone too, or another file was read since and took its number, what it said is forgotten.
