# Independent saved-PDF vector readback (research-stage)

`tools/vector_readback.py` inspects a **saved PDF** using PyMuPDF rather than reusing `tools/build_synthetic_sheet.py`'s generator variables. It prints JSON containing the local source SHA-256, exact zero-based page index, page label, rotation, MediaBox/CropBox as stored in the file, the visible page area in the coordinates of the vectors, vector primitives and text blocks.

```bash
pip install pymupdf
python tools/vector_readback.py examples/synthetic_sheet.pdf > /tmp/synthetic-vector-readback.json
python -m unittest discover -s tests -v
```

**The key distinction:** a vector primitive in the PDF is not an approved takeoff line. A sheet can contain several visually plausible polylines (kerb, property, existing utility, leader). This tool does **not** select between them. Every report declares `feature_targeting_verified=false` and `scale_verified=false`. The coordinates count y down from the top of the visible page. Do not feed them into the register or into a Bluebeam MCP payload, which count y up: `to_user_space()` in `tools/target_paths.py` turns them around, also on rotated, cropped and shifted pages.

`drawing_styles` has the colour, width, dashes, layer and opacity of each drawing object, by `drawing_index`; the opacity of a transparency group around it is counted in. `pen_lifted` marks a segment that starts a new part of its path in the very place where the last part ended; without the mark the two look like one line. `text_lines` are the texts line by line, `images` the boxes of the pictures; a page that is mostly a picture is a scan.

**A page that was not read completely is refused**, with the first message of MuPDF: a damaged file that had to be repaired, content that breaks off, a missing form, unknown operators. MuPDF itself goes on after such an error. Messages about fonts and colour profiles do not stop the reader; `reader_messages` has them.

**Left out, and marked.** `layers_off` names the layers that are switched off; what lies on them is not read. Markups saved in the PDF are not read. Their outlines and captions would otherwise come back as lines and text of the sheet, and a markup would confirm itself. `annotations_left_out` says how many there were. A markup flattened into the page cannot be told apart from the drawing.

A line or a curve that is in the file but does not show in full on the sheet carries a `hidden` reason, and `hidden_lines` counts them:

- it is transparent, or it is the edge of a filled area and not a drawn line;
- a clip cuts off a part of it;
- it may be cut off by a clip that the reader cannot judge: any shape but one upright rectangle, or a stroke painted with a pattern, which PyMuPDF lists as a clip. On a page with a soft mask or an empty clip this goes for every line, because PyMuPDF loses count of the clips there;
- too little of it is painted on the rendered sheet: it is white on white, or painted over with white. A quarter has to show, both of the whole line and of its last 10 pt at either end. So a label may cover the middle and a symbol the very tip. In a dashed line only the dashes count, and the end is longer by one gap.

`unpainted` lists the stretches of a line without paint, in points from its start; `shown_in` is the box that a clip leaves of it. With them `tools/target_paths.py` judges a line of many short segments as a whole.

A text block or line with nothing painted in its box carries a `hidden` reason too.

The reader sees paint, not whose paint it is. A covered line with new paint right on top of it, such as a hatch or a filled area, or a covered text with a new one in the same place, is not noticed.

The report is local and read-only; no network, no Bluebeam modification, no automatic quantity. Preserve user PDFs in private local storage only; report JSON containing drawing geometry is also **not suitable for this public repository** unless synthetically generated. Limits protect against unbounded vector/text arrays: 300,000 items unless `max_items` (`--max-items`) allows more, at most 1,000,000.

Choosing a line, the coordinate frames, the views with their scales and the preview are in [vector-paths.md](vector-paths.md). Neither a parsed line nor a matching schedule value establishes that it is the right feature.
