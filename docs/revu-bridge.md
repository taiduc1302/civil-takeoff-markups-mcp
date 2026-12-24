# The bridge to the markup tool

`tools/revu_bridge.py` takes proposals from the register to markups in a PDF and brings the numbers back, one checked step at a time. `tools/saved_markups.py` reads the markups that are saved in a PDF. `tools/revu_stand_in.py` is a stand-in for the program, for tests and for trying the steps offline.

**There is no connection to Revu here, and no live test was run.** The vendor's MCP server is not reimplemented. For the real program a person or an agent with its own connection sends the payload, somebody saves the file, and the bridge reads the saved file.

## The steps

| Step | What it does | Refused if |
|---|---|---|
| preflight | compares register, source PDF, working copy and, with a transport, the host | the register is malformed, the source is another file or revision, the geometry or scale of a row is not good enough, the same line is listed twice or measured already, the copy is the source under another name, shows another drawing, or has a measurement already that carries the plan id or lies in the place of a row, also if it came with the source, the wrong document is in front, or its scale is not the tested one |
| payload | writes the plan: one `add_markup` entry for each row that is `AI_PROPOSED`, and everything that later steps compare with | the preflight found anything. One bad row stops the plan; leave it out by naming the others |
| approval to write | records who let exactly this payload be written into exactly this file by this version of the host | the plan was edited |
| write | looks what is there already, sends the rest once, looks again, saves | there is no approval, or the payload, the file or the host changed since |
| readback | reads the **saved** file and compares every markup with the plan | the file is as it was before the write, or shows another drawing |
| receipt | says for every operation `RECONCILED` or `OPEN`, with the reasons | |
| register | takes the readback into a new register file. Whether the row becomes `MEASURED` is decided by the rules of the [register](markup-register-v2.md) | the row changed since the payload was made, the number is simulated, or the exact version of the program is not recorded |

The approval is one to **write proposals into a copy**. It is not a review of any quantity, and `authenticated` is always `false`: nobody checks who gave it. It holds for one payload, one file and one version of the host, and an edited one is refused. It has no end date. For the real program the command takes it only at a terminal.

### Written once

Each operation has an id, `OP-` and twelve digits, made from source, revision, page, plan row, kind and geometry. It stands at the end of the subject, because the subject survives in the saved file. The same proposal has the same id on every try.

Before anything is sent, the bridge looks for the id in the document and in its journal, `<copy>.journal.jsonl`. The journal is written before and after every call. If something of an earlier run may not be saved yet, it looks at every page, and anything that the approved file does not have stops the run: save the copy and make a new plan. After every call, whatever the answer was, the bridge looks at the document again. What it finds decides, not the answer.

| State | Meaning |
|---|---|
| `WRITTEN`, `ALREADY_THERE` | it is in the document once, with this id |
| `NOT_WRITTEN` | sent, looked, not there. The next run may send it |
| `UNKNOWN` | sent, and the document could not be read. Nothing is sent until it can be |
| `LOST` | it was there and is gone. A person decides; a fresh copy starts again |
| `DUPLICATE` | two markups with one id. A person removes one |
| `WRONG_ID` | another markup than the host named, or one that may be there without its operation id, also after a run that broke off. It is not sent again, and another run does not settle it; a person looks, and a fresh copy starts again |
| `NOT_SENT` | an earlier one has to be settled first |

A row that was measured, sent back and corrected is a new proposal with a new id. Its old markup has to go first: a person removes it from the copy, or the row is drawn into a fresh copy.

A second run on the same copy is refused while the first one is writing. A run that was killed leaves `<copy>.lock` behind; a person deletes it.

### Whose problem an error is

Errors about the connector (`MCP disabled`, `needs to be restarted`, `already in progress`), about the document (no document, read-only, locked, security, no scale) and about the payload are reported apart. Only the bare "error occurred invoking" points at the payload. The texts come from the [connector notes](mcp-notes.md).

## Try it offline

The register in `examples/` is finished, so this uses your own proposals. Take a register of version 2 with rows that are `AI_PROPOSED` and have geometry and a tested scale:

```bash
python tools/revu_stand_in.py sheet.pdf copy.pdf --ratio 500          # a working copy with a scale in it
python tools/revu_bridge.py payload register.json --pdf sheet.pdf --revision A --target copy.pdf --stand-in --out plan.json
python tools/revu_bridge.py approve plan.json --by "Your Name" --ref TRIAL-1 --out approval.json
python tools/revu_bridge.py write plan.json approval.json --stand-in --out written.json
python tools/revu_bridge.py readback plan.json register.json --saved copy.pdf --written written.json --by "Your Name" --receipt receipt.json --out register-2.json
# exits 1: the numbers are simulated, so no status moved
```

The stand-in computes its own numbers and writes real annotations, so the file is read like any other. It signs every markup, and every file that it saves with one, with `STAND-IN, NOT REVU`. The bridge never takes a number from such a file into the register, whichever way it is handed in.

## By hand, or with an agent that has its own connection

This is the way for the real program today, and it needs no connector at all:

```bash
cp sheet.pdf copy.pdf
python tools/revu_bridge.py payload register.json --pdf sheet.pdf --revision A --target copy.pdf --out plan.json --checklist steps.txt
# draw what steps.txt says into the copy and save it
python tools/revu_bridge.py readback plan.json register.json --saved copy.pdf --created-by GUI --host-version 21.10 --by "Your Name" --receipt receipt.json --out register-2.json
```

`--host-version` is the exact version of the program that saved the file, from Help, About. Without it no status moves. It is typed in, so it is no proof.

If an agent sends the payload over its own connection, that is a write as well: run `approve` first, and give the approval to `readback` with `--created-by MCP --approval approval.json`. The file that is read has to be the approved copy. Somebody has to say who drew the markups, `GUI` or `MCP`; nothing is assumed, and nothing checks the answer.

A markup is found by the operation id in its subject. Without one it is found by the plan id, if exactly one measurement in the file carries it and its subject is the planned one. A line drawn by hand may be up to 1 pt off the proposal, with any number of extra clicks, as long as it goes the same way from end to end; the register then holds the points that were drawn. Measurements in the file that nobody planned are listed, and the command ends with exit code 1. What an earlier batch measured in the same copy is not listed again. If it is another one now, is no measurement any more, or is gone from the copy since `payload` was run, its row is named as open. A markup that was not in the copy even then was deleted, or measured in another copy; the file cannot tell which. `payload` and `readback` list its row under `measured_but_not_in_this_copy`, and the exit code stays the same: look whether it should be there. The row itself keeps its old number until somebody sends it back. A row that became `MEASURED` and contradicts its independent evidence is named as open too.

## What may be claimed

Three tiers, from [AGENTS.md](../AGENTS.md):

- `PRODUCT_DOCUMENTED`: the vendor says so.
- `CURRENT_SURFACE_EXPOSED`: a host names it among its tools, with its exact version.
- `LIVE_TESTED`: there is a receipt of this bridge for exactly that version of program and connector, with a markup of that kind read back from the saved file.

`capability_tier()` in `tools/bridge_host.py` applies this. From the stand-in nothing can be claimed at all.

| Capability | Tier | Known from |
|---|---|---|
| Create a markup (`add_markup`) | `PRODUCT_DOCUMENTED`, Revu 21.10 and later | [vendor's tool list](https://support.bluebeam.com/revu/resources/revu-mcp.html), read 2026-12-24 |
| List markups (`list_markups_in_pdf`), page information, set a page scale | `PRODUCT_DOCUMENTED`, 21.9 and later | the same list |
| Create a live length or area | `PRODUCT_DOCUMENTED`, 21.10 and later ("measurement capabilities"). Seen working in September 2026 with a polyline and the intent `Perimeter`, and a polygon and the intent `Area`; the point version was not written down, so this is not `LIVE_TESTED` | [vendor's FAQ](https://community.bluebeam.com/kb/articles/327-2-can-mcp-support-qto-and-measurements), read 2026-12-24; [connector notes](mcp-notes.md); `examples/synthetic_sheet_marked.pdf` |
| Create a live count | `PRODUCT_DOCUMENTED`, 21.10 and later. Not possible in September 2026, seen later with a count intent. This bridge sends none, because no payload for one was tested here | the same FAQ and notes |
| Create a volume | not known. Draw the area and set its depth in the program | [connector notes](mcp-notes.md) |
| Save the file | no such tool in the vendor's list; a person saves | the same list; [connector notes](mcp-notes.md) |
| Read a saved length and area from the PDF | tested on one saved example, 9 measurements | `tests/test_saved_markups.py` |
| Read a saved count or volume from the PDF | number shown, never accepted: no saved example was available | `tests/test_saved_markups.py` |

Re-test instead of trusting this table if it is more than a few weeks old.

## Acceptance on a real Revu (opt-in, not done yet)

For somebody with Windows, a Revu version with the connector and half an hour. Use a **disposable copy of the synthetic sheet**, never a project file.

1. Write down the exact version of Revu (Help, About), of the connector or client, and of Windows, and the date.
2. Save the list of tools that the client shows. It decides the tier `CURRENT_SURFACE_EXPOSED`.
3. Copy `examples/synthetic_sheet.pdf`, open the copy, set the page scale to 1:500, save, close every other document.
4. Make a register with one length, one area and one `QA CHECK - DO NOT SUM` line on the plan view, and a plan with `payload`. Let a person run `approve` for it.
5. Send the payload once. Keep the answer as it came, also if it is an error.
6. Send **nothing** again. List the markups and look for the operation ids. Is each there exactly once?
7. Save. Run `readback` on the saved file, with the version, `--created-by MCP` and the approval. Every operation has to be `RECONCILED`.
8. Change one line in Revu by hand, save, run `readback` again. That operation has to be `OPEN`.
9. Provoke what can be provoked safely: another document in front, the copy opened read-only, a page without a scale, the program closed before saving. Write down the exact text of each error.
10. Create a count by hand and save. Keep the file: it is the example that `saved_markups.py` lacks.

What proves it: the plan, the answer of the connector, the saved PDF, the receipt, the screenshots of the version and the tool list. A receipt of this way says `by hand`, so it does not make anything `LIVE_TESTED` by itself. For that a transport for the real host has to run the same steps, and its receipt has to name the versions.

## What is tested and what is not

Tested offline, with synthetic files: every refusal named above; timeouts before, during and after a write; malformed payloads and answers; missing capabilities; half a batch; a killed run; a damaged journal; zero, stale and contradicting numbers; another subject, page, scale, unit, kind or geometry in the saved file. One real saved file is read, `examples/synthetic_sheet_marked.pdf`.

Not tested, and not claimed:

- **Whether Revu takes this payload, answers like the stand-in, or measures like it.** The payload has the form that worked in September 2026. Rotated and cropped pages are tested with the stand-in only.
- **Whether the errors still have these texts.** An unknown text is reported as an unknown connector error.
- **Shared sessions.** They are refused, because a write that is late there looks like a write that is lost.

Limits:

- A write that takes effect after the bridge has looked is found by the next run before anything is sent. If it takes effect in the short time between that look and the next call, there are two markups. The run then reports `DUPLICATE`.
- An agent that sends the payload over its own connection has no journal. If it sends twice, there are two markups; the readback finds them and leaves the operation open.
- The journal, the plan, the approval and the receipt are text files. They stop a mistake, not somebody who edits them. The same goes for the signature of the stand-in.
- Reconciled means that the saved file holds the planned geometry at the tested scale. It says nothing about whether the line lies on the right feature. That is the location check of the register.
- An outline that touches itself without crossing is accepted: a cut-out over a bridge, or two parts that meet in a point. How the program measures those was not tried.
- A foreign markup without an id of its own (`/NM`) is known by its subject only. An unsaved one that takes the place of a deleted one with the same subject is not noticed.
- After a write, a foreign markup that somebody adds to the copy ends the approval. A foreign markup that somebody only edits is not noticed.
- Where a detail scale lies inside a page scale, two scales cover the markup and the preflight refuses it. A transport for a real host has to say which one applies.
- A copy counts as the same drawing if its pages look the same at 72 dpi with the markups left out, and have the same size, rotation and label.
- Feet and inches, several scales inside one markup, arcs and cut-outs are not read. They come back as open, with the reason.
