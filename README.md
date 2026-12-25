# civil-takeoff-markups-mcp

A method for letting an AI agent place **native takeoff measurements** on civil drawings in a PDF markup tool — and, more importantly, the rules that make those measurements checkable afterwards.

This repository is the method, not a product. It contains the written procedures, a synthetic drawing you can run it against, and small scripts that check the two rules that matter: every markup is traceable, and no machine approves a quantity. They are there to catch the mistakes of an honest person or agent in a hurry. They cannot stop somebody who types false values into a file.

![Agent-placed markups on the synthetic sheet](examples/marked_sheet.png)

> The figure is `examples/synthetic_sheet.pdf`. Every street, station, structure and length on it is invented. Real tender drawings belong to their owners.

**Also available:** an optional [municipal pre-bid risk check](docs/municipal-context-check.md) for permit, code, fee and schedule risks that a takeoff alone cannot detect.

## Development roadmap and contributors

**Current priority:** complete the [repository development roadmap](ROADMAP.md) and all six tracked issues [#2–#7](https://github.com/taiduc1302/civil-takeoff-markups-mcp/issues) before starting further expansion. Human contributors and AI coding agents should read [AGENTS.md](AGENTS.md), [CONTRIBUTING.md](CONTRIBUTING.md) and the [technical cross-repository audit](docs/ROADMAP_2026-11-02.md). Issues are the live task board; use `CLAIM`, `PROGRESS`, `BLOCKED` and `HANDOFF` comments to coordinate. Tests and evidence—not checkboxes alone—determine completion. Offline improvements do not require GitHub Actions or a paid AI service; actual Bluebeam-native capabilities still require explicit live acceptance evidence.

## The problem this solves

General vision models read technical drawings poorly. Benchmarks built for exactly this question find that even frontier models struggle with measurement reading and fine-grained spatial grounding ([MeasureBench](https://arxiv.org/abs/2510.26865), [Picard et al.](https://arxiv.org/abs/2311.12668)). And the connector that lets an agent work inside a markup tool doesn't transmit the drawing itself: Bluebeam's documentation states that non-textual drawing details such as linework and shapes are not transmitted ([Revu and MCP](https://support.bluebeam.com/revu/resources/revu-mcp.html)).

So the agent has hands and no eyes.

**The idea:** stop asking the model to see. A civil drawing exported from CAD is not a picture — it is vector geometry with exact coordinates, stations as text at known positions, and schedules as tables. Read the geometry out of the file, do arithmetic on it, and use the connector for the one thing it does well: placing a native markup at exact coordinates.

The file supplies the geometry. A person decides what to measure. The model does the tedious middle.

## What's here

| Path | What it is |
|---|---|
| `docs/method.md` | The pipeline, step by step |
| `docs/traceability-contract.md` | How every markup is named, and why the record lives outside the PDF |
| `docs/markup-register-v2.md` | The register: its fields, what each status needs, and what it cannot show |
| `docs/qa-lifecycle.md` | The status ladder. What an agent may set, and what only a person may set |
| `docs/failure-modes.md` | Ways this fooled me, and the checks that survived |
| `docs/field-lessons.md` | Rules from several months of agent-assisted takeoffs, with project data removed |
| `docs/municipal-context-check.md` | Optional jurisdiction-specific permit/fee/timing preflight, with evidence and human review rules |
| `docs/mcp-notes.md` | Practical notes on the connector: payload shape, measurement intents, what it can't do |
| `docs/local-workflow.md` | One takeoff in one folder, from the drawing to the report, with a walkthrough |
| `tools/takeoff.py` | One command line that joins the tools below, step by step ([guide](docs/local-workflow.md)) |
| `tools/build_synthetic_sheet.py` | Generates the synthetic plan-and-profile sheet and derives the markup geometry from it |
| `tools/place_markups.py` | Turns that geometry into ready `add_markup` payloads |
| `tools/markup_register.py` | Checks the register and records each step in it. No measured length, area or volume without a tested scale |
| `tools/validate_register.py` | Reads old comment strings, on request only. They are not evidence |
| `tools/qa_state_transitions.py` | Checks a proposed status change against the lifecycle |
| `tools/validate_municipal_checks.py` | Checks the municipal evidence register and flags unanswered questions |
| `examples/` | A register with two measured runs; synthetic drawings and derived geometry (17 candidates); the marked PDF with 21 markups, which are the same 17 plus 4 text labels; fictional municipal-check register |
| `tests/test_municipal_checks.py` | Dependency-free municipal-review tests |
| `tests/test_place_markups.py` | Offline regression tests for the 17 current candidate markups, geometry, and payload shapes |
| `tests/test_marked_example.py` | Compares the saved marked PDF with the current candidates: same subjects, same coordinates. Rebuilding the sheet leaves a current one unchanged |
| `tests/test_qa_transitions.py` / `tests/test_register.py` | Tests of existing lifecycle and legacy traceability-string validators |
| `tests/test_markup_register.py` | Attempts to get a wrong or invented quantity through the register |
| `tools/validate_candidates.py` | Fail-closed structural validation before creating a proposed MCP payload |
| `tools/vector_readback.py` | Reads vector geometry and text back from a saved PDF ([notes](docs/vector-readback.md)) |
| `tools/verify_source_register.py` | Checks that the PDF named in a register is still the same file, revision and page ([evidence](docs/testing/SOURCE_REGISTER_OFFLINE_2026-11-17.md)) |
| `tools/target_vectors.py` | Picks one drawn line near an anchor, or refuses when two are possible, and draws a preview for a person to check ([evidence](docs/testing/TARGET_VECTORS_2026-11-17.md)) |
| `tools/target_paths.py` | The same for a whole line: several segments, curves, or a stretch between two stations. Gives a length only inside one view with a tested scale ([notes](docs/vector-paths.md)) |
| `tools/reconcile_quantity_preview.py` | Preview of quantities by revision; one unresolved row blocks every total ([evidence](docs/testing/QUANTITY_PREVIEW_2026-11-17.md)). Version 1 registers only |
| `tools/register_proposals.py` | Puts proposals into a register: each one once, all of them or none |
| `tools/revision_lineage.py` | The revisions of a drawing set in order, and what a new one means for the old measurements ([notes](docs/revision-lineage.md)) |
| `tools/quantity_export.py` | Totals of a version 2 register, and an export that can be checked without the drawing ([notes](docs/revision-lineage.md)) |
| `tools/open_pdf_studio_adapter.py` | Experimental route to a second PDF tool, tested only against a fake app ([evidence and open gates](docs/testing/OPEN_PDF_STUDIO_ADAPTER_OFFLINE_2026-11-17.md)) |
| `tools/revu_bridge.py` | From a proposal to a markup and back: payload, approval to write, write without doubling, readback from the saved file, receipt ([steps, claims and limits](docs/revu-bridge.md)). `tools/bridge_host.py` holds what it asks of a connection |
| `tools/revu_stand_in.py` | A stand-in for the program, for tests and for trying the bridge. It is not Revu, and its numbers move no status |
| `tools/saved_markups.py` | Reads the markups saved in a PDF, with kind, number, scale and what speaks against them |

All of these run offline. None of them claims that it selected the correct drawing feature, that a quantity was read from a live Bluebeam session, or that a person approved anything.

## Try it

From the drawing to a report in a folder of its own, offline, in about five minutes:

```bash
pip install pymupdf
python tools/takeoff.py start my-job --pdf examples/synthetic_sheet.pdf --revision A
python tools/takeoff.py candidates my-job --plan examples/takeoff_plan_synthetic.json   # exits 1: two things need a person
python tools/takeoff.py propose my-job --by "Your Name"
python tools/takeoff.py dry-run my-job
python tools/takeoff.py readback my-job --saved examples/synthetic_sheet_marked.pdf --by "Your Name"   # exits 1
python tools/takeoff.py report my-job   # exits 1: nothing is measured, every row is UNVERIFIED
```

The report ends without a total, and that is the right answer: the marked file comes from a real program, but nobody wrote its version down, so no number is taken as measured. [docs/local-workflow.md](docs/local-workflow.md) explains each step and shows the later ones.

**Host versions.** There is no version of Revu for which this repository has been shown to work. Nothing was live-tested; [docs/revu-bridge.md](docs/revu-bridge.md) lists what the vendor documents, what was seen once in 2026 and how to test it. Without Revu the steps up to `dry-run` work, and a person draws by hand.

**Your data.** Everything stays in the folder of the job. Nothing is sent anywhere. The folder holds your drawing, so keep it out of this repository ([data policy](DATA_POLICY.md)).

The smaller tools one by one:

```bash
python tools/build_synthetic_sheet.py     # writes examples/derived_markups.json, and synthetic_sheet.pdf if it is not current
python tools/place_markups.py             # validates current candidates; prints 17 add_markup payloads
python tools/qa_state_transitions.py AI_PROPOSED APPROVED --actor automation   # exits 1, as it should
```

**Fixture distinction:** the current generator builds **17 candidates** (4 runs, 4 areas, 8 static point shapes and 1 QA-only path). The older marked PDF holds **21 markups**: the same 17, at the same coordinates, and 4 text labels that the generator does not make. A synthetic candidate is not a verified live native measurement.

Then open a copy of `examples/synthetic_sheet.pdf` in a markup tool with an MCP connector, set the page scale to 1 mm = 0.5 m, and have your agent send the payloads. Read the markups back: the tool computes the lengths and areas, not the model.

On the reference run the tool returned 73.40, 66.00, 14.00 and 75.00 m. The sheet's own schedule prints 75.0 m for the first run — deliberately. That run is the point of the whole exercise: the agent does not pick a winner, it writes `CHECK` and shows both numbers.

## Optional pre-bid jurisdiction check

A correct quantity can still become a bad bid if the team misses local permits, fee schedules, right-of-way requirements or approval delays. A human estimator entering a municipality for the first time can miss these too.

The [municipal context preflight](docs/municipal-context-check.md) is a **separate** risk register, not a Bluebeam measurement or automated compliance claim. The agent records applicable official sources, dates, responsibility and possible cost/schedule consequences; missing evidence stays OPEN or FLAGGED for an estimator. It never silently clears requirements or authorizes a bid.

```bash
python tools/validate_municipal_checks.py examples/municipal_checks_synthetic.json
# exits 1: REVIEW REQUIRED (five deliberately open fictional checks)
python -m unittest discover -s tests -v
```

## The register

The PDF tool may overwrite a markup's comment, so the record lives in a file next to the drawing. The example describes two runs of the synthetic sheet:

```bash
python tools/markup_register.py check examples/markup_register_synthetic.json --pdf examples/synthetic_sheet.pdf --revision A
# exits 1: CHECK, the schedule says 75.0 m and the markup 73.4 m
```

It refuses a measured length, area or volume without a tested scale, and it shows when the evidence behind one has changed. It **cannot** authenticate a reviewer or prove that a quantity came from a live Revu session. See [docs/markup-register-v2.md](docs/markup-register-v2.md). Files in the older [version 1](docs/evidence-register-v1.md) can still be read with `tools/validate_evidence_register.py`.

## The three rules

**1. Reading a quantity back is not verification.** It proves the tool measured the path you gave it. It says nothing about whether that path is on the right feature. Independent evidence has to be a *different kind* of evidence: a dimension printed on the drawing, the drawing's own vector geometry if the markup was not placed from it, or a rendered image of the markup in place that somebody looks at. The register names who looked: an agent's look can lead to `QA_CHECKED`, but it is not a person's review.

**2. Some geometry is not quantity.** Markups that exist only to check other markups carry `QA CHECK - DO NOT SUM` in the subject, and the roll-up excludes them by rule, not by memory.

**3. Approval is not a machine state.** An agent may set `AI_PROPOSED`, `MEASURED`, `QA_CHECKED`. It may never set `ESTIMATOR_REVIEWED` or `APPROVED`. `tools/qa_state_transitions.py` refuses the step to automation, but takes the caller's word for who is asking. Whatever a register file says, `tools/markup_register.py` reports such a status as a decision to confirm with the person named, never as an approved quantity.

## What this is not

It is not a takeoff product, a legal compliance engine, or a live municipal-code lookup service, and it does not decide what to measure. Measurement rules are local — [CESMM](https://www.ice.org.uk/areas-of-interest/infrastructure-delivery/civil-engineering-standard-measurement) in one country, a national norm in another, an owner's schedule of quantities in a third. What doesn't change with the rulebook is the traceability underneath: a markup, an ID, a source, a status, and a person who signs.

It also has a clear weak spot. Scanned drawings have no vector content, so there is no exact geometry to read, and the method falls back to a person drawing the measurement and the agent tagging and reconciling it.

No proprietary drawings, tool libraries or company data are included here, and none should be added. Everything in `examples/` is synthetic.

## Limitations

- **It does not see the drawing.** Geometry comes from the PDF's vector content. Scanned sheets have none, and the method falls back to a person drawing the measurement.
- **It follows a line, it does not know what the line is.** A person gives the points. A leader or an existing pipe that shows and fits them is accepted, so somebody has to look at the preview.
- **Some lines are refused although a person can read them:** of 203 lines that people had measured on 14 real plan sheets, 170 were found, two of them wrongly, and 33 were refused ([the trial](docs/vector-paths.md)). Whole closed outlines, areas and pages with a `UserUnit` are not read at all.
- **It will assert a negative from the folder it happened to search.** An agent once reported "no marking standard in the package" after reading 25 PDFs in one tree; the standard was among 253 in another. A negative is only as good as the tree searched, so the claim has to name the folders it rests on; then it can be checked rather than believed. The register has no field for that.
- **It reads clauses wider than they are written.** The same agent read a clause about temporary raised markers as the permanent painted pattern. The check that caught it was a second session opening the clause itself before accepting the citation. Citations carry page and clause, and someone other than the author of the claim reads them.
- **Withdrawals are logged, not deleted.** A blank cell with a reason beats a filled one with a guess.
- **It does not know what a new revision changed in meaning.** It sees that a sheet looks different and stops the old quantities. A new date in the title block does that as well as a moved pipe.
- **The totals are not a bid.** They are never marked as approved, and the export has not been tried with a pricing system or compared with a real BAX export. Its hashes show a change, not who made it.
- **`tools/takeoff.py` believes what is typed.** Names, the version of the program, and "I looked at the picture" are recorded, not proved.
- **Counts** cannot be created as live count measurements through the connector in the environment this was built in.
- **The bridge was never run against Revu.** It is tested with a stand-in and with one saved file. Whether today's connector takes its payload is open; [docs/revu-bridge.md](docs/revu-bridge.md) has the test to do. Without a connection the way is by hand: draw, save, read the saved file.
- **Counts and volumes in a saved PDF** are shown but not accepted, because no saved example of one was available.
- **Connector behaviour changes.** See the dated notes in `docs/mcp-notes.md`.

## Background reading

Automation bias is the reason the rules above are shaped the way they are. A systematic review of 74 studies found people over-rely on automated advice, that inexperience and time pressure make it worse, and that what helps is showing confidence alongside the output and keeping accountability with the user ([Goddard, Roudsari & Wyatt, JAMIA 2012](https://academic.oup.com/jamia/article/19/1/121/732254)). An estimating department on bid day has time pressure by design, so the mitigations belong in the file itself.

## Contributing

Tell me where it breaks. Different drawing conventions, different measurement standards, a failure mode not in `docs/failure-modes.md` — those are the most useful issues to open.

MIT licensed.
