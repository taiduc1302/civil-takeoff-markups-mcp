#!/usr/bin/env python3
"""One takeoff from the drawing to the report, step by step, in one folder (offline).

    python tools/takeoff.py start JOB --pdf sheet.pdf --revision A
    python tools/takeoff.py candidates JOB --plan plan.json
    python tools/takeoff.py propose JOB --by NAME
    python tools/takeoff.py dry-run JOB [--simulate]
    python tools/takeoff.py readback JOB --saved marked.pdf --by NAME --host-version 21.10
    python tools/takeoff.py look JOB --plan-id S-M2 --by NAME
    python tools/takeoff.py exceptions JOB
    python tools/takeoff.py report JOB

Also: adopt (a measurement that a person drew), send-back, revise (a new revision of the drawing).

JOB is a folder. Every step adds numbered files to it and changes none. This tool only joins the others: their
rules decide. It has no connection to Revu. Between dry-run and readback a person, or an agent with its own
connection, draws the markups in a copy and saves it. Without that nothing is ever MEASURED.

It cannot tell whether a line is the right feature, who typed a name, or whether a quantity is good enough for a
bid. A person's decision is recorded with markup_register.py event, not here.

Exit codes: 0 done and nothing open, 1 done and something is open, 2 refused.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from markup_register import (WITH_QUANTITY, add_event, check, contradiction, drawn_quantity, fingerprint, not_moved, part, points,
                             proposal_key, scale_problems, status_of, validate)
from quantity_export import build_export, total_quantities, verify_export
from reconcile_quantity_preview import TYPES, good_text
from register_proposals import add_proposals, as_text, now, plan_name, same_shape, write_new
from revision_lineage import (add_revision, attach_register, changes_since, compare_revisions, current, earlier, files_read_before,
                              lineage_notes, load_registers, newest, not_attached, not_from, read_sheets, sha256)
from revu_bridge import (approve, checklist, drawn_another_way, make_plan, operation_in, read_back, record, row_refusals, same_sheets,
                         without_operation, write)
from revu_bridge import same_shape as paths_agree
from saved_markups import read_saved
from target_paths import (Sheet, _hash, _nearest, check_views, choose_path, over_the_points, preview_length, proposed_row, style_text,
                          to_reader)
from target_vectors import TargetRefusal
from validate_evidence_register import load_json, utf8_output
from vector_readback import ITEMS_HELP, MAX_ITEMS, inspect_pdf

PLAN_KEYS = {"schema_version", "scope", "views", "rows"}
ROW_KEYS = {"plan_id", "subject", "measurement_type", "page_index", "do_not_sum"}
MORE_KEYS = {"near", "part", "tolerance_pt", "points", "bid_item_id", "station", "note", "printed"}
WORDS = {None: "NOT PROPOSED", "AI_PROPOSED": "PROPOSED", "MEASURED": "MEASURED", "QA_CHECKED": "QA_CHECKED",
         "ESTIMATOR_REVIEWED": "HUMAN REVIEW to confirm: reviewed", "APPROVED": "HUMAN REVIEW to confirm: approved",
         "REJECTED-REWORK": "SENT BACK"}
BY_EYE = 5  # points; how far a line drawn by hand may pass beside the points of the plan, 0.9 m on the ground at 1:500
AROUND = 60  # points of the sheet shown around a line in a picture
ADOPTED = "drawn by a person in the PDF tool, taken over from the saved file"
file_key = os.path.normcase  # on Windows Marked.pdf and marked.pdf are one file
NOTE, CONFIRM = "note: ", "confirm: "  # neither blocks a total: a remark, and a decision that the file ascribes to a person


# ---- the folder ----

def numbered(folder, kind, suffix=".json"):
    """[(number, path)] of the files of one kind, the oldest first."""
    found = [(re.fullmatch(rf"{kind}-([1-9]\d*){re.escape(suffix)}", path.name), path) for path in Path(folder).iterdir()]
    return sorted((int(match[1]), path) for match, path in found if match)


def latest(folder, kind, suffix=".json"):
    files = numbered(folder, kind, suffix)
    return files[-1][1] if files else None


def next_file(folder, kind, suffix=".json"):
    files = numbered(folder, kind, suffix)
    return Path(folder) / f"{kind}-{files[-1][0] + 1 if files else 1}{suffix}"


def put_copy(source, target, digest):
    """The same bytes under a new name. A copy that a broken run left behind is used if it is complete."""
    if not target.exists():
        with open(target, "xb") as file:
            file.write(Path(source).read_bytes())
    if sha256(target) != digest:
        raise ValueError(f"{target.name} is there and is not the same file; look at it, then remove it by hand")


class Job:
    """What the folder says now: the revision in force, its drawing and the newest register of it."""

    def __init__(self, folder):
        self.folder = Path(folder)
        path = latest(self.folder, "lineage") if self.folder.is_dir() else None
        if path is None:
            raise ValueError(f"{self.folder.name} is no job folder; begin with: takeoff.py start")
        self.lineage = newest(path)
        self.registers, errors, gaps = load_registers(self.lineage, self.folder)
        self.missing = [text for text in gaps if text.endswith("is missing")]
        if errors:
            raise ValueError("; ".join(errors))
        self.source = current(self.lineage)
        self.drawing = self.folder / f"drawing-{len(self.lineage['revisions'])}.pdf"
        if not self.drawing.is_file() or sha256(self.drawing) != self.source["sha256"].lower():
            raise ValueError(f"{self.drawing.name} is gone or was changed; it has to be the file of revision "
                             f"{self.source['revision']}")
        self.register, self.attached = self.registers.get(self.source["revision"]), True
        self._newer_register()

    def _newer_register(self):
        """Somebody may have added a register, for example with markup_register.py event. Nothing may be gone in it."""
        path = latest(self.folder, "register")
        known = {item["file"] for entry in self.lineage["revisions"] for item in entry["registers"]}
        if path is None or path.name in known:
            return
        register = load_json(path)
        errors = validate(register)[0]
        if errors:
            raise ValueError(f"{path.name}: {'; '.join(errors)}")
        try:
            self.lineage = attach_register(self.lineage, path.name, sha256(path), register, self.register)
        except ValueError as exc:
            raise ValueError(f"{path.name} does not follow the register before it: {exc}") from exc
        self.source, self.register, self.attached = current(self.lineage), register, False
        self.registers[self.source["revision"]] = register

    def keep(self, register=None):
        """Write the register, if it is a new one, and the lineage that names it."""
        if not self.attached:
            write_new(next_file(self.folder, "lineage"), as_text(self.lineage))
            self.attached = True
        if register is not None and register != self.register:
            write_new(next_file(self.folder, "register"), as_text(register))
            self._newer_register()
            self.keep()

    def rows(self):
        return self.register["markups"] if self.register else []

    def row(self, plan_id):
        found = [row for row in self.rows() if plan_name(row) == plan_name({"plan_id": plan_id})]
        if len(found) != 1:
            raise ValueError(f"{plan_id}: {len(found)} rows in the register, expected one")
        return found[0]

    def readings(self):
        """(name of the file, content) of every readback of the revision in force, the oldest first."""
        found = [(path.name, load_json(path)) for _, path in numbered(self.folder, "readback")]
        return [(name, data) for name, data in found
                if (data["source_sha256"], data["source_revision"]) == (self.source["sha256"], self.source["revision"])]

    def lost_readings(self):
        """Names of readback files that were there for this revision, or were never finished. Nobody knows what they said."""
        files, own = numbered(self.folder, "readback"), {name for name, _ in self.readings()}
        last, before = files[-1][0] if files else 0, max((number for number, path in files if path.name not in own), default=0)
        last += any(self.folder.glob(f"saved-{last + 1}-*.png"))
        return [f"readback-{number}.json" for number in range(before + 1, last + 1) if number not in dict(files)]

    def record_of(self, kind):
        """The newest file of this kind if it belongs to the revision in force, or None."""
        path = latest(self.folder, kind)
        data = load_json(path) if path else None
        mine = (self.source["sha256"], self.source["revision"])
        return data if data and (data.get("source_sha256"), data.get("source_revision")) == mine else None


# ---- the takeoff plan ----

def plan_errors(plan):
    """What is wrong with a takeoff plan. A person writes it: what to measure, and points on the wanted line."""
    if not isinstance(plan, dict) or plan.get("schema_version") != 1 or set(plan) - PLAN_KEYS:
        return [f"expected schema_version 1 and only the fields {', '.join(sorted(PLAN_KEYS))}"]
    rows, scope, errors, names = plan.get("rows"), plan.get("scope"), [], set()
    if scope is not None and (not isinstance(scope, dict) or set(scope) != {"decided_by", "reference"}
                              or not all(map(good_text, scope.values()))):
        errors.append("scope: decided_by and reference, both text")
    if not isinstance(rows, list) or not rows:
        return errors + ["rows: expected a list with at least one row"]
    for number, row in enumerate(rows):
        where = f"rows[{number}]: "
        if not isinstance(row, dict) or not ROW_KEYS <= set(row) <= ROW_KEYS | MORE_KEYS:
            errors.append(where + f"needs {', '.join(sorted(ROW_KEYS))}; may have {', '.join(sorted(MORE_KEYS))}")
            continue
        if not good_text(row["plan_id"]) or plan_name(row) in names:
            errors.append(where + "plan_id: text, each one once")
        names.add(plan_name(row))
        if not isinstance(row["measurement_type"], str) or row["measurement_type"] not in TYPES:
            errors.append(where + f"measurement_type: one of {', '.join(TYPES)}")
        if not good_text(row["subject"]) or [text.strip() for text in row["subject"].split("|")][1:2] != [row["plan_id"]]:
            errors.append(where + "subject: SCOPE | plan_id | description, with the same plan_id")
        elif operation_in(row["subject"]):
            errors.append(where + "subject: the operation id is added later")
        if type(row["page_index"]) is not int or row["page_index"] < 0:
            errors.append(where + "page_index: counted from zero")
        if type(row["do_not_sum"]) is not bool or type(row.get("part", False)) is not bool:
            errors.append(where + "do_not_sum and part: true or false")
        if "near" in row and ("points" in row or row["measurement_type"] != "Length"):
            errors.append(where + "near: points on a drawn line, for a length only, and not together with points")
        if "points" in row and not points(row):
            errors.append(where + "points: a list of x, y in PDF user space")
    return errors


def load_plan(path):
    plan = load_json(path)
    errors = plan_errors(plan)
    if errors:
        raise ValueError("takeoff plan: " + "; ".join(errors))
    if plan.get("views"):
        check_views(plan["views"])
    return plan


# ---- candidates ----

def given_shape(report, spots, kind, views):
    """(scale, reasons against one, remarks) for points that come from a person, not from a line of the drawing."""
    try:
        to_reader(report, spots[:1])  # as for a line of the drawing: with a UserUnit a point is no point any more
    except TargetRefusal as exc:
        return None, [str(exc)], []
    box, ring = report["cropbox"], [list(map(float, p)) for p in spots] + ([list(map(float, spots[0]))] if kind == "Area" else [])
    if any(not box[i] <= p[i] <= box[i + 2] for p in ring for i in (0, 1)):
        return None, ["a point lies off the visible sheet"], []
    if not views:
        return None, ["the plan has no views, so no scale belongs to this"], []
    choice = {"source_sha256": report["source_sha256"], "page_index": report["page_index"], "points": ring,
              "curves_shorten_by_at_most_pt": 0, "geometry_hash": _hash(report["source_sha256"], report["page_index"], ring)}
    preview = preview_length(report, choice, views)
    if kind == "Area" and not preview["blocked"]:  # no side touches another view, so each one lies inside or outside
        inside = [view["viewport"] for view in views if view["viewport"] != preview["view"] and around(ring, view["box"])
                  and (view["source_sha256"], view["page_index"]) == (report["source_sha256"], report["page_index"])]
        if inside:
            return None, [f"the view {', '.join(inside)} lies inside this area; draw the outline around it"], []
    return preview["scale"], preview["blocked"], scale_remarks(preview)


def scale_remarks(preview):
    """What a person has to know about a scale that nothing speaks against: the sheet may not say it at all."""
    where = preview["printed_scale"] or ""
    if not preview["scale"] or not where.startswith(("nowhere", "only")):
        return []
    ratio, alone = f"1:{preview['scale']['resolved']['ratio']:g}", "; the number rests on the known length alone"
    return [(f"no readable scale note on the sheet says {ratio}" if where.startswith("nowhere") else f"{ratio} is printed {where}") + alone]


def around(ring, box):
    """Does the closed outline go around the middle of this box?"""
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return sum((a[1] > y) != (b[1] > y) and x < a[0] + (y - a[1]) / (b[1] - a[1]) * (b[0] - a[0])
               for a, b in zip(ring, ring[1:])) % 2 == 1


def drawn_beside(asked, row, report, views):
    """Why a shape that a person drew is not what the plan asks for now, or an empty list."""
    pts, kind = points(part(row, "geometry")), row["measurement_type"]
    scale, reasons, _ = given_shape(report, pts, kind, views)
    before = part(part(row, "scale"), "resolved").get("ratio")
    if scale and before is not None and scale["resolved"]["ratio"] != before:
        reasons = reasons + [f"the ratio of the view is {scale['resolved']['ratio']} in the plan and {before} in the register"]
    near = asked.get("near") or []
    off = [number for number, spot in enumerate(near, 1) if min(_nearest(spot, a, b)[0] for a, b in zip(pts, pts[1:])) > BY_EYE]
    ends = [(near[0], near[-1]), (near[-1], near[0])] if near else []
    if off:
        reasons = reasons + [f"it was drawn more than {BY_EYE} pt away from point {', '.join(map(str, off))} of the plan"]
    elif ends and not any(math.dist(a, pts[0]) <= BY_EYE and math.dist(b, pts[-1]) <= BY_EYE for a, b in ends):
        reasons = reasons + [f"its ends are more than {BY_EYE} pt away from the first and the last point of the plan"]
    if asked.get("points") and not same_shape(kind, asked["points"], pts, BY_EYE):
        reasons = reasons + ["the plan gives another shape"]
    return reasons


def given_row(asked, report, revision, spots, scale, created_by, note):
    """The proposal for points that come from a person."""
    row = {"plan_id": asked["plan_id"], "subject": asked["subject"], "source_sha256": report["source_sha256"],
           "source_revision": revision, "page_index": report["page_index"], "page_label": report["page_label"],
           "measurement_type": asked["measurement_type"], "unit": TYPES[asked["measurement_type"]],
           "do_not_sum": asked["do_not_sum"], "created_by": created_by, "note": note,
           "geometry": {"points": [list(p) for p in spots]}, "scale": copy.deepcopy(scale),
           **{key: asked[key] for key in ("bid_item_id", "station") if asked.get(key) is not None}}
    return {**row, "markup_id": "OP-" + proposal_key(row)[:12].upper()}


def drawing_says(choice):
    """What the drawing shows about a line, for the person who looks at the picture. See choose_path."""
    def first(texts, what):
        return "; ".join(texts[:3]) + (f"; and {len(texts) - 3} more {what}" if len(texts) > 3 else "")

    said, together = ["the line: " + style_text(choice["style"])], defaultdict(list)
    if "filled_width_pt" in choice:
        said[0] += f"; a filled strip {choice['filled_width_pt']} pt wide, and its middle line is measured"
    if "drawn_again" in choice:
        said[0] += f"; {choice['drawn_again'] + 1} times in the file, and it counts once"
    more, told = over_the_points(choice)
    if more is not None and not told:
        said[0] += f"; {abs(more):.1%} {'longer' if more >= 0 else 'shorter'} than the way over the points"
    for line in choice["runs_along"]:
        together[style_text(line["style"])].append(line["length_pt"])
    beside = [f"{len(lengths)} x {style}, {sum(lengths):.1f} pt in all" for style, lengths in sorted(together.items(), key=lambda item: -sum(item[1]))]
    ways = list(dict.fromkeys(f"{' to '.join('{:.2f},{:.2f}'.format(*way[end]) for end in ('leaves_at', 'comes_back_at'))} ({style_text(way['style'])})"
                              for way in choice["other_ways"] if not way["undecided"]))
    return said + (["along it run: " + first(beside, "styles")] if beside else []) + (
        ["others leave it and come back, and one of them may be the way that is meant: " + first(ways, "ways")] if ways else [])


def candidate(asked, report, revision, views, sheet=None):
    """One row of the plan against the drawing: {plan_id, state, reasons, proposal, quantity, ...}. sheet: see choose_path."""
    found = {"plan_id": asked["plan_id"], "state": "REFUSED", "reasons": [], "proposal": None, "quantity": None,
             "unit": TYPES[asked["measurement_type"]], "beside": []}
    if asked["measurement_type"] not in ("Length", "Area") or not {"near", "points"} & set(asked):
        why = "the plan gives no points" if asked["measurement_type"] in ("Length", "Area") \
            else f"there is no route for a {asked['measurement_type'].lower()} here"
        return {**found, "state": "BY_HAND", "reasons": [f"{why}; a person measures it in the PDF tool"]}
    if "points" in asked:
        scale, reasons, remarks = given_shape(report, asked["points"], asked["measurement_type"], views)
        found["beside"] = ["the points come from the plan; nothing here compared them with the drawing"] + remarks
        row = given_row(asked, report, revision, asked["points"], scale, "person",
                        asked.get("note", "points typed in the takeoff plan, not read from the drawing"))
    else:
        try:
            choice = choose_path(report, asked["near"], asked.get("tolerance_pt", 1.0), asked.get("part", False), sheet=sheet)
        except TargetRefusal as exc:
            return {**found, "reasons": [str(exc)]}
        preview = preview_length(report, choice, views) if views else {"scale": None, "blocked": ["the plan has no views, "
                                                                       "so no scale belongs to this line"]}
        reasons = preview["blocked"]
        found["beside"] = [f"to check: {doubt}" for doubt in choice["doubts"]] + drawing_says(choice)
        found["beside"] += [f"it does not show on the sheet from {low} pt to {high} pt behind its first point; look what is there"
                            for low, high in choice["covered"]] + (scale_remarks(preview) if views else [])
        remarks = {key: asked.get(key) for key in ("bid_item_id", "station", "note")}
        row = proposed_row(choice, asked["plan_id"], asked["subject"], revision, preview if views else None,
                           asked["do_not_sum"], **remarks)
        del row["events"]
    if asked.get("printed") is not None:
        row["independent_evidence"] = copy.deepcopy(asked["printed"])
    found["points"] = row["geometry"]["points"]
    if reasons:
        return {**found, "state": "NO_SCALE", "reasons": reasons}
    reasons = [entry["text"] for entry in row_refusals(row)]
    if reasons:
        return {**found, "reasons": reasons}
    row = add_event(dict(row, events=[]), "AI_PROPOSED", "check", now())  # refuses a row that the register would refuse
    del row["events"]
    found.update(state="FOUND", proposal=row, quantity=drawn_quantity(row))
    return dict(found, reasons=contradiction(dict(row, computed_quantity=round(found["quantity"], 2))))


def picture(pdf, page_index, spots, out, closed=False, width=3):
    """The part of the sheet around these points as a new PNG. The shape is painted on it in red, in memory only."""
    import fitz
    from verify_source_register import page_boxes
    with fitz.open(pdf) as doc:
        page = doc[page_index]
        media, crop = page_boxes(page)
        left, top, turned = max(media[0], crop[0]), min(media[3], crop[3]), page.rotation
        page.set_rotation(0)
        path = [fitz.Point(x - left, top - y) for x, y in spots]
        ink = (page.add_polygon_annot if closed else page.add_polyline_annot)(path)
        ink.set_colors(stroke=(1, 0, 0))
        ink.set_border(width=width)
        ink.set_opacity(0.5 if width > 1 else 1)  # the line below has to stay visible
        ink.update()
        xs, ys = [p.x for p in path], [p.y for p in path]
        box = fitz.Rect(min(xs) - AROUND, min(ys) - AROUND, max(xs) + AROUND, max(ys) + AROUND) & page.rect
        zoom = min(3, 1800 / max(box.width, box.height))
        page.get_pixmap(matrix=fitz.Matrix(zoom, zoom).prerotate(turned), clip=box, annots=True).save(out)
    return {"file": Path(out).name, "sha256": sha256(out)}


def picture_name(folder, kind, number, index, plan_id):
    return Path(folder) / f"{kind}-{number}-{index:02d}-{re.sub(r'[^A-Za-z0-9._-]+', '_', plan_id)[:40]}.png"


# ---- commands: each returns (lines to print, is something open) ----

def amount(value, unit):
    """Two decimals, but a small quantity must not look like zero."""
    return "no number" if value is None else f"{value:.2f} {unit}" if value >= 1 else f"{value:.3g} {unit}"


def start(args):
    folder = Path(args.job)
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise ValueError(f"{folder.name} is there already and not empty; a job starts in a new folder")
    found = read_sheets(args.pdf)
    lineage = add_revision(None, args.revision, found)
    folder.mkdir(parents=True, exist_ok=True)
    put_copy(args.pdf, folder / "drawing-1.pdf", found["pdf_sha256"])
    write_new(folder / "lineage-1.json", as_text(lineage))
    return [f"Revision {args.revision}, {len(found['sheets'])} sheet(s), SHA-256 {found['pdf_sha256']}",
            *(f"  page_index {sheet['index']}: label {sheet['label']}" for sheet in found["sheets"]),
            "Next: write a takeoff plan, then: takeoff.py candidates JOB --plan plan.json"], False


def candidates(args):
    job = Job(args.job)
    path = latest(job.folder, "plan")
    plan = load_plan(args.plan or path) if args.plan or path else None
    if plan is None:
        raise ValueError("give the takeoff plan with --plan")
    if path is None or load_json(path) != plan:
        path = next_file(job.folder, "plan")
    out, reports, sheets, rows = next_file(job.folder, "candidates"), {}, {}, []
    by_hand = {plan_name(row): row for row in job.rows() if drawn_by_hand(row)}
    number = int(out.stem.split("-")[1])
    for index, asked in enumerate(plan["rows"], 1):
        page = asked["page_index"]
        if page >= len(job.source["labels"]):
            rows.append({"plan_id": asked["plan_id"], "state": "REFUSED", "proposal": None, "quantity": None, "beside": [],
                         "unit": TYPES[asked["measurement_type"]], "reasons": [f"the drawing has no page_index {page}"]})
            continue
        if page not in reports:
            reports[page] = inspect_pdf(job.drawing, page_index=page, max_items=args.max_items)
            sheets[page] = Sheet(reports[page])
        try:
            found = candidate(asked, reports[page], job.source["revision"], plan.get("views"), sheets[page])
        except ValueError as exc:
            raise ValueError(f"nothing was written; {asked['plan_id']}: {exc}") from exc
        if plan_name(asked) in by_hand:
            found["drawn"] = drawn_beside(asked, by_hand[plan_name(asked)], reports[page], plan.get("views"))
        spots = found.pop("points", None)
        if spots:
            found["picture"] = picture(job.drawing, page, spots, picture_name(job.folder, "candidate", number, index,
                                       asked["plan_id"]), asked["measurement_type"] == "Area")
        rows.append(found)
    if not path.exists():  # a plan that was refused above must not be in force
        write_new(path, as_text(plan))
    made = {"schema_version": 1, "source_sha256": job.source["sha256"], "source_revision": job.source["revision"],
            "plan": {"file": path.name, "sha256": sha256(path)}, "rows": rows}
    write_new(out, as_text({**made, "digest": fingerprint(made)}))
    lines = []
    for row in rows:
        lines.append(f"{row['state']:<9} {row['plan_id']}: " + (f"{amount(row['quantity'], row['unit'])}, computed from the drawing, "
                     "UNVERIFIED" if row["state"] == "FOUND" else "no number"))
        lines += [f"          {text}" for text in row["reasons"] + row["beside"]]
        lines += [f"          picture: {row['picture']['file']}"] if row.get("picture") else []
    ready = sum(row["state"] == "FOUND" for row in rows)
    return lines + [f"{ready} of {len(rows)} rows can be proposed. Look at the pictures: is the red line the right feature?",
                    "Next: takeoff.py propose JOB --by NAME"], any(row["state"] != "FOUND" or row["reasons"] for row in rows)


def found_candidates(job):
    """The newest candidates, if they still belong to the newest plan and drawing."""
    made, path = job.record_of("candidates"), latest(job.folder, "plan")
    if made is None:
        raise ValueError(f"no candidates for revision {job.source['revision']} yet; run: takeoff.py candidates JOB")
    if made.get("digest") != fingerprint({key: value for key, value in made.items() if key != "digest"}):
        raise ValueError("the candidates file was edited; run candidates again")
    if made["plan"] != {"file": path.name, "sha256": sha256(path)}:
        raise ValueError("the plan is another one now; run candidates again")
    return made


def propose(args):
    job = Job(args.job)
    wanted = [row["proposal"] for row in found_candidates(job)["rows"] if row["state"] == "FOUND"]
    if not wanted:
        raise ValueError("no row of the plan was found, so there is nothing to propose")
    return take_in(job, wanted, args.by, "Next: takeoff.py dry-run JOB", load_plan(latest(job.folder, "plan")))


def plan_differs(asked, row, found=None):
    """What the plan says now that this row of the register does not say. found: the same row in the candidates."""
    printed, proposal = asked.get("printed"), (found or {}).get("proposal")
    said = [("subject", " ".join(asked["subject"].split()), " ".join(without_operation(row["subject"]).split())),
            *((name, asked.get(name), row.get(name)) for name in ("measurement_type", "page_index", "do_not_sum", "bid_item_id"))]
    if printed is not None:
        said.append(("the printed number", part(asked, "printed").get("value"), part(row, "independent_evidence").get("value")))
    if proposal:
        said.append(("the ratio of the view", *(part(part(item, "scale"), "resolved").get("ratio") for item in (proposal, row))))
    differences = [f"{name} is {json.dumps(now_said)} in the plan and {json.dumps(before)} in the register"
                   for name, now_said, before in said if now_said != before]
    if drawn_by_hand(row):
        differences += (found or {}).get("drawn", [])
    if found and not proposal and (found["state"] == "NO_SCALE" or not drawn_by_hand(row)):
        differences.append(f"the plan does not lead to it now: {'; '.join(found['reasons'])}")
    if proposal and not same_shape(row["measurement_type"], points(part(proposal, "geometry")), points(part(row, "geometry")), 1) \
            and not on_one_path(proposal, row):
        differences.append("the plan leads to another line or shape now")
    return differences


def drawn_by_hand(row):
    """Taken over with adopt: the plan never led to a line of the drawing."""
    return row.get("note") == ADOPTED


def on_one_path(proposal, row):
    """A person who draws by hand may click more often. The bridge has compared the paths when it was measured."""
    return row.get("native_readback") is not None and paths_agree(points(part(proposal, "geometry")), points(part(row, "geometry")),
                                                                  row["measurement_type"] == "Area", 1)


def take_in(job, wanted, by, after, plan):
    """Proposals into the register: new ones, and another line for a row that was sent back. All of them or none."""
    register, new, lines, at = copy.deepcopy(job.register), [], [], now()
    asked = {plan_name(row): row for row in plan["rows"]}
    for proposal in wanted:
        twins = [(index, row) for index, row in enumerate(job.rows()) if plan_name(row) == plan_name(proposal)]
        status = status_of(twins[0][1]) if twins else None
        if status in (None, "AI_PROPOSED"):
            new.append(proposal)
        elif status in ("MEASURED", "QA_CHECKED") and proposal.get("bid_item_id") != twins[0][1].get("bid_item_id"):
            index, row = twins[0]  # the bid item is no part of what was measured
            register["markups"][index] = dict(copy.deepcopy(row), bid_item_id=proposal.get("bid_item_id"))
            lines.append(f"corrected   {proposal['plan_id']}: bid item {proposal.get('bid_item_id')}, it was {row.get('bid_item_id')}")
        elif status != "REJECTED-REWORK":
            lines.append(f"left alone  {proposal['plan_id']}: it is {status} already. To measure it again, send it back first")
        elif not plan_differs(asked[plan_name(proposal)], twins[0][1], {"proposal": proposal}):
            lines.append(f"still open  {proposal['plan_id']}: it was sent back, and the plan leads to the same row again")
        else:
            index, row = twins[0]
            register["markups"][index] = add_event(dict(copy.deepcopy(proposal), events=copy.deepcopy(row["events"])),
                                                   "AI_PROPOSED", by, at)
            lines.append(f"still open  {proposal['plan_id']}: the geometry is still the one that was sent back; a person has to confirm it"
                         if not_moved(register["markups"][index]) else
                         f"proposed    {proposal['plan_id']}: another row than the one that was sent back")
    if new:
        register, report = add_proposals(register, new, by, at)
        if report["conflicts"]:
            raise ValueError("nothing was written. " + "; ".join(report["conflicts"])
                             + ". Send the old proposal back first if the new one is right")
        lines += [f"proposed    {name}" for name in report["added"]]
        lines += [f"unchanged   {name}: it was proposed before" for name in report["unchanged"]]
        lines += [f"note        {text}" for text in report["notes"]]
    job.keep(register)
    return lines + [after], any(line.startswith("still open") for line in lines)


def scales_of(rows):
    return list({fingerprint([row["page_index"], row["scale"]["box"], row["scale"]["resolved"]["ratio"]]):
                 (row["page_index"], row["scale"]["box"], row["scale"]["resolved"]["ratio"]) for row in rows}.values())


def simulate(job, waiting):
    """The whole way with the stand-in, on a copy of its own. It shows how the steps go, never a measurement."""
    from revu_stand_in import StandIn, make_copy
    target = next_file(job.folder, "simulated", ".pdf")
    make_copy(job.drawing, target, scales_of(waiting))
    with StandIn(target) as host:
        plan = make_plan(job.register, job.drawing, job.source["revision"], target, host)
        written = write(plan, approve(plan, "simulation", "SIMULATED"), host)
    receipt = read_back(plan, target, written)
    return [f"SIMULATED with the stand-in, not Revu, in {target.name}. No status moves.",
            *(f"  {op['plan_id']}: {op['state']}, simulated {amount((op['native_readback'] or {}).get('quantity'), op['unit'])}, "
              f"computed {amount(op['expected_quantity'], op['unit'])}" + "".join(f"; {text}" for text in op["problems"])
              for op in receipt["operations"])]


def dry_run(args):
    job = Job(args.job)
    waiting = [row for row in job.rows() if status_of(row) == "AI_PROPOSED"]
    if not waiting:
        raise ValueError("no proposal waits to be drawn")
    lines = simulate(job, waiting) if args.simulate else []
    target, out = next_file(job.folder, "work", ".pdf"), next_file(job.folder, "bridge")
    put_copy(job.drawing, target, job.source["sha256"])
    plan = make_plan(job.register, job.drawing, job.source["revision"], target)
    steps = next_file(job.folder, "steps", ".txt")
    write_new(steps, checklist(plan))
    write_new(out, as_text(plan))
    job.keep()
    lines += [f"to draw  {op['operation_id']}  {op['plan_id']}: about {amount(op['expected_quantity'], op['unit'])}"
              for op in plan["operations"]]
    lines += [f"not to draw  {item['markup_id']}: {item['why']}" for item in plan["left_out"]]
    return lines + [f"Nothing was drawn. {steps.name} has the steps for a person, {out.name} the payload for an agent.",
                    f"Draw into {target.name}, or another copy of the drawing, and save it. Without Revu the work stops here:",
                    "the rows stay PROPOSED. Next: takeoff.py readback JOB --saved FILE --by NAME --host-version VERSION"], False


def measured_before(op, row, why):
    """The reason, or None if this row has been measured already and the file still says the same."""
    if row is None or status_of(row) not in WITH_QUANTITY:
        return why
    found, said = op["native_readback"] or {}, "; ".join(op["problems"])
    if op["state"] == "RECONCILED" and unchanged(row, found["native_markup_id"], found):
        return None
    return differs(row, said or "another markup, number or path")


def unchanged(row, native_id, saved):
    return (native_id, saved["quantity"], [list(p) for p in saved["points"] or ()]) == \
        (row["markup_id"], row.get("computed_quantity"), [list(p) for p in part(row, "geometry").get("points") or ()])


def differs(row, said):
    return (f"it is {status_of(row)} with {amount(row.get('computed_quantity'), row['unit'])}, but the file that was read "
            f"last says something else: {said}. Send the row back, or read the right file")


def open_readings(job):
    """({row: (why, quantity)}, [measurements in no plan], [remarks]) from every file that was read for this revision.

    What a file said against a row stays open until the row is read again and agrees, or is sent back. A measurement
    that nobody planned stays open until the same file is read again without it.
    """
    against, extra, last = {}, {}, {}
    rows = {plan_name(row): row for row in job.rows()}
    for _, data in job.readings():
        file = data["file"]
        for name in data["agrees"]:
            against.pop(name, None)
            last[name] = file_key(file)
        for item in data["open"]:
            against[plan_name(item)] = item
        extra[file_key(file)] = [(file, item) for item in data["not_planned"]]
        for name, seen_in in last.items():
            row = rows.get(name)
            if seen_in == file_key(file) and row and status_of(row) in WITH_QUANTITY and row["markup_id"] not in data["ids"]:
                against[name] = {"why": differs(row, f"it is gone from {file}"), "quantity": None, "events": len(row["events"])}
    against = {name: (item["why"], item["quantity"]) for name, item in against.items() if name in rows
               and not any(event["to"] == "REJECTED-REWORK" for event in rows[name]["events"][item["events"]:])}
    read, notes = job.readings(), []
    if read:
        for name, row in rows.items():
            if status_of(row) in WITH_QUANTITY and name not in against and row["markup_id"] not in read[-1][1]["ids"]:
                notes.append((row["plan_id"], f"{NOTE}it is not in the file that was read last. If somebody deleted it, send it back"))
    notes += [(None, f"{name} is not in the folder, so nobody knows what it said. Put it back; if it was the last one, reading "
               "that saved file again does it too") for name in job.lost_readings()]
    known = {data["receipt"]["saved_pdf_sha256"] for _, data in read}
    for row in rows.values():
        digest = part(row, "native_readback").get("saved_pdf_sha256")
        if digest and status_of(row) in WITH_QUANTITY and digest not in known:
            notes.append((row["plan_id"], "the readback file that its number comes from is gone from the folder"))
    mine = {(row["markup_id"], without_operation(row["subject"])) for row in rows.values() if status_of(row) in WITH_QUANTITY}
    return against, [(file, item["subject"]) for items in extra.values() for file, item in items
                     if (item["native_id"], without_operation(item["subject"])) not in mine], notes


def beside_the_plan(receipt, rows, marks):
    """(measurements that nobody planned, rows of an earlier round that the file shows differently now).

    The payload holds only what waited to be drawn. What was measured before is no surprise in the file, if it is the same.
    A row of an earlier round that is not in this file is fine: every round may have a copy of its own.
    """
    planned, changed = {plan_name(op) for op in receipt["operations"]}, []
    before = {row["markup_id"]: row for row in rows if status_of(row) in WITH_QUANTITY and plan_name(row) not in planned}
    ids = [mark["native_id"] for mark in marks]
    extra = [item for item in receipt["measurements_not_in_the_plan"]
             if item["native_id"] not in before or ids.count(item["native_id"]) != 1]
    for mark in marks:  # all of them: one that does not look measured any more is not in the receipt
        row, said = before.get(mark["native_id"]), list(mark["problems"])
        if row is None:
            continue
        if without_operation(mark["subject"]).split() != without_operation(row["subject"]).split():
            said.append(f'its subject is "{mark["subject"]}"')
        if mark["page_index"] != row["page_index"]:
            said.append(f"it is on page_index {mark['page_index']}")
        if ids.count(mark["native_id"]) != 1 and not said:  # the reader does not compare the ids in groups with the others
            said.append("another markup has the same id")
        if said or not unchanged(row, mark["native_id"], mark):
            changed.append({"markup_id": row["markup_id"], "plan_id": row["plan_id"], "quantity": mark["quantity"],
                            "why": differs(row, "; ".join(said) or f"{amount(mark['quantity'], row['unit'])}, or another path")})
    return extra, changed


def readback(args):
    job = Job(args.job)
    if job.register is None:
        raise ValueError(f"nothing is proposed on revision {job.source['revision']} yet; begin with: takeoff.py candidates JOB")
    path = latest(job.folder, "bridge")
    if path is None:
        raise ValueError("nothing was planned yet; run: takeoff.py dry-run JOB")
    plan = load_json(path)
    if plan.get("source_sha256") != job.source["sha256"]:
        raise ValueError("the newest dry-run is for another revision; run dry-run again")
    host = {"host": f"as typed in by {args.by}", "host_version": args.host_version, "created_by": args.created_by}
    receipt = read_back(plan, args.saved, None, host, load_json(args.approval) if args.approval else None)
    register, measured, still_open = record(job.register, receipt, args.by)
    out, pictures = next_file(job.folder, "readback"), []
    for index, op in enumerate(receipt["operations"], 1):
        found = op["native_readback"]
        if found and found["points"]:
            page = next(item["page_index"] for item in plan["operations"] if item["operation_id"] == op["operation_id"])
            name = picture_name(job.folder, "saved", int(out.stem.split("-")[1]), index, op["plan_id"])
            pictures.append({"plan_id": op["plan_id"], "markup_id": found["native_markup_id"],
                             **picture(args.saved, page, found["points"], name, op["unit"] == "m2", width=1)})
    before, after = ({plan_name(row): row for row in rows} for rows in (job.rows(), register["markups"]))
    still_open = [item for item in ({**item, "plan_id": op["plan_id"], "quantity": (op["native_readback"] or {}).get("quantity"),
                                     "why": measured_before(op, before.get(plan_name(op)), item["why"])}
                                    for op in receipt["operations"] for item in still_open
                                    if item["markup_id"] == op["markup_id"]) if item["why"]]
    saved = read_saved(args.saved)
    marks = saved["markups"] + saved["grouped_or_replies"]  # a measured markup that is in a group now is still in the file
    extra, changed = beside_the_plan(receipt, job.rows(), marks)
    ids, against = [mark["native_id"] for mark in marks], {plan_name(item) for item in still_open + changed}
    for item in still_open + changed:
        item["events"] = len(after[plan_name(item)]["events"]) if plan_name(item) in after else 0
    write_new(out, as_text({"schema_version": 1, "source_sha256": receipt["source_sha256"],
                            "source_revision": receipt["source_revision"], "receipt": receipt, "measured": measured,
                            "open": still_open + changed, "not_planned": extra, "pictures": pictures, "ids": ids, "file": Path(args.saved).name,
                            "agrees": sorted(name for name, row in after.items() if status_of(row) in WITH_QUANTITY
                                             and row["markup_id"] in ids and name not in against)}))
    job.keep(register)
    why, lines = {item["markup_id"]: item["why"] for item in still_open}, []
    doubts = {plan_name(row): [text.split(": ", 1)[1] for text in validate(register)[1] if text.startswith(f"markups[{index}]: ")]
              for index, row in enumerate(register["markups"]) if row["markup_id"] in measured}
    for op in receipt["operations"]:
        number, row = (op["native_readback"] or {}).get("quantity"), after.get(plan_name(op))
        lines.append(f"{WORDS[status_of(row)] if row else 'GONE':<9} {op['plan_id']}: read back "
                     f"{amount(number, op['unit'])}, computed {amount(op['expected_quantity'], op['unit'])}")
        lines += [f"          not taken: {why[op['markup_id']]}"] if op["markup_id"] in why else []
        lines += [f"          recorded, and still open: {text}" for text in doubts.get(plan_name(op), [])]
    lines += [f"{WORDS[status_of(before[plan_name(item)])]:<9} {item['plan_id']}: {item['why']}" for item in changed]
    lines += [f"not planned: {subject}" + (f" ({times} times)" if times > 1 else "") for subject, times in Counter(item["subject"] for item in extra).items()]
    if other_way := [op["plan_id"] for op in receipt["operations"] if op["markup_id"] in why and drawn_another_way(op)]:
        lines.append(f"Drawn another way than proposed: {', '.join(other_way)}. Draw the proposed line; or, if the drawn one is the right one, "
                     "take that: send-back JOB --plan-id ID --by NAME --reason TEXT, then adopt JOB --saved FILE --by NAME, dry-run, readback")
    waiting = any(row and status_of(row) == "MEASURED" for row in after.values())
    drew = "a person drew it (GUI)" if args.created_by == "GUI" else "an agent sent it over its own connection (MCP)"
    return lines + [f"Taken as: {drew}. If that is wrong, say so with --created-by.",
                    f"{len(measured)} row(s) became MEASURED. {receipt['warning']}",
                    "Next: look at the pictures saved-*.png, then: takeoff.py look JOB --plan-id ID --by NAME" if waiting else
                    "Next: takeoff.py report JOB"], bool(still_open or changed or extra or any(doubts.values()))


def adopt(args):
    """A measurement that a person drew without a proposal, found by the plan id in its subject."""
    job, path = Job(args.job), latest(Path(args.job), "plan")
    if path is None:
        raise ValueError("there is no takeoff plan in the job; run candidates with --plan first")
    plan, saved = load_plan(path), read_saved(args.saved)
    if saved["file_sha256"] == job.source["sha256"]:
        raise ValueError("this is the untouched drawing; there is nothing of a person in it")
    pages = {row["page_index"] for row in plan["rows"] if row["page_index"] < len(job.source["labels"])}
    if other := same_sheets(job.drawing, args.saved, pages):
        raise ValueError(f"the saved file: {'; '.join(other)}")
    known, wanted, lines, reports = {plan_name(row): status_of(row) for row in job.rows() if status_of(row) != "REJECTED-REWORK"}, [], [], {}
    proposed, told = [], []
    for asked in plan["rows"]:
        marks = [mark for mark in saved["markups"] if mark["measurement_type"]
                 and without_operation(mark["subject"]).split() == asked["subject"].split()]
        if plan_name(asked) in known or not marks:
            proposed += [asked["plan_id"]] if marks and known[plan_name(asked)] == "AI_PROPOSED" else []
            continue
        name, mark, page = asked["plan_id"], marks[0], asked["page_index"]
        if len(marks) > 1:
            lines.append(f"open  {name}: {len(marks)} measurements in the file have this subject")
            continue
        if asked["measurement_type"] not in ("Length", "Area") or mark["measurement_type"] != asked["measurement_type"]:
            lines.append(f"open  {name}: the plan asks for {asked['measurement_type']}, the file has "
                         f"{mark['measurement_type']}; only a length or an area can be taken over")
            continue
        if mark["page_index"] != page or page >= len(job.source["labels"]):
            lines.append(f"open  {name}: it is on page_index {mark['page_index']}, the plan says {page}")
            continue
        if page not in reports:
            reports[page] = inspect_pdf(job.drawing, page_index=page, max_items=args.max_items)
        scale, reasons, remarks = given_shape(reports[page], mark["points"], mark["measurement_type"], plan.get("views"))
        if not reasons:
            row = given_row(asked, reports[page], job.source["revision"], mark["points"], scale, "GUI",
                            ADOPTED)
            reasons = [entry["text"] for entry in row_refusals(row)] + drawn_beside(asked, row, reports[page], plan["views"])
        if reasons:
            lines.append(f"open  {name}: {'; '.join(reasons)}")
            continue
        if asked.get("printed") is not None:
            row["independent_evidence"] = copy.deepcopy(asked["printed"])
        wanted.append(row)
        told += [f"look  {name}: {remark}" for remark in remarks]
    if not wanted:
        raise ValueError("no measurement to take over" + "".join(f"; {line}" for line in lines) + (
            f"; proposed already: {', '.join(proposed)}. To take the drawn line instead of the proposed one, send-back that row first" if proposed else ""))
    more, same_again = take_in(job, wanted, args.by, "Next: takeoff.py dry-run JOB, then readback with the same file", plan)
    return lines + told + more, bool(lines) or same_again


def look(args):
    """Somebody looked at the picture of the saved markup and found it on the intended feature."""
    job = Job(args.job)
    row = job.row(args.plan_id)
    if status_of(row) != "MEASURED":
        raise ValueError(f"{args.plan_id} is {WORDS[status_of(row)]}; only a MEASURED row can be checked")
    if plan_name(row) in (against := open_readings(job)[0]):
        raise ValueError(f"{args.plan_id}: {against[plan_name(row)][0]}")
    shown = [item for _, path in reversed(numbered(job.folder, "readback")) for made in [load_json(path)]
             if made["receipt"]["saved_pdf_sha256"] == row["native_readback"]["saved_pdf_sha256"]
             for item in made["pictures"] if item["markup_id"] == row["markup_id"]]
    if not shown:
        raise ValueError(f"there is no picture of {args.plan_id} from the file that its number comes from; run readback")
    file = job.folder / shown[0]["file"]
    if not file.is_file() or sha256(file) != shown[0]["sha256"]:
        raise ValueError(f"{file.name} is gone or was changed")
    row = dict(copy.deepcopy(row), location_check={"image_sha256": shown[0]["sha256"], "on_intended_feature": True,
                                                   "checked_by": args.by})
    given = {key: value for key, value in (("kind", args.evidence), ("ref", args.ref), ("value", args.value)) if value is not None}
    if given:
        if len(given) < 3:
            raise ValueError("independent evidence needs all three: --evidence, --ref and --value")
        if part(row, "independent_evidence") and part(row, "independent_evidence") != given:
            raise ValueError("the row has other independent evidence already; it is not exchanged here. Send the row back")
        row["independent_evidence"] = given
    lines, unmoved = [f"QA_CHECKED  {args.plan_id}: {amount(row['computed_quantity'], row['unit'])}. This is not a person's review"], False
    try:
        row = add_event(row, "QA_CHECKED", args.by, now())
    except ValueError as exc:
        lines, unmoved = [f"MEASURED  {args.plan_id}: the look is recorded, the status does not move. {exc}"], True
    register = copy.deepcopy(job.register)
    register["markups"][[item["markup_id"] for item in job.rows()].index(row["markup_id"])] = row
    errors = validate(register)[0]
    if errors:
        raise ValueError("; ".join(errors))
    job.keep(register)
    return lines + ([f"          note: {row['note']}"] if "note" in row else []) + [f"looked at: {file.name}"], unmoved


def send_back(args):
    job = Job(args.job)
    row = job.row(args.plan_id)
    register = copy.deepcopy(job.register)
    register["markups"][[item["markup_id"] for item in job.rows()].index(row["markup_id"])] = \
        add_event(row, "REJECTED-REWORK", args.by, now(), args.reason)
    job.keep(register)
    return [f"SENT BACK  {args.plan_id}: {args.reason}", "Correct your plan file, not the copy in the job, then: candidates JOB --plan FILE, propose, "
            "dry-run, readback. If the same line comes back unchanged, a person has to decide on it"], True


def revise(args):
    job = Job(args.job)
    old = job.source["revision"]
    found = read_sheets(args.pdf)
    job.keep()
    lineage = add_revision(job.lineage, args.revision, found)
    drawing = job.folder / f"drawing-{len(lineage['revisions'])}.pdf"
    put_copy(args.pdf, drawing, found["pdf_sha256"])
    report = compare_revisions(lineage, job.registers, old, None, (job.drawing, drawing))
    write_new(next_file(job.folder, "compare"), as_text(report))
    write_new(next_file(job.folder, "lineage"), as_text(lineage))
    lines = [f"Revision {args.revision} is in force. No quantity of revision {old} counts for it."]
    lines += [f"{item['result']:<16} {item['plan_id']}: {'; '.join(item['reasons'])}" for item in report["measurements"]]
    lines += [f"note: {text}" for text in report["notes"]] + [f"new sheet: {name}" for name in report["new_sheets"]]
    return lines + ["Next: read and test the scale of every view on the new drawing. Give the plan with the new "
                    f"source_sha256 {found['pdf_sha256']} in its views, and with page_index and points checked: candidates JOB --plan FILE"], True


# ---- what is open, and the report ----

def overview(job, dropped=()):
    """(rows of the report, open points as (plan id or None, text), result of the totals or None)."""
    path, made = latest(job.folder, "plan"), job.record_of("candidates")
    plan = load_plan(path) if path else {"rows": []}
    problems, totals = [], None
    if not path:
        problems.append((None, "there is no takeoff plan yet, so nobody knows whether something is missing"))
    if made and path and made["plan"] != {"file": path.name, "sha256": sha256(path)}:
        problems.append((None, "the plan was changed after the candidates were read; run candidates again"))
    elif path and job.register and not made:
        problems.append((None, "no candidates file belongs to this revision and plan, so nobody compared them; run candidates again"))
    problems += [(None, f"{file.name} is in the folder, but no revision belongs to it: revise was broken off. Repeat it, or "
                  "remove that file") for number, file in numbered(job.folder, "drawing", ".pdf")
                 if number > len(job.lineage["revisions"])]
    looked = {plan_name(row): row for row in (made or {}).get("rows", [])}
    unread, extra, remarks = open_readings(job)
    problems += remarks
    report = check(job.register) if job.register else {"rows": []}
    here = {plan_name(row): (row, seen) for row, seen in zip(job.rows(), report["rows"])}
    rows = []
    for asked in plan["rows"]:
        if plan_name(asked) not in here:
            found = looked.get(plan_name(asked))
            reasons = found["reasons"] if found and found["state"] != "FOUND" else \
                ["found, but not proposed yet"] if found else ["nobody has looked for it on this revision yet"]
            rows.append({"plan_id": asked["plan_id"], "what": asked["subject"], "status": None, "number": "none", "verified": False})
            problems += [(asked["plan_id"], text) for text in reasons]
    wanted = {plan_name(asked): asked for asked in plan["rows"]}
    earlier_rows = [asked for _, older in numbered(job.folder, "plan") for asked in load_plan(older)["rows"]]
    before = {plan_name(asked): asked["plan_id"] for asked in earlier_rows}
    had_number = {plan_name(asked) for asked in earlier_rows if asked.get("printed") is not None}
    for _, older in numbered(job.folder, "candidates"):  # they also know the rows of a plan that was changed in the folder
        read = load_json(older)
        before.update({plan_name(row): row["plan_id"] for row in read["rows"]})
        file = job.folder / read["plan"]["file"]
        if older != latest(job.folder, "candidates") and (not file.is_file() or sha256(file) != read["plan"]["sha256"]):
            problems.append((None, f"{NOTE}{file.name} was changed or removed in the folder after {older.name} was made from it"))
    problems += [(None, f"{NOTE}{plan_id} was in an earlier takeoff plan and is not in this one") for name, plan_id in before.items()
                 if name not in wanted and name not in here]
    for name, (row, seen) in here.items():
        status, unit = status_of(row), row["unit"]
        contradicted = status in WITH_QUANTITY and name in unread
        if contradicted:
            problems.append((row["plan_id"], unread[name][0]))
        if seen["measured_quantity"] is not None and not contradicted:
            number = f"{amount(seen['measured_quantity'], unit)}, measured"
        elif status == "AI_PROPOSED" and row["measurement_type"] in ("Length", "Area") and not scale_problems(row):
            number = f"{amount(drawn_quantity(row), unit)}, computed from the drawing"
            problems.append((row["plan_id"], "not measured yet"))
            if name in unread:
                problems.append((row["plan_id"], f"read back {amount(unread[name][1], unit)}, not taken: {unread[name][0]}"))
        elif row["do_not_sum"] and status == "MEASURED" and not contradicted:
            number = "a check, not a quantity"
        else:
            number = "none, see the open points"
        differences = ["it is in the register but not in the takeoff plan"] if name not in wanted else \
            plan_differs(wanted[name], row, looked.get(name)) if status != "REJECTED-REWORK" else []
        problems += [(row["plan_id"], text) for text in differences]
        if name in had_number and name in wanted and wanted[name].get("printed") is None and part(row, "independent_evidence"):
            problems.append((row["plan_id"], f"{NOTE}the plan gives no printed number any more, and the row still rests on "
                             f"{part(row, 'independent_evidence').get('value')}. If that number is another one's, send the row back"))
        rows.append({"plan_id": row["plan_id"], "what": row["subject"], "status": status, "number": number,
                     "verified": status in WITH_QUANTITY[1:] and seen["measured_quantity"] is not None and not contradicted
                     and not differences})
        if status == "MEASURED" and not row["do_not_sum"] and not part(row, "location_check"):
            problems.append((row["plan_id"], "nobody has looked at the picture of the saved markup yet"))
    if job.register:
        totals = total_quantities(job.register, job.source, earlier(job.lineage, job.registers), dropped,
                                  files_read_before(job.lineage, job.folder))
        for text in totals["open"] + totals["open_in_excluded"] + [CONFIRM + text for text in totals["unconfirmed_decisions"]]:
            index = re.match(r"(?:confirm: )?markups\[(\d+)\]: ", text)
            row = job.rows()[int(index[1])] if index else None
            if not (row and status_of(row) == "AI_PROPOSED" and text.endswith("is not QA_CHECKED")):
                problems.append((row and row["plan_id"], (CONFIRM if text.startswith(CONFIRM) else "") + text[index.end():]
                                 if index else text))
        problems += [(None, NOTE + text) for text in totals["notes"]]
    else:
        problems += [(None, f"{row['plan_id']} was in the register of revision {name}; nothing is proposed on revision "
                      f"{job.source['revision']} yet") for name, register in earlier(job.lineage, job.registers)
                     for row in (register or {}).get("markups", [])]
    problems += [(None, f"measured in {file}, but in no plan: {subject}. Plan it, or delete it there, save under the same "
                         "name and read the file again") for file, subject in extra]
    problems += quiet_changes(job)
    problems += [(None, text) for text in job.missing] + [
        (None, NOTE + text) for text in lineage_notes(job.lineage) + not_attached(job.lineage, job.registers, job.folder)]
    order = {plan_name(asked): number for number, asked in enumerate(plan["rows"])}
    rows.sort(key=lambda row: order.get(plan_name(row), len(order)))
    return rows, list(dict.fromkeys(problems)), totals


def still(problems, *aside):
    return any(not text.startswith(aside) for _, text in problems)


def exceptions(args):
    job = Job(args.job)
    problems = overview(job, args.dropped)[1]
    return [f"{name or 'job'}: {text}" for name, text in problems] or ["nothing is open"], still(problems, NOTE)


def quiet_changes(job):
    """Values that became other ones from one register of this revision to the next, in a row without a new event."""
    names = [item["file"] for item in job.lineage["revisions"][-1]["registers"]]
    older, found = None, []
    for name in names:
        newer = load_json(job.folder / name)
        for text in changes_since(older, newer):
            index, change = re.fullmatch(r"markups\[(\d+)\]: (.*)", text, re.S).groups()
            row = newer["markups"][int(index)]
            before = [item for item in older["markups"] if plan_name(item) == plan_name(row)]
            if len(before) != 1 or len(before[0]["events"]) == len(row["events"]):
                found.append((row["plan_id"], f"{NOTE}changed in {name} without a step that says so: {change}"))
        older = newer
    return found


def cell(text):
    """One cell of a table. A backslash in the text must not take the escape of a bar behind it away: that would open the next column."""
    return " ".join(str(text).replace("\\", "\\\\").replace("|", "\\|").split())


def report_text(job, dropped=()):
    rows, problems, totals = overview(job, dropped)
    done = totals is not None and totals["result"] == "TOTALS" and not still(problems, NOTE, CONFIRM)
    lines = ["# Takeoff report", "", f"**NOT APPROVED / NOT FOR BID.** Made by `tools/takeoff.py` on {now()} from the files of the job.", "",
             f"- Drawing: revision {cell(job.source['revision'])}, SHA-256 `{job.source['sha256']}`",
             f"- Register: SHA-256 `{job.source['register_sha256']}`" if job.register else "- Register: none yet", "",
             "| Plan row | Description | Status | Quantity | |", "|---|---|---|---|---|"]
    lines += [f"| {cell(row['plan_id'])} | {cell(row['what'])} | {WORDS[row['status']]} | {cell(row['number'])} | "
              f"{'evidence complete' if row['verified'] else 'UNVERIFIED'} |" for row in rows]
    lines += ["", "## Totals", ""]
    if done:
        lines += ["| Bid item | Quantity | Plan rows |", "|---|---|---|"]
        lines += [f"| {cell(item['bid_item_id'])} | {item['quantity']} {item['unit']} | {cell(', '.join(item['plan_ids']))} |"
                  for item in totals["totals"]]
    else:
        lines.append("None. One open point blocks every total, so that no part of a sum is taken for the whole.")
    lines += ["", "## Open points", ""]
    lines += [f"- {cell(name) if name else 'job'}: {cell(text)}" for name, text in problems] or ["Nothing."]
    lines += ["", "## How to read this", "",
              "- PROPOSED: a line of the drawing and a computed length. Nothing was measured.",
              "- MEASURED: the PDF tool gave the number, and it was read from the saved file. Nobody has confirmed the feature.",
              "- QA_CHECKED: somebody looked at the picture, and other evidence agrees. An agent can do that; it is no review.",
              "- HUMAN REVIEW: the file says that a person decided. Nothing here can prove it; ask that person.",
              "- UNVERIFIED: do not use the number.", ""]
    return "\n".join(lines), done, still(problems, NOTE), totals


def report(args):
    job = Job(args.job)
    text, done, still_open, totals = report_text(job, args.dropped)
    job.keep()
    if totals and totals["result"] == "TOTALS" and not done:
        text += "\nNo export was written: the register alone would give totals, but the open points above belong to it.\n"
    elif job.register:
        export = build_export(job.register, job.source["register_sha256"], job.lineage, job.registers, args.dropped,
                              files_read_before(job.lineage, job.folder))
        result = verify_export(export)
        if result["result"] == "CHANGED":
            raise ValueError("the export does not pass its own check: " + "; ".join(result["problems"]))
        path = next_file(job.folder, "export")
        write_new(path, as_text(export))
        text += f"\nThe numbers with their evidence: `{path.name}`, SHA-256 `{sha256(path)}`. " \
                f"Check it with `python tools/quantity_export.py verify {path.name}`.\n"
    out = next_file(job.folder, "report", ".md")
    write_new(out, text)
    return [text, f"written to {out.name}"], still_open or not done


def parser():
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = top.add_subparsers(dest="command", required=True)

    def command(name, run, words, *needed, **optional):
        made = commands.add_parser(name, help=words)
        made.set_defaults(run=run)
        made.add_argument("job", metavar="JOB", help="the folder of this takeoff")
        for option in needed:
            made.add_argument("--" + option, required=True)
        for option, text in optional.items():
            made.add_argument("--" + option.replace("_", "-"), help=text)
        return made

    command("start", start, "register the drawing in a new folder", "pdf", "revision")
    reads = [command("candidates", candidates, "find the lines of the takeoff plan on the drawing", plan="JSON; later the newest one of the job")]
    command("propose", propose, "put what was found into the register", "by")
    command("dry-run", dry_run, "make the payload and the steps for a person; draws nothing").add_argument(
        "--simulate", action="store_true", help="also run the steps with the stand-in, which is not Revu")
    made = command("readback", readback, "read the file that was saved after drawing", "saved", "by",
                   host_version="exact version of the program that saved the file; without it no status moves",
                   approval="approval to write, if an agent sent the payload; see revu_bridge.py approve")
    made.add_argument("--created-by", choices=("GUI", "MCP"), default="GUI", help="MCP if an agent sent the payload")
    reads.append(command("adopt", adopt, "take over measurements that a person drew without a proposal", "saved", "by"))
    made = command("look", look, "record that the saved markup lies on the right feature", "plan-id", "by",
                   evidence="kind of the independent evidence, if the plan has none", ref="where it stands")
    made.add_argument("--value", type=float, help="its number")
    command("send-back", send_back, "a row is wrong", "plan-id", "by", "reason")
    command("revise", revise, "a new revision of the drawing", "pdf", "revision")
    for name, run, words in (("exceptions", exceptions, "everything that is open"), ("report", report, "write the report and the export")):
        command(name, run, words).add_argument("--dropped", nargs="+", default=[], metavar="PLAN_ID",
                                               help="rows of an older revision that are no longer on the drawing")
    for made in reads:
        made.add_argument("--max-items", type=int, default=MAX_ITEMS, help=ITEMS_HELP)
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    utf8_output()
    try:
        lines, still_open = args.run(args)
    except (OSError, UnicodeError, ValueError, RuntimeError, ImportError) as exc:
        print(f"REFUSED: {exc}")
        return 2
    print("\n".join(lines))
    return 1 if still_open else 0


if __name__ == "__main__":
    raise SystemExit(main())
