#!/usr/bin/env python3
"""The revisions of a drawing set in order, and what a new one means for the old measurements (offline).

    python tools/revision_lineage.py add sheets-a.pdf --revision A [--lineage lineage-1.json] [--out lineage-2.json]
    python tools/revision_lineage.py attach register-a.json --lineage lineage-1.json [--out lineage-2.json]
    python tools/revision_lineage.py check lineage-2.json
    python tools/revision_lineage.py compare lineage-2.json --from A [--to C] [--pdfs sheets-a.pdf sheets-c.pdf]
    python tools/revision_lineage.py carry lineage-2.json --from A --plan S-M1 --by NAME [--onto register-c.json] [--out new.json]

Without --out nothing is written; the command shows what it would do. Every result is a new file.

A quantity of an older revision never counts for a newer one, not even if its sheet is the same. compare says per
measurement whether its sheet changed and shows both sides. carry copies the geometry alone, as a new proposal that
has to be measured, looked at and checked again.

A sheet is compared by page size, crop and rotation, linework, text and a picture of it. Not noticed are changes in
markups (reported as a note), in form fields, in a layer that is switched off, in white on white, and in a scale stored in the file.
"The same" says nothing about whether the older measurement was right.

Exit codes: 0 done, 1 a person has to look at something, 2 malformed or refused. compare never returns 0.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import math
import re
from collections import Counter
from pathlib import Path

from markup_register import (SAME_POINT, WITH_QUANTITY, changed_values, check, compare, fingerprint, not_moved, part, points,
                             status_of, validate)
from reconcile_quantity_preview import good_hash, good_id, good_quantity, good_text
from register_proposals import add_proposals, as_text, json_name, now, plan_name, same_shape, write_new
from validate_evidence_register import load_json, utf8_output

VERSION = 1
PARTS = {"page": "page size, crop, rotation or unit", "linework": "linework", "text": "text", "picture": "picture"}
ENTRY = {"revision", "pdf_sha256", "reader", "previous", "sheets", "registers"}
SHEET = {"index", "label", "label_from", "digest", "parts", "scale_notes", "markups"}
SCALE_NOTE = re.compile(r"\bSCALE\b|\bN\.?\s?T\.?\s?S\b|NOT TO SCALE|\b1\s*:\s*\d", re.I)
SHOWN = 20  # lines of text in a difference; the rest is counted


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ---- what a sheet shows ----

def simple(value):
    """Points, rectangles and quads as plain lists, coordinates to a thousandth of a point."""
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, dict):
        return {str(key): simple(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, int)):
        return value
    return [simple(item) for item in value]


def drawn_items(page):
    """One digest per drawn item, in drawing order. The sequence number is left out: it counts text as well."""
    return [fingerprint(simple({key: value for key, value in item.items() if key != "seqno"}))
            for item in page.get_drawings(extended=True)]


def text_lines(page):
    return [line.strip() for line in page.get_text().splitlines() if line.strip()]


def read_sheet(document, index):
    """Digests of one page as it is without the markups saved on it."""
    import fitz

    page = document[index]
    label = page.get_label()
    markups = [simple([item.type[0], item.rect, item.vertices, item.info.get("subject"), item.info.get("content")])
               for item in page.annots() or () if item.type[0] != fitz.PDF_ANNOT_POPUP]
    unit = document.xref_get_key(page.xref, "UserUnit")
    document.xref_set_key(page.xref, "Annots", "null")  # in memory only
    page = document.reload_page(page)
    fitz.TOOLS.reset_mupdf_warnings()
    media, crop = page.mediabox, page.cropbox
    zoom = min(2, math.sqrt(8e6 / max(page.rect.width * page.rect.height, 1)))
    picture = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csRGB)
    scans = [simple([image["bbox"], image["digest"].hex()]) for image in page.get_image_info(hashes=True)]
    drawn, words, trouble = drawn_items(page), page.get_text("words"), fitz.TOOLS.mupdf_warnings()
    if trouble and picture.is_unicolor and not (drawn or words or scans):
        raise ValueError(f"page {index} ({label or index + 1}) cannot be read: {trouble.splitlines()[0]}")
    parts = {"page": fingerprint(simple([media, crop, page.rotation, list(unit)])),
             "linework": fingerprint(drawn),
             "text": fingerprint(simple([word[:5] for word in words])),
             "picture": hashlib.sha256(f"{picture.width}x{picture.height}:{scans}:".encode() + picture.samples).hexdigest()}
    return {"index": index, "label": label or str(index + 1), "label_from": "pdf" if label else "page number",
            "digest": fingerprint(parts), "parts": parts,
            "scale_notes": [line[:80] for line in text_lines(page) if SCALE_NOTE.search(line)][:50],
            "markups": {"count": len(markups), "digest": fingerprint(markups)}}


def open_pdf(path):
    import fitz

    path = Path(path)
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise ValueError("expected an existing .pdf file")
    try:
        document = fitz.open(path)
    except RuntimeError as exc:  # its own message holds the whole path
        raise ValueError(f"{path.name}: damaged, empty or not a PDF") from exc
    if not document.is_pdf or document.needs_pass or not len(document):
        document.close()
        raise ValueError(f"{path.name}: not a PDF, protected by a password, or without pages")
    return document


def read_sheets(path):
    """{"pdf_sha256", "reader", "sheets"} of a saved PDF. Never writes to it."""
    import fitz

    before = sha256(path) if Path(path).is_file() else None
    with open_pdf(path) as document:
        sheets = [read_sheet(document, index) for index in range(len(document))]
    if sha256(path) != before:
        raise ValueError("the PDF changed while it was read")
    return {"pdf_sha256": before, "reader": f"PyMuPDF {fitz.VersionBind}, MuPDF {fitz.VersionFitz}", "sheets": sheets}


# ---- the lineage file ----

def sheet_errors(sheet, index):
    if not isinstance(sheet, dict) or set(sheet) != SHEET:
        return [f"sheets[{index}]: missing or unknown field"]
    errors = []
    if sheet["index"] != index or not good_text(sheet["label"]) or sheet["label_from"] not in ("pdf", "page number"):
        errors.append(f"sheets[{index}]: index or label")
    if not isinstance(sheet["parts"], dict) or set(sheet["parts"]) != set(PARTS) \
            or not all(map(good_hash, sheet["parts"].values())) or sheet["digest"] != fingerprint(sheet["parts"]):
        errors.append(f"sheets[{index}]: the digest does not belong to its parts")
    if not isinstance(sheet["scale_notes"], list) or not all(map(good_text, sheet["scale_notes"])) \
            or not isinstance(sheet["markups"], dict) or set(sheet["markups"]) != {"count", "digest"}:
        errors.append(f"sheets[{index}]: scale_notes or markups")
    return errors


def file_name(value):
    """A plain name in the folder of the lineage file, so that the folder can be moved as a whole."""
    return good_id(value) and not set(value) & set('/\\:') and value not in (".", "..")


def lineage_errors(lineage):
    """What is wrong with the file itself, whatever the registers say."""
    if not isinstance(lineage, dict) or type(lineage.get("schema_version")) is not int \
            or lineage["schema_version"] != VERSION or set(lineage) != {"schema_version", "revisions"}:
        return ["expected a lineage file, schema_version 1"]
    entries = lineage["revisions"]
    if not isinstance(entries, list) or not entries:
        return ["revisions: expected a list with at least one revision"]
    errors, last, names = [], None, set()
    for number, entry in enumerate(entries):
        where = f"revisions[{number}]: "
        if not isinstance(entry, dict) or set(entry) != ENTRY or not isinstance(entry["sheets"], list) \
                or not isinstance(entry["registers"], list):
            return errors + [where + "missing, unknown or malformed field"]
        if not good_id(entry["revision"]) or entry["revision"].casefold() in names:
            errors.append(where + "revision: text without padding, each one once")
        else:
            names.add(entry["revision"].casefold())
        if not good_hash(entry["pdf_sha256"]) or not good_text(entry["reader"]) or not entry["sheets"]:
            errors.append(where + "pdf_sha256, reader and sheets are needed")
        if entry["previous"] != (fingerprint(last) if last else None):
            errors.append(where + "does not follow the revision before it; the lineage was edited")
        errors += [where + text for index, sheet in enumerate(entry["sheets"]) for text in sheet_errors(sheet, index)]
        if not all(isinstance(item, dict) and set(item) == {"file", "sha256"} and file_name(item["file"])
                   and good_hash(item["sha256"]) for item in entry["registers"]):
            errors.append(where + "registers: a file name without a folder, and its SHA-256")
        last = entry
    return errors


def load_lineage(path):
    lineage = load_json(path)
    errors = lineage_errors(lineage)
    if errors:
        raise ValueError("; ".join(errors))
    return lineage


def entry_of(lineage, revision):
    for entry in lineage["revisions"]:
        if entry["revision"] == revision:
            return entry
    raise ValueError(f"revision {revision} is not in the lineage")


def current(lineage):
    """The revision in force: {"revision", "sha256", "labels", "register_sha256"}. The last one, whatever its letter is."""
    last = lineage["revisions"][-1]
    return {"revision": last["revision"], "sha256": last["pdf_sha256"], "labels": [sheet["label"] for sheet in last["sheets"]],
            "register_sha256": last["registers"][-1]["sha256"] if last["registers"] else None}


def next_in_order(before, name):
    """Does name count on from before? Only a letter or a short number at the end can tell; everything else passes."""
    numbers = [re.fullmatch(r"(\D*)(\d{1,3})", text) for text in (before, name)]
    if all(numbers):
        same_kind = numbers[0][1].casefold() == numbers[1][1].casefold()
        return not same_kind or int(numbers[1][2]) == int(numbers[0][2]) + 1
    if len(before) == len(name) == 1:
        return ord(name.lower() if name.isascii() else name) == ord(before.lower() if before.isascii() else before) + 1
    return True


def lineage_notes(lineage):
    """What a person should know about the order and about sheets that are gone.

    No error: offices count their revisions differently, and a sheet can be withdrawn.
    """
    notes, entries = [], lineage["revisions"]
    for number, entry in enumerate(entries):
        name, before = entry["revision"], entries[number - 1]["revision"] if number else None
        if number and not next_in_order(before, name):
            notes.append(f"revision {before} is followed by {name}; is one missing, or are they out of order?")
        here = {sheet["label"] for sheet in entry["sheets"]}
        gone = [sheet["label"] for sheet in entries[number - 1]["sheets"] if sheet["label"] not in here] if number else []
        if gone:
            notes.append(f"revision {name} has no sheet {', '.join(gone[:SHOWN])}{' and others' if len(gone) > SHOWN else ''}, "
                         f"which revision {before} had; every revision has to be the whole set, "
                         "not only the sheets that were replaced")
        notes += [f"revision {name} is the same file as revision {other['revision']}" for other in entries[:number]
                  if other["pdf_sha256"].lower() == entry["pdf_sha256"].lower()]
    return notes


def add_revision(lineage, revision, found):
    """Return a copy of the lineage (None: a new one) with one more revision. found: from read_sheets()."""
    entries = copy.deepcopy(lineage["revisions"]) if lineage else []
    entries.append({"revision": revision, **copy.deepcopy(found), "registers": [],
                    "previous": fingerprint(entries[-1]) if entries else None})
    result = {"schema_version": VERSION, "revisions": entries}
    errors = lineage_errors(result)
    if errors:
        raise ValueError("; ".join(errors))
    return result


def not_from(row, source):
    """Why this row was not measured on the revision that source (see current) describes."""
    if row["source_revision"] != source["revision"] or row["source_sha256"].lower() != source["sha256"].lower():
        return [f"stale: measured on revision {row['source_revision']} or on another file, "
                f"the revision asked for is {source['revision']}"]
    if row["page_label"] not in source["labels"][row["page_index"]:row["page_index"] + 1]:
        return [f"page {row['page_index']} of revision {source['revision']} is not labelled {row['page_label']}"]
    return []


def belongs(register, entry):
    """Why this register is not one of this revision."""
    source = current({"revisions": [entry]})
    return [f"{row['markup_id']}: {text}" for row in register["markups"] for text in not_from(row, source)]


def with_real_ids(older, newer):
    """A proposal gets the id of its markup later. Without this, its row would look as if it had been removed."""
    older, taken = copy.deepcopy(older), {row["markup_id"] for row in newer["markups"]}
    for row in older["markups"]:
        if row["markup_id"] not in taken:
            for other in newer["markups"]:
                if plan_name(other) == plan_name(row) and other["events"][:len(row["events"])] == row["events"]:
                    row["markup_id"] = other["markup_id"]
    return older


def earlier(lineage, registers):
    """[(revision, its register)] of the revisions before the one in force. None: the file is missing, {}: never had one."""
    return [(entry["revision"], registers.get(entry["revision"]) if entry["registers"] else {})
            for entry in lineage["revisions"][:-1]]


def changes_since(older, register):
    """Values of the register attached before that are other ones now. Allowed, but somebody should know: no event tells it."""
    return compare(with_real_ids(older, register), register)[1] if older else []


def attach_register(lineage, name, digest, register, older=None):
    """Return a copy in which this register is the one in force for the current revision.

    older: the register attached before, if there is one. Its rows and events have to be in the new one.
    """
    lineage = copy.deepcopy(lineage)
    entry = lineage["revisions"][-1]
    problems = validate(register)[0] or belongs(register, entry)
    if entry["registers"] and not problems:
        if older is None:
            raise ValueError("the register attached before is needed, to see that nothing of it is gone")
        problems = compare(with_real_ids(older, register), register)[0]
    if any(item["sha256"] == digest for item in entry["registers"]):
        problems.append("this register is attached already")
    elif any(item["file"] == name for item in entry["registers"]):
        problems.append(f"{name} is attached already with another content; every step writes a new file")
    if problems:
        raise ValueError("; ".join(problems))
    entry["registers"].append({"file": name, "sha256": digest})
    if lineage_errors(lineage):
        raise ValueError("; ".join(lineage_errors(lineage)))
    return lineage


def lineages_in(folder):
    """{name: lineage} of every lineage file in a folder. One folder holds one drawing set.

    A file that cannot be read may be the newest lineage, so it stops everything until a person has looked at it.
    """
    found = {}
    for path in sorted(Path(folder).glob("*.json")):
        try:
            data = load_json(path)
        except (OSError, ValueError, RuntimeError) as exc:
            raise ValueError(f"{path.name} cannot be read, and it may be a newer lineage: {exc}. "
                             "Repair it, or move it out of the folder") from exc
        if isinstance(data, dict) and "revisions" in data:
            if lineage_errors(data):
                raise ValueError(f"{path.name} is a damaged lineage: {'; '.join(lineage_errors(data)[:3])}. "
                                 "Repair it, or move it out of the folder")
            found[path.name] = data
    return found


def grew_from(lineage, older):
    """Does this lineage hold everything of the older one, in the same order?"""
    mine, theirs = lineage["revisions"], older["revisions"]
    return len(theirs) <= len(mine) and theirs == [
        dict(entry, registers=entry["registers"][:len(other["registers"])]) for entry, other in zip(mine, theirs)]


def not_contained(path, lineage):
    """Names of lineage files beside this one that it did not grow from: they are newer, or another branch."""
    return [name for name, other in lineages_in(Path(path).resolve().parent).items() if not grew_from(lineage, other)]


def newest(path):
    """Load a lineage file, but refuse it if another one in the folder knows something that it does not."""
    lineage = load_lineage(path)
    others = not_contained(path, lineage)
    if others:
        raise ValueError(f"{Path(path).name} is out of date: it does not contain {', '.join(others)}")
    return lineage


def load_registers(lineage, folder):
    """Return ({revision: register in force}, errors, open points). A changed file is an error, a missing one is open."""
    found, errors, gaps = {}, [], []
    for entry in lineage["revisions"]:
        name = entry["revision"]
        if not entry["registers"]:
            gaps.append(f"revision {name} has no register; nothing measured on it is known here")
        for number, item in enumerate(entry["registers"], 1):
            path = Path(folder) / item["file"]
            if not path.is_file():
                gaps.append(f"revision {name}: {item['file']} is missing")
            elif sha256(path) != item["sha256"].lower():
                errors.append(f"revision {name}: {item['file']} is not the file that was attached; it was changed")
            elif number == len(entry["registers"]):
                register = load_json(path)
                problems = validate(register)[0] or belongs(register, entry)
                errors += [f"revision {name}: {text}" for text in problems]
                if not problems:
                    found[name] = register
    return found, errors, gaps


def files_read_before(lineage, folder):
    """({SHA-256 of a saved file}, open points): what the rows of earlier revisions were read from, at any time.

    load_registers() gives the last register of a revision. A row may have been read from another file before that.
    """
    found, gaps, now_sha = set(), [], current(lineage)["sha256"].lower()
    for entry in lineage["revisions"][:-1]:
        for item in entry["registers"] if entry["pdf_sha256"].lower() != now_sha else ():
            path = Path(folder) / item["file"]
            if path.is_file():
                found |= {part(row, "native_readback").get("saved_pdf_sha256") for row in load_json(path)["markups"]}
            else:
                gaps.append(f"revision {entry['revision']}: {item['file']} is missing, so it is not known which files were read then")
    return {str(digest).lower() for digest in found if digest}, gaps


def not_attached(lineage, registers, folder):
    """Notes on registers in the folder that know something the attached ones do not. The steps on the way to them do not."""
    attached = {item["sha256"].lower() for entry in lineage["revisions"] for item in entry["registers"]}
    notes = []
    for path in sorted(Path(folder).glob("*.json")):
        data = load_json(path)
        if not isinstance(data, dict) or data.get("schema_version") != 2 or "markups" not in data or sha256(path) in attached:
            continue
        what = "is damaged" if validate(data)[0] else None
        if not what and data["markups"]:
            known = registers.get(data["markups"][0]["source_revision"])
            if known is None or compare(with_real_ids(data, known), known)[0]:
                what = "holds rows or steps that the lineage does not know"
        if what:
            notes.append(f"{path.name} is a register that is not attached, and it {what}; "
                         "attach it, or move it out of the folder")
    return notes


# ---- one revision against another ----

def sheet_state(old_entry, new_entry, label, index):
    """(is it provably the same drawing, index in the new revision or None, reasons)."""
    old = [sheet for sheet in old_entry["sheets"] if sheet["label"] == label]
    new = [sheet for sheet in new_entry["sheets"] if sheet["label"] == label]
    here = old_entry["sheets"][index] if index < len(old_entry["sheets"]) else None
    if here is None or here["label"] != label:
        return False, None, [f"page {index} of revision {old_entry['revision']} is not labelled {label}"]
    elsewhere = [sheet["label"] for sheet in new_entry["sheets"] if sheet["digest"] == here["digest"]]
    elsewhere = f"; the same drawing is on {', '.join(elsewhere)}" if elsewhere else ""
    if not new:
        return False, None, [f"no sheet is labelled {label} any more" + elsewhere]
    if len(old) > 1 or len(new) > 1:
        return False, None, [f"the label {label} is there more than once, so the sheet cannot be told"]
    there = new[0]
    reasons = [f"moved from page {index} to page {there['index']}"] if there["index"] != index else []
    if old_entry["reader"] != new_entry["reader"]:
        return False, there["index"], reasons + [
            f"the two were read with {old_entry['reader']} and {new_entry['reader']}, so they cannot be compared; "
            "add all revisions again with one version, in a new folder"]
    changed = [text for name, text in PARTS.items() if here["parts"][name] != there["parts"][name]]
    if changed:
        reasons.append("the sheet changed: " + ", ".join(changed) + elsewhere
                       + ("; its label is only its page number" if here["label_from"] == "page number" else ""))
    if here["scale_notes"] != there["scale_notes"]:
        gone, new_ones = lines_apart(here["scale_notes"], there["scale_notes"])
        reasons.append(f"scale notes: {shown(gone)} gone, {shown(new_ones)} new")
    if here["markups"] != there["markups"]:
        reasons.append("the markups saved on the sheet differ; they are not part of the comparison")
    return not changed, there["index"], reasons


def lines_apart(old, new):
    old, new = Counter(old), Counter(new)
    return sorted((old - new).elements()), sorted((new - old).elements())


def shown(lines):
    if not lines:
        return "nothing"
    return ", ".join(f'"{line}"' for line in lines[:SHOWN]) + (f" and {len(lines) - SHOWN} more" if len(lines) > SHOWN else "")


def sheet_details(old_pdf, new_pdf, old_index, new_index):
    """Which lines of text are gone or new, and how many drawn items."""
    found = []
    for path, index in ((old_pdf, old_index), (new_pdf, new_index)):
        with open_pdf(path) as document:
            document.xref_set_key(document[index].xref, "Annots", "null")
            page = document.reload_page(document[index])
            found.append((text_lines(page), drawn_items(page)))
    (old_text, old_items), (new_text, new_items) = found
    gone, new = lines_apart(old_text, new_text)
    old_only, new_only = lines_apart(old_items, new_items)
    return {"text_gone": gone[:SHOWN], "text_new": new[:SHOWN],
            "text_not_shown": max(0, len(gone) - SHOWN) + max(0, len(new) - SHOWN),
            "drawn_items_gone": len(old_only), "drawn_items_new": len(new_only)}


def side(row, complete):
    """What one register says about a plan row. complete: nothing about it is open there."""
    return {"markup_id": row["markup_id"], "status": status_of(row), "quantity": row.get("computed_quantity"),
            "unit": row["unit"], "nothing_open": complete, "page_index": row["page_index"],
            "ratio": part(part(row, "scale"), "resolved").get("ratio"), "bid_item_id": row.get("bid_item_id")}


def apart(old, new):
    """A against B for one plan row, in words."""
    texts, before, after = [], old.get("computed_quantity"), new.get("computed_quantity")
    if (old["measurement_type"], old["unit"]) != (new["measurement_type"], new["unit"]):
        texts.append(f"{old['measurement_type']} in {old['unit']} became {new['measurement_type']} in {new['unit']}")
    elif not good_quantity(before) or not good_quantity(after):
        texts.append("no two quantities to compare")
    else:
        change = after - before
        texts.append(f"quantity {before} {old['unit']}, now {after} {new['unit']} ({change:+.2f}, {change / before:+.1%})"
                     if change else f"quantity {before} {old['unit']} on both")
    same = same_shape(old["measurement_type"], points(part(old, "geometry")), points(part(new, "geometry")), SAME_POINT)
    texts.append("same geometry" if same else "another geometry")
    ratios = [part(part(row, "scale"), "resolved").get("ratio") for row in (old, new)]
    if ratios[0] != ratios[1]:
        texts.append(f"scale 1:{ratios[0]}, now 1:{ratios[1]}")
    watched = {key: old.get(key) for key in ("subject", "bid_item_id", "do_not_sum", "depth_m", "station")}
    return texts + changed_values(watched, new)


def complete_rows(register):
    """The markup ids that are measured at least and have nothing open in their own register."""
    report = check(register)
    gaps = {int(text.split("]")[0].split("[")[1]) for text in report["open"] if text.startswith("markups[")}
    return {row["markup_id"] for index, row in enumerate(register["markups"])
            if index not in gaps and status_of(row) in WITH_QUANTITY}


def sent_back_between(row, between, registers):
    """Why this plan row was sent back on the revisions in between, also if it was corrected there afterwards."""
    return [f"it was sent back on revision {entry['revision']}: {event['reason']}"
            for entry in between for other in registers.get(entry["revision"], {}).get("markups", ())
            if plan_name(other) == plan_name(row) for event in other["events"] if event["to"] == "REJECTED-REWORK"]


def still_sent_back(row):
    """The last reason, if the row is sent back or still has the geometry that was, or None."""
    if status_of(row) == "REJECTED-REWORK" or not_moved(row):
        return [event["reason"] for event in row["events"] if event["to"] == "REJECTED-REWORK"][-1]


def other_between(row, between, registers):
    """Which values this plan row has on the revisions in between, if they are not the same."""
    texts = []
    for entry in between:
        for other in registers.get(entry["revision"], {}).get("markups", ()):
            if plan_name(other) == plan_name(row):
                found = [text for text in apart(row, other) if text not in ("same geometry", "no two quantities to compare")
                         and not re.fullmatch(r"quantity \S+ \S+ on both", text)]
                texts += [f"on revision {entry['revision']} it has other values: {'; '.join(found)}"] if found else []
    return texts


def compare_revisions(lineage, registers, old, new=None, pdfs=None):
    """What a newer revision means for every measurement of an older one. Nothing is taken over.

    registers: from load_registers(); pdfs: (older PDF, newer PDF) to show what changed on the sheets.
    """
    old_entry, new_entry = entry_of(lineage, old), entry_of(lineage, new) if new else lineage["revisions"][-1]
    order = [entry["revision"] for entry in lineage["revisions"]]
    first, last = order.index(old_entry["revision"]), order.index(new_entry["revision"])
    if first >= last:
        raise ValueError(f"revision {new_entry['revision']} does not come after {old_entry['revision']}")
    for entry, path in zip((old_entry, new_entry), pdfs or ()):
        if sha256(path) != entry["pdf_sha256"].lower():
            raise ValueError(f"{Path(path).name} is not the file of revision {entry['revision']}")
    between, sheets, rows = lineage["revisions"][first + 1:last], [], []
    states = {}
    for sheet in old_entry["sheets"]:
        same, index, reasons = sheet_state(old_entry, new_entry, sheet["label"], sheet["index"])
        for entry in between if same else ():
            was_same, _, why = sheet_state(old_entry, entry, sheet["label"], sheet["index"])
            if not was_same:
                reasons.append(f"not the same on revision {entry['revision']} in between: {'; '.join(why)}")
        found = {"label": sheet["label"], "page_index": sheet["index"], "page_index_now": index, "same": same,
                 "reasons": reasons}
        if pdfs and not same and index is not None:
            found["details"] = sheet_details(*pdfs, sheet["index"], index)
        states[sheet["index"]] = found
        sheets.append(found)
    known = {sheet["label"] for sheet in old_entry["sheets"]}
    new_sheets = [sheet["label"] for sheet in new_entry["sheets"] if sheet["label"] not in known]
    mine, theirs = registers.get(old_entry["revision"]), registers.get(new_entry["revision"])
    done, done_there = (complete_rows(register) if register else set() for register in (mine, theirs))
    for row in mine["markups"] if mine else ():
        reason = still_sent_back(row)
        state = states.get(row["page_index"])
        if state is None or state["label"] != row["page_label"]:
            state = {"same": False, "reasons": [f"page {row['page_index']} of revision {old_entry['revision']} "
                                                f"is not labelled {row['page_label']}"]}
        twins = [other for other in theirs["markups"] if plan_name(other) == plan_name(row)] if theirs else []
        rows.append({"plan_id": row["plan_id"], "result": "REVIEW_REQUIRED" if state["same"] else "STALE",
                     "reasons": (state["reasons"] or [f"the sheet is the same, but this was measured on revision "
                                                      f"{old_entry['revision']}; it does not count for "
                                                      f"{new_entry['revision']}"])
                     + ([f"it was sent back on revision {old_entry['revision']}: {reason}"] if reason else [])
                     + sent_back_between(row, between, registers) + other_between(row, between, registers),
                     "before": side(row, row["markup_id"] in done),
                     "now": [dict(side(other, other["markup_id"] in done_there), differences=apart(row, other))
                             for other in twins] or f"not in the register of revision {new_entry['revision']}"})
    had = {plan_name(row) for row in mine["markups"]} if mine else set()
    gaps = [f"revision {entry['revision']} has no register here; its measurements were not compared"
            for entry, register in ((old_entry, mine), (new_entry, theirs)) if register is None]
    gaps += [f"the register of revision {entry['revision']} in between is missing, so it is not known what was sent back there"
             for entry in between if entry["registers"] and entry["revision"] not in registers]
    return {"schema_version": VERSION, "result": "REVIEW_REQUIRED", "from": old_entry["revision"],
            "to": new_entry["revision"], "in_between": [entry["revision"] for entry in between],
            "sheets": sheets, "new_sheets": new_sheets, "measurements": rows,
            "only_in_new": [row["plan_id"] for row in theirs["markups"] if plan_name(row) not in had] if theirs else [],
            "open": gaps, "notes": lineage_notes(lineage), "relinked": 0,
            "warning": f"no quantity of revision {old_entry['revision']} counts for revision {new_entry['revision']}"}


def carry_over(lineage, registers, old, plan_ids, by, at, onto=None):
    """Propose the geometry of an older revision again on the current one: (register, report) of add_proposals().

    Only for sheets that are the same. Scale, readback, quantity, checks and decisions stay where they are.
    """
    old_entry, new_entry = entry_of(lineage, old), lineage["revisions"][-1]
    if old_entry is new_entry:
        raise ValueError(f"revision {old} is the current one; there is nothing to carry over")
    if old not in registers:
        raise ValueError(f"the register of revision {old} is not there")
    if onto is None and new_entry["revision"] in registers:
        raise ValueError(f"revision {new_entry['revision']} has a register already; add to that one, not to a second one")
    if onto is not None and (validate(onto)[0] or belongs(onto, new_entry)):
        raise ValueError(f"the register to add to is malformed or not one of revision {new_entry['revision']}")
    between = lineage["revisions"][lineage["revisions"].index(old_entry) + 1:-1]
    problems = [f"the register of revision {entry['revision']} is missing, so it is not known what was sent back there"
                for entry in between if entry["registers"] and entry["revision"] not in registers]
    proposals, notes = [], []
    for plan_id in dict.fromkeys(plan_ids):
        rows = [row for row in registers[old]["markups"] if row["plan_id"] == plan_id]
        if len(rows) != 1:
            problems.append(f"{plan_id}: {len(rows)} rows on revision {old}, expected one")
            continue
        row = rows[0]
        same, index, reasons = sheet_state(old_entry, new_entry, row["page_label"], row["page_index"])
        sent_back = sent_back_between(row, between, registers)
        if sent_back:
            problems += [f"{plan_id}: {text}" for text in sent_back]
        elif not same:
            problems.append(f"{plan_id}: {'; '.join(reasons)}. Read the geometry from the new sheet")
        elif reason := still_sent_back(row):
            problems.append(f"{plan_id}: it was sent back on revision {old}: {reason}")
        else:
            others = other_between(row, between, registers)
            notes += [f"{plan_id}: {text}; those of revision {old} were taken" for text in others]
            kept = {key: row[key] for key in ("plan_id", "subject", "measurement_type", "unit", "do_not_sum", "page_label",
                                              "geometry", "bid_item_id", "station") if row.get(key) is not None}
            proposals.append(dict(
                kept, page_index=index, source_revision=new_entry["revision"], source_sha256=new_entry["pdf_sha256"],
                note=f"geometry carried over from revision {old}: markup {row['markup_id']}, register SHA-256 "
                     f"{old_entry['registers'][-1]['sha256']}. Nothing else was copied"
                     + (", not the depth either" if row.get("depth_m") is not None else "")
                     + ("; " + "; ".join(reasons + others) if reasons or others else "")))
    if problems:
        raise ValueError("; ".join(problems))
    register, report = add_proposals(onto, proposals, by, at)
    report["notes"] += notes
    return register, report


# ---- commands ----

def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="add the PDF of a new revision")
    add.add_argument("pdf")
    add.add_argument("--revision", required=True)
    add.add_argument("--lineage", help="the lineage so far; without it a new one is started")
    attach = commands.add_parser("attach", help="name the register in force for the current revision")
    attach.add_argument("register", help="a file in the folder of the lineage file")
    attach.add_argument("--lineage", required=True)
    look = commands.add_parser("check", help="are all files there, and are they the ones that were attached")
    look.add_argument("lineage")
    against = commands.add_parser("compare", help="what a newer revision means for the older measurements")
    against.add_argument("lineage")
    against.add_argument("--from", dest="old", required=True)
    against.add_argument("--to", dest="new", help="the current revision if not given")
    against.add_argument("--pdfs", nargs=2, metavar=("OLD", "NEW"), help="show what changed on the sheets")
    carry = commands.add_parser("carry", help="propose the geometry of an unchanged sheet again")
    carry.add_argument("lineage")
    carry.add_argument("--from", dest="old", required=True)
    carry.add_argument("--plan", nargs="+", required=True)
    carry.add_argument("--by", required=True, help="who records this")
    carry.add_argument("--onto", help="the register of the current revision, if there is one")
    for command in (add, attach, carry):
        command.add_argument("--out", help="new file; without it nothing is written")
    return parser.parse_args(argv)


def run(args):
    """Return (report, what to write or None, exit code)."""
    json_name(getattr(args, "out", None))
    if args.command == "add":
        if not args.lineage and args.out and lineages_in(Path(args.out).resolve().parent):
            raise ValueError("there is a lineage in this folder already; go on from it with --lineage")
        lineage = add_revision(newest(args.lineage) if args.lineage else None, args.revision, read_sheets(args.pdf))
        if args.lineage and args.out and Path(args.lineage).resolve().parent != Path(args.out).resolve().parent:
            raise ValueError("keep all lineage files in one folder, beside their registers")
        sheets = [f"{sheet['label']} (page {sheet['index']})" for sheet in lineage["revisions"][-1]["sheets"]]
        notes = [f"revision {revision} has no register and cannot get one after this; attach it first if there is one"
                 for revision, register in earlier(lineage, {})[-1:] if register == {}]
        return {"current": current(lineage), "sheets": sheets, "notes": notes + lineage_notes(lineage)}, lineage, 0
    lineage = load_lineage(args.lineage) if args.command == "check" else newest(args.lineage)
    folder = Path(args.lineage).resolve().parent
    if args.command == "attach":
        path = Path(args.register).resolve()
        if path.parent != folder or (args.out and Path(args.out).resolve().parent != folder):
            raise ValueError("the register and the lineage files belong in one folder")
        before = lineage["revisions"][-1]["registers"]
        found = load_registers(lineage, folder)
        if found[1]:
            raise ValueError("; ".join(found[1]))
        register, older = load_json(path), found[0].get(lineage["revisions"][-1]["revision"]) if before else None
        lineage = attach_register(lineage, path.name, sha256(path), register, older)
        return {"current": current(lineage), "notes": changes_since(older, register)}, lineage, 0
    registers, errors, gaps = load_registers(lineage, folder)
    if args.command == "check":
        gaps += [f"out of date: it does not contain {name}" for name in not_contained(args.lineage, lineage)]
        report = {"schema_version": VERSION, "result": "CHANGED" if errors else "REVIEW_REQUIRED" if gaps else "INTACT",
                  "current": current(lineage), "revisions": [entry["revision"] for entry in lineage["revisions"]],
                  "errors": errors, "open": gaps, "notes": lineage_notes(lineage) + not_attached(lineage, registers, folder)}
        return report, None, 2 if errors else 1 if gaps else 0
    if errors:
        raise ValueError("; ".join(errors))
    if args.command == "compare":
        return compare_revisions(lineage, registers, args.old, args.new, args.pdfs), None, 1
    register, report = carry_over(lineage, registers, args.old, args.plan, args.by, now(),
                                  load_json(args.onto) if args.onto else None)
    return report, register if report["result"] == "ADDED" else None, 1 if report["result"] == "CONFLICT" else 0


def main(argv=None):
    args = parse(argv)
    utf8_output()
    try:
        report, result, code = run(args)
        if args.command in ("add", "attach", "carry"):
            report["written_to"] = None
            if result is not None and args.out:
                write_new(args.out, as_text(result))
                report["written_to"] = Path(args.out).name
        print(as_text(report), end="")
        return code
    except (OSError, UnicodeError, ValueError, RuntimeError, ImportError) as exc:
        print(f"REFUSED: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
