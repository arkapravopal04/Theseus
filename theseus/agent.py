"""What the MCP tools return: a compact JSON payload for an agent to check, and a short markdown
text for it to read.

Built from the same analysis as every other theseus report, so an agent and a person looking at
the same change see the same verdict. Lengths are always in mm. Numbers are rounded to what means
something (77, not 77.00000020000007) because every digit costs an agent tokens.
"""

from __future__ import annotations

import collections
import math
import os
import re

from theseus.compare import _dims, _grade, _primary, file_section, plain_summary, thresholds_for
from theseus.diff import report_order
from theseus.fmt import VOLUME_PERCENT_CAP, VOLUME_PERCENT_CAP_TEXT, percent
from theseus.metrics import compute_metrics
from theseus.textconv import fingerprint, load

MAX_FACE_LINES = 100
MAX_CHANGES = 25  # listed in a diff payload; the rest are counted


# --- number and text hygiene --------------------------------------------------------------------


def json_num(x, nd: int = 2):
    """A number for the JSON payload (a number, not text: compare fmt.num). Rounded for reading: 77.00000020000007 -> 77, 4e-16 -> 0, 0.0004 stays 0.0004, -0.0 -> 0."""
    if x is None:
        return None
    x = float(x)
    if not math.isfinite(x) or abs(x) < 1e-9:
        return 0 if math.isfinite(x) else None
    digits = max(nd, 1 - math.floor(math.log10(abs(x))))
    r = round(x, digits)
    return int(r) if r == int(r) else r


def json_nums(values, nd: int = 2):
    return None if values is None else [json_num(v, nd) for v in values]


def _round_tree(value, nd: int = 3):
    if isinstance(value, float):
        return json_num(value, nd)
    if isinstance(value, dict):
        return {k: _round_tree(v, nd) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_round_tree(v, nd) for v in value]
    return value


def _pt(p) -> str:
    return "(" + ", ".join(str(json_num(c)) for c in p) + ")"


def _json_warnings(items) -> list[dict]:
    out = []
    for w in items or []:
        if isinstance(w, dict):
            extra = {k: _round_tree(v) for k, v in w.items() if k not in ("code", "message")}
            out.append({"code": w.get("code", "note"), "message": w.get("message") or w.get("code") or "", **extra})
        elif w:
            out.append({"code": "note", "message": str(w)})
    seen, unique = set(), []
    for w in out:
        if w["message"] not in seen:
            seen.add(w["message"])
            unique.append(w)
    return unique


def _warning_lines(warnings: list[dict]) -> list[str]:
    return [f"Warning: {w['message']}" for w in warnings]


# --- inspect_cad ------------------------------------------------------------------------------


def _axis_name(axis) -> str | list:
    for name, i in (("X", 0), ("Y", 1), ("Z", 2)):
        if abs(abs(axis[i]) - 1.0) < 1e-3:
            return name
    return json_nums(axis, 3)


def _brep_features(model, technical: bool) -> tuple[dict, list[dict], list[dict]]:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS

    from theseus.diff.brep import _describe_face, _in_bodies, _unique
    from theseus.diff.features import find_fillets, find_holes

    faces = [_describe_face(TopoDS.Face(f))
             for f in _in_bodies(model.shape, TopAbs_FACE) or _unique(model.shape, TopAbs_FACE)]
    faces_info = {"total": len(faces), "by_type": dict(sorted(collections.Counter(f.type for f in faces).items()))}
    if technical:
        counted = collections.Counter(f.describe(3) for f in faces)
        lines = [f"{n}x {text}" if n > 1 else text for text, n in sorted(counted.items())]
        faces_info["listing"] = lines[:MAX_FACE_LINES]
    holes = find_holes(faces, model.shape)
    fillets = find_fillets(faces, model.shape, holes)

    hole_out = []
    for h in holes:
        item = {"type": h.kind, "dia_mm": json_num(h.diameter), "at": json_nums(h.centre), "axis": _axis_name(h.axis)}
        if h.depth is not None:
            item["depth_mm"] = json_num(h.depth)
        if h.cbore:
            item["counterbore"] = {"dia_mm": json_num(h.cbore[0]), "depth_mm": json_num(h.cbore[1])}
        if h.csink_deg is not None:
            item["countersink_deg"] = json_num(h.csink_deg, 1)
        if h.stepped:
            item["stepped_mm"] = json_nums(h.stepped)
        hole_out.append(item)
    by_radius = collections.Counter(json_num(fl.radius) for fl in fillets)
    fillet_out = [{"radius_mm": r, "count": n} for r, n in sorted(by_radius.items())]
    return faces_info, hole_out, fillet_out


def inspect_file(path: str, units: str | None = None, technical: bool = False) -> dict:
    model = load(path, units)
    m = compute_metrics(model)
    lo, hi = [float(v) for v in m["bbox"][:3]], [float(v) for v in m["bbox"][3:]]
    if model.kind == "brep":
        faces, holes, fillets = _brep_features(model, technical)
        mesh = None
    else:
        faces, holes, fillets = None, [], []
        mesh = {"triangles": int(len(model.mesh.faces)), "watertight": bool(model.mesh.is_watertight)}
        if technical:
            mesh.update(vertices=int(len(model.mesh.vertices)), fingerprint=fingerprint(model.mesh))
    warnings = _json_warnings(m["warnings"])
    if m["solid_count"] > 1:
        warnings.append({"code": "assembly",
                         "message": f"this looks like an assembly ({m['solid_count']} bodies); "
                                    "features are listed across all of them."})
    d = {
        "ok": True,
        "path": os.path.abspath(path),
        "format": m["format"],
        "kind": m["kind"],
        "units": "mm",
        "size_mm": json_nums([b - a for a, b in zip(lo, hi)]),
        "bbox_mm": {"min": json_nums(lo), "max": json_nums(hi)},
        "volume_mm3": json_num(m["volume_mm3"], 1),
        "area_mm2": json_num(m["area_mm2"], 1),
        "solids": int(m["solid_count"]),
        "valid": m["valid"],
    }
    if m["open_bodies"]:
        d["open_bodies"] = int(m["open_bodies"])
    if m["units_note"]:
        d["units_note"] = m["units_note"]
    if faces is not None:
        d["faces"] = faces
        d["holes"] = holes
        d["fillets"] = fillets
    if mesh is not None:
        d["mesh"] = mesh
    if warnings:
        d["warnings"] = warnings
    return d


def _hole_line(h: dict) -> str:
    text = f"{h['type']} dia {h['dia_mm']} at {_pt(h['at'])} along {h['axis'] if isinstance(h['axis'], str) else _pt(h['axis'])}"
    if "depth_mm" in h:
        text += f", depth {h['depth_mm']}"
    if "counterbore" in h:
        text += f", counterbore dia {h['counterbore']['dia_mm']} x {h['counterbore']['depth_mm']} deep"
    if "countersink_deg" in h:
        text += f", {h['countersink_deg']} deg countersink"
    return text


def inspect_markdown(d: dict) -> str:
    sx, sy, sz = d["size_mm"]
    lo, hi = d["bbox_mm"]["min"], d["bbox_mm"]["max"]
    lines = [*_warning_lines(d.get("warnings", [])),
             f"### {os.path.basename(d['path'])} ({d['format'].upper()}, "
             f"{'exact B-rep' if d['kind'] == 'brep' else 'triangle mesh'})",
             f"- Size {sx} x {sy} x {sz} mm (bbox {_pt(lo)} to {_pt(hi)}); units: mm"
             + (f" ({d['units_note']})" if d.get("units_note") else "")]
    vol = "n/a" if d["volume_mm3"] is None else f"{d['volume_mm3']:,} mm3"
    area = "n/a" if d["area_mm2"] is None else f"{d['area_mm2']:,} mm2"
    valid = "" if d["valid"] is None else ("" if d["valid"] else ", NOT valid (the file has geometry errors)")
    lines.append(f"- Volume {vol}, surface area {area}; {d['solids']} solid{'s' if d['solids'] != 1 else ''}"
                 + (f", {d['open_bodies']} open" if d.get("open_bodies") else "") + valid)
    holes = d.get("holes") or []
    if holes:
        lines.append(f"- {len(holes)} hole{'s' if len(holes) != 1 else ''}:")
        lines += [f"  - {_hole_line(h)}" for h in holes]
    if d.get("fillets"):
        lines.append("- Fillets: " + ", ".join(f"R{f['radius_mm']} x {f['count']}" for f in d["fillets"]))
    faces = d.get("faces")
    if faces:
        counts = ", ".join(f"{n} {t}" for t, n in faces["by_type"].items())
        lines.append(f"- {faces['total']} faces: {counts}")
        lines += [f"  - {entry}" for entry in faces.get("listing", [])]
    mesh = d.get("mesh")
    if mesh:
        lines.append(f"- Mesh: {mesh['triangles']} triangles, {'closed' if mesh['watertight'] else 'NOT closed (has gaps)'}")
    return "\n".join(lines)


# --- diff_cad ---------------------------------------------------------------------------------


def _severity(mag: float, grade: str | None) -> str:
    if grade is None or grade == "micro":
        return "tiny"
    return "major" if mag >= 0.1 else "minor"


def _summary(analysis: dict, verdict: str, headline: str, sensitivity: str = "engineering",
             technical: bool = False) -> str:
    """The one-line headline: the same plain summary as every other theseus report."""
    return plain_summary(analysis, sensitivity, technical) or headline or verdict


def _changes(precise: dict | None, thresholds, technical: bool) -> tuple[list[dict], int]:
    """(the changes, the number of side effects): the same split as the CLI's change list
    (compare._primary, built on theseus.diff.is_side_effect), so both count the same changes."""
    changes, seen = [], set()
    if not precise:
        return changes, 0
    findings = report_order(precise["findings"])
    primary = _primary(findings)
    for f in primary:
        mag = float(f["magnitude_mm"])
        text = f["what"] if technical else (f.get("plain") or f["what"])
        if not technical and text in seen:
            continue  # two faces of one change, in the same words
        seen.add(text)
        item = {"id": len(changes) + 1, "what": text}
        if f.get("at") is not None:
            item["at"] = json_nums(f["at"])
        item["mm"] = json_num(mag, 3)
        item["sev"] = _severity(mag, _grade(mag, 0.0, precise["floor_mm"], thresholds))
        if f.get("feature"):
            item["feature"] = f["feature"]
        changes.append(item)
    return changes, len(findings) - len(primary)


def _delta(old_m: dict, new_m: dict) -> tuple[list, float | None]:
    """(size change per axis, volume change in %, rounded as the CLI prints it: +30, not +29.73;
    None past fmt.VOLUME_PERCENT_CAP, which is a units mix-up rather than an edit)."""
    size = json_nums([n - o for o, n in zip(_dims(old_m), _dims(new_m))])
    vo, vn = old_m.get("volume_mm3"), new_m.get("volume_mm3")
    pct = None
    if vo and vn is not None:
        if abs((vn - vo) / vo * 100.0) > VOLUME_PERCENT_CAP:
            return size, None
        pct = json_num(float(percent(vn - vo, vo).rstrip("%")))
    return size, pct


# --- whole-part changes, which have no face findings but must still be checked against expect --


def _rotation(axis, angle_deg: float):
    import numpy as np

    k = np.asarray(axis, float)
    k = k / (np.linalg.norm(k) or 1.0)
    a = math.radians(angle_deg)
    kx = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(a) * kx + (1 - math.cos(a)) * kx @ kx


def _motion_mm(motion: dict, bbox) -> float:
    """How far the part's bounding-box corners travel under the motion (a turn about the part's own
    centre still moves its corners, so this is not just the centre's shift)."""
    import itertools

    import numpy as np

    lo, hi = bbox[:3], bbox[3:]
    corners = np.array(list(itertools.product(*zip(lo, hi))), float)
    if motion.get("mirror"):
        m = motion["mirror"]
        n = np.asarray(m["normal"], float)
        n = n / (np.linalg.norm(n) or 1.0)
        return float(np.max(np.abs(2 * (corners @ n - m.get("offset", 0.0))))
                     + np.linalg.norm(m.get("slide") or [0, 0, 0]))
    angle = motion.get("angle_deg", motion.get("rotation_deg")) or 0.0
    c = np.asarray(motion.get("center") or [0.0, 0.0, 0.0], float)
    t = np.asarray(motion.get("translation") or [0.0, 0.0, 0.0], float)
    moved = (corners - c) @ _rotation(motion.get("axis") or [0, 0, 1], angle).T + c + t
    return float(np.max(np.linalg.norm(moved - corners, axis=1)))


def _motion_words(motion: dict, floor: float, headline: str) -> str:
    try:
        from theseus.compare import _alignment_plain

        return _alignment_plain(motion, floor)
    except Exception:  # noqa: BLE001 - the wording moved: the headline starts with it
        return headline.split("; ")[0]


def _whole_part_changes(analysis: dict, precise: dict, changes: list[dict], section, limit: float) -> list[dict]:
    """Changes to the part as a whole that the face findings don't carry: the part moved, turned or
    was mirrored (the findings of a moved part are dropped; a moved-and-edited part is lined back up
    first, so the move itself is no finding), or its size or volume changed with no finding at all.
    They are matched against expect like any change, so an unasked-for move is never "no
    unexpected changes"."""
    old_m, new_m = analysis["old"], analysis["new"]
    out = []
    motion = precise.get("motion") or precise.get("alignment")
    if motion:
        item = {"what": _motion_words(motion, float(precise.get("floor_mm") or 0.0), section.headline),
                "feature": "mirror" if motion.get("mirror") else "position", "whole_part": True}
        try:
            item["mm"] = json_num(_motion_mm(motion, old_m["bbox"]), 3)
        except Exception:  # noqa: BLE001 - the change is listed even if its size can't be worked out
            pass
        out.append(item)
    if not changes and not precise.get("motion") and section.status not in ("identical", "unchanged"):
        for axis, o, n in zip("XYZ", _dims(old_m), _dims(new_m)):
            d = n - o
            if abs(d) > limit:
                out.append({"what": f"part got {json_num(abs(d), 3)} mm {'longer' if d > 0 else 'shorter'} in {axis} "
                                    f"({json_num(o, 3)} -> {json_num(n, 3)} mm)",
                            "feature": "size", "mm": json_num(abs(d), 3), "whole_part": True})
        vo, vn = old_m.get("volume_mm3"), new_m.get("volume_mm3")
        if not out and vo and vn is not None and percent(vn - vo, vo) != "0%":
            out.append({"what": f"volume changed {percent(vn - vo, vo)} ({json_num(vo, 1)} -> {json_num(vn, 1)} mm³)",
                        "feature": "volume", "whole_part": True})
    for i, item in enumerate(out):
        item["id"] = len(changes) + i + 1
    return out


def _notes(precise: dict | None, technical: bool) -> list[str]:
    notes = list(precise.get("notes", [])) if precise else []
    if technical:
        return notes
    # Face, edge and vertex counts are CAD-kernel detail; "vertices" of a mesh are its points.
    return [re.sub(r"\bvertices moved\b", "mesh points moved", n) for n in notes if not n.startswith("topology")]


def diff_payload(old_path: str, new_path: str, analysis: dict, sensitivity: str = "engineering",
                 technical: bool = False, expect=None) -> tuple[dict, str]:
    """(JSON, markdown) for diff_cad, from theseus.analyze.analyze_pair's result.

    The result must only be read: the worker caches it (it passes in a deep copy, but this
    function doesn't count on that)."""
    thresholds = thresholds_for(sensitivity)
    old_m, new_m, precise = analysis["old"], analysis["new"], analysis.get("precise")
    section = file_section(os.path.basename(new_path), old_m, new_m, thresholds, precise=precise)
    changes, side = _changes(precise, thresholds, technical)
    size_delta, vol_pct = _delta(old_m, new_m)
    vo, vn = old_m.get("volume_mm3"), new_m.get("volume_mm3")
    vol_huge = vol_pct is None and bool(vo) and vn is not None
    warnings = _json_warnings([*analysis.get("warnings", []), *old_m.get("warnings", []), *new_m.get("warnings", [])])
    if analysis.get("precise_error"):
        warnings += _json_warnings([f"{analysis['precise_error']} - showing metrics only"])

    limit = max(float(precise["floor_mm"]) if precise else 0.0, thresholds.abs_mm)
    payload: dict = {
        "ok": True,
        "verdict": section.status,
        "summary": _summary(analysis, section.status, section.headline, sensitivity, technical),
        "largest_mm": json_num(section.largest_mm or 0.0, 3),
        "bbox_delta_mm": size_delta,
        "volume_delta_pct": vol_pct,
        "limit_mm": json_num(limit, 3),
        "changes": changes[:MAX_CHANGES],
        "side_effects": side,
    }
    if vol_huge:
        payload["volume_delta_note"] = (f"volume changed by {VOLUME_PERCENT_CAP_TEXT} "
                                        f"({'up' if vn > vo else 'down'}): check the units")
    if len(changes) > MAX_CHANGES:
        payload["more_changes"] = len(changes) - MAX_CHANGES
    if warnings:
        payload["warnings"] = warnings
    info = _notes(precise, technical)
    old_u, new_u = old_m.get("units_note", ""), new_m.get("units_note", "")
    if old_u != new_u:
        info.append(f"units differ: old {old_u or 'mm'}; new {new_u or 'mm'}")
    if info:
        payload["info"] = info
    if precise and precise.get("motion"):
        mo = precise["motion"]
        payload["motion"] = _round_tree({k: mo[k] for k in ("kind", "axis", "angle_deg", "center", "translation",
                                                            "mirror") if mo.get(k) is not None})
    if technical:
        payload["technical"] = _round_tree({
            "method": precise["method"] if precise else "metrics-only",
            "limit_note": precise["floor_note"] if precise else "aggregate metrics only",
            "thresholds": {"abs_mm": thresholds.abs_mm, "rel": thresholds.rel},
            "alignment": precise.get("alignment") if precise else None,
            "findings": [f for f in (precise["findings"] if precise else [])],
        })
    if expect is not None and not _split_expect(expect):
        # An empty expect is the same as none: nothing is checked, and the result says so.
        payload.setdefault("info", []).append("expect was empty, so nothing was checked against it: "
                                              "list what you meant to change to get 'unexpected_changes'.")
    elif expect is not None and precise is None:
        # Without the detailed comparison there is no list of changes to check: saying "no
        # unexpected changes" here would be a guess.
        payload["unexpected_changes"] = None
        why = analysis.get("precise_error") or "the detailed comparison didn't run"
        payload.setdefault("info", []).append(
            f"couldn't check expect: {why}. Only overall size and volume were compared, so unexpected_changes "
            "is null (unknown), not empty. Look at the verdict and sizes yourself, or try again.")
    elif expect is not None:
        extra = _whole_part_changes(analysis, precise, changes, section, limit)
        unexpected, unmet = match_expectations(changes + extra, expect)
        payload["unexpected_changes"] = unexpected
        if unmet:
            payload["unmet_expectations"] = unmet
    return payload, diff_markdown(payload, os.path.basename(old_path), os.path.basename(new_path))


def _states_place(text: str) -> bool:
    return " at (" in text or "near (" in text or "around the point (" in text


def _size_words(delta: list) -> str:
    """'30 mm longer in X, 2 mm shorter in Z' (axes that didn't change are left out)."""
    return ", ".join(f"{abs(v):g} mm {'longer' if v > 0 else 'shorter'} in {axis}"
                     for axis, v in zip("XYZ", delta) if v)


def diff_markdown(p: dict, old_name: str = "", new_name: str = "") -> str:
    lines = _warning_lines(p.get("warnings", []))
    lines.append(f"**{p['verdict']}**: {p['summary']}")
    for c in p["changes"]:
        at = f" at {_pt(c['at'])}" if c.get("at") and not _states_place(c["what"]) else ""
        lines.append(f"{c['id']}. {c['what']}{at}")
    if p.get("more_changes"):
        lines.append(f"... and {p['more_changes']} more changes")
    if p.get("side_effects"):
        lines.append(f"(+ {p['side_effects']} side effects of the above, not listed)")
    facts = []
    if p.get("volume_delta_pct"):
        facts.append(f"volume {p['volume_delta_pct']:+g}%")
    elif p.get("volume_delta_note"):
        facts.append(f"volume change {VOLUME_PERCENT_CAP_TEXT}")
    if any(p["bbox_delta_mm"] or []):
        facts.append("overall size: " + _size_words(p["bbox_delta_mm"]))
    facts.append(f"changes under {p['limit_mm']} mm are ignored")
    text = "; ".join(facts)
    lines.append(text[:1].upper() + text[1:] + ".")
    lines += [f"Note: {i}" for i in p.get("info", [])]
    if "unexpected_changes" in p:
        if p["unexpected_changes"] is None:
            lines.append("COULDN'T CHECK what you expected: the detailed comparison failed (see the note above).")
        elif p["unexpected_changes"]:
            lines.append(f"UNEXPECTED ({len(p['unexpected_changes'])}, not covered by what you said you'd change):")
            lines += [f"- {c['what']}" + (f" at {_pt(c['at'])}" if c.get("at") and not _states_place(c["what"]) else "")
                      for c in p["unexpected_changes"]]
        else:
            lines.append("No unexpected changes.")
        for u in p.get("unmet_expectations", []):
            lines.append(f"NOT SEEN: {u}")
    return "\n".join(lines)


# --- expect: which changes did the agent not ask for --------------------------------------------

FEATURE_WORDS = ("hole", "slot", "boss", "pocket", "fillet", "chamfer", "pin", "rib", "groove", "thread", "bore",
                 "step", "face", "wall", "edge", "corner")
OPPOSITES = (("wider", "narrower"), ("longer", "shorter"), ("taller", "shorter"), ("bigger", "smaller"),
             ("larger", "smaller"), ("thicker", "thinner"), ("deeper", "shallower"), ("added", "removed"),
             ("add", "remove"), ("grew", "shrank"), ("increase", "decrease"), ("increased", "decreased"),
             ("larger", "narrower"), ("bigger", "narrower"), ("wider", "smaller"))
UP_WORDS = {"wider", "longer", "taller", "bigger", "larger", "thicker", "deeper", "grew", "increase", "increased",
            "grow", "grown", "enlarged", "higher", "added", "add"}
DOWN_WORDS = {"narrower", "shorter", "smaller", "thinner", "shallower", "shrank", "decrease", "decreased",
              "shrink", "reduced", "reduce", "lower", "removed", "remove"}
MOVE_WORDS = {"moved", "move", "shifted", "shift", "relocated", "slid", "translated"}
TURN_WORDS = {"rotated", "rotate", "turned", "turn", "spun"}
MIRROR_WORDS = {"mirrored", "mirror", "flipped", "flip", "reflected"}
# Where a chamfer or fillet sits: an agent says "at the corner", theseus says "on the edge".
FEATURE_ALIASES = {"corner": ("corner", "edge"), "edge": ("edge", "corner")}
# The size a reshaped feature has now: "no longer through: now 12 mm deep". Only after "now", so
# "got 2 mm deeper (10 -> 12 mm deep)" still has to be asked for as 2 mm, not 12.
_STATED = r"\bnow\s+({n})\s*mm\b"
_NUM = r"[-+]?\d+(?:\.\d+)?"
_POINT = rf"\(\s*({_NUM})\s*,\s*({_NUM})(?:\s*,\s*({_NUM}))?\s*\)"
_ARROW = r"(?:->|=>|-->|to|until)"
_UNIT = r"(?:mm|cm|um|m|inches|inch|ft|in)"
_PAIR = (rf"(?<![a-z0-9.])(?:ø|r(?=\d))?\s*({_NUM})\s*({_UNIT}\b)?\s*{_ARROW}\s*(?:ø|r(?=\d))?\s*({_NUM})\s*({_UNIT}\b)?")
_TO_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "um": 0.001, "in": 25.4, "inch": 25.4, "inches": 25.4, "ft": 304.8}
LOCATION_TOL_MM = 1.0


def _norm(text: str) -> str:
    low = text.lower()
    for a in ("→", "➞", "➔", "⇒", "⟶", "—>"):
        low = low.replace(a, " -> ")
    for d in ("⌀", "∅", "Ø"):
        low = low.replace(d, "ø")
    low = low.replace("µm", "um").replace("μm", "um").replace("−", "-")
    return low


def _mm(value: str, unit: str | None, rest: str = "", end: int = 0) -> float:
    unit = unit or "mm"
    if unit == "in" and re.match(r"\s*(?:[+-]?[xyz]\b|the\b|a\b|an\b|this\b)", rest[end:]):
        unit = "mm"  # "moved 20 in X" is a direction, not inches
    return float(value) * _TO_MM[unit]


def _split_expect(expect) -> list[str]:
    if expect is None:
        return []
    items = [expect] if isinstance(expect, str) else list(expect)
    out = []
    for item in items:
        out += [s.strip() for s in re.split(r"[\n;]+", str(item)) if s.strip()]
    return out


def _parse_expectation(text: str) -> dict:
    low = _norm(text)
    points = [[float(g) if g is not None else None for g in m.groups()] for m in re.finditer(_POINT, low)]
    rest = re.sub(_POINT, " P ", low)
    pair = None
    m = re.search(_PAIR, rest)
    if m:
        unit = m.group(2) or m.group(4)
        pair = (_mm(m.group(1), unit), _mm(m.group(3), unit))
        rest = rest[:m.start()] + " " + rest[m.end():]
    values = []
    for m in re.finditer(rf"(?<![a-z])(?:ø|r)\s*({_NUM})|\b(?:dia(?:meter)?|radius)\s*(?:of\s*)?({_NUM})", rest):
        values.append(float(m.group(1) or m.group(2)))
    rest = re.sub(rf"(?<![a-z])(?:ø|r)\s*{_NUM}|\b(?:dia(?:meter)?|radius)\s*(?:of\s*)?{_NUM}", " ", rest)
    amounts, degrees, unverifiable = [], [], False
    for m in re.finditer(rf"(?<![a-z0-9.])({_NUM})\s*({_UNIT}\b|%|deg\w*|°)?", rest):
        unit = m.group(2)
        if unit == "%":
            unverifiable = True
            continue
        if unit and (unit == "°" or unit.startswith("deg")):
            degrees.append(abs(float(m.group(1))))
            continue
        amounts.append(abs(_mm(m.group(1), unit, rest, m.end())))
    words = set(re.findall(r"[a-z]+", re.sub(_NUM, " ", low)))
    return {
        "text": text,
        "points": points,
        "pair": pair,
        "values": values,
        "amounts": amounts,
        "degrees": degrees,
        "unverifiable": unverifiable,
        "features": [w for w in FEATURE_WORDS if w in words or w + "s" in words],
        "words": words,
    }


def _change_facts(change: dict) -> dict:
    text = _norm(str(change.get("what") or ""))
    point_pair = None
    m = re.search(rf"{_POINT}\s*->\s*{_POINT}", text)
    if m:
        g = m.groups()
        point_pair = ([float(v) for v in g[:3] if v is not None], [float(v) for v in g[3:] if v is not None])
    text_points = [[float(v) for v in g if v] for g in re.findall(_POINT, text)]
    plain = re.sub(_POINT, " ", text)
    pair = None
    m = re.search(rf"(?<![a-z0-9.])ø?({_NUM})\s*(?:mm)?\s*->\s*ø?({_NUM})", plain)
    if m:
        pair = (float(m.group(1)), float(m.group(2)))
    numbers = [float(v) for v in re.findall(rf"(?<![a-z0-9.])(?:ø|r)?({_NUM})", plain)]
    amounts = [abs(float(change["mm"]))] if change.get("mm") is not None else []
    if pair:
        amounts.append(abs(pair[1] - pair[0]))
    amounts += [float(v) for v in re.findall(rf"\b(?:got|moved|shifted)\s+({_NUM})\s*mm", plain)]
    if re.match(r"\s*(added|removed)\b", plain):
        amounts += numbers
    # An added or reshaped feature's 'mm' is how far its surface moved, not its size: "added 2 mm
    # chamfer" (above) and "now 12 mm deep" are checked against the size the words state.
    amounts += [float(v) for v in re.findall(_STATED.format(n=_NUM), plain)]
    whole = bool(change.get("whole_part"))
    if whole:  # "part moved 10 mm in +X and 5 mm in +Y": each stated distance
        amounts += [float(v) for v in re.findall(rf"(?<![a-z0-9.])({_NUM})\s*mm\b", plain)]
    degrees = [float(v) for v in re.findall(rf"(?<![a-z0-9.])({_NUM})\s*°", text)]
    return {"text": text + " " + str(change.get("feature") or "").lower(), "words": set(re.findall(r"[a-z]+", text)),
            "pair": pair, "point_pair": point_pair, "text_points": text_points, "numbers": numbers, "amounts": amounts,
            "degrees": degrees, "whole": whole, "at": change.get("at")}


def _close(a: float, b: float, rel: float = 0.02, floor: float = 0.05) -> bool:
    return abs(a - b) <= max(floor, rel * max(abs(a), abs(b)))


def _point_close(want: list, got) -> bool:
    return got is not None and all(w is None or abs(w - g) <= LOCATION_TOL_MM for w, g in zip(want, got))


def _matches(exp: dict, change: dict) -> bool:
    if exp["unverifiable"]:
        return False
    c = _change_facts(change)
    text, words = c["text"], c["words"]
    positive = False
    for feat in exp["features"]:
        if not any(alias in text for alias in FEATURE_ALIASES.get(feat, (feat,))):
            return False
        positive = True
    for a, b in OPPOSITES:
        for x, y in ((a, b), (b, a)):
            if x in exp["words"] and y in text and x not in text:
                return False
    ew = exp["words"]
    if ew & {"added", "add", "removed", "remove"} and not ({"added", "removed"} & words):
        return False  # asked for an add/remove; this is a change to something that was already there
    if ew & MIRROR_WORDS and not ({"mirror", "mirrored"} & words):
        return False
    if ew & TURN_WORDS and not ({"rotated", "turned"} & words):
        return False
    if ew & MOVE_WORDS and not ({"moved", "shifted"} & words) and not (c["whole"] and ew & TURN_WORDS):
        return False
    if c["whole"]:
        # The whole part moved, turned or was mirrored: only an expectation that says so covers it
        # (a feature word such as "hole" has already ruled it out above).
        if not ew & (MOVE_WORDS | TURN_WORDS | MIRROR_WORDS) and change.get("feature") in ("position", "mirror"):
            return False
        positive = positive or bool(ew & (MOVE_WORDS | TURN_WORDS | MIRROR_WORDS))
    # direction from the numbers in the change itself ("8 -> 10" is wider, "10 -> 8" narrower)
    if c["pair"] and not (ew & {"added", "add", "removed", "remove"}):
        went_up = c["pair"][1] > c["pair"][0]
        if (ew & UP_WORDS and not ew & DOWN_WORDS and not went_up) or (ew & DOWN_WORDS and not ew & UP_WORDS and went_up):
            return False
    # where
    pts = exp["points"]
    if pts:
        positive = True
        mine = [c["at"], *c["text_points"]]
        if len(pts) >= 2:
            if c["point_pair"]:
                if not (_point_close(pts[0], c["point_pair"][0]) and _point_close(pts[1], c["point_pair"][1])):
                    return False
            elif not _point_close(pts[1], c["at"]):
                return False  # a move to there: the change must end up there
        elif not any(_point_close(pts[0], got) for got in mine):
            return False
    # from X to Y
    if exp["pair"]:
        positive = True
        x, y = exp["pair"]
        if c["pair"]:
            if not (_close(x, c["pair"][0]) and _close(y, c["pair"][1])):
                return False
        elif not any(_close(abs(y - x), a, 0.1) for a in c["amounts"]):
            return False
    # Ø8, R3: must be a number the change states
    for v in exp["values"]:
        positive = True
        if not any(_close(v, n) for n in c["numbers"]):
            return False
    # angles: a stated angle must be one the change states
    for deg in exp["degrees"]:
        positive = True
        if not any(abs(deg - d) <= max(0.5, 0.01 * deg) for d in c["degrees"]):
            return False
    # how much (bare numbers are mm)
    for amount in exp["amounts"]:
        positive = True
        if not any(abs(a - amount) <= max(0.05, 0.1 * amount) for a in c["amounts"]):
            return False
    return positive


def match_expectations(changes: list[dict], expect) -> tuple[list[dict], list[str]]:
    """(changes no expectation covers, expectations no change matches). Conservative: a change
    counts as expected only when every feature word, place, from-to pair, angle and amount (bare
    numbers are mm) that an expectation states agrees with it; anything unclear is reported as
    unexpected. `changes` may include whole-part changes (whole_part: true): a move, turn or
    mirror is covered only by an expectation that says the part moved, turned or was mirrored."""
    exps = [_parse_expectation(t) for t in _split_expect(expect)]
    unexpected = [c for c in changes if not any(_matches(e, c) for e in exps)]
    unmet = [e["text"] for e in exps if not any(_matches(e, c) for c in changes)]
    return unexpected, unmet


# --- render_cad_diff ---------------------------------------------------------------------------

IMAGE_LABELS = {"before": "Before", "after": "After", "diff": "What changed", "views": "Standard views",
                "viewer": "Interactive 3D viewer"}


def render_payload(old_path: str, new_path: str, analysis: dict, out_dir: str, images: dict[str, str],
                   inline: list[str], technical: bool = False) -> tuple[dict, str]:
    """(JSON, markdown) for render_cad_diff. `inline` are the image kinds sent back as pictures."""
    payload, _ = diff_payload(old_path, new_path, analysis, "engineering", technical)
    out_dir = os.path.abspath(out_dir)
    paths = {k: os.path.join(out_dir, v) for k, v in images.items()}
    inline = [k for k in inline if k in paths]
    payload.update(out_dir=out_dir, images=paths, inline_images=inline)

    lines = _warning_lines(payload.get("warnings", []))
    lines.append(f"### What changed: {os.path.basename(old_path)} -> {os.path.basename(new_path)}")
    lines.append(f"- {payload['verdict']}: {payload['summary']}")
    if inline:
        lines.append(f"- Images shown inline, in order: {', '.join(IMAGE_LABELS.get(k, k) for k in inline)}")
    lines += [f"- {IMAGE_LABELS.get(k, k)}: {p}" for k, p in paths.items()]
    return payload, "\n".join(lines)
