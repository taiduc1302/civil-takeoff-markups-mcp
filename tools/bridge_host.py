"""What the bridge asks of a connection to a markup tool, and what may be claimed about it.

A transport is any object with the methods of `Transport`. This repository has one, the stand-in, which is not
Revu. Nothing here opens a connection.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from markup_register import TOLERANCE, part, points
from reconcile_quantity_preview import good_text

SHAPES = {"Length": ("PolyLine", "Perimeter"), "Area": ("Polygon", "Area")}  # docs/mcp-notes.md: type and intent
AUTHOR = "STAND-IN, NOT REVU"  # author of every markup that the stand-in writes, so its files are known everywhere
NEEDED = ("add_markup", "list_markups_in_pdf")
# First version for which the vendor says so, read on 2026-12-24. That is a statement, not a test: docs/revu-bridge.md.
DOCUMENTED = {"Length": (21, 10), "Area": (21, 10), "Count": (21, 10)}
VERSION = re.compile(r"\d+(\.\d+)+")
# What the host says about itself or the document, as seen with the real connector (docs/mcp-notes.md). None of
# it means that the payload is wrong.
HOST_STATES = {
    "MCP disabled": ("connector", "MCP_DISABLED"), "needs to be restarted": ("connector", "NEEDS_RESTART"),
    "already in progress": ("connector", "BUSY"), "no active document": ("document", "NO_DOCUMENT"),
    "readonly markups": ("document", "READ_ONLY"), "read-only": ("document", "READ_ONLY"),
    "security restrictions": ("document", "SECURITY"), "file is locked": ("document", "LOCKED"),
    "requires a scale": ("document", "NO_SCALE")}


class HostError(Exception):
    """The host answered with an error. The text is the host's own."""


class HostTimeout(Exception):
    """No answer in time. Whether the call took effect is not known."""


class Refused(ValueError):
    """A step that must not happen. problems: [{about, kind, text}]; about names what has to be put right."""

    def __init__(self, problems):
        self.problems = problems
        super().__init__("; ".join(f"{p['about']}/{p['kind']}: " + (f"{p['markup_id']}: " if "markup_id" in p else "")
                                   + p["text"] for p in problems))


class Transport:
    """Any of these may raise HostError or HostTimeout."""

    def describe(self):
        """{host, host_version, connector_version, stand_in, tools: [names], measurements: [kinds], payload_form}"""
        raise NotImplementedError

    def front_document(self):
        """{path, read_only, unsaved, shared_session} of the document that a write would go to."""
        raise NotImplementedError

    def page_scales(self, page_index):
        """[{box or None, ratio}] as the host has them now; box in PDF user space.

        Where one scale lies over another, give only the one that applies: two at one place are refused.
        """
        raise NotImplementedError

    def list_markups(self, page_index):
        """[{id, subject}] of the document in front, saved or not."""
        raise NotImplementedError

    def add_markups(self, payload):
        """Create them all and return their ids in the same order."""
        raise NotImplementedError

    def save(self):
        """True if the host saved the document in front, False if a person has to do it."""
        raise NotImplementedError


def problem(about, kind, text, markup_id=None):
    return {"about": about, "kind": kind, "text": text, **({"markup_id": markup_id} if markup_id else {})}


def classify(error):
    """Whose problem an error is. Only the bare error without a reason points at the payload."""
    if isinstance(error, HostTimeout):
        return problem("connector", "TIMEOUT", str(error) or "no answer in time")
    text = str(error)
    for words, (about, kind) in HOST_STATES.items():
        if words.lower() in text.lower():
            return problem(about, kind, text)
    if "error occurred invoking" in text.lower():
        return problem("payload", "MALFORMED_PAYLOAD", text)
    return problem("connector", "UNKNOWN_ERROR", text or "an error without a text")


def asked(call, *args):
    """The answer of the host, or Refused with whose problem it is."""
    try:
        return call(*args)
    except (HostError, HostTimeout) as exc:
        raise Refused([classify(exc)]) from exc


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def describe(transport):
    """What the host says about itself, or Refused if anything that decides later is missing."""
    found = asked(transport.describe)
    if not isinstance(found, dict) or not good_text(found.get("host")) or not isinstance(found.get("stand_in"), bool) \
            or not all(isinstance(found.get(key), list) and all(good_text(name) for name in found[key])
                       for key in ("tools", "measurements")):
        raise Refused([problem("connector", "MALFORMED_ANSWER", "the host does not say what it is and what it can do")])
    for key, name in (("host_version", "the program"), ("connector_version", "the connector")):
        if not isinstance(found.get(key), str) or not VERSION.fullmatch(found[key]):
            raise Refused([problem("connector", "NO_VERSION", f"the exact version of {name} is needed, like 21.10; "
                                   "behaviour changes between versions")])
    return found


def capability_refusals(description, rows):
    refusals = [problem("capability", "MISSING_TOOL", f"the host does not expose {name}")
                for name in NEEDED if name not in description["tools"]]
    if description.get("payload_form") != "objects":
        refusals.append(problem("capability", "PAYLOAD_FORM", "this bridge writes plain objects, the host expects "
                                f"{description.get('payload_form')!r}"))
    wanted = {row["measurement_type"] for row in rows} - set(description["measurements"])
    return refusals + [problem("capability", "MISSING_KIND", f"the host does not expose a live {kind}")
                       for kind in sorted(wanted)]


def document_refusals(transport, target, own_changes=False):
    """Is the working copy in front, in a state that can take a markup? own_changes: some of ours may be unsaved."""
    front = asked(transport.front_document)
    if not isinstance(front, dict) or not good_text(front.get("path")) or not all(
            isinstance(front.get(key), bool) for key in ("read_only", "unsaved", "shared_session")):
        return [problem("connector", "MALFORMED_ANSWER", "the host does not say which document is in front")]
    if Path(front["path"]).resolve() != Path(target).resolve():
        return [problem("document", "WRONG_DOCUMENT", f"{Path(front['path']).name} is in front, not the working copy "
                        f"{Path(target).name}")]
    states = (("read_only", "READ_ONLY", "the document in front is read-only"),
              ("shared_session", "SHARED_SESSION", "a shared session can lag; a lost write and a late one look the same"),
              ("unsaved", "UNSAVED", "the document has changes that are not saved and not from this bridge"))
    return [problem("document", kind, text) for key, kind, text in states
            if front[key] and not (key == "unsaved" and own_changes)]


def scale_refusals(transport, rows):
    """Does the host measure with the scale that was tested for each of these rows?"""
    refusals, scales = [], {}
    for row in rows:
        page, wanted = row["page_index"], part(part(row, "scale"), "resolved")["ratio"]
        if page not in scales:
            scales[page] = asked(transport.page_scales, page)
        try:
            ratios = {float(entry["ratio"]) for entry in scales[page] if entry["box"] is None or all(
                entry["box"][i] <= p[i] <= entry["box"][i + 2] for p in points(row["geometry"]) for i in (0, 1))}
        except (KeyError, TypeError, ValueError, IndexError):
            refusals.append(problem("connector", "MALFORMED_ANSWER", "the scale of the page cannot be read", row["markup_id"]))
            continue
        if not ratios:
            text = "no scale is set for the place of this markup; a person sets it in the working copy"
            refusals.append(problem("document", "NO_SCALE", text, row["markup_id"]))
        elif len(ratios) > 1:
            text = f"the scales {', '.join(f'1:{ratio:g}' for ratio in sorted(ratios))} all cover this markup"
            refusals.append(problem("document", "TWO_SCALES", text, row["markup_id"]))
        elif not abs(min(ratios) - wanted) <= TOLERANCE * wanted:
            text = f"the document measures at 1:{min(ratios):g}, the register tested 1:{wanted}"
            refusals.append(problem("document", "WRONG_SCALE", text, row["markup_id"]))
    return refusals


def count_route(description=None):
    """What can be said about creating a count. It depends on the version, it is no law of the program."""
    tier = capability_tier("Count", description)
    where = f"{description['host']} {description['host_version']}" if description else "Revu 21.10 and later"
    says = {"CURRENT_SURFACE_EXPOSED": f"{where} exposes a count", "PRODUCT_DOCUMENTED": f"the vendor documents one for {where}"}
    return {"tier": tier, "sent_by_this_bridge": False,
            "text": says.get(tier, f"{where} is not known to create a count") + "; no payload for one was tested here, so use "
            "the count tool of the program and read the saved file. A circle is no count"}


def capability_tier(kind, description=None, receipts=()):
    """The most that may be said about creating a live measurement of this kind through a connector.

    LIVE_TESTED needs a receipt of the bridge itself for exactly this host, with a markup of this kind read back
    from the saved file. The stand-in is no host: nothing can be claimed from it.
    """
    if description is None:
        return "PRODUCT_DOCUMENTED" if kind in DOCUMENTED else None
    if description["stand_in"]:
        return None
    for receipt in receipts:
        if receipt.get("host") == description and receipt["route"] == "bridge" and receipt["stand_in"] is False and any(
                result["state"] == "RECONCILED" and result["native_readback"]["measurement_type"] == kind
                for result in receipt["operations"]):
            return "LIVE_TESTED"
    if "add_markup" in description["tools"] and kind in description["measurements"]:
        return "CURRENT_SURFACE_EXPOSED"
    version = tuple(int(number) for number in description["host_version"].split("."))
    return "PRODUCT_DOCUMENTED" if kind in DOCUMENTED and version >= DOCUMENTED[kind] else None
