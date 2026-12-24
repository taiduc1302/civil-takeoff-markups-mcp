#!/usr/bin/env python3
"""Read vector geometry and text from a SAVED PDF, independent of fixture source.

Markups saved in the file are left out: a markup cannot confirm itself. A line or
a text that is in the file but does not show on the sheet is marked as hidden.

Local-only inspection; does NOT identify the intended civil drawing feature or
calibrate a scale. PyMuPDF coordinates are returned in its page coordinate
system, not in Bluebeam MCP write coordinates. Coordinate mapping is a
separate gated task.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

EDGE = 0.01  # points; a line drawn exactly on the edge of the page or of a clip is still visible
SHOWN = 0.25  # part of a line that must show, of all of it and of either end: a label may cover a stretch
END = 10  # points, 3.5 mm on paper: the end of a line; a symbol such as a manhole may cover the very tip
EVERYWHERE = (-math.inf, -math.inf, math.inf, math.inf)


def _point(point):
    x, y = float(point.x), float(point.y)
    if not math.isfinite(x) or not math.isfinite(y):
        raise ValueError("non-finite vector coordinate")
    return [round(x, 5), round(y, 5)]


def _bbox(box):
    return [round(float(v), 5) for v in box]


def _stored_cropbox(page):
    """CropBox as stored in the file (PDF user space, y up), like the MediaBox.

    PyMuPDF returns it with y counted down from the top of the MediaBox.
    """
    media, crop = page.mediabox, page.cropbox
    return _bbox((crop.x0, media.y1 - crop.y1, crop.x1, media.y1 - crop.y0))


def _visible_rect(page):
    """Area a person can see, in the coordinate system of the vectors below."""
    width, height = page.rect.width, page.rect.height
    if page.rotation % 180:
        width, height = height, width
    return _bbox((0, 0, width, height))


def _clip_box(clip):
    """Area left visible by a clip as (x0, y0, x1, y1), or None if it is not one upright rectangle."""
    if clip["type"] == "group":
        return EVERYWHERE
    if clip["type"] != "clip" or clip.get("even_odd") is None or not clip["items"]:
        return None  # without a fill rule it is not an area but a stroke painted with a pattern
    points = []
    for kind, *shape in clip["items"]:
        if kind == "re":
            points += [shape[0].tl, shape[0].tr, shape[0].br, shape[0].bl]
        elif kind == "qu":
            points += [shape[0].ul, shape[0].ur, shape[0].lr, shape[0].ll]
        elif kind == "l":
            points += shape
        else:
            return None
    xs, ys = [p.x for p in points], [p.y for p in points]
    box = min(xs), min(ys), max(xs), max(ys)
    on_corners = all(min(p.x - box[0], box[2] - p.x) <= EDGE and min(p.y - box[1], box[3] - p.y) <= EDGE
                     for p in points)
    upright = all(min(abs(p.x - q.x), abs(p.y - q.y)) <= EDGE for p, q in zip(points, points[1:] + points[:1]))
    return box if on_corners and upright else None


def _clips_are_known(page, listed):
    """False if PyMuPDF does not list every clip.

    After a soft mask or an empty clip it loses count, and a line that is cut off comes
    back as if no clip lay around it. A stroke painted with a pattern is on its list too.
    """
    from fitz import mupdf

    class Count(mupdf.FzDevice2):
        clips = masks = 0

        def clip_path(self, *_):
            self.clips += 1

        clip_stroke_path = clip_path

        def begin_mask(self, *_):
            self.masks += 1

    count = Count()
    count.use_virtual_clip_path()
    count.use_virtual_clip_stroke_path()
    count.use_virtual_begin_mask()
    mupdf.fz_run_page(mupdf.FzPage(page.this), count, mupdf.FzMatrix(), mupdf.FzCookie())
    mupdf.fz_close_device(count)
    return not count.masks and count.clips == listed


def _shows(painted, start, end, width, pixel, ink):
    """Is enough of this stretch of a line on the rendered sheet? ink: the part that its dash pattern paints.

    Looks half a pixel to either side of the line, because its ink can fall on one side only, and beside
    the line: a white line shows when it has paint on both sides.
    """
    length = math.dist(start, end)
    if not length:
        return False
    dx, dy = (end[0] - start[0]) / length, (end[1] - start[1]) / length
    near, beside = pixel / 2, width / 2 + 1
    steps = math.ceil(2 * length) if ink < 1 else min(200, math.ceil(2 * length))  # wider steps can miss every dash
    missing = max(1, SHOWN * ink * steps)
    for step in range(steps):
        along = (step + 0.5) * length / steps
        x, y = start[0] + along * dx, start[1] + along * dy
        missing -= (painted(x - near * dy, y + near * dx) or painted(x + near * dy, y - near * dx)
                    or (painted(x - beside * dy, y + beside * dx) and painted(x + beside * dy, y - beside * dx)))
        if missing <= 0:
            return True
    return False


def _why_hidden(drawing, clips, painted, pixel, start, end):
    """Reason why a line in the file does not show in full on the sheet, or None."""
    if "s" not in drawing["type"]:
        return "is the edge of a filled area, not a drawn line"
    if drawing["stroke_opacity"] == 0:
        return "is transparent"
    if None in clips:
        return "may be cut off by a clip that the reader cannot judge, so how much of it shows is unknown"
    if any(not (box[i] - EDGE <= end_point[i] <= box[i + 2] + EDGE)
           for box in clips for end_point in (start, end) for i in (0, 1)):
        return "is cut off by a clip: a part of it is in the file but never on the sheet"
    dashes = [float(number) for number in drawing["dashes"].split("]")[0].strip("[ ").split()]
    dashes *= 2  # with an odd number of them, dash and gap change places in the second round
    ink = sum(dashes[::2]) / sum(dashes) if any(dashes) else 1
    if not _shows(painted, start, end, drawing["width"], pixel, ink):
        return "does not show on the rendered sheet: blank, or painted over"
    reach = min(1, (END + max(dashes[1::2], default=0)) / math.dist(start, end))
    for tip, other in ((start, end), (end, start)):
        inner = [a + reach * (b - a) for a, b in zip(tip, other)]
        if not _shows(painted, tip, inner, drawing["width"], pixel, ink):
            return "does not show near both of its ends on the rendered sheet: blank there, or painted over"
    return None


def inspect_pdf(path, page_index=0, max_items=10000):
    """Return explicit source-identified candidates, never approved quantities."""
    try:
        import fitz
    except ImportError as exc:
        raise RuntimeError("PyMuPDF is required: pip install pymupdf") from exc
    path = Path(path)
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise ValueError("expected an existing .pdf file")
    if not isinstance(page_index, int) or isinstance(page_index, bool):
        raise ValueError("page_index must be an integer")
    if not isinstance(max_items, int) or isinstance(max_items, bool) or not 1 <= max_items <= 100000:
        raise ValueError("max_items must be in 1..100000")
    raw_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    with fitz.open(path) as document:
        if not document.is_pdf:
            raise ValueError("file content is not a PDF")
        if document.needs_pass:
            raise ValueError("password-protected PDF cannot be inspected")
        if page_index < 0 or page_index >= len(document):
            raise ValueError("page index out of bounds")
        page = document[page_index]
        left_out = sum(kind not in (fitz.PDF_ANNOT_LINK, fitz.PDF_ANNOT_POPUP) for _, kind, _ in page.annot_xrefs())
        # In memory only: drop the markups, and the rotation that vectors and text ignore as well.
        document.xref_set_key(page.xref, "Annots", "null")
        page = document.reload_page(page)
        rotation, visible = page.rotation, _visible_rect(page)
        page.set_rotation(0)
        zoom = min(2, math.sqrt(4e7 / max(visible[2] * visible[3], 1)))
        sheet = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
        pixels = sheet.samples

        def painted(x, y):
            column, row = math.floor(x * zoom), math.floor(y * zoom)
            return (0 <= column < sheet.width and 0 <= row < sheet.height
                    and pixels[row * sheet.stride + column] < 255)

        def blank(box):
            left, top = (max(0, math.floor(value * zoom)) for value in box[:2])
            right, bottom = min(sheet.width, math.ceil(box[2] * zoom)), min(sheet.height, math.ceil(box[3] * zoom))
            return not any(pixels[row * sheet.stride + left:row * sheet.stride + right].strip(b"\xff")
                           for row in range(top, bottom))

        drawings = page.get_drawings(extended=True)
        known = _clips_are_known(page, sum(drawing["type"] == "clip" for drawing in drawings))
        vectors, clips, drawing_index, hidden_lines = [], [], -1, 0
        for drawing in drawings:
            level = drawing["level"]
            del clips[level:]
            clips += [None] * (level - len(clips))  # a clip by text or image has a level but is not listed
            if drawing["type"] == "group" or drawing["type"].startswith("clip"):
                clips.append(_clip_box(drawing))
                continue
            drawing_index += 1
            for item_index, item in enumerate(drawing["items"]):
                if len(vectors) >= max_items:
                    raise ValueError("vector item limit exceeded; inspect a smaller page")
                kind = item[0]
                if kind == "l":
                    shape = {"type": "line", "start": _point(item[1]), "end": _point(item[2])}
                    hidden = _why_hidden(drawing, clips if known else [None], painted, 1 / zoom,
                                         shape["start"], shape["end"])
                    if hidden:
                        shape["hidden"] = hidden
                        hidden_lines += 1
                elif kind == "re":
                    shape = {"type": "rectangle", "rect": _bbox(item[1])}
                elif kind == "c":
                    shape = {"type": "bezier", "points": [_point(v) for v in item[1:5]]}
                elif kind == "qu":
                    quad = item[1]
                    shape = {"type": "quad", "points": [_point(getattr(quad, name)) for name in
                                                      ("ul", "ur", "ll", "lr")]}
                else:
                    shape = {"type": "unsupported", "operator": str(kind)}
                shape.update({"drawing_index": drawing_index, "item_index": item_index})
                vectors.append(shape)
        texts = []
        for block in page.get_text("blocks"):
            if len(texts) >= max_items:
                raise ValueError("text block limit exceeded; inspect a smaller page")
            if len(block) > 6 and block[6] != 0:
                continue
            value = block[4].strip()
            if value:
                texts.append({"bbox": _bbox(block[:4]), "text": value})
                if blank(block[:4]):
                    texts[-1]["hidden"] = "nothing shows in its box: the text is invisible, white, or painted over"
        return {
            "schema_version": 1,
            "source_sha256": raw_hash,
            "page_index": page_index,
            "page_label": page.get_label() or str(page_index + 1),
            "rotation_degrees": rotation,
            "mediabox": _bbox(page.mediabox),
            "cropbox": _stored_cropbox(page),
            "page_box_coordinate_system": "pdf-user-space-y-up",
            "coordinate_system": "pymupdf-unrotated-page-points-y-down",
            "visible_rect": visible,
            "annotations_left_out": left_out,
            "hidden_lines": hidden_lines,
            "read_only": True,
            "feature_targeting_verified": False,
            "scale_verified": False,
            "vectors": vectors,
            "text_blocks": texts,
        }


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (1, 2):
        print("Usage: python tools/vector_readback.py file.pdf [zero-based-page-index]", file=sys.stderr)
        return 2
    try:
        page = int(args[1]) if len(args) == 2 else 0
        report = inspect_pdf(args[0], page_index=page)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"UNRESOLVED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
