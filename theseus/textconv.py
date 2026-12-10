"""`theseus textconv FILE`: a CAD file as stable, line-by-line text, for `git diff`.

Git can show any binary file as text through a "textconv" driver (`theseus setup git` installs
this one). The summary is built so that a real design change shows up as a changed line: the
headline numbers, the holes and fillets, then every face as its surface type and dimensions, sorted
and counted, printed to 3 decimals (1 µm) with no float noise. A 4 µm larger hole is one line
changing from Ø8.000 to Ø8.004; a re-export of the same geometry changes nothing.
"""

from __future__ import annotations

import collections
import hashlib
import os
import re
import tempfile

import numpy as np

import theseus
from theseus.fmt import num
from theseus.gitops import LFS_POINTER_PREFIX, _resolve_lfs
from theseus.load import LoadError, load_model
from theseus.metrics import compute_metrics

_TRAILING = re.compile(r"(\.\d*?[1-9])0+(?![\d])")
_WHOLE = re.compile(r"(\d)\.0+(?![\d])")
_NEG_ZERO = re.compile(r"-(0\.0+)(?!\d*[1-9])")

_DECIMALS = 3  # 1 µm: a real change still changes a line, float noise doesn't
_FINGERPRINT_DECIMALS = 6


def _n(v: float) -> str:
    """A number for the text: 3 decimals at most, trailing zeros dropped, never "-0"."""
    return num(v, decimals=_DECIMALS)


def _point(p) -> str:
    return "(" + ", ".join(_n(v) for v in p) + ")"


def _tidy(text: str) -> str:
    """'plane x = -0.000' -> 'plane x = 0', 'Ø8.000' -> 'Ø8', '21.500' -> '21.5'."""
    text = _NEG_ZERO.sub(r"\1", text)
    text = _TRAILING.sub(r"\1", text)
    return _WHOLE.sub(r"\1", text)


def _face_lines(faces) -> list[str]:
    counts = collections.Counter(_tidy(f.describe(_DECIMALS)) for f in faces)
    return [f"  {count}× {text}" if count > 1 else f"  {text}" for text, count in sorted(counts.items())]


def _feature_lines(faces, shape) -> list[str]:
    """Holes and fillets first: in `git diff` the change then reads as "through hole Ø8 → Ø10", not as faces."""
    from theseus.diff.brep import _axis_name
    from theseus.diff.features import find_fillets, find_holes
    from theseus.diff.plain import where

    lines = []
    try:
        holes = find_holes(faces, shape)
        fillets = find_fillets(faces, shape, holes)
    except Exception:  # noqa: BLE001 — the face list below still says it all
        return []
    if holes:
        lines.append(f"holes: {len(holes)}")
        entries = []
        for h in holes:
            axis = h.axis if _axis_name(h.axis) else None
            text = f"  {h.kind} Ø{_n(h.diameter)} at {where(h.origin if axis is not None else h.centre, axis)}"
            if h.depth is not None:
                text += f", {_n(h.depth)} deep"
            if h.cbore:
                text += f", counterbore Ø{_n(h.cbore[0])} × {_n(h.cbore[1])} deep"
            entries.append(text)
        lines += sorted(entries)
    if fillets:
        radii = collections.Counter(_n(f.radius) for f in fillets)
        lines.append(f"fillets: {len(fillets)} (" + ", ".join(f"R{r} × {c}" for r, c in sorted(radii.items())) + ")")
    return lines


def fingerprint(mesh) -> str:
    """Vertex positions rounded to 1 nm, order-independent: any moved vertex changes it."""
    rounded = np.round(np.asarray(mesh.vertices, dtype=float), _FINGERPRINT_DECIMALS)
    return hashlib.sha256(np.unique(rounded, axis=0).tobytes()).hexdigest()[:16]


def _mesh_lines(mesh) -> list[str]:
    return [f"  triangles: {len(mesh.faces)}, vertices: {len(mesh.vertices)} (fingerprint {fingerprint(mesh)})"]


def _mm(value, unit: str = "mm") -> str:
    return "n/a" if value is None else f"{_n(value)} {unit}"


def load(path: str, units: str | None = None):
    """Load the file; a Git LFS pointer (what git hands textconv for an LFS-stored blob) is
    swapped for the real content first."""
    with open(path, "rb") as f:
        head = f.read(len(LFS_POINTER_PREFIX))
    if head != LFS_POINTER_PREFIX:
        return load_model(path, units)
    with open(path, "rb") as f:
        content = _resolve_lfs(f.read(), os.path.basename(path))
    with tempfile.TemporaryDirectory() as tmp:
        real = os.path.join(tmp, os.path.basename(path))
        with open(real, "wb") as f:
            f.write(content)
        return load_model(real, units)


def summary(path: str) -> str:
    name = os.path.basename(path)
    if not os.path.exists(path):
        return f"theseus: can't find {name}. Check the spelling and the folder.\n"
    try:
        model = load(path)
    except LoadError as e:
        reason = str(e).replace(path, name)
        return f"theseus: can't read {name} as CAD: {reason}\n"
    except OSError as e:  # a folder, no permission...: the plain reason, not "[Errno 13] ..."
        why = "it's a folder, not a file" if os.path.isdir(path) else (e.strerror or str(e)).rstrip(".").lower()
        return f"theseus: can't read {name}: {why}.\n"
    m = compute_metrics(model)
    lo, hi = m["bbox"][:3], m["bbox"][3:]
    size = " × ".join(_n(b - a) for a, b in zip(lo, hi))
    kind = "solid model" if m["kind"] == "brep" else "triangle mesh"
    valid = "" if m["valid"] is None else ("; no errors found" if m["valid"] else "; HAS GEOMETRY ERRORS")
    lines = [
        f"theseus {theseus.__version__} summary",
        f"format: {m['format'].upper()} ({kind}); {m['units_note']}",
        f"size: {size} mm",
        f"volume: {_mm(m['volume_mm3'], 'mm³')}",
        f"surface area: {_mm(m['area_mm2'], 'mm²')}",
        f"bounding box: {_point(lo)} to {_point(hi)} mm",
        f"solids: {m['solid_count']}; open bodies: {m['open_bodies']}{valid}",
        *[f"warning: {w}" for w in m["warnings"]],
    ]
    if model.kind == "brep":
        from OCP.TopAbs import TopAbs_FACE
        from OCP.TopoDS import TopoDS

        from theseus.diff.brep import _describe_face, _in_bodies

        faces = [_describe_face(TopoDS.Face(f)) for f in _in_bodies(model.shape, TopAbs_FACE)]
        lines += [*_feature_lines(faces, model.shape), "faces:", *_face_lines(faces)]
    else:
        lines += ["mesh:", *_mesh_lines(model.mesh)]
    lines.append(f"centre of mass: {'n/a' if m['com'] is None else _point(m['com']) + ' mm'}")
    return "\n".join(lines) + "\n"
