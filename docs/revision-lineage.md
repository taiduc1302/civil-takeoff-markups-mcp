# Revisions, totals and the export

A new revision of a drawing makes the old quantities doubtful, even where nothing seems to have changed. Three tools keep that visible. They work offline, on the [register](markup-register-v2.md), and write only new files. Without `--out` they show what they would do and write nothing.

```bash
# proposals into the register: each one once, all of them or none
python tools/register_proposals.py proposals.json --by agent --out register-a1.json

# the revisions in order, and which register is in force for the last one
python tools/revision_lineage.py add sheets-a.pdf --revision A --out lineage-1.json
python tools/revision_lineage.py attach register-a1.json --lineage lineage-1.json --out lineage-2.json
python tools/revision_lineage.py add sheets-b.pdf --revision B --lineage lineage-2.json --out lineage-3.json

# what revision B means for everything measured on A; then propose one geometry again
python tools/revision_lineage.py compare lineage-3.json --from A --pdfs sheets-a.pdf sheets-b.pdf
python tools/revision_lineage.py carry lineage-3.json --from A --plan S-M1 --by agent --out register-b1.json

# totals of the register in force, an export of them, and its check at the other end
python tools/quantity_export.py total register-b2.json --lineage lineage-4.json
python tools/quantity_export.py export register-b2.json --lineage lineage-4.json --out export-b.json
python tools/quantity_export.py verify export-b.json --sha256 HASH
```

Between `carry` and `total` lies the normal work: measure, read back, look, check, and record each step with `tools/markup_register.py event`. That command is also the only place where a person's decision is recorded. Then attach the finished register.

## The lineage file

One entry per revision: its name, the SHA-256 of its PDF, a digest of the entry before it, the registers attached to it, and for every sheet the label, the page and a digest of what it shows. The last entry is the revision in force. All lineage files and registers of a set lie in one folder.

- A register belongs to one PDF and one revision. The next register of a revision has to contain every row and event of the one before.
- **Every revision is the complete set.** An addendum often brings only the sheets that were replaced. Put them into the whole set first and add that file. `add` names the labels that are gone, as a note, because a sheet may also be withdrawn.
- The rows and events of an older register cannot disappear, but a value can still become another one, for example the bid item after `QA_CHECKED`. `attach` lists such values under `notes`.
- A register that was changed after it was attached is an error. A missing one is an open point.
- One folder, one drawing set. If another lineage file in the folder knows something that this one does not, this one is out of date, or there are two branches. Only `check` still reads it, and says so. A `.json` file in the folder that cannot be read, or a damaged lineage, stops every step: it may be the newest one. New files therefore have to end in `.json`.
- A register in the folder that is not attached and holds rows or steps that the attached ones do not have, or is damaged, is a note of `check`, `total` and `export`. It does not stop them. The export file does not hold this note, because it is about the folder.
- Two revisions that are the same file, and a gap such as A followed by C, are pointed out. Whether a revision is missing is for a person to say.

## What `compare` says

| Sheet of the older measurement | Result |
|---|---|
| The same, on the same page or moved to another one | `REVIEW_REQUIRED` |
| Changed; label gone; label there twice; read with another version of PyMuPDF | `STALE` |

Every line has the reason and both sides: quantity, geometry and scale before and now, if the plan row was measured again. If revision C goes back to the drawing of A, the result is `REVIEW_REQUIRED`, with a word about B in between. No old quantity comes back by itself. `compare` never exits with 0.

`carry` works only for a sheet that is the same. It copies the geometry, the name and the bid item into a new `AI_PROPOSED` row whose note names the old markup and register. It copies no scale, depth, readback, quantity, check or decision. A row that is sent back on that revision, or still has the geometry that was sent back there, is not carried. Nor is one that was ever sent back on a revision in between, even if it was corrected there: carry the corrected row from that revision, or read the geometry from the new sheet. If the row has another quantity, geometry, scale or bid item on a revision in between, `carry` takes the values of the revision you named and says so, in its notes and in the note of the row: a mistake that was found later is corrected only there. `compare` names both as well.

## When there is a total

`total` uses the rules of `markup_register.py check` and adds these. One row that fails blocks every total:

- the row belongs to the last revision of the lineage, and its page has that label there;
- it is at least `QA_CHECKED` and has a bid item; one bid item has one unit and one spelling;
- every plan row that counted on an earlier revision counts here too; a `REFERENCE` or QA row of that name is not enough. If it is no longer on the drawing, name it with `--dropped`; the export lists it. If an earlier register has one name for two rows, one row of that name is not enough either: give the others names of their own, and then say with `--dropped` that none is forgotten;
- it is not the line that was sent back under this plan id on an earlier revision, whether or not that was corrected there. A person has to confirm it, as on one revision; a decision on another line under this plan id does not settle it. The line counts as the same up to 1 pt beside the old one, and an outline also if its area is a volume now. On a sheet whose content moved further than that, or if another line was proposed, there is a note with the reason, unless the row had been corrected before the revision ended. The rule goes by the plan id: if the row has another name now and the old one is named with `--dropped`, there is only a note, because the line may be right under the new name. There is none if the row lay on that line beside the dropped one on that revision already and was not sent back there: then the dropped one was a duplicate;
- its readback does not come from a file of an earlier revision, as any register attached to it knows them; all of these registers have to be in the folder;
- no markup id, plan id or proposal is there twice, also not in other capitals;
- two markups of one bid item do not lie on each other over more than 1 percent of the smaller one, and share no counted spot. Lines closer than 1 pt count as one line. A common stretch under 5 pt is taken for a crossing or a joint, and for lines that cross at a flat angle, down to 10 degrees, as much more as the angle explains. Between two bid items it is a note, because a pipe and its trench may share a line.

Rows with `do_not_sum` are listed as excluded, with whatever is open about them. They do not block. Readbacks from more than one saved file are a note. The older preview of version 1 registers blocks there, but in version 2 reading a finished row back again would mean sending it back.

## The export

One JSON file with twelve parts (statement, source, measurements, geometry, scale, readback, independent evidence, location check, review, totals, exclusions, open points) and a manifest: the name and version of the contract and the SHA-256 of each part, taken over its JSON with sorted keys, no spaces, whole numbers without a decimal point, and every character outside ASCII written as `\uXXXX`. A blocked register is exported too, without totals and with the reasons.

`verify` needs neither the drawing nor PyMuPDF. It notices a part that was changed, removed, added or renamed, and another contract version. Then it works out every quantity from its geometry and scale again, and the totals from the quantities. It refuses fields that this tool never writes, a history that skips a step, a wrong count of decisions, and a missing note about markups on each other.

Names of people, remarks and reasons for sending a row back stay in the register. A text that looks like a path of the computer stops the export, also `/c/...`, `~/...`, `//server/...` and `%NAME%\...`; write the file name alone. Other text goes along as it was typed: subjects, references, where the scale was read. Read it before you pass the file on.

**For a pricing system:** take a file only if `verify` exits with 0, use `totals` by `bid_item_id` and `unit`, and keep the file's hash with the numbers. Look at `open.notes` and `excluded` too, and show them to a person: the exit code and the totals alone do not say that two markups in two bid items lie on each other, that readbacks come from several files, or that a plan row was dropped. `statement` always says NOT APPROVED / NOT FOR BID, no commercial handoff, not reconciled with BAX. That does not change when a person has approved a row, because nobody here can prove who that person was. **Open:** the export was never loaded into a pricing system and never compared with a real BAX export.

## What was tested, and what these tools cannot show

Tested on made-up sheets and registers: `tests/test_register_proposals.py`, `tests/test_revision_lineage.py` and `tests/test_quantity_export.py`. That includes revisions A, B and C of one set and runs that were broken off at every step of writing a file. Not tested: real drawing sets, a real markup tool, network drives that cannot link files.

- **A hash is no signature.** Whoever writes all parts and the manifest anew leaves no trace, and the same goes for the lineage. Send the hash of the file another way.
- **"The same sheet" means the same page, linework, text and picture.** A markup or form field on the sheet, a layer that is switched off, white on white, and a scale stored in the file are not part of the digest. Different markups are at least mentioned. A sheet that was exported again with other numbers in it but looks the same counts as changed.
- **The picture in a `location_check` is not compared with older ones.** The hash of a picture that was taken on an earlier revision passes. An unchanged sheet gives the same picture again, so the same hash proves nothing.
- **`STALE` does not say what the change means.** A new letter in the title block changes the sheet as much as a moved pipe does.
- **The same thing on two pages is not noticed.** An overview and a detail, or the overlap at a matchline, are two measurements here. Label the copy `REFERENCE`.
- **Two layers over one footprint**, for example two courses of gravel in one bid item, look like one area measured twice and block. Use one row with the whole depth, or another bid item.
- **A damaged page** is refused only if nothing of it can be read. One that still shows something is taken as it shows.
- **Two lines more than 1 pt apart are two lines**, also if somebody drew the same pipe twice by hand.
- **What somebody states is taken at its word**: that a revision is the next one, and that a plan row was dropped.
- **Whether the last entry is really the latest revision** only the person knows who receives the drawings.
