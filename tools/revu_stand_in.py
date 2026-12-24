#!/usr/bin/env python3
"""A stand-in for Revu and its connector, for tests and for trying the bridge offline. This is NOT Revu.

    python tools/revu_stand_in.py sheet.pdf copy.pdf --ratio 500 [--page 1 --box X0 Y0 X1 Y1]

The command makes the working copy and stores a scale in it, which in real work a person does in the program.
`StandIn` then takes payloads, writes annotations into that copy and saves it, so that the same reader reads it
as a real file. It computes each number itself, from the path in the payload and the scale stored with the page.

What it shows: that the steps of the bridge fit together and what they do when something goes wrong. What it
cannot show: that Revu accepts a payload, answers like this or measures like this. Every markup and file it
writes is signed with that, and the bridge never records a number from it.

Exit codes: 0 the copy was made, 2 refused.
"""
from __future__ import annotations

import argparse
import hashlib
import math
import sys
from pathlib import Path

from bridge_host import AUTHOR, NEEDED, HostError, HostTimeout, Transport
from saved_markups import NO_MARKUP, read_saved
from validate_evidence_register import utf8_output

DESCRIPTION = {"host": "stand-in, not Revu", "host_version": "0.1", "connector_version": "0.1", "stand_in": True,
               "tools": list(NEEDED), "measurements": ["Length", "Area"], "payload_form": "objects"}
BARE = "An error occurred invoking 'add_markup'."  # all that the real connector says about a payload it cannot read
KEYS = {("PolyLine", "Perimeter"): ("/PolyLineDimension", 130, "m"), ("Polygon", "Area"): ("/PolygonDimension", 129, "sq m")}


def measure_text(ratio):
    """The /Measure dictionary of a scale, in the form of the saved example."""
    number = "<< /Type /NumberFormat /U ({}) /C {} /D 100 /SS () >>"
    per_point = f"{ratio * 0.0254 / 72:.7g}"
    return (f"<< /Type /Measure /Subtype /RL /R (1 mm = {ratio / 1000:g} m) /X [ {number.format('m', per_point)} ] "
            f"/D [ {number.format('m', 1)} ] /A [ {number.format('sq m', 1)} ] >>")


def make_copy(source, target, scales):
    """Write a working copy of the source with these scales in it: [(page index, box or None, ratio)]."""
    import fitz
    if Path(target).exists():
        raise ValueError("the working copy exists already")
    with fitz.open(source) as doc:
        ports = {}
        for page_index, box, ratio in scales:
            if not (isinstance(ratio, (int, float)) and math.isfinite(ratio) and ratio > 0) or not 0 <= page_index < len(doc):
                raise ValueError("a scale needs a page of the file and a ratio above zero")
            box = " ".join(f"{value:g}" for value in box or doc[page_index].mediabox)
            ports.setdefault(page_index, []).append(f"<< /Type /Viewport /BBox [ {box} ] /Measure {measure_text(ratio)} >>")
        for page_index, texts in ports.items():
            doc.xref_set_key(doc[page_index].xref, "VP", f"[ {' '.join(texts)} ]")
        data = doc.tobytes()
    with open(target, "xb") as file:
        file.write(data)


def _path(text, closed):
    """Points of `M x y L x y ... [H]`, or the bare error."""
    words = text.split() if isinstance(text, str) else []
    if closed and words[-1:] == ["H"]:
        words = words[:-1]
    try:
        pts = [(float(words[i + 1]), float(words[i + 2])) for i in range(0, len(words), 3)]
    except (IndexError, ValueError):
        raise HostError(BARE) from None
    if words[::3] != ["M"] + ["L"] * (len(pts) - 1) or len(pts) < (3 if closed else 2) \
            or not all(map(math.isfinite, sum(pts, ()))):
        raise HostError(BARE)
    return pts


class StandIn(Transport):
    """One working copy, open in a program that does not exist.

    fail: {method: [what happens at the next calls]}, for tests. An exception is raised instead of the call. For
    add_markups also "timeout after" (done, but no answer), "timeout late" (done after the next look), "timeout
    later" (done at the moment of the next write), "partial" (half of it, then an error) and "answer" (done, but the
    answer is useless); for save "lie" (says yes, saves nothing). None is a normal call. distort: a function that may change a markup
    before it is written.
    """

    def __init__(self, target, fail=None, distort=None, **about):
        import fitz
        self.path, self.doc = Path(target), fitz.open(stream=Path(target).read_bytes(), filetype="pdf")
        self.scales = {page["page_index"]: page["scales"] for page in read_saved(target)["pages"]}
        self.fail, self.distort, self.late, self.calls = fail or {}, distort, [], []
        self.description = {**DESCRIPTION, **{key: about[key] for key in DESCRIPTION if key in about}}
        self.front = {"path": str(self.path), "read_only": False, "unsaved": False, "shared_session": False,
                      **about.get("front", {})}
        self.count, self.late_after_look = 0, True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.doc.close()

    def _call(self, method):
        self.calls.append(method)
        planned = self.fail.get(method)
        what = planned.pop(0) if planned else None
        if isinstance(what, BaseException):
            raise what
        return what

    def describe(self):
        self._call("describe")
        return dict(self.description)

    def front_document(self):
        self._call("front_document")
        return dict(self.front)

    def page_scales(self, page_index):
        self._call("page_scales")
        return [{"box": scale["box"], "ratio": scale["ratio"]} for scale in self.scales.get(page_index, []) if scale["ratio"]]

    def list_markups(self, page_index):
        self._call("list_markups")
        page = self.doc[page_index]
        texts = {xref: [value if kind == "string" else "" for kind, value in (self.doc.xref_get_key(xref, key) for key in ("NM", "Subj"))]
                 for xref, _, _ in page.annot_xrefs() if self.doc.xref_get_key(xref, "Subtype")[1] not in NO_MARKUP}
        listed = [{"id": name or f"object {xref}", "subject": subject} for xref, (name, subject) in texts.items()]
        if self.late_after_look:
            self._draw_late()
        return listed

    def _draw_late(self):
        while self.late:
            self._draw(self.late.pop(0))

    def add_markups(self, payload):
        what = self._call("add_markups")
        self._draw_late()
        if not isinstance(payload, list) or not payload:
            raise HostError(BARE)
        marks = [self._read(entry) for entry in payload]  # all or nothing: every entry is read before one is drawn
        if what in ("timeout late", "timeout later"):
            self.late, self.late_after_look = marks, what == "timeout late"
            raise HostTimeout("no answer in time")
        ids = [self._draw(mark) for mark in (marks[:len(marks) // 2] if what == "partial" else marks)]
        if what == "partial":
            raise HostError(BARE)
        if what == "timeout after":
            raise HostTimeout("no answer in time")
        return "done" if what == "answer" else ids

    def save(self):
        what = self._call("save")
        if what is None:
            self.doc.set_metadata({**self.doc.metadata, "producer": AUTHOR})
            self.path.write_bytes(self.doc.tobytes())
        self.front["unsaved"] = what is not None
        return what in (None, "lie")

    def _read(self, entry):
        """A payload entry as a markup with its own number, or the error of the host."""
        try:
            shape, page_index = entry["properties"], entry["pageNumber"] - 1
            kind, subject, closed = (shape["type"], shape["intent"]), shape["subject"], shape["type"] == "Polygon"
            pts = _path(entry["shape"]["path"], closed)
        except (KeyError, TypeError):
            raise HostError(BARE) from None
        if kind not in KEYS or not isinstance(subject, str) or not 0 <= page_index < len(self.doc):
            raise HostError(BARE)
        ratios = [scale["ratio"] for scale in self.scales.get(page_index, []) if scale["ratio"] and all(
            scale["box"][i] <= p[i] <= scale["box"][i + 2] for p in pts for i in (0, 1))]
        if not ratios:
            raise HostError("Measurement requires a scale")
        ground = [(x * ratios[0] * 0.0254 / 72, y * ratios[0] * 0.0254 / 72) for x, y in pts]
        around = list(zip(ground, ground[1:] + ground[:1]))
        number = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in around)) / 2 if closed else sum(
            math.dist(a, b) for a, b in around[:-1])
        mark = {"page_index": page_index, "shape": kind, "subject": subject, "label": shape.get("label", ""), "points": pts,
                "ratio": ratios[0], "number": number, "unit": KEYS[kind][2], "color": shape.get("color", "#000000")}
        return self.distort(mark) if self.distort else mark

    def _draw(self, mark):
        page = self.doc[mark["page_index"]]
        self.count += 1
        digest = hashlib.sha256(f"{self.path.name} {len(page.annot_xrefs())} {self.count} {mark['subject']}".encode()).digest()
        name = "".join(chr(65 + byte % 26) for byte in digest[:16])
        (intent, types, _), media, crop = KEYS[mark["shape"]], page.mediabox, page.cropbox
        # PyMuPDF counts from the top left of the crop box; the points in the file count from the origin, y up.
        spots = [(x - crop.x0, media.y1 - y - crop.y0) for x, y in mark["points"]]
        color = [int(mark["color"][i:i + 2], 16) / 255 for i in (1, 3, 5)]
        annot = page.add_polygon_annot(spots) if mark["shape"][0] == "Polygon" else page.add_polyline_annot(spots)
        annot.set_colors(stroke=color)
        annot.set_border(width=2)
        annot.update()

        def text(value):
            return "<FEFF" + value.encode("utf-16-be").hex() + ">"
        for key, value in (("NM", text(name)), ("Subj", text(mark["subject"])), ("T", text(AUTHOR)), ("IT", intent),
                           ("Label", text(mark["label"])), ("MeasurementTypes", str(types)),
                           ("Measure", measure_text(mark["ratio"])),
                           ("Contents", text(f"{mark['label']}\r{mark['number']:.2f} {mark['unit']}")),
                           ("Vertices", "[" + " ".join(f"{x:.2f} {y:.2f}" for x, y in mark["points"]) + "]")):
            self.doc.xref_set_key(annot.xref, key, value)
        self.front["unsaved"] = True
        return name


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source")
    parser.add_argument("copy", help="new file")
    parser.add_argument("--ratio", type=float, required=True, help="500 for 1:500")
    parser.add_argument("--page", type=int, default=1, help="counted from 1")
    parser.add_argument("--box", type=float, nargs=4, help="where the scale is valid, in PDF user space; otherwise the page")
    args = parser.parse_args(argv)
    utf8_output()
    try:
        make_copy(args.source, args.copy, [(args.page - 1, args.box, args.ratio)])
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"REFUSED: {exc}")
        return 2
    print(f"{args.copy}: a working copy with 1:{args.ratio:g} on page {args.page}. The stand-in is not Revu.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
