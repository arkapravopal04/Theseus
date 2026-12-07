"""What the MCP tools return: a JSON payload for an agent to check, and markdown for it to read.

Built from the same analysis as every other theseus report, so an agent and a person looking at
the same change see the same verdict. Lengths are always in mm.
"""

from __future__ import annotations

import collections
import math
import os

from theseus.compare import _dims, _grade, file_section, thresholds_for
from theseus.diff import report_order
from theseus.engine import SCHEMA_VERSION
from theseus.fmt import fmt_len
from theseus.metrics import compute_metrics
from theseus.textconv import fingerprint, load

MAX_FACE_LINES = 100


# --- inspect_cad ------------------------------------------------------------------------------


def _brep_features(model) -> tuple[dict, list[dict], list[dict]]:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS

    from theseus.diff.brep import _describe_face, _in_bodies, _unique
    from theseus.diff.features import find_fillets, find_holes

    faces = [_describe_face(TopoDS.Face(f))
             for f in _in_bodies(model.shape, TopAbs_FACE) or _unique(model.shape, TopAbs_FACE)]
    counted = collections.Counter(f.describe(3) for f in faces)
    lines = [f"{n}× {text}" if n > 1 else text for text, n in sorted(counted.items())]
    faces_info = {
        "total": len(faces),
        "by_type": dict(sorted(collections.Counter(f.type for f in faces).items())),
        "summary": lines[:MAX_FACE_LINES],
        "truncated": len(lines) > MAX_FACE_LINES,
    }
    holes = find_holes(faces, model.shape)
    fillets = find_fillets(faces, model.shape, holes)
    return (
        faces_info,
        [{
            "kind": h.kind,
            "diameter_mm": float(h.diameter),
            "axis": [float(v) for v in h.axis],
            "at_mm": [float(v) for v in h.centre],
            "depth_mm": None if h.depth is None else float(h.depth),
            "counterbore": {"diameter_mm": float(h.cbore[0]), "depth_mm": float(h.cbore[1])} if h.cbore else None,
            "countersink_deg": None if h.csink_deg is None else float(h.csink_deg),
            "stepped_mm": [float(d) for d in h.stepped],
            "description": h.describe(3),
        } for h in holes],
        [{
            "radius_mm": float(fl.radius),
            "at_mm": [float(v) for v in fl.centre],
            "face_count": len(fl.faces),
            "description": fl.describe(3),
        } for fl in fillets],
    )


def inspect_file(path: str, units: str | None = None) -> dict:
    model = load(path, units)
    m = compute_metrics(model)
    lo, hi = [float(v) for v in m["bbox"][:3]], [float(v) for v in m["bbox"][3:]]
    if model.kind == "brep":
        faces, holes, fillets = _brep_features(model)
        mesh = None
    else:
        faces, holes, fillets = None, [], []
        mesh = {"triangles": int(len(model.mesh.faces)), "vertices": int(len(model.mesh.vertices)),
                "watertight": bool(model.mesh.is_watertight), "fingerprint": fingerprint(model.mesh)}
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": True,
        "path": os.path.abspath(path),
        "format": m["format"],
        "kind": m["kind"],
        "units": "mm",
        "units_note": m["units_note"],
        "size_mm": [b - a for a, b in zip(lo, hi)],
        "bbox_mm": {"min": lo, "max": hi},
        "volume_mm3": None if m["volume_mm3"] is None else float(m["volume_mm3"]),
        "surface_area_mm2": None if m["area_mm2"] is None else float(m["area_mm2"]),
        "center_of_mass_mm": None if m["com"] is None else [float(c) for c in m["com"]],
        "solids": int(m["solid_count"]),
        "open_bodies": int(m["open_bodies"]),
        "valid": m["valid"],
        "faces": faces,
        "holes": holes,
        "fillets": fillets,
        "mesh": mesh,
        "warnings": list(m["warnings"]),
    }


def inspect_markdown(d: dict) -> str:
    sx, sy, sz = d["size_mm"]
    lo = ", ".join(f"{v:.3f}" for v in d["bbox_mm"]["min"])
    hi = ", ".join(f"{v:.3f}" for v in d["bbox_mm"]["max"])
    vol = "n/a" if d["volume_mm3"] is None else f"{d['volume_mm3']:.3f} mm³"
    area = "n/a" if d["surface_area_mm2"] is None else f"{d['surface_area_mm2']:.3f} mm²"
    valid = "" if d["valid"] is None else f"; valid: {'yes' if d['valid'] else 'NO'}"
    lines = [
        f"### `{os.path.basename(d['path'])}` ({d['format'].upper()}, "
        f"{'exact B-rep' if d['kind'] == 'brep' else 'triangle mesh'})",
        f"- Units: {d['units_note'] or 'mm'} (reported in mm)",
        f"- Size: {sx:.3f} × {sy:.3f} × {sz:.3f} mm (bbox `({lo})` to `({hi})`)",
        f"- Volume: {vol}; Surface area: {area}",
        f"- Solids: {d['solids']}; Open bodies: {d['open_bodies']}{valid}",
    ]
    for label, items in (("Holes", d["holes"]), ("Fillets", d["fillets"])):
        if items:
            lines.append(f"- {label} ({len(items)}):")
            lines += [f"  - {item['description']}" for item in items]
    if d["faces"] is not None:
        counts = ", ".join(f"{n} {t}" for t, n in d["faces"]["by_type"].items())
        lines.append(f"- Faces ({d['faces']['total']} total: {counts or 'none'}):")
        lines += [f"  - {entry}" for entry in d["faces"]["summary"]]
        if d["faces"]["truncated"]:
            lines.append(f"  - … (first {MAX_FACE_LINES} shown)")
    elif d["mesh"] is not None:
        mesh = d["mesh"]
        lines.append(f"- Mesh: {mesh['triangles']} triangles, {mesh['vertices']} vertices, "
                     f"watertight: {'yes' if mesh['watertight'] else 'no'}, fingerprint: `{mesh['fingerprint']}`")
    lines += [f"- Warning: {w}" for w in d["warnings"]]
    return "\n".join(lines)


# --- diff_cad and render_cad_diff -------------------------------------------------------------


def _verdict(old_path: str, new_path: str, analysis: dict, sensitivity: str):
    """The report section for this change, as every other theseus report shows it."""
    section = file_section(os.path.basename(new_path), analysis["old"], analysis["new"], thresholds_for(sensitivity),
                           precise=analysis.get("precise"))
    head = {
        "schema_version": SCHEMA_VERSION,
        "ok": True,
        "old_path": os.path.abspath(old_path),
        "new_path": os.path.abspath(new_path),
        "verdict": section.status,
        "headline": section.headline,
        "largest_deviation_mm": float(section.largest_mm or 0.0),
        "units": "mm",
    }
    return section, head


def _warnings(analysis: dict) -> list[str]:
    found = [*analysis["old"].get("warnings", []), *analysis["new"].get("warnings", [])]
    if analysis.get("precise_error"):
        found.append(f"{analysis['precise_error']} — showing metrics only")
    return list(dict.fromkeys(w for w in found if w))


def _metrics(m: dict) -> dict:
    return {
        "format": m["format"],
        "kind": m["kind"],
        "volume_mm3": m["volume_mm3"],
        "surface_area_mm2": m["area_mm2"],
        "size_mm": [float(d) for d in _dims(m)],
        "center_of_mass_mm": None if m.get("com") is None else [float(c) for c in m["com"]],
        "solids": m["solid_count"],
        "open_bodies": m["open_bodies"],
        "valid": m["valid"],
    }


def diff_payload(old_path: str, new_path: str, analysis: dict, sensitivity: str = "engineering") -> tuple[dict, str]:
    """(JSON, markdown) for diff_cad, from theseus.analyze.analyze_pair's result."""
    section, payload = _verdict(old_path, new_path, analysis, sensitivity)
    thresholds = thresholds_for(sensitivity)
    old_m, new_m, precise = analysis["old"], analysis["new"], analysis.get("precise")

    findings = []
    for f in report_order(precise["findings"]) if precise else []:
        mag = float(f["magnitude_mm"])
        kind = f.get("kind", "surface")
        grade = _grade(mag, 0.0, precise["floor_mm"], thresholds)
        findings.append({
            "what": f["what"],
            "where": None if f.get("at") is None else [float(c) for c in f["at"]],
            "how_much_mm": mag,
            "how_much": fmt_len(mag),
            "kind": kind,
            "severity": "info" if kind == "retrim" or grade is None else grade,
        })

    vol_old, vol_new = old_m.get("volume_mm3"), new_m.get("volume_mm3")
    vol_delta = None if vol_old is None or vol_new is None else vol_new - vol_old
    com_old, com_new = old_m.get("com"), new_m.get("com")
    payload.update({
        "units_note": {"old": old_m.get("units_note", ""), "new": new_m.get("units_note", "")},
        "sensitivity": sensitivity,
        "thresholds": {"abs_mm": thresholds.abs_mm, "rel": thresholds.rel},
        "method": precise["method"] if precise else "metrics-only",
        "detection_limit_mm": float(precise["floor_mm"]) if precise else 0.0,
        "detection_limit_note": precise["floor_note"] if precise else "aggregate metrics only",
        "motion": precise.get("motion") if precise else None,
        "alignment": precise.get("alignment") if precise else None,
        "metrics": {
            "old": _metrics(old_m),
            "new": _metrics(new_m),
            "delta": {
                "volume_mm3": None if vol_delta is None else float(vol_delta),
                "volume_pct": float(vol_delta / vol_old * 100.0) if vol_delta is not None and vol_old else None,
                "size_mm": [float(n - o) for o, n in zip(_dims(old_m), _dims(new_m))],
                "center_of_mass_shift_mm": None if com_old is None or com_new is None
                else float(math.dist(com_old, com_new)),
                "solids": new_m["solid_count"] - old_m["solid_count"],
            },
        },
        "findings_count": len(findings),
        "findings": findings,
        "notes": list(precise.get("notes", [])) if precise else [],
        "warnings": _warnings(analysis),
    })
    return payload, section.markdown()


IMAGE_LABELS = {"before": "Before", "after": "After", "diff": "Difference", "views": "Standard views",
                "viewer": "Interactive 3D viewer"}


def render_payload(old_path: str, new_path: str, analysis: dict, out_dir: str, images: dict[str, str],
                   inline: list[str]) -> tuple[dict, str]:
    """(JSON, markdown) for render_cad_diff. `inline` are the image kinds sent back as pictures."""
    _, payload = _verdict(old_path, new_path, analysis, "engineering")
    out_dir = os.path.abspath(out_dir)
    paths = {k: os.path.join(out_dir, v) for k, v in images.items()}
    inline = [k for k in inline if k in paths]
    payload.update(out_dir=out_dir, images=paths, inline_images=inline, warnings=_warnings(analysis))

    lines = [
        f"### Rendered diff: `{os.path.basename(old_path)}` → `{os.path.basename(new_path)}` ({payload['verdict']})",
        f"- Headline: {payload['headline'] or payload['verdict']}",
        f"- Largest deviation: {fmt_len(payload['largest_deviation_mm'])}",
    ]
    if inline:
        lines.append(f"- Inline images (in order): {', '.join(IMAGE_LABELS.get(k, k) for k in inline)}")
    lines += [f"- {IMAGE_LABELS.get(k, k)}: `{p}`" for k, p in paths.items()]
    lines += [f"- Warning: {w}" for w in payload["warnings"]]
    return payload, "\n".join(lines)
