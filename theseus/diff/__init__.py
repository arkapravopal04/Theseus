"""Precise geometric comparison: find the smallest real difference between two versions of a
part, say where it is, and state the detection limit below which a difference can't be told
apart from numerical noise.

Aggregate metrics are blunt — a hole moving 0.5 mm sideways changes neither volume nor
bounding box — so this compares the geometry itself:
  - exact B-rep vs exact B-rep (theseus.diff.brep): every face matched by surface type and
    analytic parameters (plane offset, cylinder radius and axis, ...), every vertex matched by
    position, free-form faces measured by projecting onto the other surface.
  - anything involving a mesh (theseus.diff.surface): per-vertex deltas when both meshes share
    connectivity, otherwise the surface deviation between them in both directions.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field

from theseus.model import Model

MAX_FINDINGS = 200  # kept in the result; the report shows fewer
# A whole part lined up differently by less than this is floating-point noise from re-exporting
# (a model re-centred by 1 nm), not a move anybody made: the shape is reported identical.
RIGID_NOISE_MM = 1e-5


@dataclass
class Finding:
    what: str  # human-readable, e.g. "cylinder Ø8.0000 → Ø8.0040 along Z at (20.000, 10.000)"
    magnitude_mm: float  # how far the geometry moved, for deciding how loudly to report it
    at: tuple[float, float, float] | None = None
    # "surface" (a face's own geometry changed), "added"/"removed" (a face appeared/went),
    # "region" (a mesh area that deviates), or a summary: "retrim", "vertices".
    kind: str = "surface"
    # Plain language (the default wording on every surface): "slot got 3 mm narrower (46 → 43 mm)".
    # `what` above stays the technical wording (--technical / technical=True).
    plain: str = ""
    # What the change is to, in an engineer's words: hole | slot | size | boss | pocket | fillet |
    # chamfer | wall | step | face | region | vertices | None.
    feature: str | None = None
    # A consequence of another finding (corners dragged along, neighbouring faces re-trimmed): never a
    # change in its own right, never the headline, never graded "changed".
    side_effect: bool = False
    # Assemblies: the part this finding is about, as the report names it ("Bracket:1").
    part: str | None = None


SUMMARY_KINDS = ("vertices", "retrim")


def is_side_effect(f: dict) -> bool:
    return bool(f.get("side_effect"))


def plain_text(f: dict) -> str:
    """A finding's plain wording (its technical one when it has none)."""
    return f.get("plain") or f["what"]


def report_order(findings: list[dict]) -> list[dict]:
    """The order findings are listed, numbered and headlined in: changes to faces and regions
    first, largest first; then the summaries (vertex counts, re-trimmed faces). A resized hole
    is what a reviewer needs to read first, even when the corner vertices it drags along moved
    further."""
    return sorted(findings, key=lambda f: (f.get("kind") in SUMMARY_KINDS or bool(f.get("side_effect")),
                                           -f["magnitude_mm"]))


@dataclass
class PreciseDiff:
    method: str  # what was compared, e.g. "exact B-rep", "mesh vertices", "surface deviation"
    floor_mm: float  # detection limit: differences at or below this are indistinguishable from noise
    floor_note: str  # where the limit comes from
    identical: bool
    max_deviation_mm: float = 0.0
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        # The cap applies to the individual changes: the summaries speak for all of them.
        ordered = report_order(d["findings"])
        d["findings"] = [f for f in ordered if f.get("kind") not in SUMMARY_KINDS][:MAX_FINDINGS] + \
            [f for f in ordered if f.get("kind") in SUMMARY_KINDS]
        return d


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rigid_noise(old: Model, new: Model, result: PreciseDiff) -> bool:
    """Whether every difference is the whole part shifted (or turned) rigidly by less than
    RIGID_NOISE_MM. A local edit that small still counts: only a rigid offset of everything is noise."""
    import numpy as np
    from scipy.spatial import cKDTree

    from theseus.diff.brep import KERNEL_PRECISION_MM, _vertices
    from theseus.diff.motion import _kabsch

    if any(n.startswith("topology") for n in result.notes):
        return False
    if max((f.magnitude_mm for f in result.findings), default=0.0) > RIGID_NOISE_MM:
        return False
    src, dst = _vertices(old.shape)[0], _vertices(new.shape)[0]
    if len(src) != len(dst) or len(src) < 3:
        return False
    dist, idx = cKDTree(dst).query(src)
    if float(dist.max()) > RIGID_NOISE_MM or len(set(idx.tolist())) != len(idx):
        return False
    rot, t = _kabsch(src, dst[idx])
    residual = float(np.linalg.norm(src @ rot.T + t - dst[idx], axis=1).max())
    return residual <= 2 * max(result.floor_mm, KERNEL_PRECISION_MM)


def precise_diff(old: Model, new: Model, coarse: bool = False) -> PreciseDiff:
    """coarse: a quick first look at two B-reps, not fit to report (see compare_breps)."""
    if _sha256(old.path) == _sha256(new.path):
        return PreciseDiff("byte-identical", 0.0, "the files are byte-for-byte identical", True)

    if old.kind == "brep" and new.kind == "brep":
        from theseus.diff.brep import compare_breps

        result = compare_breps(old, new, coarse=coarse)
        if not result.identical and _rigid_noise(old, new, result):
            shift = result.max_deviation_mm
            result = PreciseDiff(result.method, result.floor_mm, result.floor_note, True, notes=[
                f"the whole part sits up to {shift * 1e6:.3g} nm away from where it was: floating-point noise "
                f"from re-exporting, not a move (anything under {RIGID_NOISE_MM * 1e6:.0f} nm is)"])
    else:
        from theseus.diff.surface import compare_surfaces

        result = compare_surfaces(old, new)
    if result.identical:
        result.notes.insert(0, "file contents differ but the geometry is identical (re-export or metadata change)")
    return result
