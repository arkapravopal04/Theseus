"""Turn the analysis of each changed file (metrics per version, plus the precise geometric
comparison from theseus.diff) into a human-readable markdown report.

Two numbers decide how a difference is reported:
  - the detection limit (floor): below it a difference can't be told apart from numerical
    noise, so it isn't a difference at all. It comes from the comparison itself — kernel
    precision for exact B-reps, float precision or chord error for meshes.
  - the engineering threshold (Thresholds): above the floor, a difference bigger than this is
    "changed"; smaller ones are still reported, as "micro-changes". Nothing real is hidden.

So every file reads as exactly one of: changed, micro-change, or identical (within the floor).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape

from theseus.diff import is_side_effect, plain_text, report_order
from theseus.fmt import decimals_for, fmt_len, grouped, num, percent, plain_len
from theseus.formats.units import UNIT_WORDS, short_unit_name

DEFAULT_ABS_THRESHOLD_MM = 0.01
DEFAULT_REL_THRESHOLD = 0.001  # 0.1%

# Hidden marker so the GitHub Action can find and update its own comment instead of
# posting a new one on every push.
REPORT_MARKER = "<!-- theseus-report -->"

MAX_LISTED_FINDINGS = 10


# --- error messages shared by every surface (compare, diff, app, CI) ----------------------------

_LOAD_PREFIXES = ("failed to parse ", "failed to read ", "can't read ")


def explain_load_error(err: str, temp_path: str | None, shown: str, version: str, technical: bool = False) -> str:
    """One skipped-file message, naming the file once: "bad.step (new version) looks incomplete or
    damaged: re-export it from your CAD app." `temp_path` is the copy that was read, `shown` the name
    the reader knows. A file that isn't CAD gets the same per-format reason and next step as `textconv`
    and MCP (analyze_pair reports it as "<path> is not a recognised CAD file")."""
    label = f"{shown} ({version} version)"
    if err.endswith("is not a recognised CAD file") and temp_path:
        from theseus.formats import unreadable_reason

        try:
            err = unreadable_reason(temp_path)
        except OSError:
            err = f"{temp_path} isn't a CAD file theseus can read."
    if not temp_path:
        return f"{label}: {err}"
    if not technical:
        # The reason usually starts with the file's own name ("x.step is a SolidWorks part..." or
        # "failed to parse x.step: this STEP file looks damaged"): say the name once, with its version.
        for prefix in ("",) + _LOAD_PREFIXES:
            head = f"{prefix}{temp_path}"
            if err.startswith(head):
                rest = err[len(head):]
                if not (prefix or rest.startswith(": this ")):
                    return f"{label}{rest}"
                rest = re.sub(r"^this (\w+ )?file ", "", rest.lstrip(":").strip())
                return f"{label} {rest}" if rest.split(" ", 1)[0] in _VERBS else f"{label}: {rest}"
    return f"{label}: {err.replace(temp_path, shown)}"

_VERBS = {"is", "isn't", "looks", "has", "doesn't", "can't", "seems", "contains", "holds", "was"}


def precise_error_text(shown: str, err: str, technical: bool = False) -> str:
    """The detailed comparison failed; the size and volume comparison still stands."""
    if technical:
        return f"{shown}: {err} — showing metrics only"
    detail = err.removeprefix("precise comparison failed: ")
    return (f"{shown}: couldn't compare the shapes in detail ({detail}); showing size and volume only. "
            "If this keeps happening, please report it with both files.")


def images_error_text(shown: str, err: str, technical: bool = False) -> str:
    if technical:
        return f"{shown}: images unavailable ({err}) — text report only"
    return f"{shown}: couldn't draw the pictures ({err}); the written report is complete."


@dataclass(frozen=True)
class Thresholds:
    """How big a difference must be to be called a change rather than a micro-change.

    A length (a face offset, a bounding-box dimension, a hole diameter) is changed if it moves
    more than abs_mm — or, for sizes, by more than `rel` of the size. Volume is judged by the
    same yardstick: its change spread over the part's surface (the average thickness of
    material added or removed) against abs_mm, or relative to the volume against `rel`.
    """

    abs_mm: float = DEFAULT_ABS_THRESHOLD_MM
    rel: float = DEFAULT_REL_THRESHOLD


DEFAULT_THRESHOLDS = Thresholds()

SENSITIVITY = {
    "engineering": DEFAULT_THRESHOLDS,  # 10 µm / 0.1% — typical machining tolerances
    "fine": Thresholds(abs_mm=0.001, rel=0.0001),  # 1 µm / 0.01%
    "exact": Thresholds(abs_mm=0.0, rel=0.0),  # anything above the detection limit
}


def thresholds_for(sensitivity: str = "engineering", abs_mm: float | None = None, rel: float | None = None) -> Thresholds:
    base = SENSITIVITY[sensitivity]
    return Thresholds(abs_mm=base.abs_mm if abs_mm is None else abs_mm, rel=base.rel if rel is None else rel)


def _fmt(v: float) -> str:
    return f"{v:.3f}"


def _fmt_small(v: float) -> str:
    """Format a sub-threshold delta, which can be far smaller than _fmt's 3 decimals show."""
    return f"{v:+.6g}"


def _vol(v: float | None) -> str:
    return "n/a" if v is None else f"{_fmt(v)} mm³"


def _dims(m: dict) -> tuple[float, float, float]:
    b = m["bbox"]
    return tuple(b[i + 3] - b[i] for i in range(3))


def _fmt_dims(dims, decimals: int = 2) -> str:
    return f"{tuple(round(d, decimals) for d in dims)} mm (dx, dy, dz)"


def _title(path: str, old_path: str | None) -> str:
    if old_path and old_path != path:
        return f"`{path}` (renamed from `{old_path}`)"
    return f"`{path}`"


def _summary_lines(m: dict) -> list[str]:
    lines = [
        f"- Volume: {_vol(m['volume_mm3'])}",
        f"- Bounding box: {_fmt_dims(_dims(m))}",
        f"- Solids: {m['solid_count']}",
    ]
    if m.get("units_note"):
        lines.append(f"- Units: {m['units_note']}")
    return lines


def _warning_lines(m: dict) -> list[str]:
    return [f"- ⚠ {w}" for w in m.get("warnings", [])]


def _surface_area(m: dict) -> float:
    if m.get("area_mm2"):
        return m["area_mm2"]
    dx, dy, dz = _dims(m)  # older metrics without area: the bounding box's surface
    return max(2 * (dx * dy + dy * dz + dz * dx), 1e-12)


def _grade(delta: float, size: float, floor: float, thresholds: Thresholds) -> str | None:
    """None (noise), "micro" or "changed" for a length-valued difference."""
    delta = abs(delta)
    if delta <= floor:
        return None
    if delta > thresholds.abs_mm or (size > 0 and delta / size > thresholds.rel):
        return "changed"
    return "micro"


def _metric_rows(old: dict, new: dict, thresholds: Thresholds, floor: float) -> tuple[list[str], list[str]]:
    """(changed rows, micro notes) from the aggregate metrics."""
    rows, micro = [], []

    old_vol, new_vol = old["volume_mm3"], new["volume_mm3"]
    if (old_vol is None) != (new_vol is None):
        rows.append(f"- Volume: {_vol(old_vol)} → {_vol(new_vol)}")
    elif old_vol is not None:
        delta = new_vol - old_vol
        area = _surface_area(new)
        biggest = max(abs(old_vol), abs(new_vol))
        noise = biggest * max(old.get("volume_rel_error", 0), new.get("volume_rel_error", 0), 1e-12)
        if abs(delta) > max(floor * area, noise):
            # A volume change is judged as the average thickness of material it represents.
            if abs(delta) / area > thresholds.abs_mm or abs(delta) / biggest > thresholds.rel:
                pct = f", {percent(delta, old_vol)}" if old_vol else ""
                rows.append(f"- Volume: {_fmt(old_vol)} → {_fmt(new_vol)} mm³ "
                            f"({'+' if delta >= 0 else ''}{_fmt(delta)} mm³{pct})")
            else:
                micro.append(f"Δvolume {_fmt_small(delta)} mm³ (≈ {fmt_len(abs(delta) / area)} averaged over the surface)")

    if old["solid_count"] != new["solid_count"]:
        rows.append(f"- Solid count: {old['solid_count']} → {new['solid_count']}")
    if old.get("open_bodies", 0) != new.get("open_bodies", 0):
        rows.append(f"- Open (non-closed) bodies: {old.get('open_bodies', 0)} → {new.get('open_bodies', 0)}")

    old_dims, new_dims = _dims(old), _dims(new)
    grades = [_grade(n - o, max(o, n), floor, thresholds) for o, n in zip(old_dims, new_dims)]
    worst = max(abs(n - o) for o, n in zip(old_dims, new_dims))
    if "changed" in grades:
        d = max(2, decimals_for(min(abs(n - o) for o, n in zip(old_dims, new_dims) if abs(n - o) > floor)))
        rows.append(f"- Bounding box: {tuple(round(v, d) for v in old_dims)} → {_fmt_dims(new_dims, d)}")
    elif "micro" in grades:
        micro.append(f"Δbbox {fmt_len(worst, signed=False)} max axis")

    old_com, new_com = old["com"], new["com"]
    if old_com is not None and new_com is not None:
        shift = max(abs(n - o) for o, n in zip(old_com, new_com))
        # Not relative: a centre of mass's coordinates depend on where the origin is.
        grade = _grade(shift, 0.0, floor, thresholds)
        if grade == "changed":
            d = max(2, decimals_for(shift))
            rows.append(f"- Centre of mass: {tuple(round(c, d) for c in old_com)} → "
                        f"{tuple(round(c, d) for c in new_com)} mm")
        elif grade == "micro":
            micro.append(f"Δcentre of mass {fmt_len(shift)} max axis")

    if old.get("valid") is not False and new.get("valid") is False:
        rows.append("- Validity: valid → **invalid**")
    return rows, micro


def _info_lines(old: dict, new: dict) -> list[str]:
    """Context that isn't a geometry change (format, units)."""
    info = []
    if old.get("format") and new.get("format") and old["format"] != new["format"]:
        info.append(f"- Format: {old['format'].upper()} → {new['format'].upper()}")
    # A format change already explains differing unit notes (STEP declares units, STL can't).
    elif old.get("units_note") != new.get("units_note") and new.get("units_note"):
        info.append(f"- Units: {old.get('units_note') or 'unknown'} → {new['units_note']}")
    return info


_NUMBERS = "①②③④⑤⑥⑦⑧⑨⑩"  # match the numbered markers on the difference image


def _finding_lines(findings: list[dict], thresholds: Thresholds, floor: float) -> list[str]:
    lines = []
    for i, f in enumerate(findings[:MAX_LISTED_FINDINGS]):
        small = _grade(f["magnitude_mm"], 0.0, floor, thresholds) == "micro"
        lines.append(f"  - {_NUMBERS[i]} {f['what']}" + (" *(micro)*" if small else ""))
    if len(findings) > MAX_LISTED_FINDINGS:
        rest = findings[MAX_LISTED_FINDINGS:]
        lines.append(f"  - …and {len(rest)} more difference{'s' if len(rest) > 1 else ''} "
                     f"(largest {fmt_len(max(f['magnitude_mm'] for f in rest))})")
    return lines


_AXIS_NAMES = {(1, 0, 0): "X", (0, 1, 0): "Y", (0, 0, 1): "Z"}


def _axis_text(axis) -> str:
    for vec, name in _AXIS_NAMES.items():
        if all(abs(a - v) < 1e-6 for a, v in zip(axis, vec)):
            return name
    return "(" + ", ".join(f"{a:.3f}" for a in axis) + ")"


def motion_text(motion: dict, floor: float = 0.0) -> str:
    """'+5.000 mm X', 'by (1.250, -3.500, 7.000) mm, rotated 30° about (0.577, 0.577, 0.577)'."""
    t = motion["translation"]
    moving = [i for i, v in enumerate(t) if abs(v) > max(floor, 1e-12)]
    parts = []
    if len(moving) == 1:
        parts.append(f"{fmt_len(t[moving[0]], signed=True)} {'XYZ'[moving[0]]}")
    elif moving:
        d = max(3, decimals_for(min(abs(t[i]) for i in moving)))
        parts.append("by (" + ", ".join(f"{v:+.{d}f}" for v in t) + ") mm")
    angle = motion.get("angle_deg", motion.get("rotation_deg")) or 0.0
    if angle:
        text = f"rotated {angle:.4g}° about {_axis_text(motion['axis'])}"
        if motion.get("center") is not None:
            d = max(3, decimals_for(min([abs(c) for c in motion["center"] if abs(c) > 1e-12] or [1.0])))
            text += " through (" + ", ".join(f"{0.0 if abs(c) < 1e-12 else c:.{d}f}".rstrip("0").rstrip(".")
                                              for c in motion["center"]) + ")"
        parts.append(text)
    return ", ".join(parts) or "repositioned"


_PLANE_NAMES = {"X": "YZ", "Y": "XZ", "Z": "XY"}


def mirror_text(mirror: dict, floor: float = 0.0) -> str:
    """'about XY', 'about XY at z = 5.000', 'about the plane ⟂ (0.707, 0.707, 0.000), then turned 15°'."""
    name = _axis_text(mirror["normal"])
    if name in _PLANE_NAMES:
        text = f"about {_PLANE_NAMES[name]}"
        if abs(mirror["offset"]) > max(floor, 1e-9):
            text += f" at {name.lower()} = {mirror['offset']:.{max(3, decimals_for(abs(mirror['offset'])))}f}"
    else:
        text = f"about the plane ⟂ {name}"
    if mirror["turn_deg"]:
        text += f", then turned {mirror['turn_deg']:.4g}°"
    slide = mirror.get("slide", [0.0, 0.0, 0.0])
    if any(abs(v) > max(floor, 1e-9) for v in slide):
        moved = motion_text({"translation": slide, "rotation_deg": 0.0, "axis": [0, 0, 1]}, floor)
        text += f", then moved {moved}"
    return text


def alignment_text(alignment: dict, floor: float = 0.0) -> str:
    """'moved +5.000 mm X', 'mirrored about XY'."""
    if alignment.get("mirror"):
        return f"mirrored {mirror_text(alignment['mirror'], floor)}"
    text = motion_text(alignment, floor)
    return text if text.startswith(("rotated", "repositioned")) else f"moved {text}"


def _limit_text(precise: dict) -> str:
    return f"{precise['method']}; detection limit: {precise['floor_note']}"


@dataclass
class Section:
    """One file's part of the report."""

    path: str
    old_path: str | None
    status: str  # new | deleted | changed | mirrored | moved | micro | identical | unchanged
    suffix: str  # what follows the file name in its heading, e.g. " (changed)"
    lines: list[str]  # the body, as markdown bullets
    headline: str = ""  # one line for the summary table
    largest_mm: float | None = None

    def heading(self, html_names: bool = False) -> str:
        if html_names:
            name = f"<code>{escape(self.path)}</code>"
            if self.old_path and self.old_path != self.path:
                name += f" (renamed from <code>{escape(self.old_path)}</code>)"
            return name + escape(self.suffix)
        return _title(self.path, self.old_path) + self.suffix

    def markdown(self) -> str:
        return "\n".join([f"### {self.heading()}", *self.lines])


def _headline(findings: list[dict], rows: list[str]) -> str:
    if findings:
        return findings[0]["what"]
    return rows[0][2:] if rows else ""


def _technical_section(
    path: str,
    old: dict | None,
    new: dict | None,
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    old_path: str | None = None,
    precise: dict | None = None,
) -> Section | None:
    """Classify one file's change and build its report section, in the technical wording.

    precise: theseus.diff.PreciseDiff.to_dict() for the two versions, when available. Without
    it only aggregate metrics are compared, and small differences are listed as notes under
    "no significant change".
    """
    if old is None and new is None:
        return None

    if old is None:
        dims = _fmt_dims(_dims(new))
        return Section(path, old_path, "new", " (new file)", [*_summary_lines(new), *_warning_lines(new)],
                       headline=f"new — {_vol(new['volume_mm3'])}, {dims}")

    if new is None:
        was = f"{_vol(old['volume_mm3'])}, {_fmt_dims(_dims(old))}, {old['solid_count']} solid(s)"
        return Section(path, old_path, "deleted", " (deleted)", [f"- Was: {was}"], headline=f"deleted (was {was})")

    floor = precise["floor_mm"] if precise else 0.0
    scale = max(max(abs(v) for v in old["bbox"]), max(abs(v) for v in new["bbox"]), 1.0)
    rows, micro = _metric_rows(old, new, thresholds, max(floor, scale * 1e-12))
    info = _info_lines(old, new)
    warnings = _warning_lines(new)

    if precise is None:
        if not rows:
            return Section(path, old_path, "unchanged", " — no significant change",
                           [*info, *[f"- {m} (below noise threshold)" for m in micro], *warnings],
                           headline="no significant change")
        return Section(path, old_path, "changed", " (changed)", [*rows, *info, *warnings], headline=_headline([], rows))

    findings = report_order(_expanded(precise["findings"]))
    notes = [f"- {n}" for n in precise.get("notes", [])]
    if precise["identical"] and not rows:
        # Metric differences above the floor can't coexist with identical geometry; whatever
        # remains is integration noise, so the precise verdict stands.
        within = "byte-for-byte" if precise["method"] == "byte-identical" else \
            f"to within {fmt_len(precise['floor_mm'])}, {precise['method']}"
        return Section(path, old_path, "identical", f" — identical ({within})", [*notes, *info, *warnings],
                       headline="identical" + (" (re-export)" if precise["method"] != "byte-identical" else ""))

    if precise.get("motion") and precise["motion"].get("mirror"):
        how = (f"identical to the old version's mirror image — {precise['method']}, "
               f"detection limit {fmt_len(precise['floor_mm'])}")
        mirrored = mirror_text(precise["motion"]["mirror"], floor)
        return Section(path, old_path, "mirrored", f" — mirrored ({mirrored}; opposite hand)",
                       [f"- Shape: {how}", *info, *warnings], headline=f"mirror image {mirrored}, opposite hand")

    if precise.get("motion"):
        how = (f"identical once moved back — {precise['method']}, "
               f"detection limit {fmt_len(precise['floor_mm'])}")
        moved = motion_text(precise["motion"], floor)
        verb = "" if moved.startswith(("rotated", "repositioned")) else "moved "
        return Section(path, old_path, "moved", f" — moved ({moved}; shape unchanged)",
                       [f"- Shape: {how}", *info, *warnings], headline=f"{verb}{moved}, shape unchanged")

    # A re-trimmed face's boundary shift isn't a distance the geometry moved (see compare_breps).
    measured = [f for f in findings if f.get("kind") != "retrim"]
    largest = max([precise["max_deviation_mm"]] + [f["magnitude_mm"] for f in measured])
    changed_findings = [f for f in measured if _grade(f["magnitude_mm"], 0.0, floor, thresholds) == "changed"]
    alignment = precise.get("alignment")
    if alignment:
        how = alignment_text(alignment, floor)
        notes.insert(0, f"- **Lined up first: {how}.** Everything else here compares the versions after that "
                        f"({alignment['surface_share']:.0%} of the surface area and "
                        f"{alignment['vertex_share']:.0%} of the vertices then agree exactly).")
    geometry = []
    if findings:
        n = len(findings)
        geometry = [f"- Geometry: {n} difference{'s' if n > 1 else ''} ({_limit_text(precise)}):",
                    *_finding_lines(findings, thresholds, floor)]
    if rows or changed_findings:
        lead = [notes.pop(0)] if alignment else []
        headline = _headline(findings, rows)
        if alignment:
            headline = f"{alignment_text(alignment, floor)}; then {headline}"
        return Section(path, old_path, "changed", " (changed)",
                       [*lead, *rows, *geometry, *[f"- {m}" for m in micro], *notes, *info, *warnings],
                       headline=headline, largest_mm=largest)

    if not measured and not micro and not alignment:
        return Section(path, old_path, "identical", " — same geometry, its faces divided differently",
                       [*geometry, *notes, *info, *warnings], headline="same geometry, faces divided differently")

    if alignment and alignment.get("mirror"):
        # Tiny differences don't make it a micro-change: it's the opposite hand.
        mirrored = mirror_text(alignment["mirror"], floor)
        return Section(path, old_path, "mirrored", f" — mirrored ({mirrored}; opposite hand; otherwise within {fmt_len(largest)})",
                       [*geometry, *[f"- {m}" for m in micro], *notes, *info, *warnings],
                       headline=f"mirror image {mirrored}, opposite hand", largest_mm=largest)

    suffix = (f" — micro-change only (largest {fmt_len(largest)}, under the "
              f"{fmt_len(thresholds.abs_mm)} reporting threshold)")
    return Section(path, old_path, "micro", suffix, [*geometry, *[f"- {m}" for m in micro], *notes, *info, *warnings],
                   headline=_headline(findings, rows), largest_mm=largest)


def _expanded(findings: list[dict]) -> list[dict]:
    """Technical wording lists every face on its own, as it always has: a finding that pairs several
    faces into one change (a slot's two walls) is shown as its faces again."""
    out = []
    for f in findings:
        parts = f["what"].split("; ") if f.get("feature") in ("slot", "size", "wall", "boss") else [f["what"]]
        out += [{**f, "what": w} for w in parts]
    return out


# --- plain wording (the default) --------------------------------------------------------------

_UNITLESS = {"stl", "obj", "ply", "off", "brep", "glb", "3mf"}


def _warning_dicts(warnings) -> list[dict]:
    out = []
    for w in warnings or []:
        out.append(w if isinstance(w, dict) else {"code": "", "message": str(w)})
    return out


def _file_unit(m: dict | None) -> str | None:
    """The length unit a file declares ("mm", "in", ...), from its units note; None if it declares none."""
    found = re.search(r"file units: ([a-z]+)", (m or {}).get("units_note") or "")
    return short_unit_name(found.group(1)) if found else None


def _units_headline(w: dict, old: dict | None, new: dict | None, after: str = "") -> str:
    """'these look like different units (mm vs in): the new file is 25.4 times the old one on every axis,
    but the shape is the same — …'. `after`: what the comparison found once the units were fixed."""
    scale = w.get("scale") or 0
    big, small = ("new", "old") if w.get("file") == "old" else ("old", "new")
    units = {side: _file_unit(m) for side, m in (("old", old), ("new", new))}
    if (units["old"] == units["new"] or None in units.values()) and w.get("suggest_units"):
        units[small] = w["suggest_units"]
        units[big] = units[big] or "mm"
    factor = num(scale if scale >= 1 else 1 / scale, decimals=3) if scale else "?"
    after = f", {after}" if after else ""
    fmt = ((new if small == "new" else old) or {}).get("format", "")
    if fmt in _UNITLESS and w.get("suggest_units") and units[small] == units[big]:
        # e.g. an STL saved in inches next to an inch STEP: the STL has no units, so it was read as mm
        return (f"the {small} file has no units and was read as mm, but it looks like it's in "
                f"{w['suggest_units']} (the {big} file is {factor} times bigger on every axis){after} — "
                f"compare with --units {w['suggest_units']}")
    fix = (f"compare with --units {w.get('suggest_units')}" if fmt in _UNITLESS and w.get("suggest_units")
           else f"re-export the {small} file in the right units")
    return (f"these look like different units ({units['old']} vs {units['new']}): the {big} file is {factor} times "
            f"the {small} one on every axis{after} — {fix}")


def _glb_headline(w: dict) -> str:
    """'the new GLB file reads as 40 m across, which looks like the wrong unit — re-export it with the right scale'."""
    files = w.get("files") or []
    which = "both GLB files read" if len(files) > 1 else f"the {files[0] if files else 'GLB'} GLB file reads"
    size = w.get("largest_mm") or 0.0
    across = f"{num(size / 1000, decimals=1)} m" if size >= 1000 else plain_len(size)
    return (f"{which} as {across} across (GLB numbers are metres), which looks like the wrong unit — "
            "re-export with the right scale")


def _mesh_notes(warnings: list[dict]) -> str:
    """Short headline notes for mesh problems the report explains in full: ' (note: the new mesh
    has holes, so its volume can't be measured)'."""
    notes = []
    for w in warnings:
        side = w.get("file", "")
        if w.get("code") == "open_mesh":
            notes.append(f"the {side} mesh has holes, so its volume can't be measured".replace("  ", " "))
        elif w.get("code") == "inside_out_mesh":
            notes.append(f"the {side} mesh was inside out (turned right way out to measure)".replace("  ", " "))
    return f" (note: {'; '.join(notes)})" if notes else ""


def _size_text(m: dict, step: float | None = None) -> str:
    return " × ".join(num(d, step) for d in _dims(m)) + " mm"


def _volume_text(v: float | None) -> str:
    return "n/a" if v is None else f"{grouped(v, 0 if abs(v) >= 100 else 2)} mm³"


def _plain_rows(old: dict, new: dict, thresholds: Thresholds, floor: float) -> tuple[list[str], list[str], str]:
    """(changed rows, tiny notes, volume change like "+4.0%" or "") from the aggregate metrics."""
    rows, tiny, vol_change = [], [], ""
    old_vol, new_vol = old["volume_mm3"], new["volume_mm3"]
    if (old_vol is None) != (new_vol is None):
        rows.append(f"- Volume: {_volume_text(old_vol)} → {_volume_text(new_vol)}")
    elif old_vol is not None:
        delta = new_vol - old_vol
        area = _surface_area(new)
        biggest = max(abs(old_vol), abs(new_vol))
        noise = biggest * max(old.get("volume_rel_error", 0), new.get("volume_rel_error", 0), 1e-12)
        if abs(delta) > max(floor * area, noise):
            if abs(delta) / area > thresholds.abs_mm or abs(delta) / biggest > thresholds.rel:
                vol_change = percent(delta, old_vol)
                rows.append(f"- Volume: {vol_change} ({grouped(old_vol, 0 if abs(old_vol) >= 100 else 2)} → {_volume_text(new_vol)}, "
                            f"{'+' if delta > 0 else '-'}{_volume_text(abs(delta))})")
            else:
                tiny.append(f"volume changed by {grouped(delta, 3)} mm³ (too small to matter)")

    if old["solid_count"] != new["solid_count"]:
        rows.append(f"- Solid bodies: {old['solid_count']} → {new['solid_count']}")
    if old.get("open_bodies", 0) != new.get("open_bodies", 0):
        rows.append(f"- Loose surfaces (not closed solids): {old.get('open_bodies', 0)} → {new.get('open_bodies', 0)}")

    old_dims, new_dims = _dims(old), _dims(new)
    grades = [_grade(n - o, max(o, n), floor, thresholds) for o, n in zip(old_dims, new_dims)]
    if "changed" in grades:
        step = min(abs(n - o) for o, n in zip(old_dims, new_dims) if abs(n - o) > floor)
        rows.append(f"- Overall size: {_size_text(old, step)[:-3]} → {_size_text(new, step)}")
    elif "micro" in grades:
        worst = max(abs(n - o) for o, n in zip(old_dims, new_dims))
        tiny.append(f"overall size changed by {plain_len(worst)} (too small to matter)")

    if old.get("valid") is not False and new.get("valid") is False:
        rows.append("- ⚠ the new file has geometry errors; some CAD/CAM programs may refuse it")
    return rows, tiny, vol_change


def _plain_info(old: dict, new: dict) -> list[str]:
    info = []
    if old.get("format") and new.get("format") and old["format"] != new["format"]:
        info.append(f"- Format: {old['format'].upper()} → {new['format'].upper()}")
    elif _file_unit(old) != _file_unit(new):
        def unit(m: dict) -> str:
            return f"in {UNIT_WORDS.get(_file_unit(m), _file_unit(m))}" if _file_unit(m) else "without a stored unit (read as mm)"
        info.append(f"- Units: the old file is {unit(old)}, the new file is {unit(new)} (both shown here in mm)")
    return info


def _limit_note(precise: dict | None, thresholds: Thresholds) -> list[str]:
    if not precise or precise.get("method") == "byte-identical":
        return []
    floor = precise.get("floor_mm") or 0.0
    note = f"Changes under {plain_len(thresholds.abs_mm)} count as tiny." if thresholds.abs_mm else ""
    if floor >= 0.0005:
        note += f" These files can't show changes under {plain_len(floor)}."
    return [f"- *{note.strip()}*"] if note.strip() else []


def _primary(findings: list[dict]) -> list[dict]:
    return [f for f in findings if not is_side_effect(f) and f.get("kind") != "retrim"]


# What a reader needs to hear about first: a named feature (hole, slot, boss, fillet...) before the
# part's overall size, and that before a bare surface. Within a rank, report_order (largest first).
_GENERAL_FEATURES = {"size": 1, "face": 2, "region": 2, "surface": 2, "added": 2, "removed": 2, None: 2}
HEADLINE_CHANGES = 2  # changes named in a headline; the rest are "+N more"


def _by_importance(primary: list[dict], floor: float, thresholds: Thresholds) -> list[dict]:
    def key(item):
        i, f = item
        tiny = _grade(f["magnitude_mm"], 0.0, floor, thresholds) != "changed"
        return tiny, _GENERAL_FEATURES.get(f.get("feature"), 0), i

    return [f for _, f in sorted(enumerate(primary), key=key)]


def _changes_headline(ordered: list[dict]) -> str:
    """'through hole at (50, 25) got wider: Ø8 → Ø10 mm; part got 30 mm longer in X (100 → 130 mm)',
    then '(+2 more)' past HEADLINE_CHANGES: every change is either named or counted, never dropped."""
    shown = ordered[:HEADLINE_CHANGES]
    if len(ordered) == 1:
        return plain_text(ordered[0])
    # Several changes: each one's main clause ("part got 30 mm longer in X (100 → 130 mm)"), not
    # its details ("; the +X end moved..."), so the "; " between changes stays unambiguous.
    text = "; ".join(plain_text(f).split("; ")[0] for f in shown)
    rest = len(ordered) - len(shown)
    return text + (f" (+{rest} more)" if rest else "")


def _change_lines(primary: list[dict], side_effects: list[dict]) -> list[str]:
    n = len(primary)
    lines = [f"- {n} change{'s' if n != 1 else ''}:"] if n else []
    for i, f in enumerate(primary[:MAX_LISTED_FINDINGS]):
        lines.append(f"  {i + 1}. {plain_text(f)}")
    if n > MAX_LISTED_FINDINGS:
        rest = n - MAX_LISTED_FINDINGS
        lines.append(f"  - …and {rest} more change{'s' if rest > 1 else ''}")
    if side_effects:
        k = len(side_effects)
        what = "; ".join(plain_text(f) for f in side_effects) if k <= 3 else \
            f"{k} surfaces, corners and edges that moved along with the changes above"
        lines.append(f"  - Side effects (not counted as changes): {what}")
    return lines


# A symmetric part: the files can't tell this move from a flip or another turn, so the detail says so
# (the headline keeps the simplest move, which is always one of the right answers).
_SYMMETRIC_LINE = ("- The part is symmetric: flipping it over or turning it another way gives exactly the same "
                   "file, so it may have been moved that way instead.")


def _motion_plain(motion: dict, floor: float = 0.0) -> str:
    """'part moved 10 mm in +X and 5 mm in +Y', 'part rotated 90° about Z',
    'part rotated 30° about Z around the point (50, 25)'."""
    from theseus.diff.plain import moved, where

    angle = motion.get("angle_deg", motion.get("rotation_deg")) or 0.0
    t = [0.0 if abs(v) <= max(floor, 1e-9) else v for v in motion.get("translation") or [0, 0, 0]]
    if angle:
        axis = motion.get("axis") or [0, 0, 1]
        text = f"part rotated {num(angle, decimals=3)}° about {_axis_text(axis)}"
        centre = motion.get("center")
        if centre is not None:
            # A turn about the origin needs no "around": only say where the axis is when it's elsewhere.
            point = where(centre, axis, step=max(floor, 0.01))
            if any(c not in "(0, )" for c in point):
                text += f" around the point {point}"
        if any(t):
            text += f", and moved {moved(t)}"
        return text
    return f"part moved {moved(t)}" if any(t) else "part repositioned"


def _mirror_plain(mirror: dict, floor: float = 0.0) -> str:
    name = _axis_text(mirror["normal"])
    if name in _PLANE_NAMES:
        offset = mirror["offset"] if abs(mirror["offset"]) > max(floor, 1e-9) else 0.0
        text = f"mirror image through {name.lower()} = {num(offset)}"
    else:
        text = "mirror image through a tilted plane"
    text += " (opposite hand)"
    if mirror.get("turn_deg"):
        text += f", then turned {num(mirror['turn_deg'], decimals=3)}°"
    slide = mirror.get("slide", [0.0, 0.0, 0.0])
    if any(abs(v) > max(floor, 1e-9) for v in slide):
        from theseus.diff.plain import moved

        text += f", then moved {moved(slide)}"
    return text


def _alignment_plain(alignment: dict, floor: float) -> str:
    if alignment.get("mirror"):
        return _mirror_plain(alignment["mirror"], floor)
    return _motion_plain(alignment, floor)


def _plain_section(path: str, old: dict | None, new: dict | None, thresholds: Thresholds, old_path: str | None,
                   precise: dict | None, warnings: list[dict]) -> Section | None:
    top = [f"- ⚠ {w['message']}" for w in warnings]
    units = next((w for w in warnings if w.get("code") == "units_mismatch"), None)

    glb = next((w for w in warnings if w.get("code") == "glb_scale"), None)
    notes = _mesh_notes(warnings)

    def lead(headline: str) -> str:
        if units:
            headline = _units_headline(units, old, new)
        elif glb:
            headline = _glb_headline(glb)  # sizes "as read" are 1000x off: no use listing them
        return headline + notes

    if old is None:
        size = f"{_size_text(new)}, volume {_volume_text(new['volume_mm3'])}"
        return Section(path, old_path, "new", " (new file)",
                       [*top, f"- Size: {_size_text(new)}", f"- Volume: {_volume_text(new['volume_mm3'])}",
                        f"- Solid bodies: {new['solid_count']}", *_warning_lines(new)],
                       headline=f"new file — {size}")
    if new is None:
        size = f"{_size_text(old)}, volume {_volume_text(old['volume_mm3'])}"
        return Section(path, old_path, "deleted", " (deleted)", [*top, f"- Was: {size}"],
                       headline=f"deleted — was {size}")

    floor = precise["floor_mm"] if precise else 0.0
    scale = max(max(abs(v) for v in old["bbox"]), max(abs(v) for v in new["bbox"]), 1.0)
    rows, tiny, vol_change = _plain_rows(old, new, thresholds, max(floor, scale * 1e-12))
    info = _plain_info(old, new)
    file_warnings = _warning_lines(new)
    volume = f" — volume {vol_change}" if vol_change else ""

    if precise is None:
        if not rows:
            return Section(path, old_path, "unchanged", " — no significant change",
                           [*top, *info, *[f"- {m}" for m in tiny], *file_warnings],
                           headline=lead("no significant change"))
        first = rows[0][2:]
        return Section(path, old_path, "changed", " (changed)", [*top, *rows, *info, *file_warnings],
                       headline=lead(first))

    findings = report_order(precise["findings"])
    primary = _primary(findings)
    side_effects = [f for f in findings if f not in primary]
    limit = _limit_note(precise, thresholds)

    rescaled = next((w for w in warnings if w.get("code") == "units_rescaled"), None)
    if units and rescaled:
        # The comparison is of the files with one rescaled to match. Sizes and volumes "as saved"
        # are 25.4x (or 1000x) apart by definition, so they're no change to list: say so once.
        rows = [f"- Size as saved: {_size_text(old)[:-3]} → {_size_text(new)} "
                f"(the same part once the units are fixed)" if precise["identical"] or precise.get("motion")
                else f"- Size as saved: {_size_text(old)[:-3]} → {_size_text(new)}"]
        changes = _change_lines(primary, side_effects)
        ordered = _by_importance(primary, floor, thresholds)
        if precise["identical"]:
            after = "but the shape is the same"
        elif precise.get("motion") and not precise["motion"].get("mirror"):
            after = f"but the shape is the same ({_motion_plain(precise['motion'], floor)})"
        elif primary:
            n = len(primary)
            after = f"after fixing that, {n} change{'s' if n != 1 else ''}: {_changes_headline(ordered)}"
        else:
            after = "but the shape is otherwise the same"
        return Section(path, old_path, "changed", " (changed)",
                       [*top, *rows, *changes, *info, *file_warnings, *limit],
                       headline=_units_headline(units, old, new, after) + notes,
                       largest_mm=max([precise["max_deviation_mm"]] + [f["magnitude_mm"] for f in primary]))

    if precise["identical"] and not rows:
        if precise["method"] == "byte-identical":
            headline = "identical (the files are the same)"
        elif _file_unit(old) and _file_unit(new) and _file_unit(old) != _file_unit(new):
            headline = f"identical (different units: {_file_unit(old)} vs {_file_unit(new)})"
        else:
            headline = "identical (re-export)"
        note = ["- The two files are exactly the same, byte for byte."] if precise["method"] == "byte-identical" else \
            ["- The files differ, but the shape is the same (saved again, or only metadata changed)."]
        return Section(path, old_path, "identical", " — identical", [*top, *note, *info, *file_warnings],
                       headline=lead(headline))

    motion = precise.get("motion")
    if motion and motion.get("mirror"):
        text = _mirror_plain(motion["mirror"], floor)
        return Section(path, old_path, "mirrored", " — mirrored",
                       [*top, f"- The new part is the {text.replace('mirror image', 'mirror image of the old one', 1)}; "
                              "its shape is otherwise identical.", *info, *file_warnings],
                       headline=lead(f"{text}; shape otherwise identical"))
    if motion:
        text = _motion_plain(motion, floor)
        return Section(path, old_path, "moved", " — moved",
                       [*top, f"- The whole {text}; its shape is unchanged.",
                        *([_SYMMETRIC_LINE] if motion.get("symmetric") else []), *info, *file_warnings],
                       headline=lead(f"{text}; shape unchanged"))

    measured = [f for f in findings if f.get("kind") != "retrim"]
    largest = max([precise["max_deviation_mm"]] + [f["magnitude_mm"] for f in primary or measured])
    changed = [f for f in primary if _grade(f["magnitude_mm"], 0.0, floor, thresholds) == "changed"]
    alignment = precise.get("alignment")
    lead_lines = []
    moved_first = ""
    if alignment:
        moved_first = _alignment_plain(alignment, floor)
        lead_lines = [f"- **First, the {moved_first}.** The changes below are measured after lining it back up."]
    changes = _change_lines(primary, side_effects)
    n = len(primary)
    ordered = _by_importance(primary, floor, thresholds)
    biggest = _changes_headline(ordered) if primary else (rows[0][2:] if rows else "")

    if rows or changed:
        summary = f"{n} change{'s' if n != 1 else ''} — {biggest}" if primary else biggest
        headline = f"{moved_first}; {summary}" if moved_first else summary
        return Section(path, old_path, "changed", " (changed)",
                       [*top, *lead_lines, *changes, *rows, *info, *file_warnings, *limit],
                       headline=lead(headline + volume), largest_mm=largest)

    if not measured and not alignment:
        return Section(path, old_path, "identical", " — identical",
                       [*top, "- Same shape: the CAD program just split its faces differently.", *info, *file_warnings],
                       headline=lead("same shape (the CAD program split its faces differently)"))

    if alignment and alignment.get("mirror"):
        return Section(path, old_path, "mirrored", " — mirrored",
                       [*top, *lead_lines, *changes, *info, *file_warnings, *limit],
                       headline=lead(f"{moved_first}; otherwise within {plain_len(largest)}"), largest_mm=largest)

    what = f"{biggest} " if biggest else ""
    return Section(path, old_path, "micro", " — tiny change",
                   [*top, *lead_lines, *changes, *info, *file_warnings, *limit],
                   headline=lead(f"tiny change only: {what}(under {plain_len(thresholds.abs_mm)})"
                                 if thresholds.abs_mm else f"tiny change only: {what}".strip()), largest_mm=largest)


_PART_KINDS = ("moved", "renamed", "replaced", "added", "removed")
MAX_LISTED_PART_CHANGES = 25  # an assembly lists more than a part: each line is a whole part
MAX_CHANGES_PER_PART = 3


_PLACE = re.compile(r" \([^()]*(?:\([^()]*\)[^()]*)*\)$")  # a trailing "(20 × 20 × 5 mm at (1, 2, 3))"
_PER_AXIS = re.compile(r" \([+-][\d.]+ [XYZ](?:, [+-][\d.]+ [XYZ])*\)")  # " (+121.83 X, +177.94 Y, -290.47 Z)"


def _part_headline(f: dict, only: bool) -> str:
    """One change to a part, short enough for a headline: 'Shell and 3 other parts moved 362 mm
    and turned 180° about Y together', 'Base Plate added' — the details stay in the list below.
    only: it's the file's one change, so it's told whole."""
    text = plain_text(f)
    if only and not (f.get("part") or "").endswith(" parts"):  # a group's names belong in the list
        return text
    if f.get("kind") in ("added", "removed", "replaced", "moved"):
        text = _PLACE.sub("", text)  # where it is, or which parts moved together
    return _PER_AXIS.sub("", text).split("; ")[0]


def _assembly_section(path: str, old: dict, new: dict, thresholds: Thresholds, old_path: str | None,
                      precise: dict, warnings: list[dict], technical: bool) -> Section:
    """Two assemblies compared part by part (theseus.diff.assembly): the part summary leads
    ("53 parts: 1 edited, 1 moved; 51 unchanged"), then what happened to each changed part."""
    text = (lambda f: f["what"]) if technical else plain_text  # noqa: E731
    summary = precise["assembly"]["summary"]
    floor = precise["floor_mm"]
    findings = report_order(precise["findings"])
    primary = _primary(findings)
    side_effects = [f for f in findings if f not in primary]
    part_level = [f for f in primary if f.get("kind") in _PART_KINDS]
    edits = [f for f in primary if f.get("kind") not in _PART_KINDS]
    real_edits = [f for f in edits if _grade(f["magnitude_mm"], 0.0, floor, thresholds) == "changed"]
    # What a reviewer needs first: parts that appeared, went or moved, then the real edits, then tiny ones.
    ordered = part_level + real_edits + [f for f in edits if f not in real_edits]

    # A part with many face changes gets its biggest few listed and the rest counted, so one
    # reworked part can't crowd every other part out of the list.
    listed, hidden, per_part = [], {}, {}
    for f in ordered:
        part = f.get("part")
        if part and f.get("kind") not in _PART_KINDS:
            per_part[part] = per_part.get(part, 0) + 1
            if per_part[part] > MAX_CHANGES_PER_PART:
                hidden[part] = hidden.get(part, 0) + 1
                continue
        listed.append(text(f))
    listed += [f"{part}: …and {k} more change{'s' if k > 1 else ''} to this part" for part, k in hidden.items()]

    lines = [f"- ⚠ {w['message']}" for w in warnings] + [f"- **{summary}**"]
    if ordered:
        lines.append(f"- {len(ordered)} change{'s' if len(ordered) != 1 else ''}:")
        for i, line in enumerate(listed[:MAX_LISTED_PART_CHANGES]):
            lines.append(f"  {i + 1}. {line}")
        if len(listed) > MAX_LISTED_PART_CHANGES:
            rest = len(listed) - MAX_LISTED_PART_CHANGES
            lines.append(f"  - …and {rest} more line{'s' if rest > 1 else ''}")
    if side_effects:
        lines.append(f"  - Side effects (not counted as changes): {len(side_effects)} surfaces, corners and edges "
                     "that moved along with the changes above")
    lines += _info_lines(old, new) if technical else _plain_info(old, new)
    lines += _warning_lines(new)
    lines += _limit_note(precise, thresholds)

    if part_level or real_edits or precise["assembly"].get("renamed"):
        status = "changed"
        if technical:
            first = "; ".join(f["what"] for f in ordered[:2])
        else:  # the counts say how much changed; one short example says what kind of change
            first = _part_headline(ordered[0], len(ordered) == 1) if ordered else ""
            if len(first) > 90:
                first = first[:89].rstrip() + "…"
        headline = f"{summary} — {first}" if first else summary
    else:
        status = "micro"
        headline = f"{summary} (tiny changes only)"
    largest = max([precise["max_deviation_mm"]] + [f["magnitude_mm"] for f in primary])
    return Section(path, old_path, status, " (changed)" if status == "changed" else " — tiny change", lines,
                   headline=headline, largest_mm=largest)


def file_section(
    path: str,
    old: dict | None,
    new: dict | None,
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    old_path: str | None = None,
    precise: dict | None = None,
    technical: bool = False,
    warnings: list | None = None,
) -> Section | None:
    """Classify one file's change and build its report section (None if neither version exists).

    precise: theseus.diff.PreciseDiff.to_dict() for the two versions, when available. Without
    it only aggregate metrics are compared, and small differences are listed as notes under
    "no significant change".
    technical: the face-level wording ("plane y = 23.000 → 21.500 — -1.500 mm") instead of the
    plain one ("slot got 3 mm narrower (46 → 43 mm)").
    warnings: analyze_pair's result["warnings"] ({code, message, ...}), shown first.
    """
    if old is None and new is None:
        return None
    warnings = _warning_dicts(warnings if warnings is not None else (precise or {}).get("warnings"))
    if old is not None and new is not None and precise and precise.get("assembly") and not precise["identical"] \
            and not any(w.get("code") in ("units_mismatch", "glb_scale") for w in warnings):
        return _assembly_section(path, old, new, thresholds, old_path, precise, warnings, technical)
    if not technical:
        return _plain_section(path, old, new, thresholds, old_path, precise, warnings)
    section = _technical_section(path, old, new, thresholds, old_path, precise)
    if section is not None and warnings:
        section.lines = [f"- ⚠ {w['message']}" for w in warnings] + section.lines
        units = next((w for w in warnings if w.get("code") == "units_mismatch"), None)
        if units:
            section.headline = f"{_units_headline(units, old, new)}; as compared: {section.headline}"
    return section


def plain_summary(analysis: dict, sensitivity: str = "engineering", technical: bool = False) -> str:
    """The one-line headline for analyze_pair's result, e.g.
    "1 change — slot got 3 mm narrower (46 → 43 mm) — volume +4.0%"."""
    if analysis.get("old") is None and analysis.get("new") is None:
        return ""
    section = file_section("", analysis.get("old"), analysis.get("new"), thresholds_for(sensitivity),
                           precise=analysis.get("precise"), technical=technical, warnings=analysis.get("warnings"))
    return section.headline if section else ""


def diff_one_file(
    path: str,
    old: dict | None,
    new: dict | None,
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    old_path: str | None = None,
    precise: dict | None = None,
    technical: bool = False,
) -> str:
    """Return a markdown section describing the change to a single file (see file_section)."""
    section = file_section(path, old, new, thresholds, old_path, precise, technical)
    return section.markdown() if section else ""


# Order of files in the summary: what needs a reviewer's eyes first.
_STATUS_ORDER = ["changed", "mirrored", "moved", "new", "deleted", "micro", "unchanged", "identical"]
_STATUS_LABEL = {"changed": "**changed**", "mirrored": "**mirrored**", "moved": "moved", "new": "new", "deleted": "deleted",
                 "micro": "micro-change", "unchanged": "no significant change", "identical": "identical"}
PLAIN_STATUS_LABEL = {"changed": "**changed**", "mirrored": "**mirrored**", "moved": "moved", "new": "new file",
                      "deleted": "deleted", "micro": "tiny change", "unchanged": "no significant change",
                      "identical": "identical"}
_OPEN = {"changed", "mirrored", "moved", "new", "deleted"}  # sections expanded by default
_HEADLINE_CHARS = 110


def table_headline(s: Section) -> str:
    """The headline next to the status label, without saying the label twice ("new file | new file — …")."""
    label = PLAIN_STATUS_LABEL[s.status].strip("*")
    text = s.headline
    for word in dict.fromkeys((label, s.status)):
        # Only a whole leading label ("tiny change only: x" -> "x", "identical (re-export)" stays):
        # never leave half of it behind ("only: x").
        m = re.match(re.escape(word) + r"(?: only)?(?:\s*[—:;]\s*|$)", text)
        if m:
            text = text[m.end():]
            break
    return text or "—"


def _cell(text: str) -> str:
    text = text if len(text) <= _HEADLINE_CHARS else text[: _HEADLINE_CHARS - 1] + "…"
    return text.replace("|", "\\|").replace("\n", " ")


def _image_block(images: dict[str, str], technical: bool = True) -> list[str]:
    diff_label = "Difference" if technical else "What changed"
    shown = [(label, images[key]) for key, label in (("before", "Before"), ("after", "After"), ("diff", diff_label))
             if key in images]
    if not shown:
        return []
    lines = ["", "| " + " | ".join(label for label, _ in shown) + " |",
             "|" + ":-:|" * len(shown),
             "| " + " | ".join(f"[![{label}]({url})]({url})" for label, url in shown) + " |", ""]
    names = (("views", "standard views"), ("viewer", "interactive 3D viewer")) if technical else \
        (("views", "more views"), ("viewer", "rotate it in 3D"))
    extras = [f"[{label}]({images[key]})" for key, label in names if key in images]
    if extras:
        lines += ["Also: " + " · ".join(extras), ""]
    return lines


def build_report(
    results: dict[str, tuple],
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    renamed_from: dict[str, str] | None = None,
    images: dict[str, dict[str, str]] | None = None,
    footer: str | None = None,
    technical: bool = False,
) -> str:
    """results: path -> (old_metrics_or_None, new_metrics_or_None[, precise_or_None[, warnings]]).
    renamed_from: new path -> old path, for files renamed in this change.
    images: path -> {"before"/"after"/"diff"/"views"/"viewer": URL or relative path}.
    footer: a closing note (e.g. where to download images that couldn't be shown inline).
    technical: today's face-level wording instead of the plain one."""
    renamed_from = renamed_from or {}
    images = images or {}
    sections = [file_section(path, value[0], value[1], thresholds, renamed_from.get(path),
                             value[2] if len(value) > 2 else None, technical,
                             value[3] if len(value) > 3 else None)
                for path, value in results.items()]
    sections = sorted((s for s in sections if s), key=lambda s: _STATUS_ORDER.index(s.status))

    out = [REPORT_MARKER, "## theseus report", ""]
    if not sections:
        out.append("No CAD file changes to report." if technical else "No CAD files changed.")
    elif technical:
        out += ["| File | Result | Largest difference | What changed |", "|---|---|---|---|"]
        for s in sections:
            largest = fmt_len(s.largest_mm) if s.largest_mm else "—"
            out.append(f"| `{_cell(s.path)}` | {_STATUS_LABEL[s.status]} | {largest} | {_cell(s.headline)} |")
    else:
        out += ["| File | Result | What changed |", "|---|---|---|"]
        for s in sections:
            out.append(f"| `{_cell(s.path)}` | {PLAIN_STATUS_LABEL[s.status]} | {_cell(table_headline(s))} |")
    for s in sections:
        out += ["", f"<details{' open' if s.status in _OPEN else ''}>",
                f"<summary>{s.heading(html_names=True)}</summary>", "",
                *_image_block(images.get(s.path, {}), technical), *s.lines, "", "</details>"]
    if footer:
        out += ["", footer]
    return "\n".join(out) + "\n"
