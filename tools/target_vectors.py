#!/usr/bin/env python3
"""Conservative line target selection and PNG overlay for SAVED vector PDFs.

All outputs are proposals, never independently verified scale/feature quantities.
No source PDF is written. Ambiguous line candidates are refused, not ranked.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from validate_evidence_register import utf8_output
from vector_readback import EDGE, inspect_pdf


class TargetRefusal(ValueError):
    pass


def _point(p):
    if not isinstance(p, (tuple, list)) or len(p) != 2:
        raise TargetRefusal("endpoint must have exactly two coordinates")
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in p):
        raise TargetRefusal("non-finite or nonnumeric endpoint")
    return (float(p[0]), float(p[1]))


def _segments(item):
    """End-point pairs of everything in one vector item that runs between two points.

    A closed rectangle is stored as one rectangle or quad item, so without its
    edges a shape lying on or beside the wanted line would go unnoticed.
    """
    kind = item.get("type")
    if kind == "line":
        return [(item.get("start"), item.get("end"))]
    if kind not in {"rectangle", "quad", "bezier"}:
        return []
    points = item.get("rect" if kind == "rectangle" else "points")
    if not isinstance(points, (list, tuple)) or len(points) != 4:
        raise TargetRefusal("malformed vector item in the report")
    if kind == "bezier":
        return [(points[0], points[3])]
    if kind == "rectangle":
        x0, y0, x1, y1 = points
        corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    else:  # quad points are stored as upper left, upper right, lower left, lower right
        corners = [points[0], points[1], points[3], points[2]]
    return list(zip(corners, corners[1:] + corners[:1]))


def _deviation(p, q, a, b):
    """Largest distance between an end and its anchor, in the better direction."""
    return min(max(math.dist(p, a), math.dist(q, b)), max(math.dist(p, b), math.dist(q, a)))


def choose_line(report, start, end, tolerance_pt=1.0):
    """Find a single line matching BOTH supplied endpoints within tolerance."""
    if not isinstance(report, dict) or report.get("coordinate_system") != "pymupdf-unrotated-page-points-y-down":
        raise TargetRefusal("unrecognized PDF coordinate basis")
    sha = report.get("source_sha256")
    if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha.lower()):
        raise TargetRefusal("missing source SHA-256")
    if not isinstance(report.get("page_index"), int) or isinstance(report["page_index"], bool) or report["page_index"] < 0:
        raise TargetRefusal("invalid zero-based page index")
    if not isinstance(report.get("page_label"), str) or not report["page_label"]:
        raise TargetRefusal("missing page label")
    if not isinstance(tolerance_pt, (int, float)) or isinstance(tolerance_pt, bool) or not math.isfinite(tolerance_pt) or not 0 < tolerance_pt <= 5:
        raise TargetRefusal("tolerance must be >0 and <=5 PDF points")
    visible, vectors = report.get("visible_rect"), report.get("vectors")
    if (not isinstance(visible, list) or len(visible) != 4 or not isinstance(vectors, list)
            or not isinstance(report.get("hidden_lines"), int)):
        raise TargetRefusal("report has no visible page area, no vector list or no word on hidden lines")
    a, b = _point(start), _point(end)
    if math.dist(a, b) < 1e-6:
        raise TargetRefusal("degenerate line anchor")
    # Each end may be off by the tolerance. A tenth of the anchor length keeps the
    # direction within about 12 degrees; a larger share lets a short line drawn
    # ACROSS the anchor pass as the line itself.
    if tolerance_pt > math.dist(a, b) / 10:
        raise TargetRefusal("tolerance exceeds a tenth of the anchor length; use a smaller one for a short line")
    candidates, other_edges = [], 0
    for item in vectors:
        if not isinstance(item, dict):
            raise TargetRefusal("malformed vector item in the report")
        for p, q in _segments(item):
            deviation = _deviation(_point(p), _point(q), a, b)
            if deviation > tolerance_pt:
                continue
            if item["type"] == "line":
                candidates.append((item, deviation))
            else:
                other_edges += 1
    if len(candidates) != 1:
        raise TargetRefusal(f"expected one unambiguous line; found {len(candidates)} candidates"
                            + (f" and {other_edges} edge(s) of a closed shape or curve" if other_edges else ""))
    if other_edges:
        raise TargetRefusal("ambiguous: a closed shape or curve has an edge between the same ends as the line")
    selected, deviation = candidates[0]
    p, q = _point(selected["start"]), _point(selected["end"])
    low, high = _point(visible[:2]), _point(visible[2:])
    if any(not (low[i] - EDGE <= end_point[i] <= high[i] + EDGE) for end_point in (p, q) for i in (0, 1)):
        raise TargetRefusal("line runs outside the visible page; a person cannot see all of it on the sheet")
    if selected.get("hidden"):
        raise TargetRefusal(f"the line {selected['hidden']}")
    canonical = sorted([list(p), list(q)])
    context = f'{sha}:{report["page_index"]}:{canonical}'
    geometry_hash = hashlib.sha256(context.encode("utf-8")).hexdigest()
    return {"source_sha256": sha, "page_index": report["page_index"],
            "page_label": report["page_label"], "drawing_index": selected.get("drawing_index"),
            "item_index": selected.get("item_index"), "geometry_hash": geometry_hash,
            "start": list(p), "end": list(q), "max_endpoint_deviation_pt": round(deviation, 5),
            "coordinate_system": report["coordinate_system"], "status": "AI_PROPOSED",
            "feature_targeting_verified": False, "visual_location_checked": False,
            "scale_verified": False, "quantity_eligible_for_handoff": False}


def preview_line(pdf_path, selection, output_png, dpi=120):
    """Overlay selected line in memory, export PNG; NEVER save original PDF."""
    import fitz

    pdf = Path(pdf_path)
    png = Path(output_png)
    if png.suffix.lower() != ".png" or png.exists() or not png.parent.is_dir():
        raise TargetRefusal("output PNG must be new in an existing directory")
    if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
        raise TargetRefusal("source PDF required")
    if not isinstance(dpi, int) or isinstance(dpi, bool) or not 72 <= dpi <= 300:
        raise TargetRefusal("DPI must be 72..300")
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    if sha != selection.get("source_sha256"):
        raise TargetRefusal("source SHA changed since geometry selection")
    # A person approves what the picture shows. Draw only a line that is read from
    # the PDF again and is the one that was hashed at selection.
    try:
        report = inspect_pdf(pdf, page_index=selection.get("page_index"))
    except ValueError as exc:
        raise TargetRefusal(f"source cannot be previewed: {exc}") from exc
    line = choose_line(report, selection.get("start"), selection.get("end"), tolerance_pt=0.001)
    if line["geometry_hash"] != selection.get("geometry_hash"):
        raise TargetRefusal("selection does not match the line read from the PDF")
    with fitz.open(pdf) as doc:
        page = doc[line["page_index"]]
        # Explicitly unsaved annotation: pixels are a preview, not native Revu/OPDS markup.
        ink = page.add_line_annot(fitz.Point(*line["start"]), fitz.Point(*line["end"]))
        ink.set_colors(stroke=(1, 0, 0))
        ink.set_border(width=2)
        ink.update()
        pixels = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), annots=True)
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != sha:
        raise TargetRefusal("source PDF changed unexpectedly")
    pixels.save(png)
    return {"png": str(png), "png_sha256": hashlib.sha256(png.read_bytes()).hexdigest(),
            "source_sha256": sha, "visual_location_checked": False,
            "status": "PREVIEW_ONLY_REVIEW_REQUIRED"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf")
    parser.add_argument("page_index", type=int)
    parser.add_argument("x1", type=float)
    parser.add_argument("y1", type=float)
    parser.add_argument("x2", type=float)
    parser.add_argument("y2", type=float)
    parser.add_argument("--tolerance", type=float, default=1.0)
    parser.add_argument("--preview-png")
    args = parser.parse_args(argv)
    utf8_output()
    try:
        report = inspect_pdf(args.pdf, page_index=args.page_index)
        choice = choose_line(report, (args.x1, args.y1), (args.x2, args.y2), args.tolerance)
        if args.preview_png:
            choice["preview"] = preview_line(args.pdf, choice, args.preview_png)
        print(json.dumps(choice, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"REVIEW REQUIRED: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
