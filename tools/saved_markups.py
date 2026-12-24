#!/usr/bin/env python3
"""Read the markups that are saved IN a PDF: ids, subjects, native measurements and their numbers (offline).

    python tools/saved_markups.py marked.pdf

What counts as a measurement is decided by the keys that the markup tool writes (/IT, /MeasurementTypes,
/Measure), not by the look of the shape: a circle is no count and a plain polyline is no length. The stored
number is text that can be out of date, so it is compared with the markup's own points at the markup's own
scale. A number that cannot be read is None with a reason, never zero.

This reads a file. It cannot tell which program wrote it, whether its scale is the scale of the drawing, or
whether a markup lies on the right feature.

Exit codes: 0 every measurement reads well, 1 something is wrong with at least one or there is none, 2 the file
cannot be read.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from pathlib import Path

from validate_evidence_register import utf8_output

POINT = 0.0254 / 72  # metres on paper
METRES = {"m": 1, "mm": 0.001, "cm": 0.01, "km": 1000}
UNITS = {"m": "m", "sq m": "m2", "m2": "m2", "m\u00b2": "m2", "cu m": "m3", "m3": "m3", "m\u00b3": "m3"}
KINDS = {("/PolyLine", "/PolyLineDimension"): "Length", ("/Line", "/LineDimension"): "Length",
         ("/Polygon", "/PolygonDimension"): "Area", ("/Polygon", "/PolygonCount"): "Count"}
UNIT_OF = {"Length": "m", "Area": "m2", "Volume": "m3", "Count": "ea"}
# /MeasurementTypes as the saved example of this repository has it. Another number says that the markup
# shows something else as well, and which number is the quantity would be a guess.
TYPES_KEY = {"Length": 130, "Area": 129}
UNSEEN = ("Count", "Volume")  # no saved example of these was available, so their number is shown and never trusted
NO_MARKUP = ("/Link", "/Popup", "/Widget")
ROUNDING = 0.01  # points; a saved file rounds each coordinate to two decimals


def _python(value, depth=6):
    """A PDF object as plain Python. PyMuPDF keeps seven digits of a number; more of them would be noise."""
    from fitz import mupdf
    value = mupdf.pdf_resolve_indirect(value)
    if mupdf.pdf_is_int(value):
        return mupdf.pdf_to_int(value)
    if mupdf.pdf_is_number(value):
        return float(f"{mupdf.pdf_to_real(value):.7g}")
    if mupdf.pdf_is_string(value):
        return mupdf.pdf_to_text_string(value)
    if mupdf.pdf_is_name(value):
        return "/" + mupdf.pdf_to_name(value)
    if mupdf.pdf_is_bool(value):
        return bool(mupdf.pdf_to_bool(value))
    if mupdf.pdf_is_array(value) and depth:
        return [_python(mupdf.pdf_array_get(value, i), depth - 1) for i in range(mupdf.pdf_array_len(value))]
    if mupdf.pdf_is_dict(value) and depth:
        return {mupdf.pdf_to_name(mupdf.pdf_dict_get_key(value, i)): _python(mupdf.pdf_dict_get_val(value, i), depth - 1)
                for i in range(mupdf.pdf_dict_len(value))}
    return None


def _get(obj, *names):
    """Some keys of a PDF dictionary; the others, such as the way back to the page, are not followed."""
    from fitz import mupdf
    return {name: _python(mupdf.pdf_dict_gets(obj, name)) for name in names}


def _numbers(value, multiple):
    ok = isinstance(value, list) and value and len(value) % multiple == 0 and all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in value)
    return value if ok else []


def _pairs(value):
    value = _numbers(value, 2)
    return [[float(x), float(y)] for x, y in zip(value[::2], value[1::2])]


def _format(measure, key):
    """The one number format of this kind, or {}: several (feet and inches) are not read here."""
    found = measure.get(key)
    return found[0] if isinstance(found, list) and len(found) == 1 and isinstance(found[0], dict) else {}


def read_scale(measure):
    """(metres on the ground per point, None) of a /Measure dictionary, or (None, reason)."""
    if not isinstance(measure, dict):
        return None, "no scale is stored with it"
    if measure.get("Subtype", "/RL") != "/RL" or measure.get("Y") not in (None, measure.get("X")):
        return None, "its scale is not one ratio for both directions"
    x, d = _format(measure, "X"), _format(measure, "D")
    if x.get("U") not in METRES or d.get("U") not in METRES:
        return None, "its scale is not in one metric unit"
    factors = x.get("C"), d.get("C")
    if not all(isinstance(c, (int, float)) and not isinstance(c, bool) and 0 < c < math.inf for c in factors):
        return None, "its scale has no usable factor"
    per_point = factors[0] * METRES[x["U"]]
    if not math.isclose(per_point, factors[0] * factors[1] * METRES[d["U"]], rel_tol=1e-6):
        return None, "its scale contradicts itself: the unit of the axis and the unit of the distance do not fit"
    return per_point, None


def _stored_number(text, label, number_format):
    """(number, unit, decimals, None) from the text of a measurement, or (None, None, None, reason)."""
    lines = [line.strip() for line in re.split(r"[\r\n]+", text or "") if line.strip()]
    if lines and label and lines[0] == label.strip():
        del lines[0]
    decimal, thousands = (number_format.get(key) or default for key, default in (("RD", "."), ("RT", ",")))
    shape = re.compile(rf"(-?(?:\d{{1,3}}(?:{re.escape(thousands)}\d{{3}})+|\d+))(?:{re.escape(decimal)}(\d+))?(?:\s+(.*))?")
    found = [match for match in map(shape.fullmatch, lines) if match]
    if len(found) != 1:
        return None, None, None, "its text shows no number" if not found else "its text shows several numbers"
    whole, fraction, unit = found[0].groups()
    return float(f"{whole.replace(thousands, '')}.{fraction or 0}"), unit, len(fraction or ""), None


def path_length(points):
    return sum(math.dist(p, q) for p, q in zip(points, points[1:]))


def ring_area(points):
    return abs(sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(points, points[1:] + points[:1]))) / 2


def _drawn(kind, points, per_point):
    """(quantity that the points give, how much the rounding of the file can move it)."""
    if kind == "Length":
        return path_length(points) * per_point, len(points) * ROUNDING * per_point
    return ring_area(points) * per_point ** 2, path_length(points + points[:1]) * ROUNDING * per_point ** 2


def _measurement(raw, markup):
    """Fill in kind, number and scale of one markup, and everything that speaks against them."""
    kind, problems = KINDS.get((raw["Subtype"], raw["IT"])), markup["problems"]
    if kind is None:
        markup["not_measured"] = f"a plain {markup['shape']}, not a native measurement"
        if raw["Measure"] is not None or raw["MeasurementTypes"] is not None:
            problems.append("it has some keys of a measurement but is none that this reader knows")
        return
    if raw["MeasurementTypes"] not in (None, TYPES_KEY.get(kind)) and kind != "Count":
        markup["not_measured"] = "its keys contradict each other"
        problems.append(f"/MeasurementTypes {raw['MeasurementTypes']} is not that of a plain {kind}")
        return
    measure = raw["Measure"] if isinstance(raw["Measure"], dict) else {}
    number, unit, decimals, reason = _stored_number(raw["Contents"], raw["Label"],
                                                    _format(measure, "D" if kind == "Length" else "A"))
    if kind == "Area" and UNITS.get(unit) == "m3":
        kind = "Volume"
    if kind == "Count":
        unit = "ea" if reason is None and unit in (None, "ea", "Count") and not decimals else unit
    markup["measurement_type"], wanted = kind, UNIT_OF[kind]
    if reason:
        problems.append(reason)
    elif UNITS.get(unit, unit) != wanted:
        problems.append(f"its number is in {unit!r}, not in {wanted}")
    elif number <= 0:
        problems.append("its stored number is zero or less; nothing was measured")
    else:
        markup["quantity"], markup["unit"] = number, wanted
    if kind in UNSEEN:
        problems.append(f"no saved {kind.lower()} was available to test this reader with; a person reads its number")
        return
    per_point, why = read_scale(raw["Measure"])
    if why:
        problems.append(why)
        return
    markup["scale_text"], markup["ratio"] = measure.get("R"), round(per_point / POINT, 4)
    if len(markup["points"]) < (2 if kind == "Length" else 3):
        problems.append("its points are missing")
        return
    drawn, rounding = _drawn(kind, markup["points"], per_point)
    markup["geometry_quantity"] = round(drawn, 4)
    if markup["quantity"] and abs(number - drawn) > 0.5 * 10 ** -decimals + rounding + 1e-6 * drawn:
        problems.append(f"its stored number {number} {wanted} does not follow from its own points and scale "
                        f"({drawn:.{decimals + 1}f} {wanted}); it is out of date or was typed in")


def _markup(obj, page_index, label):
    raw = _get(obj, "Subtype", "NM", "Subj", "T", "Contents", "Label", "IT", "MeasurementTypes", "Measure", "Vertices",
               "L", "Rect", "F")
    text = {key: raw[key] if isinstance(raw[key], str) else "" for key in ("NM", "Subj", "T", "Contents")}
    markup = {"native_id": text["NM"] or None, "page_index": page_index, "page_label": label, "subject": text["Subj"],
              "author": text["T"], "shape": (raw["Subtype"] or "/unknown")[1:], "measurement_type": None,
              "points": _pairs(raw["L"] if raw["Subtype"] == "/Line" else raw["Vertices"]),
              "rect": _numbers(raw["Rect"], 4), "quantity": None, "unit": None, "stored_text": text["Contents"],
              "scale_text": None, "ratio": None, "geometry_quantity": None, "not_measured": None, "problems": [],
              "looks_measured": (raw["Subtype"], raw["IT"]) in KINDS or raw["Measure"] is not None
              or raw["MeasurementTypes"] is not None}
    if not text["NM"]:
        markup["problems"].append("it has no id of its own (/NM)")
    if isinstance(raw["F"], int) and raw["F"] & (2 | 32):
        markup["problems"].append("it is hidden in the file")
    _measurement(raw, markup)
    return markup


def _scales(page_obj):
    """Scales stored with the page, one for each viewport that has one."""
    found = []
    for port in _get(page_obj, "VP")["VP"] or []:
        box = _numbers(port.get("BBox"), 4) if isinstance(port, dict) else []
        if box and port.get("Measure") is not None:
            per_point, why = read_scale(port["Measure"])
            found.append({"box": [min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])],
                          "scale_text": port["Measure"].get("R") if isinstance(port["Measure"], dict) else None,
                          "ratio": round(per_point / POINT, 4) if per_point else None, "problem": why})
    return found


def _hidden_by_layers(layer, switched_off):
    """Why a markup on this layer, or on this group of layers with a policy (/OCMD), may not be visible."""
    from fitz import mupdf
    if _get(layer, "Type")["Type"] != "/OCMD":
        off = mupdf.pdf_to_num(layer) in switched_off
    elif not mupdf.pdf_is_null(mupdf.pdf_dict_gets(layer, "VE")):
        return ["whether its layers show it is a rule (/VE) that this reader does not know"]
    else:
        listed, policy = mupdf.pdf_dict_gets(layer, "OCGs"), _get(layer, "P")["P"]
        listed = [mupdf.pdf_array_get(listed, i) for i in range(mupdf.pdf_array_len(listed))] if mupdf.pdf_is_array(listed) else [listed]
        states = [mupdf.pdf_to_num(one) in switched_off for one in listed if mupdf.pdf_is_dict(one)]
        off = bool(states) and {"/AllOn": any(states), "/AnyOff": not any(states), "/AllOff": not all(states)}.get(policy, all(states))
    return ["it is on a layer that is switched off"] if off else []


def read_saved(path):
    """Everything about the markups of one saved PDF. The file is read once, so the hash belongs to the content."""
    import fitz
    from fitz import mupdf

    path = Path(path)
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise ValueError("expected an existing .pdf file")
    data = path.read_bytes()
    if not data.startswith(b"%PDF-"):
        raise ValueError("file content is not a PDF")
    markups, grouped, others, pages = [], [], 0, []
    with fitz.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass:
            raise ValueError("password-protected PDF cannot be read")
        switched_off = {xref for xref, layer in (doc.get_ocgs() or {}).items() if not layer["on"]}
        pdf, producer = mupdf.pdf_document_from_fz_document(doc.this), doc.metadata.get("producer") or ""
        for page in doc:
            label = page.get_label() or str(page.number + 1)
            page_obj = mupdf.pdf_new_indirect(pdf, page.xref, 0)
            unit = _get(page_obj, "UserUnit")["UserUnit"]
            pages.append({"page_index": page.number, "page_label": label, "scales": _scales(page_obj)})
            annots = mupdf.pdf_dict_gets(page_obj, "Annots")
            for i in range(mupdf.pdf_array_len(annots)):
                obj = mupdf.pdf_array_get(annots, i)
                if not mupdf.pdf_is_dict(obj) or _get(obj, "Subtype")["Subtype"] in NO_MARKUP:
                    others += 1
                    continue
                markup = _markup(obj, page.number, label)
                if unit not in (None, 1):
                    markup["problems"].append("the page has a unit of its own (/UserUnit), so its points are not points")
                markup["problems"] += _hidden_by_layers(mupdf.pdf_dict_gets(obj, "OC"), switched_off)
                belongs = not mupdf.pdf_is_null(mupdf.pdf_dict_gets(obj, "IRT"))
                (grouped if belongs else markups).append(markup)
    ids = [markup["native_id"] for markup in markups]
    for markup in markups:
        if markup["native_id"] and ids.count(markup["native_id"]) > 1:
            markup["problems"].append("another markup has the same id")
    return {"schema_version": 1, "file_sha256": hashlib.sha256(data).hexdigest(), "producer": producer, "pages": pages,
            "markups": markups, "grouped_or_replies": grouped, "other_annotations": others,
            "feature_targeting_verified": False, "host_authenticated": False}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    utf8_output()
    if len(args) != 1:
        print("Usage: python tools/saved_markups.py marked.pdf")
        return 2
    try:
        report = read_saved(args[0])
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        print(f"UNRESOLVED: {exc}")
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=False))
    marks = report["markups"] + report["grouped_or_replies"]
    return 0 if any(mark["looks_measured"] for mark in marks) and not any(mark["problems"] for mark in marks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
