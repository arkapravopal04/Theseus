"""Exact comparison of two B-rep shapes, face by face and vertex by vertex.

Each face is reduced to its surface type and analytic parameters (a plane's normal and offset,
a cylinder's axis and radius, ...) plus its area and centroid. Faces are matched old-to-new
by type and position; a matched pair whose surface parameters differ is a change *to that
surface* ("plane x = 200.000 → 200.190"); a pair with the same surface but a different
boundary was re-trimmed by a neighbouring change; unmatched faces were added or removed.
Vertices are matched by position as a safety net, within each vertex's own tolerance.

The detection limit is the coarsest of: the kernel's confusion tolerance, the precision the
file declares (STEP UNCERTAINTY_MEASURE_WITH_UNIT), and the precision its numbers were
written with (an exporter printing 6 significant digits can't record changes smaller than
that).
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GeomAbs import (
    GeomAbs_Cone,
    GeomAbs_Cylinder,
    GeomAbs_Plane,
    GeomAbs_Line,
    GeomAbs_Sphere,
    GeomAbs_SurfaceOfRevolution,
    GeomAbs_Torus,
)
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.gp import gp_Pnt
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID, TopAbs_VERTEX
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Shape
from OCP.OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeMap

from theseus.diff import Finding, PreciseDiff
from theseus.fmt import decimals_for, fmt_len, fmt_point, plain_len, plain_point
from theseus.model import Model, skin_of

KERNEL_PRECISION_MM = 1e-7  # OCCT's Precision::Confusion()
_TYPE_NAMES = {
    GeomAbs_Plane: "plane", GeomAbs_Cylinder: "cylinder", GeomAbs_Cone: "cone",
    GeomAbs_Sphere: "sphere", GeomAbs_Torus: "torus",
}
_AXES = {(1, 0, 0): "X", (0, 1, 0): "Y", (0, 0, 1): "Z"}
_MAX_SAMPLES_PER_FREEFORM_FACE = 200
_MAX_DEVIATION_CHECKS = 5
_MAX_VERTEX_CHECKS = 40
_POINTS_PER_FACE = 8
_MAX_MEASURED_UNPARTNERED = 150
_MAX_SAME_FACE_TILT = math.radians(30)
_COARSE_SAMPLE_STEP = 10
_PLAINLY_DIFFERENT_MM = 0.1


# --- detection limit -------------------------------------------------------------------

_POINT = re.compile(rb"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(([^)]*)\)")
_UNCERTAINTY = re.compile(rb"UNCERTAINTY_MEASURE_WITH_UNIT\s*\(\s*LENGTH_MEASURE\s*\(\s*([-+.\dEe]+)\s*\)")


_MIN_VALUES_AT_CAP = 3  # distinct values printed at the maximum digit count that show a writer cut them


def _sig_digits(number: bytes) -> int:
    mantissa = re.split(rb"[eE]", number.strip().lstrip(b"+-"))[0].replace(b".", b"")
    return len(mantissa.lstrip(b"0")) or 1


_PRECISION_CACHE: dict[tuple, tuple[float, str]] = {}


def step_precision_mm(path: str, mm_per_unit: float) -> tuple[float, str]:
    """(limit in mm, explanation) from what a STEP file says and shows about its precision.
    Remembered per file version: an assembly asks once for every part it compares, and reading a
    big file's every coordinate takes seconds."""
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), st.st_mtime_ns, st.st_size, mm_per_unit)
    except OSError:
        key = None
    if key is not None and key in _PRECISION_CACHE:
        return _PRECISION_CACHE[key]
    result = _step_precision_mm(path, mm_per_unit)
    if key is not None:
        if len(_PRECISION_CACHE) > 64:
            _PRECISION_CACHE.clear()
        _PRECISION_CACHE[key] = result
    return result


def _step_precision_mm(path: str, mm_per_unit: float) -> tuple[float, str]:
    with open(path, "rb") as f:
        text = f.read()
    limit, why = KERNEL_PRECISION_MM, f"geometry kernel precision ({fmt_len(KERNEL_PRECISION_MM)})"

    m = _UNCERTAINTY.search(text)
    if m:
        declared = abs(float(m.group(1))) * mm_per_unit
        if declared > limit:
            limit, why = declared, f"the file's declared precision ({fmt_len(declared)})"

    coords = [c for pt in _POINT.findall(text) for c in pt.split(b",") if c.strip()]
    if coords:
        digits = max(_sig_digits(c) for c in coords)
        # Only meaningful when the exporter evidently prints a fixed number of digits, i.e. it
        # cut values short. A file of round numbers hasn't been cut at all, and a lone "100.01"
        # is a dimension, not a truncation: judging the precision by the digits of the very value
        # that changed would hide that change. A writer that cuts at N digits leaves many
        # different values at exactly N digits (every arc, direction and curve parameter);
        # beyond ~10 digits the limit is negligible either way.
        # And a writer that cuts does so at every size: an arc point at 12.3457 and a direction at
        # 0.707107 both end at the cap. Values that all sit at one order of magnitude (a box placed
        # at x = 100000 is "1.00012E+05", "1.0003E+05", ...) are round numbers far from the origin,
        # exact as written: reading them as cut would hide every change below 10 mm.
        at_cap = {abs(float(c)) for c in coords if _sig_digits(c) == digits}
        magnitudes = {math.floor(math.log10(v)) for v in at_cap if v > 0}
        if digits >= 5 and ((len(at_cap) >= _MIN_VALUES_AT_CAP and len(magnitudes) >= 2) or digits >= 10):
            biggest = max(abs(float(c)) for c in coords) * mm_per_unit
            written = biggest * 10.0 ** (1 - digits)
            if written > limit:
                limit, why = written, f"coordinates written with {digits} significant digits ({fmt_len(written)})"
    return limit, why


def detection_limit(old: Model, new: Model) -> tuple[float, str]:
    best = (KERNEL_PRECISION_MM, f"geometry kernel precision ({fmt_len(KERNEL_PRECISION_MM)})")
    for model in (old, new):
        if model.format == "step":
            best = max(best, step_precision_mm(model.path, model.mm_per_file_unit))
    return best


# --- face descriptors ------------------------------------------------------------------


def _canonical_dir(v: np.ndarray) -> np.ndarray:
    """A direction with its sign fixed (largest component positive), so an axis and its
    reverse compare equal — face orientation isn't a geometric change."""
    v = v / np.linalg.norm(v)
    # Rounded: at a tie (a face at 45°) float noise mustn't decide which component rules the sign.
    return -v if v[np.argmax(np.round(np.abs(v), 6))] < 0 else v


def _vec(d) -> np.ndarray:
    return np.array([d.X(), d.Y(), d.Z()])


def _axis_name(axis: np.ndarray) -> str | None:
    for vec, name in _AXES.items():
        if np.allclose(axis, vec, atol=1e-6):  # as loose as a lined-up part's fit noise can leave it
            return name
    return None


@dataclass
class Face:
    type: str
    area: float
    centroid: np.ndarray
    face: object
    axis: np.ndarray | None = None  # plane normal, or the axis of a cylinder/cone/torus
    origin: np.ndarray | None = None  # point on the axis closest to the world origin, or a centre
    offset: float = 0.0  # plane: signed distance from the origin along the normal
    radius: float = 0.0
    radius2: float = 0.0  # torus minor radius / cone half-angle (radians)

    extent: float = 0.0  # bounding-box diagonal: how far a tilt moves the face's far edge
    concave: bool | None = None  # cylinder/cone: a bore's wall (cached; see _is_bore)

    @property
    def size(self) -> float:
        return math.sqrt(max(self.area, 0.0))

    @property
    def label(self) -> str:
        axis = _axis_name(self.axis) if self.axis is not None else None
        if self.type == "plane":
            return "plane" if axis else f"plane ⟂ {fmt_point(self.axis, 4)}"
        if self.type in ("cylinder", "cone", "torus"):
            return f"{self.type} along {axis or fmt_point(self.axis, 4)}"
        return self.type if self.type == "sphere" else f"{self.type} surface"

    def params(self, decimals: int = 3) -> list[tuple[str, str]]:
        """(name, value) pairs that identify this surface, formatted for a report."""
        axis = _axis_name(self.axis) if self.axis is not None else None
        if self.type == "plane":
            return [(f"{axis.lower()} =" if axis else "offset", f"{self.offset:.{decimals}f}")]
        if self.origin is not None and axis and self.type in ("cylinder", "torus"):
            where = fmt_point(self.origin[[i for i in range(3) if i != "XYZ".index(axis)]], decimals)
        else:
            where = fmt_point(self.origin if self.origin is not None else self.centroid, decimals)
        if self.type == "cylinder":
            return [("Ø", f"{2 * self.radius:.{decimals}f}"), ("at", where)]
        if self.type == "sphere":
            return [("Ø", f"{2 * self.radius:.{decimals}f}"), ("at", where)]
        if self.type == "torus":
            return [("R", f"{self.radius:.{decimals}f}"), ("r", f"{self.radius2:.{decimals}f}"), ("at", where)]
        if self.type == "cone":
            return [("angle", f"{math.degrees(2 * self.radius2):.4f}°"), ("apex", where)]
        return [("near", where)]

    def describe(self, decimals: int = 3) -> str:
        return " ".join([self.label, *(_param(k, v) for k, v in self.params(decimals))])


def _param(name: str, value: str) -> str:
    return f"{name}{value}" if name in ("Ø", "R", "r") else f"{name} {value}"


def _unique(shape: TopoDS_Shape, kind) -> list:
    shapes = ShapeMap()
    TopExp.MapShapes_s(shape, kind, shapes)
    return [shapes.FindKey(i) for i in range(1, shapes.Extent() + 1)]


def _in_bodies(shape: TopoDS_Shape, kind) -> list:
    """Sub-shapes of the part itself. STEP files also carry annotation and construction geometry
    (sheets, wires, points for PMI): when there are solids, they're the part; otherwise the faces
    are, unless there's nothing but wires. A change in open bodies still shows, as their count."""
    if kind == TopAbs_SOLID:
        return _unique(shape, kind)
    containers = _unique(shape, TopAbs_SOLID) or _unique(shape, TopAbs_FACE) or [shape]
    shapes = ShapeMap()
    for container in containers:
        TopExp.MapShapes_s(container, kind, shapes)
    return [shapes.FindKey(i) for i in range(1, shapes.Extent() + 1)]


def _describe_face(face) -> Face:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    c = props.CentreOfMass()
    adaptor = BRepAdaptor_Surface(face, True)
    kind = adaptor.GetType()
    box = Bnd_Box()
    BRepBndLib.Add_s(face, box)
    out = Face(type=_TYPE_NAMES.get(kind, str(kind).rsplit("_", 1)[-1].lower().replace("surface", "") or "other"),
               area=props.Mass(), centroid=np.array([c.X(), c.Y(), c.Z()]), face=face,
               extent=box.CornerMin().Distance(box.CornerMax()) if not box.IsVoid() else 0.0)

    def axis_origin(ax) -> None:
        out.axis = _canonical_dir(_vec(ax.Direction()))
        loc = _vec(ax.Location())
        out.origin = loc - np.dot(loc, out.axis) * out.axis

    if kind == GeomAbs_Plane:
        pln = adaptor.Plane()
        out.axis = _canonical_dir(_vec(pln.Axis().Direction()))
        out.offset = float(np.dot(_vec(pln.Location()), out.axis))
    elif kind == GeomAbs_Cylinder:
        cyl = adaptor.Cylinder()
        axis_origin(cyl.Axis())
        out.radius = cyl.Radius()
    elif kind == GeomAbs_Cone:
        cone = adaptor.Cone()
        axis_origin(cone.Axis())
        out.origin = _vec(cone.Apex())
        out.radius2 = abs(cone.SemiAngle())
    elif kind == GeomAbs_Sphere:
        sph = adaptor.Sphere()
        out.origin = _vec(sph.Location())
        out.radius = sph.Radius()
    elif kind == GeomAbs_Torus:
        tor = adaptor.Torus()
        out.axis = _canonical_dir(_vec(tor.Axis().Direction()))
        out.origin = _vec(tor.Location())
        out.radius, out.radius2 = tor.MajorRadius(), tor.MinorRadius()
    elif kind == GeomAbs_SurfaceOfRevolution:
        _revolved_line(adaptor, out)
    return out


_COAXIAL = 1e-9  # radians: a revolved line this parallel to its axis sweeps a cylinder


def _revolved_line(adaptor, out: Face) -> None:
    """A straight line swept round an axis is a cylinder (parallel to the axis) or a cone (meeting it).
    IGES writes holes this way: without this, a widened hole reads as a curved surface off by 1 mm."""
    curve = adaptor.BasisCurve()
    if curve.GetType() != GeomAbs_Line:
        return
    ax = adaptor.AxeOfRevolution()
    axis, loc = _vec(ax.Direction()), _vec(ax.Location())
    line = curve.Line()
    d, p = _vec(line.Direction()), _vec(line.Location())
    radial = (p - loc) - np.dot(p - loc, axis) * axis
    if math.acos(min(1.0, abs(float(np.dot(d, axis))))) < _COAXIAL:
        out.type = "cylinder"
        out.axis = _canonical_dir(axis)
        out.origin = loc - np.dot(loc, out.axis) * out.axis
        out.radius = float(np.linalg.norm(radial))
        return
    # A cone only if the line crosses the axis (coplanar with it); otherwise it's a hyperboloid.
    normal = np.cross(axis, d)
    if np.linalg.norm(normal) < 1e-12 or abs(float(np.dot(p - loc, normal / np.linalg.norm(normal)))) > 1e-7 * max(
            1.0, float(np.linalg.norm(p - loc))):
        return
    along = float(np.dot(d, axis))
    t = -float(np.dot(radial, d - along * axis)) / float(np.dot(d - along * axis, d - along * axis))
    out.type = "cone"
    out.axis = _canonical_dir(axis)
    out.origin = p + t * d  # the apex
    out.radius2 = math.acos(min(1.0, abs(along)))


# --- comparing a matched pair ----------------------------------------------------------


def _angle(a: np.ndarray, b: np.ndarray) -> float:
    return math.acos(min(1.0, abs(float(np.dot(a, b)))))


def _line_offset(o1: np.ndarray, o2: np.ndarray, axis: np.ndarray) -> np.ndarray:
    d = o2 - o1
    return d - np.dot(d, axis) * axis


def _surface_changes(a: Face, b: Face) -> list[tuple[str, float]]:
    """(description, displacement in mm) for each way b's surface differs from a's."""
    out = []
    if a.axis is not None and b.axis is not None:
        tilt = _angle(a.axis, b.axis)
        if tilt > 0:
            out.append((f"tilted {math.degrees(tilt):.4g}°", tilt * max(a.extent, b.extent)))
    if a.type == "plane":
        out.append(("offset", b.offset - a.offset))
    elif a.type in ("cylinder", "torus"):
        out.append(("radius", b.radius - a.radius))
        out.append(("axis", float(np.linalg.norm(_line_offset(a.origin, b.origin, a.axis)))))
        if a.type == "torus":
            out.append(("minor radius", b.radius2 - a.radius2))
    elif a.type == "cone":
        out.append(("apex", float(np.linalg.norm(b.origin - a.origin))))
        out.append(("half-angle", (b.radius2 - a.radius2) * max(a.extent, b.extent)))
    elif a.type == "sphere":
        out.append(("radius", b.radius - a.radius))
        out.append(("centre", float(np.linalg.norm(b.origin - a.origin))))
    return out


def _is_bore(f: Face) -> bool | None:
    """Whether a cylinder or cone faces its axis (a hole's wall) rather than away from it (a boss's)."""
    if f.type not in ("cylinder", "cone") or f.axis is None:
        return None
    if f.concave is None:
        from theseus.diff.features import _is_concave

        try:
            f.concave = _is_concave(f)
        except Exception:  # noqa: BLE001 — unknown: no grounds to keep the faces apart
            return None
    return f.concave


def _sides_differ(a: Face, b: Face) -> bool:
    """A boss's wall and a hole's wall on the same circle are two different faces, not one surface
    that stayed: the material is on opposite sides (a boss replaced by a hole at the same spot)."""
    x, y = _is_bore(a), _is_bore(b)
    return x is not None and y is not None and x != y


def _surface_distance(a: Face, b: Face) -> float:
    return max((abs(m) for _, m in _surface_changes(a, b)), default=0.0)


def _face_points(face, deflection: float) -> np.ndarray:
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        BRepMesh_IncrementalMesh(face, deflection)
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            return np.zeros((0, 3))
    trsf = loc.Transformation()
    n = tri.NbNodes()
    step = max(1, n // _MAX_SAMPLES_PER_FREEFORM_FACE)
    pts = [tri.Node(i).Transformed(trsf) for i in range(1, n + 1, step)]
    return np.array([[p.X(), p.Y(), p.Z()] for p in pts])


def _freeform_deviation(a: Face, b: Face, deflection: float, floor: float = 0.0,
                        coarse: bool = False) -> tuple[float, np.ndarray | None]:
    """Largest distance from points on face b to face a (and where).

    Projecting a point onto a spline surface can settle on a local minimum and report a distance
    far larger than the true one, so the worst points are confirmed against the face itself."""
    surface = BRep_Tool.Surface_s(a.face)

    def worst_of(points: np.ndarray) -> tuple[float, np.ndarray | None]:
        suspects = []
        for p in points:
            proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*p), surface)
            if proj.NbPoints() and proj.LowerDistance() > floor:
                suspects.append((proj.LowerDistance(), p))
        suspects.sort(key=lambda s: -s[0])
        worst, where = 0.0, None
        for _, p in suspects[:_MAX_DEVIATION_CHECKS]:
            extrema = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*p)).Vertex(), a.face)
            if extrema.IsDone() and extrema.Value() > worst:
                worst, where = extrema.Value(), p
        return worst, where

    # Plainly different faces (a part that moved has hundreds) don't need the fine measurement,
    # and on a big spline part it's what takes the minutes.
    points = _face_points(b.face, deflection)
    worst, where = worst_of(points[:: _COARSE_SAMPLE_STEP])
    return (worst, where) if coarse or worst > _PLAINLY_DIFFERENT_MM else worst_of(points)


_ANALYTIC = ("plane", "cylinder", "cone", "sphere", "torus")


def _change_text(a: Face, b: Face, changes: list[tuple[str, float]], floor: float) -> str:
    """'cylinder along Z Ø8.0000 → 8.0020 at (50.0000, 25.0000) — Ø +2.0 µm'."""
    decimals = decimals_for(min(abs(m) for _, m in changes))
    parts = []
    for (name, va), (_, vb) in zip(a.params(decimals), b.params(decimals)):
        parts.append(_param(name, va) if va == vb else f"{_param(name, va)} → {vb}")
    details = []
    for what, m in changes:
        if what.startswith("tilted"):
            details.append(f"{what} (far edge moves {fmt_len(m)})")
        elif what == "offset":
            details.append(fmt_len(m, signed=True))
        elif what in ("axis", "centre", "apex"):
            details.append(f"{what} moved {fmt_len(m)}")
        elif what == "radius" and a.type in ("cylinder", "sphere"):
            details.append(f"Ø {fmt_len(2 * m, signed=True)}")  # engineers think in diameters
        elif what in ("radius", "minor radius"):
            details.append(f"{'R' if what == 'radius' else 'r'} {fmt_len(m, signed=True)}")
        elif what == "half-angle":
            details.append("cone angle changed")
    return " ".join([a.label, *parts]) + (" — " + ", ".join(details) if details else "")

# --- matching --------------------------------------------------------------------------


def _match(old: list[Face], new: list[Face]) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """Greedy one-to-one matching of faces of the same type, cheapest first."""
    from scipy.spatial import cKDTree  # imported here: textconv only needs _describe_face, and scipy is slow to load

    candidates = []
    for kind in {f.type for f in new}:
        old_idx = [i for i, f in enumerate(old) if f.type == kind]
        new_idx = [j for j, f in enumerate(new) if f.type == kind]
        if not old_idx:
            continue
        tree = cKDTree(np.array([old[i].centroid for i in old_idx]))
        k = min(8, len(old_idx))
        dists, hits = tree.query(np.array([new[j].centroid for j in new_idx]), k=k)
        dists, hits = np.reshape(dists, (len(new_idx), k)), np.reshape(hits, (len(new_idx), k))
        for row, j in enumerate(new_idx):
            for dist, hit in zip(dists[row], hits[row]):
                a, b = old[old_idx[hit]], new[j]
                # Too far apart to be the same face moved — it's a removed face and an added one.
                if dist > 2 * max(a.size, b.size) + 1e-6:
                    continue
                # Likewise a round face turned far off its own axis: it's a different hole.
                if a.type != "plane" and a.axis is not None and b.axis is not None \
                        and _angle(a.axis, b.axis) > _MAX_SAME_FACE_TILT:
                    continue
                if _sides_differ(a, b):
                    continue
                cost = dist + _surface_distance(a, b) + abs(a.area - b.area) / (4 * max(a.size, b.size, 1e-9))
                candidates.append((cost, old_idx[hit], j))

    pairs, used_old, used_new = [], set(), set()
    for _, i, j in sorted(candidates):
        if i not in used_old and j not in used_new:
            pairs.append((i, j))
            used_old.add(i)
            used_new.add(j)
    return (pairs, [i for i in range(len(old)) if i not in used_old],
            [j for j in range(len(new)) if j not in used_new])


# --- the comparison --------------------------------------------------------------------


def _vertices(shape) -> tuple[np.ndarray, np.ndarray]:
    pts, tols = [], []
    for v in _in_bodies(shape, TopAbs_VERTEX):
        vertex = TopoDS.Vertex(v)
        p = BRep_Tool.Pnt_s(vertex)
        pts.append((p.X(), p.Y(), p.Z()))
        tols.append(BRep_Tool.Tolerance_s(vertex))
    return np.array(pts).reshape(-1, 3), np.array(tols)


def _vertex_findings(old_shape, new_shape, floor: float) -> list[Finding]:
    """Vertices with no counterpart within tolerance — a safety net under the face matching."""
    from scipy.spatial import cKDTree

    (op, ot), (np_, nt) = _vertices(old_shape), _vertices(new_shape)
    if not len(op) or not len(np_):
        return []
    count, worst, worst_at = 0, 0.0, None
    for src, src_tol, dst, dst_tol, other in ((np_, nt, op, ot, old_shape), (op, ot, np_, nt, new_shape)):
        dist, idx = cKDTree(dst).query(src)
        off = dist > np.maximum(np.maximum(src_tol, dst_tol[idx]), floor)
        # A vertex with no counterpart that still lies on the other version's geometry only splits
        # an edge somewhere else: an exporter's choice, not a change. Farthest first, within reason.
        candidates = np.nonzero(off)[0]
        candidates = candidates[np.argsort(-dist[candidates])]
        real = len(candidates) - min(len(candidates), _MAX_VERTEX_CHECKS)
        part = skin_of(other)
        for i in candidates[:_MAX_VERTEX_CHECKS]:
            extrema = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*src[i])).Vertex(), part)
            if extrema.IsDone() and extrema.Value() <= max(src_tol[i], floor):
                continue
            real += 1
            gap = extrema.Value() if extrema.IsDone() else float(dist[i])
            if gap > worst:
                worst, worst_at = gap, src[i]
        count = max(count, real)
    if not count or worst_at is None:
        return []
    return [Finding(f"{count} vert{'ex' if count == 1 else 'ices'} moved, added or removed — "
                    f"largest {fmt_len(worst)} at {fmt_point(worst_at)}", worst, tuple(map(float, worst_at)),
                    "vertices",
                    plain=f"{count} corner{'' if count == 1 else 's'} moved, added or removed — "
                          f"up to {plain_len(worst)} near {plain_point(worst_at)}", feature="vertices")]


def _worded(face_findings: list, old_faces: list, new_faces: list, old_shape, new_shape, floor: float,
            thorough: bool, frame=None) -> list[Finding]:
    """The face findings with their plain wording (theseus.diff.plain); the technical wording stands
    whatever happens there."""
    try:
        from theseus.diff import plain

        if thorough:
            return plain.describe(face_findings, old_faces, new_faces, old_shape, new_shape, floor, frame)
        return plain.describe_cheap(face_findings, old_faces, new_faces, floor)
    except Exception:  # noqa: BLE001 — wording only; the findings themselves must survive
        return [f for f, _, _ in face_findings]

def _counts(shape) -> dict[str, int]:
    return {name: len(_in_bodies(shape, kind)) for name, kind in
            (("solids", TopAbs_SOLID), ("faces", TopAbs_FACE), ("edges", TopAbs_EDGE), ("vertices", TopAbs_VERTEX))}


def inside_points(f: Face) -> list[np.ndarray]:
    """Points on a face's true surface, away from its edges: mesh nodes won't do, as a cylinder's
    are all on its end rims, which often lie on the neighbouring faces of any version of the part."""
    BRepMesh_IncrementalMesh(f.face, max(f.size * 0.05, 1e-3))
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(f.face, loc)
    if tri is None:
        return []
    trsf = loc.Transformation()
    surface = BRep_Tool.Surface_s(f.face)
    out = []
    count = tri.NbTriangles()
    for t in range(1, count + 1, max(1, count // _POINTS_PER_FACE)):
        nodes = [tri.Node(n).Transformed(trsf) for n in tri.Triangle(t).Get()]
        centre = gp_Pnt(sum(p.X() for p in nodes) / 3, sum(p.Y() for p in nodes) / 3, sum(p.Z() for p in nodes) / 3)
        proj = GeomAPI_ProjectPointOnSurf(centre, surface)
        if proj.NbPoints():
            p = proj.NearestPoint()
            out.append(np.array([p.X(), p.Y(), p.Z()]))
    return out


def face_gap(f: Face, other_skin) -> float:
    """The farthest a face gets from another version's surface (see theseus.model.skin_of)."""
    worst = 0.0
    for p in inside_points(f):
        extrema = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*p)).Vertex(), other_skin)
        if extrema.IsDone():
            worst = max(worst, extrema.Value())
    return worst


def gap_tolerance(floor: float) -> float:
    """A gap must clear this to count as a change: rounding in both versions can add up to the floor twice."""
    return max(2 * floor, 1e-6)


def _same_corners(a: Face, b: Face, floor: float) -> bool:
    from scipy.spatial import cKDTree

    pa, pb = _vertices(a.face)[0], _vertices(b.face)[0]
    if len(pa) != len(pb) or not len(pa):
        return False
    return float(cKDTree(pb).query(pa)[0].max()) <= max(floor, KERNEL_PRECISION_MM) * 10


def _same_surface(a: Face, b: Face, floor: float) -> bool:
    if a.type != b.type or a.type not in _ANALYTIC:
        return False
    return _surface_distance(a, b) <= max(floor, KERNEL_PRECISION_MM) and not _sides_differ(a, b)


_SCALE_REL = 1e-6  # how evenly every size must have grown for a whole-part scale


def _uniform_scale(old_shape, new_shape, old_faces: list[Face], new_faces: list[Face], floor: float) -> Finding | None:
    """The new version is the old one scaled by one factor on every axis, and nothing else: every
    vertex and every face lands exactly on the new one once scaled. Read face by face, that's a
    longer X, a wider hole, a taller Z... and at 2x even a hole "removed" and another "added"."""
    from scipy.spatial import cKDTree

    src, dst = _vertices(old_shape)[0], _vertices(new_shape)[0]
    if len(src) != len(dst) or len(src) < 4 or len(old_faces) != len(new_faces):
        return None
    lo_a, hi_a = src.min(axis=0), src.max(axis=0)
    lo_b, hi_b = dst.min(axis=0), dst.max(axis=0)
    da, db = hi_a - lo_a, hi_b - lo_b
    used = da > 1e-9 * max(float(da.max()), 1e-9)
    if not used.any() or (db[used] <= 0).any() or ((db > 1e-9 * max(float(db.max()), 1e-9)) != used).any():
        return None
    ratios = db[used] / da[used]
    k = float(ratios.mean())
    if not np.allclose(ratios, k, rtol=_SCALE_REL, atol=0):
        return None
    size = float(np.linalg.norm(db))
    tol = max(10 * floor, _SCALE_REL * size, KERNEL_PRECISION_MM)
    if abs(k - 1.0) * size <= 10 * tol:
        return None  # too slight to tell from an edit of the ends
    t = lo_b - k * lo_a
    mapped = src * k + t
    dist, idx = cKDTree(dst).query(mapped)
    if float(dist.max()) > tol or len(set(idx.tolist())) != len(idx):
        return None
    # Every face scaled with it: same kind, k² the area, k times the radius, centre where it maps to.
    tree = cKDTree(np.array([f.centroid for f in new_faces]))
    taken = set()
    for f in old_faces:
        hits = tree.query_ball_point(f.centroid * k + t, tol + _SCALE_REL * size)
        match = next((j for j in hits if j not in taken and new_faces[j].type == f.type
                      and abs(new_faces[j].area - k * k * f.area) <= max(1e-6 * k * k * f.area, tol * tol)
                      and abs(new_faces[j].radius - k * f.radius) <= tol
                      and abs(new_faces[j].radius2 - (f.radius2 if f.type == "cone" else k * f.radius2)) <= tol), None)
        if match is None:
            return None
        taken.add(match)
    from theseus.fmt import num, plain_point

    centre = t / (1.0 - k)  # the point that stayed put
    step = float(np.abs(db - da)[used].min())
    dims_a = " × ".join(num(x, step) for x in da)
    dims_b = " × ".join(num(x, step) for x in db)
    factor = num(k, decimals=4)
    shift = float(np.linalg.norm(mapped - src, axis=1).max())
    return Finding(f"uniformly scaled ×{k:.6g} about {fmt_point(centre)}: {' × '.join(f'{x:.3f}' for x in da)} → "
                   f"{' × '.join(f'{x:.3f}' for x in db)} mm (every vertex and face matches once scaled)",
                   shift, tuple(map(float, (lo_b + hi_b) / 2)), "surface",
                   plain=f"part scaled ×{factor} (the same on every axis, every feature with it): "
                         f"{dims_a} → {dims_b} mm, about {plain_point(centre)}",
                   feature="size")


def compare_breps(old: Model, new: Model, min_floor: float = 0.0, name_features: bool = True,
                  coarse: bool = False, frame=None) -> PreciseDiff:
    """min_floor: a coarser detection limit imposed by the caller (the residual of an alignment).
    name_features: off when only `identical` matters, which doesn't depend on the wording.
    frame: the rotation `old` was turned by to line it up with `new` (theseus.diff.align), so the
    wording can name directions in the part's own axes ("got 20 mm longer in its own X").
    coarse: sample free-form faces sparsely, for a first look that may be thrown away (see
    theseus.analyze). It can miss a small local deviation, so it's never the reported result."""
    floor, floor_note = detection_limit(old, new)
    if min_floor > floor:
        floor, floor_note = min_floor, f"how exactly the versions could be aligned ({fmt_len(min_floor)})"
    old_faces = [_describe_face(TopoDS.Face(f)) for f in _in_bodies(old.shape, TopAbs_FACE)]
    new_faces = [_describe_face(TopoDS.Face(f)) for f in _in_bodies(new.shape, TopAbs_FACE)]
    scaled = _uniform_scale(old.shape, new.shape, old_faces, new_faces, floor)
    if scaled is not None:
        return PreciseDiff("exact B-rep", floor, floor_note, identical=False, max_deviation_mm=scaled.magnitude_mm,
                           findings=[scaled])
    pairs, removed, added = _match(old_faces, new_faces)

    # (finding, old face index or None, new face index or None): a feature found below can account
    # for its faces' findings.
    face_findings: list[tuple[Finding, int | None, int | None]] = []
    retrimmed = []  # (boundary shift, face, old index, new index): same surface, different extent
    deflection = max(max([f.size for f in new_faces + old_faces] or [1.0]) * 1e-3, 1e-3)

    for i, j in pairs:
        a, b = old_faces[i], new_faces[j]
        perimeter = 4 * max(a.size, b.size, 1e-9)
        shift = max(float(np.linalg.norm(a.centroid - b.centroid)), abs(a.area - b.area) / perimeter)
        if a.type in _ANALYTIC:
            changes = [(what, m) for what, m in _surface_changes(a, b) if abs(m) > floor]
            if changes:
                face_findings.append((Finding(_change_text(a, b, changes, floor), max(abs(m) for _, m in changes),
                                              tuple(map(float, b.centroid))), i, j))
                continue
        elif shift > floor * 1e-2:
            # Free-form surface: no parameters to compare, so measure it. (Skipped when area and
            # centroid agree to far below the floor — an edit can't preserve both that exactly.)
            dev, where = _freeform_deviation(a, b, deflection, floor, coarse)
            if dev > floor:
                face_findings.append((Finding(
                    f"{b.describe()} deviates by up to {fmt_len(dev)}" + (f" at {fmt_point(where)}" if where is not None else ""),
                    dev, tuple(map(float, where)) if where is not None else None,
                    plain=f"a curved surface is up to {plain_len(dev)} off near "
                          f"{plain_point(where if where is not None else b.centroid)}", feature="face"), i, j))
                continue
        # Same surface and the same corners: the centroid and area integrals of a trimmed spline
        # just aren't that exact. Nothing moved.
        if shift > floor and not _same_corners(a, b, floor):
            retrimmed.append((shift, b, i, j))

    # An unpartnered face on a surface the other version also has wasn't added or removed: the
    # exporter split it differently (a hole as two halves), or it was trimmed into several pieces.
    # Still counted, as re-trimmed; a real edit there also moves vertices and boundaries.
    # The same goes for one measured to lie on the other version: it's that surface written another
    # way (a plane as a spline). Otherwise its size is how far the geometry really moved, which isn't
    # the size of the face: filling a 2 mm recess removes a 25 mm floor, but only moves it 2 mm.
    # Measuring takes time, so the first look (which only has to count) and a part with very many
    # unpartnered faces (which has plainly changed) go by the face's size instead.
    tolerance = gap_tolerance(floor)
    measure = not coarse and len(removed) + len(added) <= _MAX_MEASURED_UNPARTNERED
    old_skin, new_skin = (skin_of(old.shape), skin_of(new.shape)) if measure and (removed or added) else (None, None)
    for i in removed:
        f = old_faces[i]
        if any(_same_surface(f, g, floor) for g in new_faces):
            gap = 0.0
        else:
            gap = face_gap(f, new_skin) if measure else f.size
        if gap <= tolerance:
            retrimmed.append((f.size, f, i, None))
            continue
        face_findings.append((Finding(f"removed face: {f.describe()} ({f.area:.3f} mm²)", gap,
                                      tuple(map(float, f.centroid)), "removed"), i, None))
    for j in added:
        f = new_faces[j]
        if any(_same_surface(f, g, floor) for g in old_faces):
            gap = 0.0
        else:
            gap = face_gap(f, old_skin) if measure else f.size
        if gap <= tolerance:
            retrimmed.append((f.size, f, None, j))
            continue
        face_findings.append((Finding(f"added face: {f.describe()} ({f.area:.3f} mm²)", gap,
                                      tuple(map(float, f.centroid)), "added"), None, j))

    findings: list[Finding] = []
    used_old: set[int] = set()
    used_new: set[int] = set()
    if name_features and not coarse and (face_findings or retrimmed):
        try:
            from theseus.diff.features import compare_features

            findings, used_old, used_new = compare_features(old_faces, new_faces, old.shape, new.shape, floor)
        except Exception:  # noqa: BLE001 — recognising features only improves the wording; the faces still stand
            findings, used_old, used_new = [], set(), set()

    def accounted(i: int | None, j: int | None) -> bool:
        """A feature speaks for a change only if it covers both sides: a hole that became an
        unrecognised notch leaves the notch's new face still to report."""
        return (i is None or i in used_old) and (j is None or j in used_new)

    remaining = [(f, i, j) for f, i, j in face_findings if not accounted(i, j)]
    findings += _worded(remaining, old_faces, new_faces, old.shape, new.shape, floor,
                        thorough=name_features and not coarse, frame=frame)
    try:
        from theseus.diff.plain import replaced

        findings = replaced(findings)
    except Exception:  # noqa: BLE001 — wording only: both findings stand on their own
        pass
    retrimmed = [(shift, b) for shift, b, i, j in retrimmed if not accounted(i, j)]
    summaries = []
    if retrimmed:
        shift, face = max(retrimmed, key=lambda t: t[0])
        n = len(retrimmed)
        summaries.append(Finding(
            f"{n} face{'s' if n > 1 else ''} with unchanged surfaces re-trimmed by "
            f"neighbouring changes (largest boundary shift {fmt_len(shift)}, {face.describe()})",
            shift, tuple(map(float, face.centroid)), "retrim",
            plain=f"{n} neighbouring surface{'s' if n > 1 else ''} trimmed to fit (no change of {'their' if n > 1 else 'its'} own)",
        ))
    summaries += _vertex_findings(old.shape, new.shape, floor)
    # Corners dragged along and faces re-trimmed are consequences of the changes above, never changes
    # of their own. With nothing above them, they are the only evidence of a change, and say so.
    for f in summaries:
        f.side_effect = bool(findings)
        if f.kind == "vertices" and f.side_effect:
            f.plain = f.plain.split(" — ")[0].replace("moved, added or removed", "moved along with the change")
    findings += summaries

    notes = []
    old_counts, new_counts = _counts(old.shape), _counts(new.shape)
    if old_counts != new_counts:
        notes.append("topology: " + ", ".join(f"{k} {old_counts[k]} → {new_counts[k]}"
                                              for k in old_counts if old_counts[k] != new_counts[k]))

    # How far a re-trimmed face's boundary shifted says how it was cut up (a whole face against half
    # of one reads as tens of mm), not how far the geometry moved.
    max_dev = max((f.magnitude_mm for f in findings if f.kind != "retrim"), default=0.0)
    return PreciseDiff("exact B-rep", floor, floor_note, identical=not findings and old_counts == new_counts,
                       max_deviation_mm=max_dev, findings=findings, notes=notes)
