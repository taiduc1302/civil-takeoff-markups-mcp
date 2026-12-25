#!/usr/bin/env python3
"""Pick one whole line of a SAVED vector PDF, of several segments and curves, or refuse.

    python tools/target_paths.py sheet.pdf --near "X,Y X,Y" --list
    python tools/target_paths.py sheet.pdf --near "X,Y X,Y" [--part] [--views views.json] [--preview-png new.png]

A person gives points on the wanted line: its start, any points between, its end. Points and results are in
PDF user space, y counted up, like the markup register; --frame reader takes them as vector_readback.py prints
them, y counted down. The tool joins what meets end to end and never guesses at a branch. With --views it also
says which length the line would have at the scale of its view, or why it gives no number.

It cannot tell what a line means. A leader, an existing pipe or a restoration edge is a line like any other: the
person who gives the points decides, and somebody has to look at the preview. Every result is a proposal. The
length is computed here and was not measured by the PDF tool.

Exit codes: 0 one line found (with --views: and a length), 1 one line found but no length, 2 refused.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import itertools
import json
import math
import re
from collections import defaultdict, namedtuple
from pathlib import Path

from markup_register import (SAME_POINT, TOLERANCE, drawn_quantity, drawn_twice, inside_errors, metres_per_point,
                             points as xy, proposal_key, row_errors, scale_problems)
from reconcile_quantity_preview import good_quantity
from target_vectors import TargetRefusal, _point
from validate_evidence_register import load_json, utf8_output
from vector_readback import EDGE, END, ITEMS_HELP, MAX_ITEMS, SHOWN, along, dash_ink, flat_curve, inspect_pdf, path_length

JOIN = SAME_POINT  # points; two ends closer than that are one end. Saved files round coordinates
CELL = 5  # points; see Near
FINE = 10  # squares across a crowded one: text drawn as strokes can put over a thousand pieces on 5 x 5 pt
CROWD = 40  # pieces
COVERED = 72  # points, one inch on paper: a label covers less than that, a longer blank is something else
BESIDE = 10  # points; another line that runs along the chosen one for longer than that is named
NEAR_TEXT = 40  # points; how far a text may stand from a line to be shown with it
NEAR_BOX = 72  # points; a scale note is often printed just outside the box that somebody drew around a view
FRAMES = ("pdf", "reader")
NEEDED_KEYS = {"viewport", "source_sha256", "page_index", "box"}
VIEW_KEYS = NEEDED_KEYS | {"resolved", "verified"}
SYMBOL = 20  # points, 7 mm on paper; a closed outline up to that size that hangs on nothing else is a symbol, not a way
STRIP = 10  # points; a filled strip up to that width is a line that was drawn with a width of its own
SAME_WAY = 0.1  # points; two lines that nowhere lie farther apart have one course
SNAP = 0.2  # points; a point this near was taken from the drawing, by a PDF tool that snaps to its lines
SAME_LENGTH = 0.005  # part of the length; lines past the same points whose lengths differ by less leave the number as it is
GAP = 25  # points; letters and symbols in a line, and the gaps between dashes, take less
TOUCH = 0.3  # points, a tenth of a millimetre on paper; where a line ends this near to another one, a person sees them touch
STRAIGHT = 5  # degrees; a line goes straight on if it turns by less
TURN = 50  # degrees; the chords of a curve and the bends of a pipe turn by less
MOST_WAYS = 8  # from one point to the next; where so many lead there, a point more says it better
LONGER = 0.05  # part of the way over the points; a quarter of a circle with one point between is 0.03 longer than that way
SHORTER = 0.03  # the same; no curve makes a line shorter than the way over its points, only points beside it do
DETOUR = 0.1  # part of the straight way from one point to the next; a line longer than that has a bend there which nobody clicked
RIVAL = 0.5  # part of the way; what runs beside the chosen line for longer, in pieces, may be the wanted one


# ---- frames ----

def _origin(report):
    """User-space x of the left edge and y of the top edge of the visible page."""
    media, crop, visible = report["mediabox"], report["cropbox"], report["visible_rect"]
    box = [max(media[0], crop[0]), max(media[1], crop[1]), min(media[2], crop[2]), min(media[3], crop[3])]
    if abs(box[2] - box[0] - visible[2]) > 0.01 or abs(box[3] - box[1] - visible[3]) > 0.01:
        raise TargetRefusal("the page boxes do not fit the page that is shown, for example because of a UserUnit; "
                            "its coordinates cannot be turned into PDF user space")
    return box[0], box[3]


def to_user_space(report, points):
    """From the coordinates of vector_readback.py (y down, cropped, not rotated) to PDF user space (y up).

    /Rotate turns the page on the screen only; coordinates in the file do not change with it.
    """
    left, top = _origin(report)
    return [[round(left + x, 5), round(top - y, 5)] for x, y in map(_point, points)]


def to_reader(report, points):
    """The way back, for points that a person gives in PDF user space."""
    left, top = _origin(report)
    return [[round(x - left, 5), round(top - y, 5)] for x, y in map(_point, points)]


# ---- plane geometry ----

def _segments(points):
    return zip(points, points[1:])


def _nearest(point, a, b):
    """(distance from the point to the segment, how far along the segment)."""
    length = math.dist(a, b)
    if not length:
        return math.dist(point, a), 0
    x, y = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    at = min(length, max(0, (point[0] - a[0]) * x + (point[1] - a[1]) * y))
    return math.dist(point, (a[0] + at * x, a[1] + at * y)), at


def _in_box(box, point, edge=EDGE):
    return all(box[i] - edge <= point[i] <= box[i + 2] + edge for i in (0, 1))


def _crosses(box, a, b):
    """Does any part of the segment lie in the box?"""
    first, last = 0, 1
    for i in (0, 1):
        step = b[i] - a[i]
        for wall, sign in ((box[i], 1), (box[i + 2], -1)):
            room, speed = sign * (a[i] - wall), sign * step
            if speed == 0:
                if room < 0:
                    return False
            elif speed > 0:
                first = max(first, -room / speed)
            else:
                last = min(last, -room / speed)
    return first <= last


def _box_distance(box, points):
    """Distance between a box and a path; 0 if they touch."""
    if any(_crosses(box, a, b) for a, b in _segments(points)):
        return 0
    corners = [(box[i], box[j]) for i in (0, 2) for j in (1, 3)]
    outside = (math.hypot(*(max(box[i] - p[i], 0, p[i] - box[i + 2]) for i in (0, 1))) for p in points)
    return min(min(outside), min(_nearest(corner, a, b)[0] for corner in corners for a, b in _segments(points)))


# ---- from the items of the file to whole lines ----

def _cells(a, b, size=CELL, within=(-math.inf, -math.inf, math.inf, math.inf)):
    """The squares of a grid that a segment passes through, and those that it nearly touches.

    within: the first and the last column and row that count, as (column, row, column, row).
    """
    (x0, y0), (x1, y1) = (a, b) if a[0] <= b[0] else (b, a)
    first, last = int((x0 - EDGE) // size), int((x1 + EDGE) // size)
    rise = (y1 - y0) / (x1 - x0) if x1 > x0 else 0
    for column in range(max(first, within[0]), min(last, within[2]) + 1):
        low, high = (y0, y1) if first == last or not rise else (
            y0 + rise * (min(x1, max(x0, side)) - x0) for side in (column * size - EDGE, (column + 1) * size + EDGE))
        for row in range(max(int((min(low, high) - EDGE) // size), within[1]), min(int((max(low, high) + EDGE) // size), within[3]) + 1):
            yield column, row


class Near:
    """Finds the lines near a point without looking at every line of the sheet."""

    def __init__(self, lines):
        self.cells, self.before, self.fine = defaultdict(list), [], {}
        for number, line in enumerate(lines):
            before = [0]  # how far along the line each of its points is
            self.before.append(before)
            for step, (a, b) in enumerate(_segments(line["points"])):
                before.append(before[-1] + math.dist(a, b))
                place = number, step
                for cell in _cells(a, b):
                    self.cells[cell].append(place)
        for cell, places in self.cells.items():
            if len(places) > CROWD:
                corner = [FINE * k for k in cell]
                small = self.fine[cell] = defaultdict(list)
                for place in places:
                    for part in _cells(*lines[place[0]]["points"][place[1]:place[1] + 2], CELL / FINE,
                                       (*corner, corner[0] + FINE - 1, corner[1] + FINE - 1)):
                        small[part].append(place)
        self.lines = lines

    def at(self, point, within):
        """{(line, segment): distance} for everything within this distance of the point."""
        box = point[0] - within, point[1] - within, point[0] + within, point[1] + within
        x0, y0, x1, y1 = (int(value // CELL) for value in box)
        places = set()
        for cell in itertools.product(range(x0, x1 + 1), range(y0, y1 + 1)):
            small = self.fine.get(cell) if within < CELL / 4 else None
            if small is None:
                places.update(self.cells.get(cell, ()))
            else:
                u0, v0, u1, v1 = (int(value // (CELL / FINE)) for value in box)
                for part in itertools.product(range(u0, u1 + 1), range(v0, v1 + 1)):
                    places.update(small.get(part, ()))
        found = {}
        for number, step in places:
            distance = _nearest(point, *self.lines[number]["points"][step:step + 2])[0]
            if distance <= within:
                found[number, step] = distance
        return found


def _items(report):
    """The lines and curves of each drawing object as pieces, in the order of the file; closed shapes as outlines."""
    styles, vectors = report.get("drawing_styles"), report.get("vectors")
    if not isinstance(vectors, list) or not isinstance(styles, list):
        raise TargetRefusal("the report has no vector list or no styles")
    for item in vectors:
        kind, number = item.get("type"), item.get("drawing_index")
        if kind == "line":
            path, lost = [item["start"], item["end"]], 0
        elif kind == "bezier":
            path, lost = flat_curve(item["points"])
        elif kind == "rectangle":
            x0, y0, x1, y1 = item["rect"]
            path, lost = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]], 0
        elif kind == "quad":  # stored as upper left, upper right, lower left, lower right
            a, b, d, c = item["points"]
            path, lost = [a, b, c, d, a], 0
        else:
            raise TargetRefusal(f"the page has a vector item that this tool does not know: {item.get('operator', kind)}")
        path = [list(_point(p)) for p in path]
        if path_length(path):  # a point is no line; it may stand between two pieces that belong together
            hidden, bare, box = item.get("hidden"), item.get("unpainted", []), item.get("shown_in")
            # Paint is judged later, for the line as a whole. What else hides an item hides all of it, or cuts it off
            # outside of a box.
            yield number, styles[number], kind, {"points": path, "lost": lost, "hidden": hidden, "bare": bare,
                                                 "never": hidden if box or not bare else None, "shown_in": box,
                                                 "pen_lifted": bool(item.get("pen_lifted"))}


def _points(pieces):
    """The points of all pieces, each only once where one ends and the next begins."""
    found = []
    for piece in pieces:
        found += [p for p in piece["points"] if not found or p != found[-1]]
    return found


def _line(pieces, style, kind, drawings, filled=0, again=0):
    """filled: the width of the filled strip of which this is the middle line. again: so many objects more draw the same."""
    points = _points(pieces)
    closed = kind in ("rectangle", "quad") or len(pieces) > 1 and math.dist(points[0], points[-1]) <= JOIN
    return {"pieces": pieces, "points": points, "style": style, "kind": kind, "closed": closed,
            "drawings": list(dict.fromkeys(drawings)), "filled": filled, "again": again}


def _alike(line, other):
    """Are two lines drawn in one style, and if they are filled strips, about as wide?"""
    return abs(line["filled"] - other["filled"]) <= 0.1 + 0.2 * min(line["filled"], other["filled"]) and line["style"] == other["style"]


def _strips(pieces):
    """The middle lines of an object that is made of filled strips: [(their pieces, the width)], else None.

    A CAD program writes a line with a width of its own, such as a pavement marking, as triangles. Each of them takes over
    two corners of the one before it and adds a new one on the other side. So every two corners are a cut across the strip,
    and the middle between them is a point of the line that was drawn.
    """
    if len(pieces) % 3:
        return None
    runs, found = [], []
    for sides in zip(pieces[::3], pieces[1::3], pieces[2::3]):
        a, b, c = corners = [side["points"][0] for side in sides]
        if [side["points"][1:] for side in sides] != [[b], [c], [a]]:
            return None
        if runs and runs[-1][0][-2:] == [a, b]:
            runs[-1][0].append(c)
            runs[-1][1].append(sides[1])
        else:
            runs.append((corners, [sides[1]]))
    for corners, second_sides in runs:
        middle = [[(p[i] + q[i]) / 2 for i in (0, 1)] for p, q in zip(corners[::2], corners[1::2])]
        lengths = [math.dist(p, q) for p, q in _segments(middle)]
        if len(corners) % 2 or not all(lengths):
            return None
        cuts = list(zip(corners[::2], corners[1::2]))
        widths = [abs((q[0] - p[0]) * (b[1] - a[1]) - (q[1] - p[1]) * (b[0] - a[0])) / length  # square to the part, at both of its ends
                  for p, q, length, *both in zip(middle, middle[1:], lengths, cuts, cuts[1:]) for a, b in both]
        if max(widths) > STRIP or sum(lengths) < 3 * max(widths) or max(widths) - min(widths) > 0.1 + 0.2 * max(widths):
            return None
        # The second side of every other triangle leads from cut to cut, so it shows where the strip is covered.
        found.append(([dict(side, points=[p, q], lost=0, bare=[[end * length / path_length(side["points"]) for end in stretch] for stretch in side["bare"]])
                       for side, p, q, length in zip(second_sides[::2], middle, middle[1:], lengths)], sum(widths) / len(widths)))
    return found


def _once(lines):
    """The same lines without those that are drawn once more: one style, one course. Of two such the one that shows better is kept."""
    found = {}
    for line in lines:
        way = tuple(map(tuple, line["points"]))
        key = json.dumps([line["style"], line["kind"], round(line["filled"], 1)]), min(way, way[::-1])
        found.setdefault(key, []).append(line)
    return [dict(min(same, key=lambda line: sum(bool(piece["never"]) + bool(piece["bare"]) + bool(piece["shown_in"]) for piece in line["pieces"])),
                 again=len(same) - 1) for same in found.values()]


def _placed(pieces):
    """(piece, where it starts along the line). The small gaps between two pieces that were joined count as well."""
    before, last = 0, None
    for piece in pieces:
        before += math.dist(last, piece["points"][0]) if last else 0
        yield piece, before
        before, last = before + path_length(piece["points"]), piece["points"][-1]


def _turned(line):
    """The same line, drawn from its other end."""
    pieces = [dict(piece, points=piece["points"][::-1],
                   bare=[[path_length(piece["points"]) - end for end in stretch[::-1]] for stretch in piece["bare"][::-1]])
              for piece in line["pieces"][::-1]]
    return _line(pieces, line["style"], line["kind"], line["drawings"][::-1], line["filled"], line["again"])


def _joints(lines):
    """{(line, end): (line, end)} where exactly two free ends of one style meet and nothing else of that style is there."""
    near, joints = Near(lines), {}
    for number, line in enumerate(lines):
        if line["closed"]:
            continue
        for end in (0, -1):
            place, others = line["points"][end], set()
            for other, step in near.at(place, JOIN):
                there = lines[other]
                if not _alike(there, line):
                    continue
                free = [side for side, last in ((0, 0), (-1, len(there["points"]) - 2)) if not there["closed"]
                        and step == last and math.dist(there["points"][side], place) <= JOIN]
                others.update((other, side) for side in free or ("inside",))
            others.discard((number, end))
            if len(others) == 1 and (other := others.pop())[1] != "inside" and other[0] != number:
                joints[number, end] = other
    return {end: other for end, other in joints.items()
            if joints.get(other) == end and not _doubles_back(lines[end[0]], end[1], lines[other[0]], other[1])}


def _doubles_back(line, end, other, side):
    """Do both lines leave the joint in the same direction? Then one lies on the other and does not go on from it."""
    (x, y), (u, v) = ([p[i] - q[i] for i in (0, 1)] for q, p in (
        (line["points"][end], line["points"][1 if end == 0 else -2]),
        (other["points"][side], other["points"][1 if side == 0 else -2])))
    return x * u + y * v > 0.9998 * math.hypot(x, y) * math.hypot(u, v)  # one degree


def whole_lines(report):
    """Everything on the page that is drawn from one point to another, joined where nobody has to guess.

    The items of one drawing object follow each other as the file says, up to where the pen was lifted. Beyond that,
    and from one object to the next, two lines are joined only where two free ends of the same style meet and no third
    line of that style is near. Rectangles stay on their own. A filled strip counts as its middle line, and what the file
    draws several times in one style and one place counts once.
    """
    lines = []
    for number, items in itertools.groupby(_items(report), key=lambda item: item[0]):
        items, last = list(items), None
        strips = _strips([piece for *_, piece in items]) if all(kind == "line" for _, _, kind, _ in items) else None
        if strips:
            lines += [(pieces, items[0][1], "strip", [number], width) for pieces, width in strips]
            continue
        for number, style, kind, piece in items:
            outline = kind in ("rectangle", "quad")
            if last == piece["points"][0] and not outline and not piece["pen_lifted"]:
                lines[-1][0].append(piece)
            else:
                lines.append(([piece], style, kind if outline else "line", [number]))
            last = None if outline else piece["points"][-1]
    lines = _once([_line(*line) for line in lines])
    joints, done, joined = _joints(lines), set(), []
    starts = [(n, 0) for n in range(len(lines)) if (n, 0) not in joints] + \
             [(n, -1) for n in range(len(lines)) if (n, -1) not in joints] + [(n, 0) for n in range(len(lines))]
    for number, end in starts:  # free ends first; what is left after them are rings
        chain = []
        while number not in done:
            done.add(number)
            chain.append(lines[number] if end == 0 else _turned(lines[number]))
            number, end = joints.get((number, -1 - end), (number, end))
        if chain:
            joined.append(_line([piece for line in chain for piece in line["pieces"]], chain[0]["style"],
                                chain[0]["kind"], [n for line in chain for n in line["drawings"]], chain[0]["filled"],
                                min(line["again"] for line in chain)))
    return joined


# ---- choosing ----

def _passes(line, point, tolerance):
    """Each time that the line comes within the tolerance of the point: (distance, how far along the line)."""
    found, before, open_until = [], 0, None
    for a, b in _segments(line["points"]):
        length, (distance, at) = math.dist(a, b), _nearest(point, a, b)
        if distance <= tolerance:
            x, y = (b[0] - a[0]) / length, (b[1] - a[1]) / length
            foot = (point[0] - a[0]) * x + (point[1] - a[1]) * y
            off = (point[1] - a[1]) * x - (point[0] - a[0]) * y
            half = math.sqrt(max(0, tolerance ** 2 - off ** 2))
            here = (distance, before + at)
            if open_until is not None and foot - half <= 0 and before - open_until < 1e-6:
                found[-1] = min(found[-1], here)
            else:
                found.append(here)
            open_until = before + min(length, foot + half)
        before += length
    return found


def _why_not(line, near, tolerance, part):
    """(places along the line, reason, reaches): places if the points describe this line, else the reason.

    reaches: it comes past all points in their order, so it is a rival of any other line that does.
    """
    passes = [_passes(line, point, tolerance) for point in near]
    missed = [number for number, found in enumerate(passes, 1) if not found]
    if missed:
        return None, f"does not come within {tolerance:g} pt of point {', '.join(map(str, missed))}", False
    if line["closed"]:
        return None, "is a closed outline, so there are two ways between two points of it; " + (
            "" if part else "ask for a part of it, and ") + "give a point between", True
    if any(len(found) > 1 for found in passes):
        number = next(n for n, found in enumerate(passes, 1) if len(found) > 1)
        return None, f"comes past point {number} more than once", True
    length = path_length(line["points"])
    ends = {0: line["points"][0], length: line["points"][-1]}
    places = [next((at for at, end in ends.items() if math.dist(end, point) <= tolerance), found[0][1])
              if number in (0, len(near) - 1) else found[0][1] for number, (point, found) in enumerate(zip(near, passes))]
    if any(p >= q for p, q in zip(places, places[1:])) and any(p <= q for p, q in zip(places, places[1:])):
        return None, "comes past the points in another order", False
    beyond = [math.dist(near[0], line["points"][0 if places[0] < places[-1] else -1]),
              math.dist(near[-1], line["points"][-1 if places[0] < places[-1] else 0])]
    if not part and max(beyond) > tolerance:
        return None, (f"goes on beyond the points, by {min(places):.1f} pt and {length - max(places):.1f} pt; "
                      "ask for a part of it if that is what you mean"), True
    return places, None, True


def _describe(report, line, near, reason, texts=True):
    points = line["points"]
    found = {"style": line["style"], "kind": line["kind"], "closed": line["closed"],
             "from": to_user_space(report, points[:1])[0], "to": to_user_space(report, points[-1:])[0],
             "length_pt": round(path_length(points), 3), "segments": len(points) - 1,
             "distance_pt": round(min(_nearest(p, a, b)[0] for p in near for a, b in _segments(points)), 3),
             "hidden": sorted({piece["hidden"] for piece in line["pieces"] if piece["hidden"]}), "why_not": reason, **_drawn_as(line)}
    if texts:
        found["nearby_text"] = nearby_text(report, points)
    return found


def _drawn_as(line):
    """What the points of a line do not tell: the width of the strip, and how often the file draws it once more."""
    return {**({"filled_width_pt": round(line["filled"], 2)} if line["filled"] else {}), **({"drawn_again": line["again"]} if line["again"] else {})}


def nearby_text(report, points, most=5):
    """The texts that stand closest to a line. A hint for the person who looks, not a proof of what the line is."""
    found = sorted((round(_box_distance(line["bbox"], points), 1), line["text"]) for line in report["text_lines"]
                   if "hidden" not in line)
    return [{"text": text, "distance_pt": distance} for distance, text in found[:most] if distance <= NEAR_TEXT]


def _check_request(report, near, tolerance, frame):
    if not isinstance(report, dict) or report.get("coordinate_system") != "pymupdf-unrotated-page-points-y-down":
        raise TargetRefusal("unrecognized PDF coordinate basis")
    if frame not in FRAMES:
        raise TargetRefusal(f"frame: expected one of {', '.join(FRAMES)}")
    if not isinstance(near, (list, tuple)) or not near:
        raise TargetRefusal("give the points as a list: the start, any points between, the end")
    if not isinstance(tolerance, (int, float)) or isinstance(tolerance, bool) or not 0 < tolerance <= 5:
        raise TargetRefusal("tolerance must be >0 and <=5 PDF points")
    return [list(_point(p)) for p in near] if frame == "reader" else to_reader(report, near)


def _nothing_found(report):
    """What to say about a page without the wanted line: a scan has none, however clear it looks."""
    page = report["visible_rect"][2] * report["visible_rect"][3]
    share = sum((x1 - x0) * (y1 - y0) / page for x0, y0, x1, y1 in report["images"])  # a scan can come in strips
    by_hand = "Measure by hand in the PDF tool and read the saved markup back."
    if share >= 0.5:
        return (f" An image covers {min(share, 1):.0%} of this page: it is a scan or a flattened picture, "
                f"and there is no geometry to read in it. {by_hand}")
    unread = " Layers that are switched off are not read: " + ", ".join(report["layers_off"]) + "." if report["layers_off"] else ""
    if report["annotations_left_out"]:
        unread += f" The {report['annotations_left_out']} markups saved on this page are not read here either."
    return unread + (f" There is no {'other ' if unread else ''}vector line on this page. {by_hand}" if not report["vectors"] else "")


def list_lines(report, near, tolerance_pt=1.0, within=20, part=False, frame="pdf"):
    """Every line that comes within so many points of one of the given points, the closest first."""
    near = _check_request(report, near, tolerance_pt, frame)
    if not 0 < within <= 500:
        raise TargetRefusal("within must be >0 and <=500 PDF points")
    found = []
    for line in whole_lines(report):
        if min(_nearest(p, a, b)[0] for p in near for a, b in _segments(line["points"])) <= within:
            reason = _why_not(line, near, tolerance_pt, part)[1] if len(near) > 1 else None
            found.append(_describe(report, line, near, reason))
    if not found:
        raise TargetRefusal(f"no line within {within:g} pt of these points." + _nothing_found(report))
    return sorted(found, key=lambda line: line["distance_pt"])


def _cut(line, start, end):
    """The pieces of a line between two distances along it."""
    pieces = []
    for piece, before in _placed(line["pieces"]):
        length = path_length(piece["points"])
        low, high = max(0, start - before), min(length, end - before)
        if high - low > 1e-9:
            points, at = [list(along(piece["points"], low)[0])], 0
            for a, b in _segments(piece["points"]):
                at += math.dist(a, b)
                if low + 1e-9 < at < high - 1e-9:  # or the same point would stand there twice, as a segment without length
                    points.append(b)
            points.append(piece["points"][-1] if high == length else list(along(piece["points"], high)[0]))
            bare = [[max(a, low) - low, min(b, high) - low] for a, b in piece["bare"] if min(b, high) > max(a, low)]
            pieces.append(dict(piece, points=points, bare=bare))
    return pieces


def _covered(pieces, style):
    """[from, to] of every stretch where nothing shows for longer than a gap between dashes, and why that is too much."""
    ink, gap = dash_ink(style["dashes"] or "")
    bare, before = [], path_length(_points(pieces))
    for piece, at in _placed(pieces):
        for start, end in piece["bare"]:
            if bare and at + start - bare[-1][1] < JOIN + 0.01:
                bare[-1][1] = at + end
            else:
                bare.append([at + start, at + end])
    covered = [stretch for stretch in bare if stretch[1] - stretch[0] > gap + 1]
    reach = min(before, END + gap)

    def blank(low, high):
        return sum(max(0, min(b, high) - max(a, low)) for a, b in covered)

    if blank(0, before) > (1 - SHOWN * ink) * before:
        return covered, "does not show on the rendered sheet: blank, or painted over"
    if max(blank(0, reach), blank(before - reach, before)) > (1 - SHOWN * ink) * reach:
        return covered, "does not show near both of its ends on the rendered sheet: blank there, or painted over"
    longest = max((b - a for a, b in covered), default=0)
    if longest > COVERED:
        return covered, f"does not show for {longest:.0f} pt on the rendered sheet; that is more than a label"
    return covered, None


def _alongside(same, chosen, lines, near, tolerance, reach):
    """(other lines that lie within the tolerance of the chosen one for more than a crossing, a doubt, the styles in it). same: those on its course, with itself.

    There is a doubt if lines go the same way within the reach, for a good part of it: the wanted line may be drawn in pieces,
    also of several styles, and then no single one of them comes past all points. One that runs along all the way in one
    piece was looked at before: it does not come within the tolerance of the points.
    """
    length, together, beside = path_length(chosen), defaultdict(float), defaultdict(set)
    steps = min(2000, math.ceil(length / 2))
    for step in range(steps):
        place, (x, y) = along(chosen, (step + 0.5) * length / steps)
        close = set()
        for (number, segment), distance in near.at(place, max(tolerance, reach)).items():
            if number in same:
                continue
            if distance <= tolerance:
                close.add(number)
            (a, b), (c, d) = lines[number]["points"][segment:segment + 2]
            if distance <= reach and abs((c - a) * x + (d - b) * y) > 0.95 * math.dist((a, b), (c, d)):  # 18 degrees
                beside[number].add(step)
        for number in close:
            together[number] += length / steps
    pieces = {number: at for number, at in beside.items() if len(at) < 0.98 * steps}
    styles = list(dict.fromkeys(style_text(lines[number]["style"]) for number in pieces))
    shared, rival = len(set().union(*pieces.values())) * length / steps, None
    if shared >= RIVAL * length:
        rival = f"others run along it, {reach:.2f} pt away or less, for {shared / length:.0%} of the way"
    return [{"style": lines[number]["style"], "kind": lines[number]["kind"], "length_pt": round(shared, 1)}
            for number, shared in sorted(together.items()) if shared > max(BESIDE, 5 * tolerance)], rival, styles


def _nearer(same, near, index, lines, tolerance):
    """[(number of the point, the line that lies nearer to it than the chosen one)]. same: see _alongside.

    A point in a gap of the chosen line has none of its lines by it; there no other one counts as nearer.
    """
    found = []
    for number, point in enumerate(near, 1):
        there = [(distance, other) for (other, _), distance in index.at(point, 2 * tolerance).items()]
        own = min((distance for distance, other in there if other in same), default=0)
        distance, other = min(there, default=(0, None))
        if distance < own - JOIN:
            found.append((number, lines[other]))
    return found


def _straight(p, q, r):
    """Does a line go on from p over q to r without a turn of more than one degree?"""
    (x, y), (u, v) = (q[0] - p[0], q[1] - p[1]), (r[0] - q[0], r[1] - q[1])
    return x * u + y * v > 0.9998 * math.hypot(x, y) * math.hypot(u, v)


def _nodes(line):
    """The ends and corners of a line. Where one of them touches another line is a branch; elsewhere two lines only cross."""
    points = line["points"]
    drawn = {tuple(p) for piece in line["pieces"] for p in (piece["points"][::len(piece["points"]) - 1] if piece["lost"]
                                                            else piece["points"])}  # not the points put into a curve
    return [points[0], points[-1]] + [q for p, q, r in zip(points, points[1:], points[2:])
                                      if tuple(q) in drawn and not _straight(p, q, r)]


def _contacts(index, nodes, spots):
    """[(line, which of its nodes, a line that is touched there, does one go on over the other?)] for these (line, node); see _groups."""
    found = []
    for number, place in spots:
        line, node = index.lines[number], nodes[number][place]
        for other, step in index.at(node, JOIN):
            if other != number:
                there = index.lines[other]
                found.append((number, place, other, _alike(there, line) or place < 2 and (  # the two ends come first
                    any(math.dist(end, node) <= JOIN for end in nodes[other])
                    or _along(line["points"][:2] if place == 0 else line["points"][-2:], there["points"][step:step + 2]))))
    return found


def _groups(count, contacts):
    """(for every line the number of its group, {pairs of groups that touch at the side}).

    A group: lines of one style that touch at an end or a corner, one after the other, and lines of two styles where one
    ends at an end or a corner of the other, or runs on along it. Where one of another style ends or turns at the side of
    a line, only the two groups are named: over ticks, match lines and property lines everything on a sheet hangs together.
    """
    group, sides = list(range(count)), []

    def first(number):
        while group[number] != number:
            group[number] = number = group[group[number]]
        return number

    for number, _, other, goes_on in contacts:
        if goes_on:
            group[first(other)] = first(number)
        else:
            sides.append((number, other))
    return [first(number) for number in range(count)], {(first(a), first(b)) for a, b in sides if first(a) != first(b)}


class Sheet:
    """The lines of one page, joined, with what finds them. One is enough for all lines that are asked for on the page.

    On a real sheet it takes ten seconds and more, each line after that about one.
    """

    def __init__(self, report):
        self.report = report

    @functools.cached_property
    def lines(self):
        return whole_lines(self.report)

    @functools.cached_property
    def index(self):
        return Near(self.lines)

    @functools.cached_property
    def nodes(self):
        return [_nodes(line) for line in self.lines]

    @functools.cached_property
    def contacts(self):
        return _contacts(self.index, self.nodes, [(number, place) for number, nodes in enumerate(self.nodes) for place in range(len(nodes))])


class Cut:
    """A sheet on which some lines are replaced by what is left of them: {number: parts}. The parts are numbered on from the last line."""

    def __init__(self, sheet, left):
        self.whole, self.first, self.left = sheet.index, len(sheet.lines), left
        self.came_from = [number for number, parts in left.items() for _ in parts]
        self.lines = sheet.lines + [part for parts in left.values() for part in parts]
        self.parts = Near(self.lines[self.first:])
        self.before = sheet.index.before + self.parts.before
        self.nodes = sheet.nodes + [_nodes(part) for part in self.lines[self.first:]]
        here = [contact for contact in sheet.contacts if contact[0] not in left]
        spots = {contact[:2]: None for contact in here if contact[2] in left}
        spots.update({(number, place): None for number in range(self.first, len(self.lines)) for place in range(len(self.nodes[number]))})
        self.contacts = [contact for contact in here if contact[2] not in left] + _contacts(self, self.nodes, spots)

    def at(self, point, within):
        found = {place: distance for place, distance in self.whole.at(point, within).items() if place[0] not in self.left}
        found.update({(number + self.first, step): distance for (number, step), distance in self.parts.at(point, within).items()})
        return found

    def drawn(self, number):
        """The number of the line on the sheet that this one is or belongs to."""
        return number if number < self.first else self.came_from[number - self.first]


def _along(side, other):
    """Do two segments run the same way or the opposite one, within 18 degrees?"""
    (x, y), (u, v) = ([q[i] - p[i] for i in (0, 1)] for p, q in (side, other))
    return abs(x * u + y * v) > 0.95 * math.hypot(x, y) * math.hypot(u, v)


def _runs_past(index, place, within, belongs):
    """Do lines come to the place and go on beyond it, within 18 degrees? belongs(number): does this line count?"""
    arms, reach = [], max(1, 2 * within)
    for number, step in index.at(place, within):
        if belongs(number):
            points, before = index.lines[number]["points"], index.before[number]
            at = before[step] + _nearest(place, *points[step:step + 2])[1]
            foot = along(points, at)[0]
            arms += [(foot, along(points, end)[0]) for end in (at - reach, at + reach) if 0 <= end <= before[-1]]
    return any(_along(p, q) and sum((p[1][i] - p[0][i]) * (q[1][i] - q[0][i]) for i in (0, 1)) < 0
               for p, q in itertools.combinations(arms, 2))


def _in_pieces(same, near, sheet, tolerance):
    """The lines at the points if others that touch each other come past all of them, though no single one does. same: see _alongside."""
    index = sheet.index
    at_points = [{number for number, _ in index.at(point, tolerance) if number not in same} for point in near]
    if not all(at_points):
        return []
    group, sides = _groups(len(sheet.lines), [contact for contact in sheet.contacts if contact[0] not in same and contact[2] not in same])
    groups = [{group[number] for number in there} for there in at_points]
    past_all = set.intersection(*groups).union(*(
        pair for pair in sides if all(there & set(pair) for there in groups)
        and not any(_runs_past(index, point, tolerance, lambda number: group[number] in pair) for point in (near[0], near[-1]))))
    return [sheet.lines[number] for number in sorted(set.union(*at_points)) if group[number] in past_all]


def _places(index, point):
    """How far along the one line of this index it comes to the point."""
    points = index.lines[0]["points"]
    return [index.before[0][step] + _nearest(point, *points[step:step + 2])[1] for _, step in index.at(point, JOIN)]


def _without(line, on_chosen, nodes):
    """What is left of a line without the stretches that lie on the chosen one."""
    mine, left = Near([line]), []
    cuts = sorted([*zip(mine.before[0], line["points"]), *((place, node) for node in nodes for place in _places(mine, node))])
    for (low, p), (high, q) in zip(cuts, cuts[1:]):
        steps = max(2, math.ceil(math.dist(p, q)))  # looked at every point: two lines that cross touch only here and there
        if high > low and not all(on_chosen.at([p[i] + step / steps * (q[i] - p[i]) for i in (0, 1)], JOIN) for step in range(steps + 1)):
            if left and left[-1][1] == low:
                left[-1][1] = high
            else:
                left.append([low, high])
    return [_line(pieces, line["style"], "line", line["drawings"], line["filled"]) for low, high in left if (pieces := _cut(line, low, high))]


def _one_way(first, second):
    """Do two stretches run on one course, the same way or the opposite one? Then they have one length, whatever draws them."""
    if math.dist(first[0], second[0]) > math.dist(first[0], second[-1]):
        second = second[::-1]
    return max(math.dist(first[0], second[0]), math.dist(first[-1], second[-1])) <= SAME_WAY and all(
        all(there.at(point, SAME_WAY) for point in points) for there, points in ((Near([{"points": first}]), second), (Near([{"points": second}]), first))
    ) and abs(path_length(first) - path_length(second)) <= 2 * SAME_WAY


def _symbol(line):
    """The box of a small closed outline, such as a valve or a catch basin, or None."""
    xs, ys = zip(*line["points"])
    small = math.dist(line["points"][0], line["points"][-1]) <= JOIN and max(max(xs) - min(xs), max(ys) - min(ys)) <= SYMBOL
    return [min(xs), min(ys), max(xs), max(ys)] if small else None


def _hatching(lines, meets, style):
    """The lines of a hatch: three or more straight ones of one other style and direction that end on the chosen line."""
    found = defaultdict(set)
    for number, _ in meets:
        points = lines[number]["points"]
        if len(points) == 2 and lines[number]["style"] != style:
            turn = math.degrees(math.atan2(points[1][1] - points[0][1], points[1][0] - points[0][0]))
            for direction in {math.floor(turn) % 180, math.ceil(turn) % 180}:  # 44.99 and 45.01 have one in common
                found[json.dumps(lines[number]["style"]), direction].add(number)
    return set().union(*(numbers for numbers in found.values() if len(numbers) >= 3))


def _other_ways(pieces, line, places, near, sheet, same, tolerance):
    """Ways over other lines that leave the chosen stretch and come back to it: [(from, to, open, lines of the way, places)].

    The lines of one way may have several styles, as in a main that changes its width at a lateral, and at one place it
    may go on from the side of a line of another style; see _groups. from and to: how far along the stretch. open: a line
    of the chosen style leaves it or comes back to it, and no given point between these two places tells which way is meant.
    places: every place at which such an open way touches the stretch.
    Two groups that only touch at the side count if both touch the stretch with more than its own rest and the lines of a
    hatch. They are listed and leave nothing open where one of them runs past the chosen line:
    a main and the property line pass both ends of a lateral, and the next lateral joins them. Nor does a way leave
    anything open that only a hatch line leads away from the stretch, for example into the corner of a patch.
    The rest of the chosen line itself, before and after the stretch, counts as another line. Where the stretch does not
    leave the box of a small symbol, there is no way of its own: a main that runs on behind a manhole touches its circle.
    """
    stretch = _line(pieces, line["style"], "line", [])
    on_it, nodes = Near([stretch]), _nodes(stretch)

    def around(distance):
        beside = range(-math.ceil(distance / CELL), math.ceil(distance / CELL) + 1)
        squares = {(x + i, y + j) for x, y in on_it.cells for i in beside for j in beside}
        return sorted({number for square in squares for number, _ in sheet.index.cells.get(square, ())})
    there = Cut(sheet, {number: _without(sheet.lines[number], on_it, nodes) for number in around(JOIN)})
    rest, parts = there.lines, range(there.first, len(there.lines))
    beyond = {number for number in parts if there.drawn(number) in same}  # the rest of the chosen line itself
    group, sides = _groups(len(rest), there.contacts)
    meets = [(number, node) for number in parts for node in there.nodes[number]]  # any other line is not near the stretch
    meets += [(number, node) for node in nodes for number, _ in there.at(node, JOIN)]
    meets = [(number, at) for number, node in meets if (at := _places(on_it, node))]
    given = [place - places[0] for place in places]

    def contacts(without=()):
        """({group: its places on the stretch}, the groups of which a line of the chosen style touches it)."""
        touched, alike = defaultdict(set), set()
        for number, at in meets:
            if number not in without:
                touched[group[number]].update(at)
                alike.update({group[number]} if rest[number]["style"] == line["style"] else ())
        for point, end in ((near[0], 0), (near[-1], given[-1])):  # what passes within the tolerance fits that point as well
            here = [number for number, _ in there.at(point, tolerance) if number not in without]
            for number in [n for n in here if all(abs(place - end) > 2 * tolerance for place in touched[group[n]])]:
                touched[group[number]].add(end)
                alike.update({group[number]} if rest[number]["style"] == line["style"] else ())
        return touched, alike
    touched, alike = contacts()

    def at_a_symbol(low, high):
        between = [along(stretch["points"], place)[0] for place in (low, high)]
        between += [p for place, p in zip(on_it.before[0], stretch["points"]) if low < place < high]
        return any(all(_in_box(box, p, JOIN) for p in between) for box in boxes)
    boxes = [box for number in around(SYMBOL) if (box := _symbol(sheet.lines[number]))]
    beside = [{group[number] for number, _ in there.at(point, tolerance)} for point in near[1:-1]]
    hatch = _hatching(rest, meets, line["style"])
    firm, _ = contacts(without=hatch)
    others, in_style = contacts(without=hatch | beyond)  # nobody comes back to the last point from behind it
    alone = {key for key, at in touched.items() if max(at) - min(at) > 2 * JOIN}
    pairs = {tuple(sorted(pair)) for pair in sides if set(pair) <= set(others)
             and (alone.isdisjoint(pair) or not in_style.isdisjoint(pair))}
    members = defaultdict(list)
    for number, key in enumerate(group):
        members[key].append(number)
    ways = [(sorted(set().union(*((others if len(keys) > 1 else touched)[key] for key in keys))),
             [at_point for at_point, passed in zip(given[1:-1], beside) if passed.isdisjoint(keys)],
             [rest[number] for number in sorted((number for key in keys for number in members[key]), key=there.drawn)],
             not (in_style if len(keys) > 1 else alike).isdisjoint(keys), keys)
            for keys in [*((key,) for key in touched), *sorted(pairs)]  # a symbol as it was drawn: one side of it may lie on the chosen line
            if not all(_symbol(sheet.lines[there.drawn(number)]) for key in keys for number in members[key])]
    ways += [(sorted(at), given[1:-1], [stretch], True, ()) for node in nodes if len(at := _places(on_it, node)) > 1]  # meets itself
    found = []

    def runs_past(place, keys):
        within = tolerance if place in (0, given[-1]) else JOIN
        return _runs_past(there, along(stretch["points"], place)[0], within, lambda number: group[number] in keys)
    for at, decided, way, same_style, keys in ways:
        apart = [(p, q) for p, q in zip(at, at[1:]) if q - p > 2 * JOIN and not at_a_symbol(p, q)]
        if apart:
            undecided = [(p, q) for p, q in apart if not any(p < point < q for point in decided)
                         and not (len(keys) == 1 and not firm[keys[0]].issuperset((p, q)))
                         and not (len(keys) > 1 and (runs_past(p, keys) or runs_past(q, keys)))]
            found.append((*(undecided or [(at[0], at[-1])])[0], bool(undecided) and same_style, way, [] if not undecided or not same_style else [
                place for place in at if (place in firm[keys[0]] if len(keys) == 1 else not runs_past(place, keys))]))
    return found


def _loop(pieces, places):
    """(place, how long) of the first loop in the chosen stretch: it comes back to where it was, and no given point lies on the way round."""
    stretch = _line(pieces, None, "line", [])
    on_it, given = Near([stretch]), [place - places[0] for place in places[1:-1]]
    return next(((node, q - p) for node in _nodes(stretch) for at in [sorted(_places(on_it, node))] for p, q in zip(at, at[1:])
                 if q - p > 2 * JOIN and not any(p < point < q for point in given)), None)


def _hash(sha, page, points):
    way = [[round(c, 3) + 0.0 for c in p] for p in points]
    return hashlib.sha256(f"{sha}:{page}:{min(way, way[::-1])}".encode()).hexdigest()


def style_text(style):
    """A style in a few words. Of a layer that belongs to a referenced drawing only its own name, which often says what a line is."""
    layer = (style.get("layer") or "").split("|")[-1]
    return f"{style.get('color')} {style.get('width')} pt {style.get('dashes')}" + (f", layer {layer}" if layer else "")


def _refusal(what, found):
    text = "; ".join(f"[{number}] {style_text(line['style'])}, {line['length_pt']:.1f} pt long: {line['why_not']}"
                     for number, line in enumerate(found[:5], 1))
    error = TargetRefusal(what + (f" Nearby: {text}" if text else ""))
    error.nearby = found
    return error


def _cut_open(line, near, tolerance):
    """(a closed outline cut open at the first point, the places of the points on it), or (the outline, None).

    With a point between the first and the last one there is only one way round. Where the outline begins in the file is no matter.
    """
    length = path_length(line["points"])
    start = min(_passes(line, near[0], tolerance))[1] % length
    opened = _line(_cut(line, start, length) + _cut(line, 0, start), line["style"], "line", line["drawings"], line["filled"], line["again"])
    passes = [_passes(opened, point, tolerance) for point in near]
    if any(JOIN < at < length - JOIN for _, at in passes[0]) or any(len(found) != 1 for found in passes[1:]):
        return line, None
    places = [found[0][1] for found in passes[1:]]
    back = places[0] > places[-1]
    if any(p >= q for p, q in zip(places, places[1:])) and any(p <= q for p, q in zip(places, places[1:])):
        return line, None
    return dict(opened, closed=False, runs_on=(True, True)), [length if back else 0, *places]


Leg = namedtuple("Leg", "number line low high gap turn")  # one line of a way, see _put_together: its number, itself as the way runs, from where to where, the gap and the turn before it


def _go_on(sheet, line, used, most):
    """([a Leg for every line that goes on behind the end of this one, in its style], why there is none).

    At the end itself with a turn of so many degrees at most. If nothing of its style touches the end, then over a gap and
    always straight on: a letter, a symbol, the space between two dashes.
    """
    before, (tip, way) = sheet.index.before, (line["points"][-1], along(line["points"], max(0, path_length(line["points"]) - 1))[1])

    def turn(other):
        return math.degrees(abs(math.atan2(way[0] * other[1] - way[1] * other[0], way[0] * other[0] + way[1] * other[1])))
    arms = []
    for number, at in sorted({(number, round(before[number][step] + _nearest(tip, *sheet.lines[number]["points"][step:step + 2])[1], 3))
                              for number, step in sheet.index.at(tip, TOUCH) if number not in used and _alike(sheet.lines[number], line)}):
        whole = before[number][-1]
        for there, low in ((sheet.lines[number], at), (_turned(sheet.lines[number]), whole - at)):
            if whole - low > JOIN:
                arms.append(Leg(number, there, low, None, 0, turn(along(there["points"], min(whole, low + 1))[1])))
    if arms:
        return [arm for arm in arms if arm.turn <= most], f"{len(arms)} other ways in its style leave that place, none of them straight on"
    found, seen = [], set(used)
    for ahead in range(1, GAP + 1, 2):
        for number, _ in sheet.index.at((tip[0] + ahead * way[0], tip[1] + ahead * way[1]), 1.2 + 0.1 * ahead):
            if number in seen or not _alike(sheet.lines[number], line) or sheet.lines[number]["closed"]:
                continue
            seen.add(number)
            for there in (sheet.lines[number], _turned(sheet.lines[number])):
                (x, y), direction = there["points"][0], along(there["points"], min(1, before[number][-1]))[1]
                gap = math.dist(tip, (x, y))
                aside = max(abs((x - tip[0]) * v - (y - tip[1]) * u) for u, v in (way, direction))  # each end off the line of the other
                if ((x - tip[0]) * way[0] + (y - tip[1]) * way[1] > 0 and gap <= GAP and aside <= 0.15 + gap * math.tan(math.radians(STRAIGHT))
                        and turn(direction) <= 2 * STRAIGHT):
                    found.append(Leg(number, there, 0, None, gap, turn(direction)))
        nearest = min((leg.gap for leg in found), default=GAP)
        if nearest <= ahead + 1:
            break
    return [leg for leg in found if leg.gap <= nearest + 1], f"nothing in its style goes straight on within {GAP} pt"


def _follow(sheet, leg, goal, tolerance, reach, last, most):
    """(the ways from a leg to a point, where the others ended: [(how far from the point, place, why)]). most: see _go_on.

    A point between may lie in a gap; the way comes to it where the next line begins. The last point has to lie on a line.
    """
    ways, ended, unfinished = [], [], [([leg], 0)]
    while unfinished and len(ways) <= MOST_WAYS and len(ended) < 200:
        way, gone = unfinished.pop()
        leg = way[-1]
        length, tip = path_length(leg.line["points"]), leg.line["points"][-1]
        there = [at for _, at in _passes(leg.line, goal, tolerance) if at > leg.low + JOIN or len(way) > 1 and at > leg.low - 1e-6]
        if there and gone + leg.gap + min(there) - leg.low > reach:
            ended.append((0, goal, "a way leads there, but a long way around; if it is the wanted one, give a point on it"))
            continue
        if there:
            # The first time that it comes to the point. Behind that the stroke may run once around a manhole, back to the same place.
            ways.append(way[:-1] + [leg._replace(high=length if len(there) == 1 and math.dist(tip, goal) <= tolerance else min(there))])
            continue
        gone += leg.gap + length - leg.low
        onward, why = _go_on(sheet, leg.line, {used.number for used in way}, most) if gone < reach else ([], "to go on from there is a long way around; if that is the wanted one, give a point on it")
        if not onward:
            ended.append((math.dist(tip, goal), tip, why))
        for after in onward:
            done = way[:-1] + [leg._replace(high=length)]
            if after.gap and not last and _nearest(goal, tip, after.line["points"][0])[0] <= tolerance:
                ways.append(done + [after._replace(high=after.low)])
            else:
                unfinished.append((done + [after], gone))
    return ways, ended


def _put_together(sheet, near, tolerance, part):
    """([(a line, the numbers of the lines it is made of)], why there is none): the ways from point to point over nodes and gaps.

    Where more lines of its style meet, or where a gap breaks it, a line ends for whole_lines. Here it goes on if something of the
    same style goes straight on. Only if that does not lead to the next point, it may turn by up to TURN degrees at a node.
    At a given point it may turn into any line of its style that begins there, also from the side of a longer one.
    """
    ways, why = [], ""
    for number in sorted({number for number, _ in sheet.index.at(near[0], tolerance)}):
        line, whole = sheet.lines[number], sheet.index.before[number][-1]
        comes_past = [at for _, at in _passes(line, near[0], tolerance)] if not line["closed"] else []
        for there, lows in (line, sorted(comes_past)), (_turned(line), sorted(whole - at for at in comes_past)):
            start, end = (math.dist(there["points"][i], near[0]) for i in (0, -1))
            for time, low in enumerate(lows):
                if start <= min(tolerance, end) and (part or not time) or part and min(start, end) > tolerance:
                    ways.append([Leg(number, there, 0 if start <= tolerance and not time else low, None, 0, 0)])
    for goal, (point, following) in enumerate(zip(near, near[1:]), 2):
        begun = list(ways)
        for way in ways:
            last = way[-1]
            tip = last.line["points"][-1]
            if last.high is not None and math.dist(tip, point) <= tolerance:  # the point is on a node
                for number, step in sorted(sheet.index.at(tip, TOUCH)):
                    other, whole = sheet.lines[number], sheet.index.before[number][-1]
                    if number != last.number and _alike(other, last.line):  # also one that the way has left before, as in a rung between two rails of one stroke
                        at = sheet.index.before[number][step] + _nearest(tip, *other["points"][step:step + 2])[1]
                        begun += [way + [Leg(number, there, low, None, 0, 0)] for there, low in ((other, at), (_turned(other), whole - at)) if whole - low > JOIN]
            elif last.high is not None:  # or a line of its style begins there, at the side of this one
                for number in sorted({number for number, _ in sheet.index.at(point, tolerance)} - {last.number}):
                    for there in (sheet.lines[number], _turned(sheet.lines[number])):
                        start = there["points"][0]
                        if math.dist(start, point) <= tolerance and _alike(there, last.line) and not there["closed"]:
                            begun += [way[:-1] + [last._replace(high=at), Leg(number, there, 0, None, 0, 0)]
                                      for _, at in _passes(last.line, start, TOUCH)[:1] if at > last.low + JOIN]
        for most in (STRAIGHT, TURN):
            reached, ended = {}, []
            for way in begun:
                leg = way[-1]
                on, off = _follow(sheet, leg if leg.high is None else leg._replace(low=leg.high, high=None), following, tolerance,
                                  1.6 * math.dist(point, following) + 20, goal == len(near), most)  # half a circle is 1.57 times as long
                ended += off
                for found in on:
                    whole_way = way[:-1] + [found[0]._replace(low=leg.low)] + found[1:]
                    reached.setdefault((*((each.number, each.low, *each.line["points"][0]) for each in whole_way), round(whole_way[-1].high, 1)), whole_way)
            if reached:
                break
        ways = list(reached.values())
        if len(ways) > MOST_WAYS:
            return [], f" More than {MOST_WAYS} ways lead over nodes and gaps to point {goal}. Give a point between, before it."
        if not ways:
            places = {}
            for left, place, reason in sorted(ended, key=lambda end: end[0]):
                (x, y), = to_user_space(sheet.report, [place])
                places.setdefault(f"{x:.2f},{y:.2f}", f"{left:.1f} pt before it: {reason}")
            if places:
                why = f" On the way to point {goal} a line ends at " + "; or at ".join(f"{place}, {said}" for place, said in list(places.items())[:3])
                why += ". If the wanted one turns there, give that place as a point." if "leave that place" in why else "."
            return [], why
    if not part and ways:
        ways = [way for way in ways if way[-1].high > path_length(way[-1].line["points"]) - JOIN]
    found = []
    for way in ways:
        pieces = []
        for leg in way:
            if leg.gap:
                pieces.append({"points": [pieces[-1]["points"][-1], leg.line["points"][0]], "lost": 0, "hidden": None, "bare": [], "never": None,
                               "shown_in": None, "pen_lifted": False, "gap": True})
            pieces += _cut(leg.line, leg.low, leg.high)
        line = _line(pieces, way[0].line["style"], "line", [number for leg in way for number in leg.line["drawings"]], way[0].line["filled"])
        found.append((dict(line, closed=False, runs_on=(way[0].low > 0, way[-1].high < path_length(way[-1].line["points"]) - JOIN),
                           nodes=sum(not leg.gap for leg in way[1:]), gaps=[leg.gap for leg in way if leg.gap], turn=max(leg.turn for leg in way)),
                      [leg.number for leg in way]))
    for number, point in enumerate(near, 1):
        once = [way for way in found if len(_passes(way[0], point, tolerance)) <= sum(math.dist(point, other) <= 2 * tolerance for other in near)]
        if found and not once:
            return [], f" A way over nodes and gaps comes past point {number} more than once, so a loop in it would count."
        found = once
    return found, why


def over_the_points(selection):
    """(by which part the line is longer than the straight way from point to point, a doubt if that is much); (None, None) with two points.

    It compares the line with nothing but the points, so a curve with few points on it looks the same as a wrong line.
    """
    legs = selection["from_point_to_point"]
    if len(legs) < 2:
        return None, None
    line, straight = (math.fsum(leg[key] for leg in legs) for key in ("pt", "straight_pt"))
    more, room = line / straight - 1, 2 * selection["request"]["tolerance_pt"]
    detours = [(leg["pt"] - leg["straight_pt"], number) for number, leg in enumerate(legs, 1) if leg["pt"] > leg["straight_pt"] * (1 + DETOUR) + room]
    if (-SHORTER <= more <= LONGER or abs(line - straight) <= room) and not detours:
        return more, None
    said = f"the line is {abs(more):.0%} {'longer' if more >= 0 else 'shorter'} than the way over the points, {line:.1f} pt against {straight:.1f} pt"
    if detours:
        number = max(detours)[1]
        leg = legs[number - 1]
        said += f", and from point {number} to point {number + 1} it is {leg['pt']:.1f} pt against {leg['straight_pt']:.1f} pt"
    return more, said + (". Is there a curve or a bend that has no point, or is it another line?" if more > 0 or detours else ". Is it another line?")


def choose_path(report, near, tolerance_pt=1.0, part=False, frame="pdf", sheet=None):
    """The one line that starts at the first point, passes those between in order and ends at the last one.

    With part=True the first and the last point only have to lie on the line, and the stretch between them is taken.
    A line that does not show in full is refused, and so are two lines that fit, unless they run on one course.

    Sometimes a line fits, but something speaks for another one: a line that lies nearer to a point, others that run along it
    or lead another way. If only the start and the end are given, this is a refusal. With a point between, the line is given
    and what speaks against it stands under doubts, for the person who looks. If no line fits in one piece, it is put
    together where it goes straight on over a node or a gap; that is a doubt, too.

    The first doubt is always the length of the line against the way over the points, if the two differ by much.

    If more than two points are given and all lie within SNAP of one line, that one is taken, and what else fits is a doubt.

    Everything in the result is in PDF user space. sheet: Sheet(report), if several lines are asked for.
    """
    asked, near = near, _check_request(report, near, tolerance_pt, frame)
    if len(near) < 2:
        raise TargetRefusal("give at least the start and the end of the line")
    if tolerance_pt > min(math.dist(p, q) for p, q in zip(near, near[1:])) / 10:
        raise TargetRefusal("tolerance exceeds a tenth of the distance between two of the points; use a smaller one")
    sheet = sheet or Sheet(report)
    if sheet.report is not report:
        raise TargetRefusal("the sheet belongs to another report")

    def told(found):
        doubt = over_the_points(found)[1]
        return dict(found, doubts=[doubt] * bool(doubt) + found["doubts"])
    found = error = None
    try:
        found = _choose(sheet, asked, near, tolerance_pt, part, frame)
    except TargetRefusal as refusal:
        error = refusal
    if len(near) > 2 and tolerance_pt > SNAP and (error or found["doubts"]):
        try:
            exact = _choose(sheet, asked, near, SNAP, part, frame)
        except TargetRefusal:
            exact = None
        if exact and (error or exact["drawing_objects"] != found["drawing_objects"] or abs(exact["length_pt"] - found["length_pt"]) > JOIN):
            other = str(error).split(". ")[0] if error else f"{found['length_pt']:.1f} pt fit as well"
            exact["doubts"].append(f"it lies within {SNAP} pt of every point, so it was taken; within {tolerance_pt:g} pt: {other}")
            return told(dict(exact, request=_request(asked, tolerance_pt, part, frame)))
    if error:
        raise error
    return told(found)


def _request(asked, tolerance, part, frame):
    return {"near": [list(p) for p in asked], "tolerance_pt": tolerance, "part": part, "frame": frame}


def _choose(sheet, asked, near, tolerance_pt, part, frame):
    """choose_path with one tolerance. asked: the points as they were given; near: the same in the coordinates of the report."""
    report, lines, index = sheet.report, sheet.lines, sheet.index
    beside_it, doubts, refused = [], [], []  # what speaks for another line, what else a person has to look at, and with two points: why not

    def doubt(text, advice, found=(), more="", told=doubts):
        if len(near) < 3:
            refused.append(_refusal(f"a line fits, but {text}{more}. {advice}, or a point between: then the line is given, and this is told as a doubt.",
                                    [_describe(report, line, near, "fits all points"), *found]))
        told.append(text)
    close = {number for point in near for number, _ in index.at(point, 2 * tolerance_pt)}
    fits, rivals, others, same = [], [], [], []  # same: the numbers of the lines that are one course for the answer
    for number in sorted(close):
        line = lines[number]
        places, reason, reaches = _why_not(line, near, tolerance_pt, part)
        if line["closed"] and reaches and part and len(near) > 2:
            line, places = _cut_open(line, near, tolerance_pt)
        if places:
            fits.append((line, places, number))
        elif reaches:
            rivals.append((line, reason, number))
        else:
            others.append((line, reason, number))
    if fits and len(fits) + len(rivals) > 1:
        parts = [(line, places) for line, places, _ in fits] + [(line, _why_not(line, near, tolerance_pt, True)[0]) for line, _, _ in rivals]
        ways = [_points(_cut(line, *sorted((places[0], places[-1])))) if places else None for line, places in parts]
        lengths = [path_length(way) for way in ways if way]
        if all(ways) and all(_one_way(ways[0], way) for way in ways[1:]):  # the one on top, if nothing hides it
            same = [number for *_, number in fits + rivals]
            fits, rivals = [max(fits, key=lambda fit: (not any(piece["never"] for piece in fit[0]["pieces"]), fit[0]["drawings"]))], []
        elif all(ways) and len(near) > 2 and max(lengths) - min(lengths) <= SAME_LENGTH * min(lengths) + 2 * SAME_WAY:
            same = [number for *_, number in fits + rivals]
            beside_it.append(f"{len(ways) - 1} more {'comes' if len(ways) == 2 else 'come'} past all points, and the lengths differ by {max(lengths) - min(lengths):.2f} pt at most")
            fits, rivals = [min(fits, key=lambda fit: sum(math.dist(point, along(fit[0]["points"], at)[0]) for point, at in zip(near, fit[1])))], []
    why = ""
    if not fits and not rivals:
        whole, why = _put_together(sheet, near, tolerance_pt, part)
        if not whole and not part:
            longer, why = _put_together(sheet, near, tolerance_pt, True)
            if longer:
                why = " A line over nodes and gaps fits, but it goes on beyond the points; ask for a part of it if that is what you mean."
        lengths = [path_length(way["points"]) for way, _ in whole]
        if len(whole) > 1 and len(near) > 2 and max(lengths) - min(lengths) <= SAME_LENGTH * min(lengths) + 2 * SAME_WAY and not all(
                _one_way(whole[0][0]["points"], way["points"]) for way, _ in whole[1:]):
            doubts.append(f"{len(whole)} ways lead past all points; their lengths differ by {max(lengths) - min(lengths):.2f} pt at most")
            whole = [min(whole, key=lambda way: sum(min(_passes(way[0], point, tolerance_pt + JOIN))[0] for point in near))]
        if whole and all(_one_way(whole[0][0]["points"], way["points"]) for way, _ in whole[1:]):
            line, same = whole[0]
            fits = [(line, [min((distance, at) for distance, at in _passes(line, point, tolerance_pt + JOIN))[1] for point in near[1:-1]], None)]
            fits[0][1][:] = [0, *fits[0][1], path_length(line["points"])]
        elif whole:
            why = (f" {len(whole)} ways lead from point to point over nodes and gaps, " + ", ".join(
                sorted({f"{path_length(way['points']):.1f}" for way, _ in whole}, key=float)) + " pt long. Give a point between that only the wanted one passes.")
    if len(fits) != 1 or rivals:
        found = [_describe(report, line, near, "fits all points") for line, *_ in fits]
        others.sort(key=lambda other: other[1].count(","))  # those that miss the fewest points first
        found += [_describe(report, line, near, reason) for line, reason, _ in rivals + others]
        what = f"expected one line through these points; {len(fits)} fit"
        if fits:
            what += (f" and {len(rivals)} more come past all of them" if rivals else "") + ". Give a point between that only the wanted one passes"
        hint = "" if fits or rivals else _nothing_found(report) or _hint(report, asked, tolerance_pt, part, frame, lines)
        raise _refusal(what + "." + hint + why, found)
    line, places, chosen = fits[0]
    same = same or [chosen]
    if chosen is None:
        doubt(f"it is put together from {len(same)} lines of its style"
              + (f", places where more of them meet: {line['nodes']}" if line["nodes"] else "")
              + (f", the sharpest turn there {line['turn']:.0f} degrees" if line["turn"] > 2 * STRAIGHT else "")
              + (f", gaps: {len(line['gaps'])}, {sum(line['gaps']):.1f} pt in all, the longest {max(line['gaps']):.1f} pt, which are counted"
                 if line["gaps"] else ""), "Give the ends of one of them")
    nearer = _nearer(same, near, index, lines, tolerance_pt)
    if nearer:
        doubt("another one lies nearer to point " + ", ".join(str(number) for number, _ in nearer), "Give the points more exactly",
              [_describe(report, other, near, f"lies nearer to point {number}") for number, other in nearer],
              ". It may be the wanted one, drawn in pieces", beside_it)
    pieces = _in_pieces(same, near, sheet, tolerance_pt)
    if pieces:
        doubt("others that meet end to end come past all points as well", "Give points that only the wanted one passes",
              [_describe(report, other, near, "is a part of another way past all points") for other in pieces],
              ". They may be the wanted one, drawn in pieces", beside_it)
    turned = places[0] > places[-1]
    if turned:
        whole, line = path_length(line["points"]), dict(_turned(line), runs_on=line.get("runs_on", (False, False)))
        places = [whole - place for place in places]
    pieces = _cut(line, places[0], places[-1])
    points = _points([{"points": [[round(c, 5) for c in p] for p in piece["points"]]} for piece in pieces])
    if not all(_in_box(report["visible_rect"], p) for p in points):
        raise TargetRefusal("the line runs outside the visible page; a person cannot see all of it on the sheet")
    never = next((piece["never"] for piece in pieces if piece["never"] and not (
        piece["shown_in"] and all(_in_box(piece["shown_in"], p) for p in piece["points"]))), None)
    covered, blank = _covered(pieces, line["style"])
    twice = drawn_twice("Length", points) and "runs twice over the same stretch, which would count twice"
    if never or blank or twice:
        raise TargetRefusal(f"the line {never or blank or twice}")
    whole, runs_on = path_length(line["points"]), line.get("runs_on", (False, False))
    at_points = [{"asked": list(given), "taken": to_user_space(report, [along(line["points"], place)[0]])[0],
                  "distance_pt": round(math.dist(point, along(line["points"], place)[0]), 3),
                  "is": "end of the line" if place == 0 and not runs_on[0] or place == whole and not runs_on[1] else "on the line"}
                 for given, point, place in zip(asked, near, places)]
    saved = to_user_space(report, points)
    if any(math.dist(place["taken"], end) > 2 * JOIN for place, end in zip((at_points[0], at_points[-1]), (saved[0], saved[-1]))):
        raise TargetRefusal("the stretch that was cut out does not end at the points; this is an error of the tool")
    loop = _loop(pieces, places)
    if loop:  # as in a stroke that runs around a manhole and goes on; whoever gives points beside it does not mean to count it
        (x, y), = to_user_space(report, loop[:1])
        raise TargetRefusal(f"the line comes back to {x:.2f},{y:.2f} after a loop of {loop[1]:.1f} pt, which would count in the length. "
                            "If the loop belongs to the line, give a point on it; if not, draw the line by hand")
    if refused:  # not before what stops the line with a point between as well
        raise refused[0]
    legs = [(q - p, math.dist(a, b)) for (p, q), (a, b) in zip(_segments(places), _segments(near))]  # from point to point: over the line, and straight
    ways = _other_ways(pieces, line, places, near, sheet, same, tolerance_pt)
    # Other lines lead from the one point to the other as well, or, if the line makes a detour there, from one place of it to another.
    for number, (on_line, straight) in enumerate(legs, 1) if len(near) > 2 else ():
        low, high, room = (*(places[number + i] - places[0] for i in (-1, 0)), 2 * tolerance_pt)
        if on_line > straight * (1 + SAME_LENGTH) + room and any(all(any(abs(place - end) <= room for place in at) for end in (low, high))
                or on_line > straight * (1 + DETOUR) + room and sum(low - room <= place <= high + room for place in at) > 1 for *_, at in ways):
            raise _refusal(f"2 ways lead from point {number} to point {number + 1}: this line, {on_line:.1f} pt where it is {straight:.1f} pt straight, and other "
                           "lines, some in its style. Give a point between these two that only the wanted one passes.", [_describe(report, line, near, "fits all points")])
    on_sheet = [to_user_space(report, [along(points, place)[0] for place in way[:2]]) for way in ways]
    around = {}
    for (_, _, undecided, way, _), ends in zip(ways, on_sheet):
        if undecided:
            around.setdefault(" to ".join(f"{x:.2f},{y:.2f}" for x, y in ends), way)
    if around:
        doubt("it is not the only way: other lines, some in its style, leave it and come back to it, from " + ", from ".join(list(around)[:3])
              + (f", and at {len(around) - 3} more places" if len(around) > 3 else ""),
              "Give a point between two such places that only the wanted way passes",
              [_describe(report, other, near, "is a part of the other way") for other in next(iter(around.values()))[:20]])
    alongside = [{"style": lines[number]["style"], "kind": lines[number]["kind"], "length_pt": round(path_length(points), 1)}
                 for number in same if number != chosen and chosen is not None]
    beside, rival, styles = _alongside(same, points, lines, index, tolerance_pt, tolerance_pt + max(place["distance_pt"] for place in at_points))
    if rival:
        doubt(rival, "Give the points more exactly, or a smaller tolerance", (),
              ": " + "; ".join(styles) + ". They may be the wanted line, drawn in pieces", beside_it)
    if refused:
        raise refused[0]
    if beside_it:
        doubts.insert(0, "is it the line you mean? " + "; ".join(beside_it))
    return {"source_sha256": report["source_sha256"], "page_index": report["page_index"],
            "page_label": report["page_label"], "coordinate_system": report["page_box_coordinate_system"],
            "points": saved, "length_pt": round(path_length(points), 4), "doubts": doubts,
            "curves_shorten_by_at_most_pt": round(math.fsum(piece["lost"] for piece in pieces), 4),
            "part_of_a_longer_line": places[0] > 0 or places[-1] < whole or any(runs_on),
            "at_the_points": at_points, "from_point_to_point": [{"pt": round(on_line, 3), "straight_pt": round(straight, 3)} for on_line, straight in legs],
            "style": line["style"], **_drawn_as(line), "drawing_objects": line["drawings"],
            "covered": [[round(end, 1) for end in stretch] for stretch in covered],
            "runs_along": alongside + beside, "other_ways": [
                {"style": way[0]["style"], "leaves_at": leaves, "comes_back_at": back, "undecided": bool(undecided), "lines": len(way),
                 "other_widths": sorted({other["style"]["width"] or 0 for other in way} - {way[0]["style"]["width"] or 0}),
                 "length_pt": round(sum(path_length(other["points"]) for other in way), 1)}
                for (_, _, undecided, way, _), (leaves, back) in zip(ways, on_sheet)],
            "nearby_text": nearby_text(report, points),
            "not_taken": [_describe(report, other, near, reason, texts=False) for other, reason, _ in others],
            "request": _request(asked, tolerance_pt, part, frame),
            "geometry_hash": _hash(report["source_sha256"], report["page_index"], saved),
            "status": "AI_PROPOSED", "feature_targeting_verified": False, "visual_location_checked": False,
            "scale_verified": False}


def _hint(report, asked, tolerance, part, frame, lines):
    """A forgotten flip of y is the usual reason why nothing is there. Say so, do not correct it."""
    near = _check_request(report, asked, tolerance, FRAMES[1 - FRAMES.index(frame)])
    if any(_why_not(line, near, tolerance, part)[0] for line in lines):
        return (f" A line fits if the points are read in the frame {FRAMES[1 - FRAMES.index(frame)]!r}: "
                "pdf counts y up from the bottom, reader counts it down from the top.")
    return ""


# ---- scale and views ----

NUMBER = r"(?:[1-9]\d{0,2}(?:[,. \u00a0]\d{3})+(?!\d)|\d+(?:\.\d+)?)(?![\d:])"
AND = r"\s*(?:[/\\&+|]|\bAND\b)\s*"  # 1:500/100 is short for 1:500 and 1:100, and 1"=40'/4 for 1"=40' and 1"=4'
MONTH = r"(?:JAN(?:UARY)?|FEB(?:RUARY)?|MAR(?:CH)?|APR(?:IL)?|MAY|JUNE?|JULY?|AUG(?:UST)?|SEPT?(?:EMBER)?|OCT(?:OBER)?|NOV(?:EMBER)?|DEC(?:EMBER)?)"
# What ends such a bare number: no date, no 3 OF 5, and not the beginning of a scale of its own, 1/2" = 1' or 1 cm = 1 m.
BARE = r"(?![\d:]|[.-]\d|/\d+/\d|\s*OF\b|[\s.-]*" + MONTH + r"(?![A-Z])|(?:\s+\d+)?(?:\s*/\s*\d+)?\s*(?:\"|\u201d|''|IN\b|INCH\b|[MC]M\b|=))"
RATIO = re.compile(r"(?<!\d)(?<!\d[.,])(?<!1:)1\s*[:\u2236]\s*(" + NUMBER  # 1:1:6 is a mix
                   + ")((?:" + AND + r"(?!1\s*[:\u2236])" + NUMBER + BARE + ")*)", re.I)
METRIC = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*([mc]m)\s*=\s*(\d+(?:\.\d+)?)\s*m\b((?:" + AND + r"\d+(?:\.\d+)?(?:\s*m\b|" + BARE + "))*)", re.I)
FOOT = r"\s*(?:['\u2019](?!')|FT\b|FEET\b)(?:\s*-?\s*\d+\s*(?:\"|\u201d|''))?"  # 4' and 4'-0"
FEET = re.compile(r"(?<![\d.])(?<!\d/)(?:(\d+)[ -])?(\d+(?:\.\d+)?)(?:/(\d+))?\s*(?:\"|\u201d|''|IN\b|INCH\b)\s*=\s*"
                  r"(\d+(?:\.\d+)?)" + FOOT + "((?:" + AND + r"\d+(?:\.\d+)?(?:" + FOOT + "|" + BARE + "))*)", re.I)
AXIS = r"HZ|HOR|HORZ|HORIZ|HORIZONTAL(?:LY)?|VER|VERT|VERTICAL(?:LY)?"
# Between a scale and the word for its direction: a paper size, another number, the word SCALE.
BETWEEN = r"(?:\W|\d|(?<=\d)X(?=\W*\d)|\b(?:SCALES?|ON|AT|IN|FOR|WHEN|PLOT(?:TED)?|PRINT(?:ED)?|PAPER|SHEET|SIZE|FULL|HALF|ISO|ANSI|ARCH|[A-E]\d?)\b)*"
AXIS_BEHIND = re.compile(rf"{BETWEEN}(?:H|V|{AXIS})(?![A-Z]|-[A-Z]{{2}})", re.I)
# DETAIL H 1:20 and SECTION V-V 1:20 are titles, so a single letter counts only at the start or behind SCALE or PROFILE.
AXIS_BEFORE = re.compile(rf"(?:(?:^|\bSCALE|\bPROFILE|[,;/(])\W*[HV]|\b(?:{AXIS})){BETWEEN}$", re.I)
# Anywhere else, the word counts unless it describes the next one, as in HORIZONTAL CONTROL PLAN.
AXIS_NAMED = re.compile(rf"\b(?:{AXIS})(?![A-Z]|\W*(?!(?:{AXIS}|SCALES?|DIRECTIONS?|AXIS|RATIO|AS|IS|ONLY|AND|OR|AT|ON|IN)\b)[A-Z]{{2}})", re.I)
# One scale for both directions, unless it goes on with AS NOTED or with a number that is not the scale itself.
BOTH_AXES = re.compile(rf"\b(?:[HV]|{AXIS})\b\.?\s*(?:\bAND\b|[&+/])\s*\b(?:[HV]|{AXIS})\b(?!\W*(?:SCALES?\b\W*)?(?:AS|NOT|NTS|N\.T|SEE|VAR|"
                       r"(?!1\s*[:\u2236]|[\d ./-]+(?:\"|\u201d|''|IN\b|INCH\b|[MC]M\b)\s*=)\d))", re.I)
AXIS_LABEL = re.compile(rf"\b(?:{AXIS})\W*SCALES?\b|\bSCALES?\W*(?:{AXIS})(?![A-Z]|\W*[A-Z])", re.I)  # its number is a text of its own
VERSION = re.compile(r"\bVER\W*(\d+(?:\.\d+)?)(?![\d.]|\s*[:\u2236])", re.I)
NO_SCALE = re.compile(r"\bN\.?[\s-]?T\.?[\s-]?S\b|\bNOT[\s-]+(?:DRAWN[\s-]+)?TO[\s-]+SCALE\b|\bNO[\s-]+SCALE\b|"
                      r"\bSCALE\s*[:=]?\s*(?:NONE|N/?A)\b", re.I)
NUMBER_BY_SCALE = re.compile(r"\bSCALES?\b\D{0,12}[1-9]", re.I)  # a scale bar starts with 0
LIKE_A_SCALE = re.compile(r"\d\s*:\s*1\s*:\s*\d|\d\s*(?:\"|\u201d|'')\s*=\s*\d")
NO_SCALE_BEGINS = re.compile(r"\b(?:NO|NOT|NOT[\s-]+DRAWN|NOT[\s-]+(?:DRAWN[\s-]+)?TO)[\s-]*$", re.I)
NO_SCALE_GOES_ON = re.compile(r"(?:DRAWN|TO|SCALE)\b", re.I)
EXAGGERATED = re.compile(r"\bEXAG", re.I)  # the scale up is another one than the scale across
RISE = re.compile(r"\b(?:H\s*:\s*V|V\s*:\s*H)\b|\b(?:SIDE|BACK|FORE)?SLOPE[SD]?\b|\bBATTER(?:S|ED)?\b|\bTAPER(?:S|ED)?\b|\bCROSSFALL\b|"
                  r"\bBEVEL\b|\bCHAMFER\b|\bSPLAY\b", re.I)
WITH_A_SLOPE = re.compile(r"\b(?:MAX|MIN|MAXIMUM|MINIMUM|TYP|APPROX|AT|OR|OF|IS|ARE|TO\s+BE|SIDE|BACK|FORE|CUT|FILL|EXISTING|FLATTER|STEEPER)\b|"
                          r"\d+(?:\.\d+)?\s*%", re.I)
STEEP = 5  # details are drawn at 1:5 and smaller; 1:3 right beside the word slope is a slope, whatever else the text says
BESIDE_A_SLOPE = re.compile(r"\b(?:(?:SIDE|BACK|FORE)?SLOPES?|BATTERS?|TAPERS?)\W*1\s*[:\u2236]|"
                            r"1\s*[:\u2236]\s*[\d.]+\W*(?:(?:SIDE|BACK|FORE)?SLOPES?|BATTERS?|TAPERS?)\b", re.I)
DRAWING = re.compile(r"\b(?:SCALES?|DETAILS?|SECTIONS?|PLANS?|PROFILES?|ELEVATIONS?|VIEWS?|INSETS?)\b", re.I)


def _second(first, number):
    """Can a bare number behind a scale be a second one? A year, a sheet number 101 or a version cannot.

    Nobody draws a hundred times higher than wide, and scales are round: 100, 25, 125, or in feet 48, 96, 192.
    """
    digits = f"{number:.6f}".replace(".", "").strip("0")
    return first <= 100 * number <= 10000 * first and (len(digits) <= 2 or digits == "125" or number < 1000 and number % 12 == 0)


def printed_ratios(text):
    """Every scale in a line of text as the number behind "1:"."""
    def plain(number):
        return float(re.sub(r"[,. \u00a0](?=\d{3})", "", number) if re.match(r"[1-9]\d*\D\d{3}", number) else number)
    found = []


    def with_unit(first, more, unit):
        return [first, *(number for number, has_unit in re.findall(rf"(\d+(?:\.\d+)?)({unit})?", more, re.I)
                         if has_unit or _second(float(first), float(number)))]
    for first, more in RATIO.findall(text):
        found += [plain(first), *(second for second in map(plain, re.findall(NUMBER, more)) if _second(plain(first), second))]
    found += [float(ground) * (1000 if unit.lower() == "mm" else 100) / float(paper)
              for paper, unit, first, more in METRIC.findall(text) if float(paper) for ground in with_unit(first, more, r"\s*m\b")]
    for whole, number, under, first, more in FEET.findall(text):
        inches = float(whole or 0) + float(number) / float(under or 1) if float(under or 1) else 0
        found += [float(feet) * 12 / inches for feet in with_unit(first, more, FOOT)] if inches else []
    return [ratio for ratio in found if ratio > 0]


def _one_direction(text):
    """Does the text speak of the scale across or the one up, and give no second one? Then the other one is not known."""
    ratios, text = printed_ratios(text), BOTH_AXES.sub("  ", text)
    if not ratios:
        return bool(AXIS_LABEL.search(text))
    if RATIO.search(text):
        text = VERSION.sub(lambda match: match[0] if _second(ratios[0], float(match[1])) else "  ", text)
    found = [match for pattern in (RATIO, METRIC, FEET) for match in pattern.finditer(text)]
    return len(ratios) == 1 and (bool(AXIS_NAMED.search(text)) or any(
        AXIS_BEHIND.match(text, match.end()) or AXIS_BEFORE.search(text[:match.start()]) for match in found))


def _over_lines(lines):
    """[(text, box)] for every "not to scale" that is printed over two or three lines, or side by side as separate texts."""
    found, todo = [], [(line["text"], line["bbox"], [n]) for n, line in enumerate(lines) if NO_SCALE_BEGINS.search(line["text"])]
    while todo:
        text, box, used = todo.pop()
        for n, line in enumerate(lines):
            other = line["bbox"]
            height = min(box[2] - box[0], box[3] - box[1], other[2] - other[0], other[3] - other[1])
            if n in used or not NO_SCALE_GOES_ON.match(line["text"]) or _apart(box, other) > height:
                continue
            both = f"{text} {line['text']}", [*map(min, box[:2], other[:2]), *map(max, box[2:], other[2:])]
            if NO_SCALE.search(both[0]):
                found.append(both)
            elif len(used) < 3 and NO_SCALE_BEGINS.search(both[0]):
                todo.append((*both, used + [n]))
    return found


def scale_notes(report):
    """What the page prints about scales: text, box in PDF user space, ratios, and whether it says "not to scale".

    1:3 can also be a slope. A ratio below 1:50 is taken for one only if the text has a word for a slope and nothing
    else but words such as MAX, because TAPERED INLET 1:20 is the title of a detail; steeper than 1:5 also if it stands
    right beside that word, as in DITCH SLOPE 1:3, and no word such as DETAIL is there. It is then listed as "maybe a
    slope" and does not block anything. Every other ratio is a scale.
    """
    notes = []
    split = [{"text": text, "bbox": box} for text, box in _over_lines(report["text_lines"])]
    for line in report["text_lines"] + split:
        text, ratios = line["text"], printed_ratios(line["text"])
        never = bool(NO_SCALE.search(text))
        slope = ratios and max(ratios) < 50 and RISE.search(text) \
            and not re.search(r"\w", WITH_A_SLOPE.sub(" ", RISE.sub(" ", RATIO.sub(" ", text)))) \
            or ratios and max(ratios) < STEEP and BESIDE_A_SLOPE.search(WITH_A_SLOPE.sub(" ", text)) and not DRAWING.search(text)
        exaggerated = bool(EXAGGERATED.search(text))
        one_direction = _one_direction(text)
        unread = not ratios and not never and bool(NUMBER_BY_SCALE.search(text)
                                                   or DRAWING.search(text) and LIKE_A_SCALE.search(text))
        if ratios or never or unread or exaggerated or one_direction:
            a, b = to_user_space(report, [line["bbox"][:2], line["bbox"][2:]])
            notes.append({"text": text, "box": [a[0], b[1], b[0], a[1]], "ratios": ratios, "not_to_scale": never,
                          "exaggerated": exaggerated, "one_direction": one_direction,
                          "is": "maybe a slope" if slope and not never and not exaggerated else "scale",
                          **({"hidden": line["hidden"]} if "hidden" in line else {})})
    return notes


def check_views(views):
    """Refuse a list of views that cannot be used. A view is the scale object of the register plus its file and page."""
    if not isinstance(views, list) or not views:
        raise TargetRefusal("views: expected a list with at least one view")
    names = set()
    for number, view in enumerate(views):
        where = f"views[{number}]: "
        if not isinstance(view, dict) or not NEEDED_KEYS <= set(view) <= VIEW_KEYS:
            raise TargetRefusal(where + f"expected the fields {', '.join(sorted(VIEW_KEYS))}")
        if not isinstance(view["source_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", view["source_sha256"]):
            raise TargetRefusal(where + "source_sha256: expected the SHA-256 of the PDF on which this scale was read and tested")
        page, name, box = view["page_index"], view["viewport"], view["box"]
        if type(page) is not int or page < 0 or not isinstance(name, str) or not name.strip():
            raise TargetRefusal(where + "a view needs a name in viewport and a zero-based page_index")
        corners = xy({"points": [box[:2], box[2:]]}) if isinstance(box, list) and len(box) == 4 else []
        if not corners or not all(corners[0][i] < corners[1][i] for i in (0, 1)):
            raise TargetRefusal(where + "box: expected left, bottom, right, top in PDF user space")
        problems = inside_errors({"scale": {key: view[key] for key in view if key not in ("page_index", "source_sha256")}})
        if problems:
            raise TargetRefusal(where + "; ".join(problems))
        if (view["source_sha256"], page, name.strip().casefold()) in names:
            raise TargetRefusal(where + "two views of one page have the same name")
        names.add((view["source_sha256"], page, name.strip().casefold()))
    return views


def _apart(box, other):
    return math.hypot(*(max(box[i] - other[i + 2], 0, other[i] - box[i + 2]) for i in (0, 1)))


def _notes_of(view, views, notes):
    """The scale notes in the box of this view, and those just outside that are not nearer to another view."""
    found = []
    for note in notes:
        here = _apart(view["box"], note["box"])
        elsewhere = min((_apart(other["box"], note["box"]) for other in views if other is not view), default=math.inf)
        if here == 0 or here <= min(NEAR_BOX, elsewhere) and elsewhere > 0:
            found.append(dict(note, where="in the view" if here == 0 else f"{here:.0f} pt beside the view"))
    return found


def _agrees(ratio, printed):
    return good_quantity(ratio) and abs(ratio - printed) <= TOLERANCE * printed


def _doubt(note):
    """Why this note does not give one scale for every direction, or None."""
    if note["not_to_scale"]:
        return "NOT TO SCALE"
    if note["one_direction"] and not note["exaggerated"]:
        return "a scale for one direction only, as in a profile"
    if note["exaggerated"] or note["ratios"] and max(note["ratios"]) > min(note["ratios"]) * (1 + TOLERANCE):
        return "different scales, for example across and up as in a profile"
    return None if note["ratios"] else "a scale note that this tool cannot read"


def _belongs(note, view):
    """Is this note the one of the view it stands at? One that prints another ratio than that view has may be meant for any."""
    ratio = (view.get("resolved") or {}).get("ratio")
    return bool(_doubt(note)) or not good_quantity(ratio) or all(_agrees(ratio, printed) for printed in note["ratios"])


def _other_notes(view, views, notes, mine):
    """(scale notes that no view explains, those that belong to another view), without those at this view."""
    mine, open_ones, of_others = [note["box"] for note in mine], [], []
    at = [(other, [note["box"] for note in _notes_of(other, views, notes)]) for other in views if other is not view]
    for note in notes:
        if note["is"] == "scale" and note["box"] not in mine:
            there = [other for other, boxes in at if note["box"] in boxes]
            owner = next((other for other in there if _belongs(note, other)), None)
            where = f"at the view {(owner or there[0])['viewport']}" if there else "at no view"
            (of_others if owner else open_ones).append(dict(note, where=where))
    return open_ones, of_others


def _where_printed(ratio, notes, elsewhere, at_others):
    """Where the sheet prints this ratio, for a person who wants to look it up; None without a ratio."""
    if not good_quantity(ratio):
        return None
    here, free, there = ([note for note in some if note["is"] == "scale" and any(_agrees(ratio, printed) for printed in note["ratios"])]
                         for some in (notes, elsewhere, at_others))
    return "at this view" if here else "elsewhere on the sheet" if free else "only at another view: " + ", ".join(
        dict.fromkeys(note["where"].removeprefix("at the view ") for note in there)) if there else "nowhere on the sheet"


def _printed_problems(view, notes, elsewhere, at_others):
    """What the sheet prints against the ratio of this view. elsewhere: notes that no view explains; see _other_notes."""
    ratio, problems = (view.get("resolved") or {}).get("ratio"), []
    said = [note for note in notes if note["is"] == "scale"]
    printed_somewhere = any(_agrees(ratio, printed) for note in elsewhere + at_others for printed in note["ratios"]) if good_quantity(ratio) else None
    if not said and any(note["ratios"] for note in elsewhere) and printed_somewhere is False:
        problems.append(f"1:{ratio:g} was given, no scale is printed at this view, and elsewhere the sheet only has "
                        + ", ".join(repr(note["text"]) for note in elsewhere if note["ratios"]))
    for note in elsewhere if not said and good_quantity(ratio) else ():  # it may be the note of this view
        if _doubt(note) and (note["one_direction"] or note["exaggerated"] or any(_agrees(ratio, printed) for printed in note["ratios"])
                             or note["not_to_scale"] and not printed_somewhere):
            problems.append(f"no scale is printed at this view, and elsewhere the sheet has {_doubt(note)}: {note['text']!r}; "
                            "if that belongs to another view, give that view as well; its name, page and box are enough")
    for note in said:
        about = f"{note['text']!r} {note['where']}" + (", a text that does not show" if "hidden" in note else "")
        if _doubt(note):
            problems.append(f"{_doubt(note)}: {about}")
        elif good_quantity(ratio) and not all(_agrees(ratio, printed) for printed in note["ratios"]):
            problems.append(f"1:{ratio:g} was given, but the sheet prints another scale: {about}")
    return problems


def preview_length(report, selection, views):
    """The length that the chosen line has at the scale of its view, or None and every reason against a number.

    Returns length_m, blocked (reasons), view (its name), scale (for the register row; None if anything is
    blocked), scale_notes (what the sheet prints about scales and where) and printed_scale (where it prints the ratio
    of this view: a length whose ratio stands "nowhere on the sheet" rests on the known length alone).
    """
    _unchanged(selection, report)
    mine = [view for view in check_views(views) if view["source_sha256"] == report["source_sha256"]]
    named = [(view["page_index"], view["viewport"].strip().casefold()) for view in mine]
    old = [view["viewport"] for view in views if view not in mine
           and (view["page_index"], view["viewport"].strip().casefold()) not in named]
    page_views = [view for view in mine if view["page_index"] == report["page_index"]]
    path, blocked, notes, where = selection["points"], [], [], None
    if not mine:
        blocked.append("the views belong to another file; read the scale on this one, test it on a known length, and give "
                       f"views with source_sha256 {report['source_sha256']}")
    elif old:  # one of them may still lie under this line, or inside this area
        blocked.append(f"the views {', '.join(old)} belong to another file, so it is not known what lies there now; read and test "
                       "their scale on this one too, or take them out if it has no such view")

    def under(points):
        return [view for view in page_views if any(_crosses(view["box"], a, b) for a, b in _segments(points))]

    touched = under(path)
    if not touched:
        blocked.append("no view lies under this line, so no scale belongs to it")
    elif len(touched) > 1:
        blocked.append("several views lie under this line: " + ", ".join(view["viewport"] for view in touched))
    elif not all(_in_box(touched[0]["box"], p, 0) for p in path):
        blocked.append(f"the line leaves the view {touched[0]['viewport']}")
    view = touched[0] if len(touched) == 1 else None
    if view:
        printed = scale_notes(report)
        notes = _notes_of(view, page_views, printed)
        elsewhere, at_others = _other_notes(view, page_views, printed, notes)
        blocked += _printed_problems(view, notes, elsewhere, at_others)
        where = _where_printed((view.get("resolved") or {}).get("ratio"), notes, elsewhere, at_others)
        notes += elsewhere + at_others
        scale = {key: view.get(key) for key in ("viewport", "box", "resolved", "verified")}
        row = {"measurement_type": "Length", "geometry": {"points": path}, "scale": scale}
        blocked += scale_problems(row)
        known = xy(scale["verified"] or {})
        if len(known) == 2 and len(under(known)) > 1:
            blocked.append("the known length lies in several views")
    length = None if blocked else drawn_quantity(row)
    lost = selection["curves_shorten_by_at_most_pt"]
    return {"length_m": None if blocked else round(length, 4), "unit": "m", "view": view and view["viewport"],
            "curves_shorten_by_at_most_m": None if blocked else round(lost * metres_per_point(row), 4),
            "blocked": blocked, "scale": None if blocked else scale,
            "geometry_hash": selection["geometry_hash"], "scale_notes": notes,
            "printed_scale": where, "printed_scale_agrees": not blocked and where in ("at this view", "elsewhere on the sheet"),
            "warning": "computed from the drawing, not measured by the PDF tool; NOT FOR BID"}


def _unchanged(selection, *others):
    """Refuse a selection whose points were edited, and anything that was made for another selection."""
    keys = "source_sha256", "page_index", "geometry_hash"
    if selection["geometry_hash"] != _hash(*(selection[key] for key in keys[:2]), selection["points"]) \
            or any(other[key] != selection[key] for other in others for key in keys if key in other):
        raise TargetRefusal("the selection was changed after it was made, or belongs to another page or line")


# ---- the register row ----

def proposed_row(selection, plan_id, subject, source_revision, preview=None, do_not_sum=False, **remarks):
    """A row for the register, version 2, without events and without anything that claims a measurement.

    remarks: bid_item_id, station, note. The scale goes in only if preview_length found nothing against it. What speaks
    against the line goes into the note, so that whoever approves the row reads it. The markup id is a placeholder, made
    from the proposal itself; the PDF tool gives the real one.
    """
    if set(remarks) - {"bid_item_id", "station", "note"}:
        raise ValueError(f"unknown field: {', '.join(sorted(set(remarks) - {'bid_item_id', 'station', 'note'}))}")
    _unchanged(selection, *([preview] if preview else []))
    row = {"markup_id": "", "plan_id": plan_id, "subject": subject, "source_sha256": selection["source_sha256"],
           "source_revision": source_revision, "page_index": selection["page_index"],
           "page_label": selection["page_label"], "measurement_type": "Length", "unit": "m", "do_not_sum": do_not_sum,
           "created_by": "agent", "geometry": {"points": [list(p) for p in selection["points"]]},
           **{key: value for key, value in remarks.items() if value is not None}, "events": []}
    if preview and preview["scale"]:
        row["scale"] = json.loads(json.dumps(preview["scale"]))
    said = [f"to check: {doubt}" for doubt in selection["doubts"]] + (
        ["no scale: " + "; ".join(preview["blocked"])] if preview and not preview["scale"] else [])
    if said:
        row["note"] = "; ".join([*([row["note"]] if "note" in row else []), *said])
    row["markup_id"] = "OP-" + proposal_key(row)[:12].upper()
    problems = row_errors(row)
    if problems:
        raise ValueError("; ".join(problems))
    return row


# ---- preview ----

def preview_path(pdf_path, selection, output_png, dpi=120, max_items=MAX_ITEMS):
    """Draw the chosen line in red and the ones that were not taken in orange into a new PNG.

    The line is read from the PDF once more and has to be the one that was chosen. The PDF is never saved.
    """
    import fitz

    pdf, png = Path(pdf_path), Path(output_png)
    if png.suffix.lower() != ".png" or png.exists() or not png.parent.is_dir():
        raise TargetRefusal("output PNG must be new in an existing directory")
    if not isinstance(dpi, int) or isinstance(dpi, bool) or not 72 <= dpi <= 300:
        raise TargetRefusal("DPI must be 72..300")
    try:
        report = inspect_pdf(pdf, page_index=selection.get("page_index"), max_items=max_items)
    except ValueError as exc:
        raise TargetRefusal(f"source cannot be previewed: {exc}") from exc
    if report["source_sha256"] != selection.get("source_sha256"):
        raise TargetRefusal("source SHA changed since the line was chosen")
    request = selection.get("request") or {}
    again = choose_path(report, request.get("near"), request.get("tolerance_pt"), request.get("part"), request.get("frame"))
    if again["geometry_hash"] != selection.get("geometry_hash") or again["points"] != selection.get("points"):
        raise TargetRefusal("the selection is not the line read from the PDF")
    near = to_reader(report, [place["taken"] for place in again["at_the_points"]])
    lines = whole_lines(report)
    close = {number for point in near for number, _ in Near(lines).at(point, 2 * again["request"]["tolerance_pt"])}
    chosen = to_reader(report, again["points"])
    wanted = [list(p) for p in request["near"]] if request["frame"] == "reader" else to_reader(report, request["near"])
    others = [lines[number]["points"] for number in sorted(close)
              if not _why_not(lines[number], wanted, request["tolerance_pt"], request["part"])[0]]
    with fitz.open(pdf) as doc:
        page = doc[report["page_index"]]
        # Never saved: these annotations are only there to be painted.
        for path, color, width in [(path, (1, 0.6, 0), 1.5) for path in others] + [(chosen, (1, 0, 0), 2)]:
            ink = page.add_polyline_annot([fitz.Point(*p) for p in path])
            ink.set_colors(stroke=color)
            ink.set_border(width=width)
            ink.update()
        pixels = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), annots=True)
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != report["source_sha256"]:
        raise TargetRefusal("source PDF changed unexpectedly")
    pixels.save(png)
    return {"png": str(png), "png_sha256": hashlib.sha256(png.read_bytes()).hexdigest(),
            "source_sha256": report["source_sha256"], "others_drawn": len(others),
            "visual_location_checked": False, "status": "PREVIEW_ONLY_REVIEW_REQUIRED"}


def _near(text):
    try:
        return [[float(number) for number in pair.split(",")] for pair in text.split()]
    except ValueError:
        raise argparse.ArgumentTypeError('expected points like "238.35,1024 654.47,1024"') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pdf")
    parser.add_argument("--page", type=int, default=0, help="page index, counted from zero")
    parser.add_argument("--near", type=_near, required=True, help='points on the line: --near="X,Y X,Y"; start, any between, end')
    parser.add_argument("--frame", choices=FRAMES, default="pdf",
                        help="pdf: y counted up, as in the register; reader: y counted down, as vector_readback.py prints it")
    parser.add_argument("--tolerance", type=float, default=1.0, help="points; how far a given point may lie off the line")
    parser.add_argument("--part", action="store_true", help="the points lie on a longer line; take the stretch between them")
    parser.add_argument("--list", action="store_true", help="show every line near the points and choose none")
    parser.add_argument("--within", type=float, default=20, help="points; how far --list looks")
    parser.add_argument("--views", help="JSON list of views with their scales; adds the length or the reason for none")
    parser.add_argument("--max-items", type=int, default=MAX_ITEMS, help=ITEMS_HELP)
    parser.add_argument("--preview-png", help="new file; the chosen line in red, others nearby in orange")
    args = parser.parse_args(argv)
    if args.list and (args.views or args.preview_png):
        parser.error("--list chooses no line, so it takes no --views and no --preview-png")
    utf8_output()
    try:
        report = inspect_pdf(args.pdf, page_index=args.page, max_items=args.max_items)
        if args.list:
            print(json.dumps(list_lines(report, args.near, args.tolerance, args.within, args.part, args.frame),
                             indent=2, ensure_ascii=False))
            return 0
        choice = choose_path(report, args.near, args.tolerance, args.part, args.frame)
        if args.views:
            choice["length"] = preview_length(report, choice, load_json(args.views))
        if args.preview_png:
            choice["preview"] = preview_path(args.pdf, choice, args.preview_png, max_items=args.max_items)
        print(json.dumps(choice, indent=2, ensure_ascii=False))
        return 1 if args.views and choice["length"]["blocked"] else 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"REVIEW REQUIRED: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
