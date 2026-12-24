# Connector notes

Observations from working against Bluebeam's MCP connector. Dated, because connector behaviour changes — see the last section.

## What the connector gives you, and what it doesn't

The vendor's documentation is explicit: the server runs locally, transmits text and metadata, and **non-textual drawing details such as linework and shapes are not transmitted** ([Revu and MCP](https://support.bluebeam.com/revu/resources/revu-mcp.html)). Visual searches return nothing.

That single sentence is the whole design constraint. The agent can create, read and modify markups, set a page scale, and read page information. It cannot see the drawing. The geometry has to come from the PDF's own vector content, read separately — for example with [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/recipes-drawing-and-graphics.html).

MCP itself is an open standard for connecting AI applications to other software ([spec](https://modelcontextprotocol.io/)); the connector is one server among many, and nothing in this method is specific to the protocol.

## Coordinates

PDF space, origin at the lower-left of the page, units of points (72 pt = 1 inch). Paths use a subset of SVG path syntax: `M`, `L`, `C`, `H`, where `H` closes a polygon and is ignored on open shapes.

A warning worth repeating: the `x`, `y`, `width`, `height` properties returned when listing markups are **display** coordinates with a flipped y-axis. They are not interchangeable with the coordinates used to create geometry. Mixing the two produces markups that are plausibly placed and wrong.

## Making a measurement rather than a shape

Creating a `PolyLine` gives you a coloured line. Creating a `PolyLine` **with a measurement intent set in the same call** gives you a live measurement the tool computes and keeps updated.

- Set the intent inside the creation call. Setting it afterwards on an existing markup does not take effect.
- Length and perimeter: `PolyLine` with intent `Perimeter`.
- Area: `Polygon` with intent `Area`.
- Depth or wall area: set as a property on an existing length or area measurement.
- **Counts could not be created as live count measurements** on the version of September 2026; later ones can, see below and [revu-bridge.md](revu-bridge.md). A count-style marker placed this way is a static shape. It will not auto-increment or feed a count total. Use the application's own count tool, then read the result back and tag it like any other markup.

There is no `Length` or `Count` markup *type*. Passing one returns an invalid-type error.

## When a write fails with a bare, generic error

In order:

1. **Check the payload shape.** This has been the cause every time so far. As of 2026-09-17 the working form is plain objects:

   ```jsonc
   { "pageNumber": 1,
     "properties": { "type": "PolyLine", "intent": "Perimeter", "subject": "...", "color": "#1A59D9" },
     "shape": { "path": "M 238.35 1024.0 L 654.47 1024.0" } }
   ```

   An earlier connector version accepted only arrays of `{key, value}` pairs and rejected the form above. Both forms fail with the *same* bare error, so if one does not work, try the other before concluding anything.

2. **Check the host application's log** for whether a transaction was even started for your call. No transaction means the request never arrived, which means it is still your payload.

3. **Confirm reads still work.** If they do, the connector is healthy. Reads and writes fail together on a genuine connector fault, so "reads work, writes don't" is evidence *for* the connector, not against it.

4. **Check the markup type is supported** and that any layer you reference already exists — the connector will not create one.

Only after all four is it reasonable to suspect the connector itself. Starting a fresh conversation cannot fix a malformed request, and the appearance that it might has cost several wasted sessions.

## Further observations (September to November 2026)

Added 2026-12-08. Each item cost at least one wasted round trip. Re-test before relying on any of them.

**Classify the error before touching the payload.** These are document or connector states, not payload faults: "MCP disabled", "Revu needs to be restarted to use MCP", "MCP command already in progress", "No active document", "Cannot modify ReadOnly markups", "Not allowed due to security restrictions", "File is locked". Before asking for a restart, look for an open modal dialog in the application; one such dialog caused three pointless restarts.

**"Needs to be restarted" and "MCP disabled"** (added 2026-12-09). "Revu needs to be restarted to use MCP" came back from an open-file call nine times in two sessions and cleared every time without a restart, after a dialog was closed or the file was opened by hand; every call sent beside it answered "already in progress". Send one call at a time, look for a dialog, retry one read, and only then consider a restart. The opposite case: "MCP disabled" kept coming back after the preference had been ticked in a running application, until the application was restarted.

**Requests**

- `pageNumber` belongs inside each markup. At the top level it returns an invalid page index for any value, which looks like the wrong-document error.
- An `add_markup` batch is all-or-nothing: one self-intersecting area rejects the whole batch. Split self-touching rings first.
- Holes in an area go in `shape.cutouts`; paths close with `H`.
- One call at a time. Parallel calls return "MCP command already in progress".
- Listing all markups of a large document can return more than a megabyte. List per page.
- A custom `status` value is rejected unless a state model defines it.
- A custom-column import replaces the whole column set: export, append, re-import.
- On later builds a count can be created as a polygon with a count intent and a list of centres, and its members moved by setting the centres again. Re-test on your build; the earlier note above still describes what was seen in September.
- A label set through a property change applies to measurements only; on a plain line the text went into the comment.
- Layers can be added to a copy of the PDF with a PDF library before it is opened; the connector then accepts them.
- A length is drawn with its leader a few points off the measured points. The offset is display only, and reviewers ask about it.

**Documents and pages**

- Writes go to whatever document is in front. Page count and page size do not prove which one that is: two documents had the same number of pages of the same size. Prove it by page labels or a text search for a sheet number, immediately before each write batch.
- "Measurement requires a scale" means the page, or the viewport the points fall in, has no scale. A viewport calibration is not visible in the page information; prove it with one disposable length on a printed dimension.
- A page whose MediaBox does not start at 0,0 shifts every markup by that origin. Rotated pages (`/Rotate`) have a displayed frame that differs from the content frame.
- A digitally signed PDF can refuse a page-scale change ("protected scale", reported as a security restriction) while still accepting markups.
- Hide captions and per-segment values on dense sheets; the numbers stay in the markups list.

**Saving and reading back**

- The connector cannot save. On a local file a created measurement lives in the application's memory until a person or a separate step saves it, and the unsaved marker is not set reliably by connector edits. Save after every batch and keep the payloads so a batch can be replayed.
- The application overwrites a measurement's comment with its quantity. Keep traceability in the subject.
- A thumbnail of one markup shows only that markup; it cannot show whether it sits in the right place.
- When reading a saved PDF with a library, group members and replies are separate annotations pointing at a parent (`/IRT`); counting them as markups inflated one count by about half. Page insertion with a PDF library can drop those children and the page scale: compare markup counts per page after any split or merge.
- A markup created or reshaped with a PDF library keeps stale stored quantity text, or a library placeholder. Compute totals from geometry and compare with the stored text; never read the stored text alone.

**Shared sessions**

- In a shared review session, layers and custom columns were refused, and markups that arrived inside an uploaded document were read-only for everyone. Say which markups will stay editable before uploading.
- A `true` from the connector, or an immediate readback, does not prove a session write persisted. Wait for the session to show it, and never resend additions while it lags.
- Large property updates in one call started a long sync and then a "busy" state. Batches of about a hundred were safe.

## Version note

Everything above the "Further observations" section was observed against Revu 21 with the MCP connector as of **2026-09-17**; that section was observed on later builds through November 2026. The payload-shape change described in step 1 happened between July and September 2026. Re-test rather than trusting these notes if they are more than a few weeks stale, and open an issue if behaviour has moved.
