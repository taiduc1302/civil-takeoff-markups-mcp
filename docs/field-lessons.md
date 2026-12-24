# Field lessons

Rules that came out of several months of agent-assisted civil takeoffs, July to December 2026. Each one is a failure that actually happened, reduced to what was seen and the rule that now applies.

Project names, clients, people, sheet identifiers and quantities are left out on purpose, as the [data policy](../DATA_POLICY.md) requires. Where a number appears it is a ratio or a rounded proportion, kept only because the size of the error is the lesson. Connector-specific facts are in [mcp-notes.md](mcp-notes.md); the shorter stories behind the three main rules are in [failure-modes.md](failure-modes.md).

These are procedures. Nothing in this repository enforces them yet unless a tool in `tools/` says so; the [roadmap](../ROADMAP.md) tracks which become code.

## 1. Before measuring

**QA the drawing pack first.** Agents pick files by name before opening them. A mis-named set is skipped, and rotated sheets, image-only pages, text drawn as outlines and sheets with several scales quietly ruin accuracy. List every page of every file with its regime, rotation, page boxes and scale evidence before the first measurement, and run that over the whole folder, not only the file called "civil".

**Three PDF regimes.** Layered CAD export, flat vector re-print, raster scan. Callouts and stations are often glyph outlines, so a text extraction sees only the title block. A sheet with tens of thousands of vectors was once called "raster" because the text parser found nothing. Classify the regime before choosing a method.

**Always the newest revision.** Work was done on a superseded sheet while a newer one sat in the same folder. Read the revision table, not only the title-block date: one field kept a permit date while the table said "Issued for Tender".

**A title-block scale is a claim.** A sheet stamped with one scale measured at another against a printed dimension. Plan-and-profile sheets carry two scales, and insets carry their own. Verify against a printed dimension or two printed stations at the spot you measure; treat other views on the sheet as count-only until their own scale is proven. A calibration stored in the page (not printed as text) is a scale too.

**Plan what to measure, get it agreed, then measure.** "Do a takeoff" over a full set has no end, and agents stop after the first sheets. A list of quantities agreed beforehand, with every tender-form line either planned or marked NOT PLANNED with a reason, gives the task an end and makes "finished" checkable per sheet.

**The payment clause defines the quantity.** A trench pay width was fixed by the measurement clause while the drawn trench was wider; depth bands were measured from a different surface than the one assumed; edge cuts were incidental to an area item. One item's reading changed three times before anyone read the measurement and payment section. Read it first, and write the pay basis next to the item. Decide which pay item each class of line belongs to, or that it is incidental to another, before measuring.

**List what is needed to build but is not drawn.** The agreed list held fittings only where callouts label them; plugs, test points, adjustment rings and service stubs had no line, although the specification said such items are "not necessarily shown". Take that list from the payment clauses, give each line a rule or a NOT PLANNED reason, and reconcile it against an independent list from a colleague when one exists: each side had item groups the other lacked.

**Restoration that is not on the drawings: the standard and the surface first.** Reinstatement over trenches was first taken as a strip of trench width plus a margin, from linework. Looked at from street level, the walk was concrete panels, which come out whole, joint to joint, with everything standing on them. One row changed fourfold and then went to zero in an afternoon. In order: read the owner's reinstatement standard; take the surface type and joint spacing at each spot from the existing-feature layers and dated street-level imagery; build the zone from drawn curb and property lines, and label any closing edge you invent as assumed; list everything standing on the surface as its own line; get the method agreed on one location before doing the rest.

## 2. Reading the drawing

**A callout points with its leader, not with its text.** Features were located where the label sat instead of where its arrow ended, and one label serving two leaders was counted once. Follow the leader to its end; count leaders, not text blocks.

**The whole detail in the frame, or no reading.** An agent rendered a crop that cut off half of a detail, with the leader's arrowhead outside the frame, and then stated which edge the leader pointed to. Cite a leader, note or dimension only from a frame that holds the detail's title and both ends of every leader. If printed words are cut by the frame edge, the frame is too small.

**Read the governing detail as a picture, and register its leaders first.** Before an edge, zone or linear takeoff, render each relevant section and typical detail and list every leader that carries a work verb (sawcut, seal, mill, remove): what it points at, depth, material, the plan element and the pay item. Resolve every conditional ("IF REINFORCED", "WHICHEVER IS SMALLER") per location. A row carrying two values is not ready to hand over.

**A printed station and offset beat the drawn symbol.** Short leads measured to symbol centres came out almost a tenth short of the lengths computed from printed stations and offsets: the printed offset referred to the edge of the structure, not its centre. Where a structure carries printed coordinates, compute the length from them, compare with the markup and report the difference.

**Tie two sheets by two features printed on both.** A side-street alignment was joined to the main street on an assumed origin and sat more than ten metres off; a person saw the empty strip before the agent did. Join sheets, alignments or a control model only through two or more common features, and report the residual before any quantity crosses the join.

**Nested and adjacent dimensions.** A minimum width was read as the neighbouring radius; the outer of three nested widths was the one that mattered. Read the whole dimension chain and check that it closes.

**One section's dimension is not the whole run.** A wall height from one section was applied to every side; each side had its own section and the volume fell by more than a tenth.

**Absence of a label is not absence of the feature.** Pavement markings were drawn as unlabelled outlines; a text sweep found nothing and the report said "not on any drawing". Search geometry as well as text, and vary the vocabulary.

**An empty result is not evidence of absence.** Wrong page, wrong document in front, a partial local copy of the folder, an index blind to image-only files: each was reported as "does not exist". Before writing "not shown" or "not specified", search the notes on every sheet, typical sections, specifications, referenced standards, reports, addenda and owner answers, and record where you looked.

**Read an addendum answer at its exact strength.** An answer that a shallower detail "is acceptable" was carried as a change to every location. Quote the question beside the answer. "Acceptable" or "may" grants an option; "shall" changes the requirement. Show the quantity under each reading and leave the choice to the estimator.

**When an addendum changes the basis, everything derived moves with it.** Counts, joints, deductions, summary boxes and anything taken from a sequencing schedule stayed on the old basis until a person asked. Work an addendum deletes is greyed and relabelled, never deleted.

**Existing conditions are not work.** Existing features were deducted from a resurfacing area with no work assigned to them. Deduct only what is paid under another item.

**Someone else's quantities are an unchecked takeoff.** Legend quantities on a concept plan were gross where net was needed. A quantity borrowed from a budget takeoff, a colleague's export or an earlier issue keeps its source and set revision in every file until it is re-measured on the current set. A file name or a heading such as "schedule of quantities" grants no authority: every number says who made it.

**Concept, scanned or unscaled drawings: check against independent public data.** Parcel edges, building footprints and utility records from public sources confirm or disprove a derived scale. Each discrepancy becomes a question with a quantity range. Existing ground comes from a published bare-earth elevation model with its year, accuracy and datum stated, never from a consumer globe viewer.

**Earthwork starts from a written start surface.** A fill volume between an early survey and the handover levels was another party's work. Write down which surface the scope starts from and get it confirmed before any cut and fill run.

## 3. Measuring

**A boundary comes from the drawn line.** Not from a fill pattern's extent, not from the filter that identified the item, and never from the edge of the analysis crop. Hand-corrected geometry beat the machine by nearly a tenth on area because of this.

**Name the feature each measurement came off.** A plausible wrong boundary always sits near the real one. Filter by the local bearing of the feature you follow, not a fixed threshold.

**Layers give identity, not finished geometry.** CAD layers arrive as dashes plotted several times (one copy per reference file), zero-length dots and parallel lines on one layer. Chain them, remove duplicates along the same line, and report what was removed.

**Lines drawn twice, double lines, dashed lines.** Naive chaining walks a twice-drawn line out and back and doubles its length. A distance threshold cannot tell the second thread of a double line from a slightly offset trace. Record line multiplicity explicitly and have a person confirm it. For dashed lines say which convention is used: the sum of dashes was about two-thirds of the bridged length on one sheet, and the owner's figure matched the dash sum.

**Do not remove duplicates by buffered union.** A union of narrow strips around lines lost length at every crossing, about five percent in total.

**Edges from zones are not a sum of perimeters.** Summed perimeters, the perimeter of the union and the real cut length were three different numbers, the first more than half again as large as the last. Weld neighbouring zones so hairline gaps do not double a boundary, count shared edges once, and re-run at several tolerances.

**Never union different classes before extracting edges.** A script merged two depths into one zone and the cut between them vanished. The boundary between two items, depths or materials is itself a candidate edge item. Classify each boundary piece by what lies beyond it; the all-edges total must not move when pieces are reclassified. Short pieces get a visual review, and slivers become NOT COUNTED with a reason rather than being deleted.

**Overlap-test lines as well as polygons.** New edge lines sat on top of existing ones, and at shared joints both neighbours were drawn with full perimeters: four cuts where the method needs two. Overlapping polygons of one item summed to nearly twice their union. Fix the geometry, never the total: a deduction kept in a spreadsheet leaves the wrong markup on the sheet.

**The same ground on several drawing sets is counted on one.** A patch drawn on two utility drawings was counted twice, three times in one day in different forms, and each was found only by a second reader of the saved files. An overlap check that works within one sheet cannot see this. Name the owning sheet in the subject and mark the copies on other sheets as reference: `REFERENCE` as the first word of the subject, and `do_not_sum` in the register row.

**The pay item comes from the drawing's hatch.** Surface items were assigned from a background fill instead of the vector hatch read against the legend, and the check meant to catch it compared our polygons with our own earlier polygons. Every geometric check references the drawing's linework or hatch.

**The sequence changes the quantities.** Once a removal or pour sequence is chosen, joints shared by units done in different shifts are cut twice and shift counts change. Re-derive every dependent quantity, and have a generated schedule assert that every unit was placed exactly once.

**Quantities the drawings do not show.** Relief cuts, cuts to break slabs into liftable pieces, and the full set of work along a trench through pavement (cuts on both sides, removal, reinstatement, temporary surfacing) are means and methods. A "drawn only" takeoff misses them. List them separately with a basis and ask.

**Pipes: three lengths must agree.** Printed length, centre-to-centre distance, and invert difference over slope. When they disagree the run is withheld, not picked.

**Boundary splits are estimates.** A split line taken from a non-drawing source moved one item's share by more than its own size for a small shift. Report the sensitivity with the split, and check the split line by render on every view.

## 4. Verifying

**A check must be able to fail.** If you cannot state the result that would falsify it, it is not a check. A test that compares our markups with our own earlier markups cannot fail. Two agents that share a model or a reading method verify arithmetic only.

**Set the pass mark before the run.** One control comparison had its expected result and tolerance written down first, and the zone that fell outside the band was investigated. Another compared depth per square metre, matched, and hid that a large share of the area was missing from the model. Reconcile area before volume, and do not file missing scope under "known limits".

**On a rotated page, look at the saved file.** Five markups landed a quarter turn away from where they were proposed. Their lengths were right, the readback matched, single-markup thumbnails looked fine, and the writer's own check used the same transform as the write. A second reader found it by rendering the saved page. After the first write on every sheet, and always on a rotated one, render the saved file with its annotations.

**A reviewer's minimum is hash, recompute and a full-page render.** Recomputing markups from their own vertices proves arithmetic. Only the render, or a measurement of the drawing's own vectors, says anything about place.

**A coincidence is not a verification, in either direction.** A wrong total agreed closely with the length of a CAD layer and was marked verified. The layer drew a different physical thing. A check names the physical object on both sides.

**Check the composition, not the sum.** Two errors that cancel look like a reconciliation. Send per-item splits with every total.

**Coverage, not just totals.** A reviewer found hatched cells with no markup. Every drawn item in a view gets a counted markup or a NOT COUNTED note with its reason. A hard-coded page list silently dropped a whole sheet; derive page lists and extents from the data. A gap finder must find a planted gap before its other results are trusted.

**Each sheet has a counting extent.** Reference copies on neighbouring sheets and match-line overlaps made the raw sum of the markups list several percent higher than what was counted. Mark each markup counted, partial or reference so a sum of the list means something.

**A zero on a listed pay item is a finding.** If the owner lists an item, the designer saw something.

**Re-read from disk.** A script's "saved" is a claim about what it tried. The same applies to a figure reported by another agent session: re-read the current file before using it.

**Look for the explanation before calling it an anomaly.** Twice a "mismatch" was reported while its one-sentence explanation was already in the source notes.

## 5. Changing a number

**Never replace a number before reading its derivation.** Three items were overwritten in one day, each declared to have "no basis", while the derivation sat in the cell beside the number. One quantity was wrong for five weeks and changed eight times because each fix replaced a figure without reading how the previous one had been derived. To supersede a quantity, quote its recorded basis and say what in that derivation was wrong.

**An unknown stays open until a person closes it.** A question that could not be answered from the documents turned into a confident rule a few minutes later under pressure to "look again and answer". When told to answer anyway, give both readings with both numbers and keep the question open. An agent's later confidence is not a resolution.

**What a person says about scope is a definition.** A statement from the estimator, the owner or a specification clause about what an item covers goes into the item's pay basis, not into a list of "conflicts". Counts and site facts reported by colleagues are different: those are claims to check.

**Never delete a counted markup.** Re-subject it as NOT COUNTED with the reason, who decided and the old subject; mark re-measured originals SUPERSEDED in the same step. Set `do_not_sum` in its register row as well: the preview does not guess from the words alone, it stops. Before handover check each code for two counted sets covering one feature.

**When a quantity is challenged, lay out the basis first.** What was counted, what the drawing shows, why that reading was chosen, the alternative, and which numbers change where. Then propose a fix.

## 6. Handing over

**Every quantity gets a markup.** Quantities that existed only in a spreadsheet could not be split, challenged or found on the drawing. Draw computed geometry too and label it as calculated.

**Markups first, then the workbook from the saved file.** Two workbook versions were issued while the markups still showed the earlier geometry, and a reviewer looking at the drawing saw no change. Change the markups, save, read back, and generate the workbook from that file. No row leaves before its geometry has been rendered over the sheet.

**Evidence a person can follow.** Crops without their sheet were rejected three times; a label typed in by coordinate missed its feature; questions used the agent's internal ids. Show the whole sheet with a numbered highlight beside the enlarged crop, with file name, sheet and page; place labels from the feature's geometry; ask in plain words.

**A reviewer must be able to reproduce every quantity from the markups list.** Every workbook row carries its origin: a markup subject, a calculation from named markups, or a placeholder. A conversion shows source unit, factor and result. Say where to find each quantity: sheet, filter text, tab and row.

**Subject conventions.** Search in a markup list is a substring match, so a search for one code also finds longer codes that contain it. Put codes first, listed one by one and never as a range, then a separator, then the drawing's own wording, the same in every file. Keep zones, dates, sequence and review status out of the subject, in the label or a column.

**Generate handover numbers; do not retype them.** A retyped summary carried six errors, and "verified within about three percent" hid a larger deviation in one zone. Report the largest per-group deviation, and state predicted effects only from a saved, re-runnable calculation.

**A visual shows what was counted.** A 3D view drew more than the counted volume and its legend re-added a component. Build any visual from the same geometry and run that produced the numbers, and open the published copy before sending it.

**"All checked" is a claim about a list.** A report lists reviewer findings one by one with their state. While any is open, it says so.

## 7. Running agents

**One writer per markup application.** The connector is one bridge to one window for the whole machine. Two sessions writing at once land in each other's documents.

**Saved means the file changed on disk.** A save step answered "not saved" several times in one session and was counted as a save; a person's "saved" was wrong for some tabs; a readback sent together with the save read the old file. Accept a save only from the file's new modified time and hash, tab by tab, and never send the save and the readback together.

**A fix is done when it is merged and installed.** A change to a noisy guard was recorded as done on the day it was written, while the installed copy stayed the old one for eleven days and fired dozens of times a day on one job. "Done" on a branch is "in review".

**A tool fault that pushes work outside the tools is reported that day.** One failing tool call moved a whole job to hand-typed requests with no record, no history and no checks, and the fault sat in a job note for ten days. The same goes for a hold: it needs an owner, a condition and a date, or it outlives its reason.

**A write approval is typed by the person in the session that writes.** An approval relayed by another agent session is information, not approval.

**The application's processes belong to the user.** Never start, stop or kill the markup application or its connector without the user's yes. Starting it from automation created second instances and the connector bound to the wrong one.

**A summary is not a source.** After a context reset, a carried-over summary stated an earlier conclusion as fact without its provenance. Numbers and readings come from the saved files, not from the chat summary.

**Post-mortems come from the logs of every session, with timestamps.** Two explanations written from one session's memory both named the wrong cause. A sentence that cannot be tied to a log line is marked as a guess.

**A task brief carries the definition.** "Check whether these overlap" is not a takeoff task. A measuring brief states the pay basis, the details to open and what the current record says.

**A guard that fires too often is ignored.** A reminder about unsaved markups fired dozens of times per session, including on turns with nothing to save, and agents learned to dismiss it. A guard has to know which document and which session it is about, and fire once.

**Skills that encode preferences last; skills that patch model accuracy expire.** Keep format, naming and approval steps; treat accuracy workarounds as dated and re-test them on new models.
