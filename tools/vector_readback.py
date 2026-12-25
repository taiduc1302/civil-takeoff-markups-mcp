#!/usr/bin/env python3
"""Read vector geometry and text from a SAVED PDF, independent of fixture source.

Markups saved in the file are left out: a markup cannot confirm itself. A line, a
curve or a text that is in the file but does not show on the sheet is marked as hidden.

Local-only inspection; does NOT identify the intended civil drawing feature or
calibrate a scale. PyMuPDF coordinates are returned in its page coordinate
system, not in Bluebeam MCP write coordinates. Coordinate mapping is a
separate gated task.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

EDGE = 0.01  # points; a line drawn exactly on the edge of the page or of a clip is still visible
SHOWN = 0.25  # part of a line that must show, of all of it and of either end: a label may cover a stretch
END = 10  # points, 3.5 mm on paper: the end of a line; a symbol such as a manhole may cover the very tip
EVERYWHERE = (-math.inf, -math.inf, math.inf, math.inf)
CUT_OFF = "is cut off by a clip: a part of it is in the file but never on the sheet"
LONGEST = 20000  # points, 7 m on paper; what is longer is not looked at piece by piece
# No line is lost by these. Where layer marks and clips cross, as in most CAD exports, a line loses at most its layer name.
HARMLESS = re.compile(r"\b(?:fonts?|glyphs?|cmap|encoding|icc|metadata)\b|marked content sequence / clip nesting", re.I)
MAX_ITEMS = 300000  # lines and shapes of one page; 87 real CAD sheets had 107,000 to 898,000 of them, half of the sheets under 177,000
MOST_ITEMS = 1000000  # what max_items can allow; about 2.5 GB of memory
ITEMS_HELP = f"refuse a page with more lines and shapes than that; at most {MOST_ITEMS}, which takes minutes and some GB of memory"
SAVE_ANEW = "Open the file in the PDF program, save it anew, compare it with the original and use that file"
FLAT = 0.02  # points; how far a curve may lie from the short lines that stand for it, 4 mm on the ground at 1:500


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


def along(path, distance):
    """(point, direction) at this distance from the start of a list of points; None beyond a path without length."""
    found = None
    for (x, y), (u, v) in zip(path, path[1:]):
        length = math.dist((x, y), (u, v))
        if length:
            dx, dy = (u - x) / length, (v - y) / length
            step = min(distance, length)
            found = (x + step * dx, y + step * dy), (dx, dy)
            if distance <= length:
                break
            distance -= length
    return found


def path_length(path):
    return math.fsum(math.dist(p, q) for p, q in zip(path, path[1:]))


def flat_curve(points):
    """(points of short lines that stand for a cubic curve, the most by which they are shorter than it).

    A curve lies within the hull of its four points and is no longer than the way over them. So the curve is
    halved until the two inner points lie within FLAT of the straight line between the ends, and the way over
    all inner points less the way over the ends is a limit for the length that is lost.
    """
    def beside(p, a, b):
        length = math.dist(a, b)
        part = length and ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / length ** 2
        part = min(1, max(0, part))
        return math.dist(p, (a[0] + part * (b[0] - a[0]), a[1] + part * (b[1] - a[1])))

    def middle(p, q):
        return (p[0] + q[0]) / 2, (p[1] + q[1]) / 2

    flat, lost, todo = [list(points[0])], [], [(*points, 0)]
    while todo:
        a, b, c, d, depth = todo.pop()
        if depth < 16 and max(beside(b, a, d), beside(c, a, d)) > FLAT:
            ab, bc, cd = middle(a, b), middle(b, c), middle(c, d)
            abc, bcd = middle(ab, bc), middle(bc, cd)
            half = middle(abc, bcd)
            todo += [(half, bcd, cd, d, depth + 1), (a, ab, abc, half, depth + 1)]
        else:
            flat.append(list(d))
            lost.append(math.dist(a, b) + math.dist(b, c) + math.dist(c, d) - math.dist(a, d))
    return flat, math.fsum(lost)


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


def _pen_lifted(page):
    """(cells of 0.01 pt where the pen was lifted and set down again at the same place, errors that the page gave).

    PyMuPDF does not tell where a new part of a path starts. If it starts where the last part ended, the line
    seems to go on there, also at a branch.
    """
    from fitz import mupdf

    cells = set()

    class Walk(mupdf.FzPathWalker2):
        def __init__(self, ctm):
            super().__init__()
            self.to_page = ctm.a, ctm.b, ctm.c, ctm.d, ctm.e, ctm.f
            self.start = self.last = None
            self.use_virtual_moveto()
            self.use_virtual_lineto()
            self.use_virtual_curveto()
            self.use_virtual_closepath()

        def moveto(self, _, x, y):
            if self.last and math.dist(self.on_page(x, y), self.last) < 0.001:
                column, row = (math.floor(100 * value) for value in self.last)
                cells.update((column + i, row + j) for i in (-1, 0, 1) for j in (-1, 0, 1))
            self.start = self.last = self.on_page(x, y)

        def on_page(self, x, y):
            a, b, c, d, e, f = self.to_page
            return a * x + c * y + e, b * x + d * y + f

        def lineto(self, _, x, y):
            self.last = self.on_page(x, y)

        def curveto(self, _, *numbers):
            self.last = self.on_page(*numbers[-2:])

        def closepath(self, _):
            self.last = self.start

    class Strokes(mupdf.FzDevice2):
        def stroke_path(self, _, path, stroke, ctm, *rest):
            walk = Walk(ctm)
            mupdf.fz_walk_path(mupdf.FzPath(mupdf.ll_fz_keep_path(path)), walk, walk.m_internal)

    strokes, cookie = Strokes(), mupdf.FzCookie()
    strokes.use_virtual_stroke_path()
    mupdf.fz_run_page(mupdf.FzPage(page.this), strokes, mupdf.FzMatrix(), cookie)
    mupdf.fz_close_device(strokes)
    return cells, cookie.m_internal.errors


def dash_ink(dashes):
    """(part of a line that its dash pattern paints, its longest gap), from a pattern like "[ 5 3 ] 0"."""
    lengths = [float(number) for number in dashes.split("]")[0].strip("[ ").split()]
    lengths *= 2  # with an odd number of them, dash and gap change places in the second round
    return (sum(lengths[::2]) / sum(lengths), max(lengths[1::2])) if any(lengths) else (1, 0)


def _beside(drawing):
    """How far beside a white line to look for paint; None for any other line, which has to show by its own ink."""
    white = drawing["color"] is None or min(drawing["color"]) > 0.99
    return drawing["width"] / 2 + 1 if white else None


def _paint_seen(painted, path, distance, beside, pixel):
    """Is there paint on the rendered sheet at this distance along a line?

    Looks half a pixel to either side of the line, because its ink can fall on one side only. A white line
    shows when it has paint on both sides: see _beside.
    """
    (x, y), (dx, dy) = along(path, distance)
    near = pixel / 2
    return (painted(x - near * dy, y + near * dx) or painted(x + near * dy, y - near * dx)
            or beside is not None and (painted(x - beside * dy, y + beside * dx) and painted(x + beside * dy, y - beside * dx)))


def _shows(painted, path, start, end, beside, pixel, ink):
    """Is enough of the path between these two distances on the rendered sheet? ink: the part that its dashes paint."""
    length = end - start
    if length <= 0:
        return False
    steps = math.ceil(2 * length) if ink < 1 else min(200, math.ceil(2 * length))  # wider steps can miss every dash
    missing = max(1, SHOWN * ink * steps)
    for step in range(steps):
        missing -= _paint_seen(painted, path, start + (step + 0.5) * length / steps, beside, pixel)
        if missing <= 0:
            return True
    return False


def unpainted(painted, path, beside, pixel, gap):
    """[from, to] along the path for every stretch without paint, to half a point.

    A gap between two dashes is left out. At an end of the path nobody can tell yet whether it is one:
    the line can go on in the next item of the file.
    """
    length, bare = path_length(path), []
    if length > LONGEST:
        return [[0, length]]
    steps = math.ceil(2 * length)
    for step in range(steps):
        if not _paint_seen(painted, path, (step + 0.5) * length / steps, beside, pixel):
            if bare and bare[-1][1] == step:
                bare[-1][1] = step + 1
            else:
                bare.append([step, step + 1])
    return [[round(number * length / steps, 2) for number in (start, end)] for start, end in bare
            if start == 0 or end == steps or (end - start) * length / steps > gap + 1]


def _left_by(clips):
    """What several clips together leave visible."""
    boxes = [EVERYWHERE, *clips]
    return [*(max(box[i] for box in boxes) for i in (0, 1)), *(min(box[i] for box in boxes) for i in (2, 3))]


def _never_whole(drawing, clips, path):
    """Reason why a line in the file cannot show in full, whatever is painted around it, or None."""
    if "s" not in drawing["type"]:
        return "is the edge of a filled area, not a drawn line"
    if drawing["stroke_opacity"] == 0:
        return "is transparent"
    if None in clips:
        return "may be cut off by a clip that the reader cannot judge, so how much of it shows is unknown"
    left = _left_by(clips)
    if any(not (left[i] - EDGE <= point[i] <= left[i + 2] + EDGE) for point in path for i in (0, 1)):
        return CUT_OFF
    return None


def _why_blank(drawing, painted, pixel, path):
    """Reason why too little of a line is seen on the rendered sheet, or None."""
    beside, length, (ink, gap) = _beside(drawing), path_length(path), dash_ink(drawing["dashes"])
    if not _shows(painted, path, 0, length, beside, pixel, ink):
        return "does not show on the rendered sheet: blank, or painted over"
    reach = min(length, END + gap)
    if not all(_shows(painted, path, *stretch, beside, pixel, ink) for stretch in ((0, reach), (length - reach, length))):
        return "does not show near both of its ends on the rendered sheet: blank there, or painted over"
    return None


def inspect_pdf(path, page_index=0, max_items=MAX_ITEMS):
    """Return explicit source-identified candidates, never approved quantities.

    A page that MuPDF could not read completely is refused, because nobody knows what is missing. MuPDF goes on
    after an error and only says so on the screen, in front of the result.
    """
    try:
        import fitz
    except ImportError as exc:
        raise RuntimeError("PyMuPDF is required: pip install pymupdf") from exc
    tools = fitz.TOOLS
    before = tools.mupdf_display_errors(), tools.mupdf_display_warnings()
    tools.mupdf_display_errors(False)
    tools.mupdf_display_warnings(False)
    tools.mupdf_warnings()  # forgets what it said about another file
    try:
        report = _inspect(fitz, path, page_index, max_items)
        said = [line for line in tools.mupdf_warnings().splitlines() if line.strip() and "repeated" not in line]
    except fitz.mupdf.FzErrorBase as exc:
        raise ValueError(f"the PDF cannot be read: {exc}") from exc
    finally:
        tools.mupdf_display_errors(before[0])
        tools.mupdf_display_warnings(before[1])
    lost = [line for line in said if not HARMLESS.search(line)]
    if lost:
        raise ValueError(f"the page could not be read completely, so lines may be missing: {lost[0]}. {SAVE_ANEW}")
    return {**report, "reader_messages": said}


def _inspect(fitz, path, page_index, max_items):
    path = Path(path)
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise ValueError("expected an existing .pdf file")
    if not isinstance(page_index, int) or isinstance(page_index, bool):
        raise ValueError("page_index must be an integer")
    if not isinstance(max_items, int) or isinstance(max_items, bool) or not 1 <= max_items <= MOST_ITEMS:
        raise ValueError(f"max_items must be in 1..{MOST_ITEMS}")
    raw_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    with fitz.open(path) as document:
        if not document.is_pdf:
            raise ValueError("file content is not a PDF")
        if document.needs_pass:
            raise ValueError("password-protected PDF cannot be inspected")
        if page_index < 0 or page_index >= len(document):
            raise ValueError("page index out of bounds")
        page = document[page_index]
        off = sorted({layer["name"] for layer in document.get_ocgs().values() if not layer["on"]})
        left_out = sum(kind not in (fitz.PDF_ANNOT_LINK, fitz.PDF_ANNOT_POPUP) for _, kind, _ in page.annot_xrefs())
        # In memory only: drop the markups, and the rotation that vectors and text ignore as well.
        document.xref_set_key(page.xref, "Annots", "null")
        page = document.reload_page(page)
        rotation, visible = page.rotation, _visible_rect(page)
        page.set_rotation(0)
        zoom = min(2, math.sqrt(4e7 / max(visible[2] * visible[3], 1)))
        sheet = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
        pixels, wide, high, stride = sheet.samples, sheet.width, sheet.height, sheet.stride

        def painted(x, y):
            column, row = math.floor(x * zoom), math.floor(y * zoom)
            return 0 <= column < wide and 0 <= row < high and pixels[row * stride + column] < 255

        def blank(box):
            left, top = (max(0, math.floor(value * zoom)) for value in box[:2])
            right, bottom = min(wide, math.ceil(box[2] * zoom)), min(high, math.ceil(box[3] * zoom))
            return not any(pixels[row * stride + left:row * stride + right].strip(b"\xff")
                           for row in range(top, bottom))

        drawings = page.get_drawings(extended=True)
        known = _clips_are_known(page, sum(drawing["type"] == "clip" for drawing in drawings))
        lifted, errors = _pen_lifted(page)
        if document.is_repaired or errors:
            raise ValueError("the file is damaged and was repaired while it was read, so lines may be missing. " + SAVE_ANEW
                             if document.is_repaired else "the page could not be read completely, so lines may be missing: "
                             + (fitz.TOOLS.mupdf_warnings().splitlines() or ["no reason given"])[0] + f". {SAVE_ANEW}")
        vectors, styles, clips, faded, drawing_index, hidden_lines = [], [], [], [], -1, 0
        for drawing in drawings:
            level = drawing["level"]
            del clips[level:]
            clips += [None] * (level - len(clips))  # a clip by text or image has a level but is not listed
            faded = [(depth, opacity) for depth, opacity in faded if depth < level]
            if drawing["type"] == "group" or drawing["type"].startswith("clip"):
                clips.append(_clip_box(drawing))
                faded.append((level, drawing.get("opacity", 1)))
                continue
            drawing_index += 1
            styles.append({"color": drawing.get("color") and [round(part, 3) for part in drawing["color"]],
                           "width": drawing.get("width") and round(drawing["width"], 3),
                           "dashes": drawing.get("dashes"), "layer": drawing.get("layer") or None,
                           "opacity": drawing.get("stroke_opacity")
                           and round(math.prod([opacity for _, opacity in faded], start=drawing["stroke_opacity"]), 3)})
            for item_index, item in enumerate(drawing["items"]):
                if len(vectors) >= max_items:
                    raise ValueError(f"the page has more than {max_items} lines and shapes" + (
                        f"; allow more, up to {MOST_ITEMS}, with --max-items or max_items" if max_items < MOST_ITEMS else ", more than this tool takes"))
                kind = item[0]
                if kind == "l":
                    shape = {"type": "line", "start": _point(item[1]), "end": _point(item[2])}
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
                if kind in "lc":
                    x, y = shape["start"] if kind == "l" else shape["points"][0]
                    if (math.floor(100 * x), math.floor(100 * y)) in lifted:
                        shape["pen_lifted"] = True
                    path = [shape["start"], shape["end"]] if kind == "l" else flat_curve(shape["points"])[0]
                    hidden = _never_whole(drawing, clips if known else [None], path)
                    if hidden in (None, CUT_OFF):
                        bare = unpainted(painted, path, _beside(drawing), 1 / zoom, dash_ink(drawing["dashes"])[1])
                        if bare:
                            shape["unpainted"] = bare
                    if hidden == CUT_OFF:
                        shape["shown_in"] = [round(max(-1e7, min(1e7, float(side))), 5) for side in _left_by(clips)]
                    hidden = hidden or _why_blank(drawing, painted, 1 / zoom, path)
                    if hidden:
                        shape["hidden"] = hidden
                        hidden_lines += 1
                shape.update({"drawing_index": drawing_index, "item_index": item_index})
                vectors.append(shape)
        texts, texts_hidden = [], "nothing shows in its box: the text is invisible, white, or painted over"
        for block in page.get_text("blocks"):
            if len(texts) >= max_items:
                raise ValueError("text block limit exceeded; inspect a smaller page")
            if len(block) > 6 and block[6] != 0:
                continue
            value = block[4].strip()
            if value:
                texts.append({"bbox": _bbox(block[:4]), "text": value})
                if blank(block[:4]):
                    texts[-1]["hidden"] = texts_hidden
        lines = []
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", ()):
                value = "".join(span["text"] for span in line["spans"]).strip()
                if value:
                    lines.append({"bbox": _bbox(line["bbox"]), "text": value})
                    if blank(line["bbox"]):
                        lines[-1]["hidden"] = texts_hidden
        images = [_bbox(image["bbox"]) for image in page.get_image_info()]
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
            "layers_off": off,
            "hidden_lines": hidden_lines,
            "read_only": True,
            "feature_targeting_verified": False,
            "scale_verified": False,
            "vectors": vectors,
            "drawing_styles": styles,
            "text_blocks": texts,
            "text_lines": lines,
            "images": images,
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print the lines, shapes and texts of one page of a saved PDF as JSON.")
    parser.add_argument("pdf")
    parser.add_argument("page_index", type=int, nargs="?", default=0, help="counted from zero")
    parser.add_argument("--max-items", type=int, default=MAX_ITEMS, help=ITEMS_HELP)
    args = parser.parse_args(argv)
    try:
        report = inspect_pdf(args.pdf, page_index=args.page_index, max_items=args.max_items)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"UNRESOLVED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
