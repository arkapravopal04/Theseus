"""Plain-language wording for exact B-rep changes: "slot got 3 mm narrower (46 → 43 mm)" instead of
"plane y = 23.000 → 21.500 — -1.500 mm".

The technical line (Finding.what) is never changed here; this adds Finding.plain and
Finding.feature. It reads the geometry itself to name what changed, and only says what the
geometry shows: when nothing is recognised the line stays a plain description of the face
("a flat face moved 1.5 mm in -Y (y 23 → 21.5)"), never a guess.

Recognised from face changes (holes and fillets are named by theseus.diff.features):
  - slot / gap: two parallel planes facing each other across empty space, both moved; or one
    moved and its unchanged partner across the gap.
  - overall size: two parallel planes facing away from each other at the ends of the part, or
    one end face, moved. thicker/thinner for the part's thinnest direction, else longer/shorter.
  - wall: like size, but not at the ends of the part.
  - boss: the flat top on the axis of a round (convex) face; added or removed together with it.
  - pocket / slot / step: a recess, found from its floor or its walls by probing the material around
    it. Walled all round: a pocket (or a slot, when 2.5x longer than wide); walled on two opposite
    sides or open at an end: a slot; fewer: a step. Always located at its centre; a change between
    its end walls is "longer"/"shorter", across its long way "wider"/"narrower", and the walls and
    floor of one recess changing are one line ("got 6 mm longer in X and 3 mm deeper").
  - chamfer: a flat face cutting a corner between two flat faces: its legs, before and after, or
    added / removed.
  - a round face that is the whole part (a shaft) is the part, not a boss: its end moving is the part
    getting longer, saying which end moved.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.GeomAbs import GeomAbs_Line
from OCP.gp import gp_Pnt, gp_Vec
from OCP.OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeMap
from OCP.TopAbs import TopAbs_EDGE, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS

from theseus.diff import Finding
from theseus.fmt import grouped, num, plain_len, plain_point

_PARALLEL = 1e-6  # radians
_PROBE_STEPS = 80


# --- words -----------------------------------------------------------------------------------


def axis_index(v) -> int | None:
    """0/1/2 if v is (anti)parallel to X/Y/Z."""
    v = np.asarray(v, dtype=float)
    for i in range(3):
        if abs(abs(v[i]) - 1.0) < 1e-6:
            return i
    return None


def direction(v) -> str:
    """'+X', '-Y', or a rounded vector for an odd direction."""
    v = np.asarray(v, dtype=float)
    i = axis_index(v / max(np.linalg.norm(v), 1e-300))
    if i is not None:
        return ("+" if v[i] > 0 else "-") + "XYZ"[i]
    u = v / max(np.linalg.norm(v), 1e-300)
    return "(" + ", ".join(num(c) for c in u) + ")"


def moved(d, step: float | None = None) -> str:
    """'20 mm in +X', '10 mm in +X and 5 mm in +Y', '11.18 mm (+10 X, +5 Y, +1 Z)'."""
    d = np.asarray(d, dtype=float)
    length = float(np.linalg.norm(d))
    tol = max(length * 1e-9, 1e-12)
    axes = [i for i in range(3) if abs(d[i]) > tol]
    if step is None and axes:
        step = min(abs(d[i]) for i in axes)  # every amount keeps the digits that show it: never "0 mm"
    if len(axes) == 1:
        i = axes[0]
        return f"{num(abs(d[i]), step)} mm in {'+' if d[i] > 0 else '-'}{'XYZ'[i]}"
    if len(axes) == 2:
        return " and ".join(f"{num(abs(d[i]), step)} mm in {'+' if d[i] > 0 else '-'}{'XYZ'[i]}" for i in axes)
    parts = ", ".join(f"{'+' if d[i] >= 0 else '-'}{num(abs(d[i]), step)} {'XYZ'[i]}" for i in range(3))
    return f"{num(length, step)} mm ({parts})"


def where(point, axis=None, step: float | None = None) -> str:
    """A feature's position: '(50, 25)' when it runs along X/Y/Z (that coordinate dropped), else 3D."""
    p = np.asarray(point, dtype=float)
    i = axis_index(axis) if axis is not None else None
    if i is not None:
        p = p[[k for k in range(3) if k != i]]
    return plain_point(p, step)


def _change_words(delta: float, more: str, less: str) -> str:
    return more if delta > 0 else less


# --- geometry helpers -------------------------------------------------------------------------


def outward_normal(face) -> np.ndarray | None:
    """The unit normal pointing out of the material (a Face's .face), at the middle of its parameters."""
    adaptor = BRepAdaptor_Surface(face.face, True)
    u = (adaptor.FirstUParameter() + adaptor.LastUParameter()) / 2
    v = (adaptor.FirstVParameter() + adaptor.LastVParameter()) / 2
    p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
    adaptor.D1(u, v, p, du, dv)
    n = du.Crossed(dv)
    if n.Magnitude() < 1e-12:
        return None
    vec = np.array([n.X(), n.Y(), n.Z()]) / n.Magnitude()
    return -vec if face.face.Orientation() == TopAbs_REVERSED else vec


def _angle(a, b) -> float:
    return math.acos(min(1.0, abs(float(np.dot(a, b)))))


def _lateral(a: np.ndarray, b: np.ndarray, n: np.ndarray) -> float:
    d = b - a
    return float(np.linalg.norm(d - np.dot(d, n) * n))


class Side:
    """One version of the part: its faces and shape, with lazily built lookups."""

    def __init__(self, faces: list, shape, frame: np.ndarray | None = None):
        self.faces, self.shape = faces, shape
        # When the old version was lined up (turned) before comparing: the rotation that took it into
        # place, so a direction can be named in the part's own axes ("its own X").
        self.frame = None if frame is None else np.asarray(frame, dtype=float)
        self._box = self._classifiers = self._edges = self._face_edges = self._points = None
        self._outward: dict[int, np.ndarray | None] = {}

    def span(self, n: np.ndarray) -> tuple[float, float]:
        """How far the part reaches along direction n: (lowest, highest) of point · n."""
        i = axis_index(n)
        if i is not None:
            lo, hi = self.box
            return (lo[i], hi[i]) if n[i] > 0 else (-hi[i], -lo[i])
        if self._points is None:
            from theseus.diff.brep import _vertices

            self._points = _vertices(self.shape)[0]
        proj = self._points @ np.asarray(n, dtype=float)
        return float(proj.min()), float(proj.max())

    @property
    def box(self) -> tuple[np.ndarray, np.ndarray]:
        if self._box is None:
            box = Bnd_Box()
            BRepBndLib.AddOptimal_s(self.shape, box, False, False)
            lo, hi = box.CornerMin(), box.CornerMax()
            self._box = (np.array([lo.X(), lo.Y(), lo.Z()]), np.array([hi.X(), hi.Y(), hi.Z()]))
        return self._box

    @property
    def scale(self) -> float:
        lo, hi = self.box
        return max(float(np.linalg.norm(hi - lo)), 1e-9)

    def outward(self, i: int) -> np.ndarray | None:
        if i not in self._outward:
            try:
                self._outward[i] = outward_normal(self.faces[i])
            except Exception:  # noqa: BLE001 — no normal means no recognition, not a failure
                self._outward[i] = None
        return self._outward[i]

    def side_of(self, i: int) -> int:
        """+1 if face i's outward normal points along its canonical axis, -1 if against, 0 unknown."""
        n = self.outward(i)
        f = self.faces[i]
        if n is None or f.axis is None:
            return 0
        d = float(np.dot(n, f.axis))
        return 1 if d > 0.5 else -1 if d < -0.5 else 0

    def inside(self, point) -> bool:
        from theseus.diff.features import _classifiers, _in_material

        if self._classifiers is None:
            from theseus.diff.brep import _unique

            self._classifiers = _classifiers(_unique(self.shape, TopAbs_SOLID))
        return _in_material(self._classifiers, point)

    def neighbours(self, i: int, edge_dir: np.ndarray | None = None) -> list[int]:
        """Faces sharing an edge with face i (only straight edges along edge_dir, if given)."""
        from theseus.diff.brep import _unique

        if self._edges is None:
            self._edges = ShapeMap()
            TopExp.MapShapes_s(self.shape, TopAbs_EDGE, self._edges)
            self._face_edges = {}
            for k, f in enumerate(self.faces):
                self._face_edges[k] = {self._edges.FindIndex(e) for e in _unique(f.face, TopAbs_EDGE)}
        wanted = set()
        for e in _unique(self.faces[i].face, TopAbs_EDGE):
            if edge_dir is not None:
                line = _line_dir(e)
                if line is None or _angle(line[0], edge_dir) > 1e-4:
                    continue
            wanted.add(self._edges.FindIndex(e))
        return [k for k, edges in self._face_edges.items() if k != i and edges & wanted]


def _line_dir(edge) -> tuple[np.ndarray, float] | None:
    curve = BRepAdaptor_Curve(TopoDS.Edge(edge))
    if curve.GetType() != GeomAbs_Line:
        return None
    d = curve.Line().Direction()
    return np.array([d.X(), d.Y(), d.Z()]), abs(curve.LastParameter() - curve.FirstParameter())


def edge_corner(side: Side, i: int, along: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, list[int]] | None:
    """(corner point, edge direction, the two flat faces) of the sharp edge that face i rounds off or
    cuts: the line where its two flat neighbours would meet. None if there's no such edge."""
    from theseus.diff.brep import _unique

    f = side.faces[i]
    e = along
    if e is None:
        lengths: list[tuple[np.ndarray, float]] = []
        for edge in _unique(f.face, TopAbs_EDGE):
            line = _line_dir(edge)
            if line is None:
                continue
            for k, (d, total) in enumerate(lengths):
                if _angle(d, line[0]) < 1e-4:
                    lengths[k] = (d, total + line[1])
                    break
            else:
                lengths.append(line)
        if not lengths:
            return None
        e = max(lengths, key=lambda t: t[1])[0]
    e = np.asarray(e, dtype=float) / np.linalg.norm(e)
    flats = [k for k in side.neighbours(i, e) if side.faces[k].type == "plane"
             and abs(float(np.dot(side.faces[k].axis, e))) < 1e-6]
    pair = None
    for x in range(len(flats)):
        for y in range(x + 1, len(flats)):
            if _angle(side.faces[flats[x]].axis, side.faces[flats[y]].axis) > math.radians(10):
                pair = (flats[x], flats[y])
                break
        if pair:
            break
    if pair is None:
        return None
    g, h = side.faces[pair[0]], side.faces[pair[1]]
    matrix = np.array([g.axis, h.axis, e])
    try:
        corner = np.linalg.solve(matrix, np.array([g.offset, h.offset, float(np.dot(e, f.centroid))]))
    except np.linalg.LinAlgError:
        return None
    return corner, e, list(pair)


def _corner_text(corner: np.ndarray, e: np.ndarray) -> str:
    return "on the edge at " + where(corner, e)


def chamfer_legs(side: Side, i: int) -> tuple[list[float], np.ndarray, np.ndarray] | None:
    """(legs, corner, edge direction) of a flat face cutting a convex corner, or None."""
    f = side.faces[i]
    if f.type != "plane":
        return None
    found = edge_corner(side, i)
    if found is None:
        return None
    corner, e, (k1, k2) = found
    if abs(float(np.dot(f.axis, e))) > 1e-6:
        return None
    dist = float(np.dot(f.axis, corner)) - f.offset
    n_out = side.outward(i)
    if n_out is None or dist * float(np.dot(n_out, f.axis)) <= 0:
        return None  # the corner is inside the material: not a corner this face cuts off
    legs = []
    for k in (k1, k2):
        d = np.cross(e, side.faces[k].axis)
        d /= np.linalg.norm(d)
        c = abs(float(np.dot(f.axis, d)))
        if c < 1e-6:
            return None
        legs.append(abs(dist) / c)
    # A chamfer is small next to the faces it joins.
    if max(legs) > 0.5 * max(side.faces[k1].extent, side.faces[k2].extent):
        return None
    return legs, corner, e


def _axial_span(f) -> tuple[float, float]:
    from theseus.diff.features import _axial_range

    return _axial_range(f)


def _convex_round(f) -> bool:
    from theseus.diff.features import _is_concave

    return f.type == "cylinder" and not _is_concave(f)


def _sweep(f) -> float:
    from theseus.diff.features import _sweep as sweep

    return sweep(f)


# --- planes -----------------------------------------------------------------------------------


@dataclass
class _Plane:
    finding: Finding
    i: int
    j: int
    a: object  # old Face
    b: object  # new Face
    s: int  # outward along the canonical axis: +1 / -1 (0 unknown)

    @property
    def n(self) -> np.ndarray:
        return self.a.axis

    @property
    def delta(self) -> float:
        return self.b.offset - self.a.offset


def _finding(what: str, magnitude: float, at, kind: str, plain: str, feature: str | None) -> Finding:
    return Finding(what, magnitude, at, kind, plain=plain, feature=feature)


def _size_word(old: Side, axis: int | None, delta: float) -> str:
    dims = old.box[1] - old.box[0]
    others = [dims[k] for k in range(3) if k != axis]
    thinnest = axis is not None and dims[axis] < min(others) - 1e-9
    return _change_words(delta, "thicker" if thinnest else "longer", "thinner" if thinnest else "shorter")


def _pair_planes(planes: list[_Plane]) -> list[tuple[_Plane, _Plane]]:
    """Parallel planes on opposite sides of a gap or of material, both moved: one change each pair."""
    options = []
    for x, p in enumerate(planes):
        for y in range(x + 1, len(planes)):
            q = planes[y]
            if not p.s or not q.s or p.s == q.s or _angle(p.n, q.n) > _PARALLEL:
                continue
            if abs(p.a.offset - q.a.offset) < 1e-9:
                continue
            if _lateral(p.a.centroid, q.a.centroid, p.n) > 0.5 * (p.a.extent + q.a.extent):
                continue
            options.append((abs(p.a.offset - q.a.offset), x, y))
    pairs, used = [], set()
    for _, x, y in sorted(options):
        if x not in used and y not in used:
            pairs.append((planes[x], planes[y]))
            used |= {x, y}
    return pairs


def _at_end(side: Side, f, s: int, tol: float) -> bool:
    """Whether a plane is one end of the part (its outward normal pointing out of it), in any direction."""
    if not s or f.axis is None:
        return False
    if axis_index(f.axis) is None and (side.frame is None or axis_index(side.frame.T @ f.axis) is None):
        return False  # a sloped face (a chamfer) at the corner of a part isn't one of its ends
    lo, hi = side.span(f.axis)
    return abs(f.offset - (hi if s > 0 else lo)) <= tol


def _dir_name(side: Side, n: np.ndarray) -> str:
    """'in X'; for a part that was turned before comparing, 'in its own X'; else 'along (0.87, 0.5, 0)'."""
    i = axis_index(n)
    if i is not None:
        return f"in {'XYZ'[i]}"
    if side.frame is not None:
        j = axis_index(side.frame.T @ np.asarray(n, dtype=float))
        if j is not None:
            return f"in its own {'XYZ'[j]}"
    return f"along {direction(n)}"


def _end_move(p: "_Plane", step: float | None) -> str:
    """'10 mm in +Z'; for a face that isn't square to X, Y or Z, '20 mm outward'."""
    if axis_index(p.n) is not None:
        return moved(p.delta * p.n, step)
    return f"{num(abs(p.delta), step)} mm {'outward' if p.delta * p.s > 0 else 'inward'}"


def _end_name(side: Side, n: np.ndarray, s: int) -> str:
    """'the +X end', 'the -Z end' (s: +1 if the face looks along n, -1 against it)."""
    i = axis_index(n)
    if i is not None:
        return f"the {'+' if s * n[i] > 0 else '-'}{'XYZ'[i]} end"
    if side.frame is not None:
        own = side.frame.T @ (s * np.asarray(n, dtype=float))
        j = axis_index(own)
        if j is not None:
            return f"its own {'+' if own[j] > 0 else '-'}{'XYZ'[j]} end"
    return "one end"


def _pair_text(p: _Plane, q: _Plane, old: Side, new: Side, floor: float) -> Finding:
    lower, upper = sorted((p, q), key=lambda t: t.a.offset)
    old_w, new_w = upper.a.offset - lower.a.offset, upper.b.offset - lower.b.offset
    change = new_w - old_w
    what = f"{p.finding.what}; {q.finding.what}"
    at = tuple(float(v) for v in (np.asarray(p.finding.at) + np.asarray(q.finding.at)) / 2) \
        if p.finding.at and q.finding.at else p.finding.at
    gap = lower.s > 0 > upper.s
    axis = axis_index(p.n)
    axis_name = "XYZ"[axis] if axis is not None else None
    step = abs(change) or None
    if abs(change) <= max(floor, 1e-9):
        shift = p.delta * p.n
        if gap:
            recess = _gap_recess(old, p.n, lower.a.offset, upper.a.offset, (lower.a.centroid + upper.a.centroid) / 2)
            to = where(recess.centre + shift, recess.depth_dir, abs(p.delta) or None)
            return _finding(what, abs(p.delta), at, "surface",
                            f"{recess.noun} moved {moved(shift)}: {recess.at()} → {to} (still {num(old_w)} mm wide)",
                            _recess_feature(recess.noun))
        return _finding(what, abs(p.delta), at, "surface",
                        f"wall moved {moved(shift)} (still {num(old_w)} mm thick)", "wall")
    if gap:
        recess = _gap_recess(old, p.n, lower.a.offset, upper.a.offset, (lower.a.centroid + upper.a.centroid) / 2)
        if recess.noun == _CAVITY:
            return _cavity_finding(what, abs(change), at, recess, lower, upper, old, new, step)
        long_way = recess.length is not None and old_w > recess.length
        word = _change_words(change, "longer", "shorter") if long_way else _change_words(change, "wider", "narrower")
        across = f" {_dir_name(old, p.n)}" if long_way else ""
        return _recess_finding(what, abs(change), at, f"{recess.noun} at {recess.at()}",
                               f"{num(abs(change), step)} mm {word}{across} ({num(old_w, step)} → {num(new_w, step)} mm)",
                               _recess_feature(recess.noun), _recess_key(recess, old))
    tol = max(10 * floor, 1e-6 * old.scale)
    if _at_end(old, lower.a, lower.s, tol) and _at_end(old, upper.a, upper.s, tol):
        word = _size_word(old, axis, change)
        return _finding(what, abs(change), at, "surface",
                        f"part got {num(abs(change), step)} mm {word} {_dir_name(old, p.n)} "
                        f"({num(old_w, step)} → {num(new_w, step)} mm)", "size")
    word = _change_words(change, "thicker", "thinner")
    across = f" in {axis_name}" if axis_name else ""
    return _finding(what, abs(change), at, "surface",
                    f"wall got {num(abs(change), step)} mm {word}{across} ({num(old_w, step)} → {num(new_w, step)} mm)",
                    "wall")


def _facing_partner(p: _Plane, old: Side, new: Side, floor: float) -> float | None:
    """Offset of the unchanged plane across the empty space in front of this one (a slot's other wall)."""
    best = None
    for k, g in enumerate(old.faces):
        if k == p.i or g.type != "plane" or _angle(g.axis, p.n) > _PARALLEL:
            continue
        if old.side_of(k) != -p.s:
            continue
        ahead = (g.offset - p.a.offset) * p.s
        if ahead <= max(floor, 1e-9):
            continue
        if _lateral(p.a.centroid, g.centroid, p.n) > 0.5 * (p.a.extent + g.extent):
            continue
        if best is None or ahead < best[0]:
            best = (ahead, g.offset)
    if best is None:
        return None
    offset = best[1]
    # Still there, unchanged, in the new version; and the space between really is empty.
    if not any(g.type == "plane" and _angle(g.axis, p.n) <= _PARALLEL and abs(g.offset - offset) <= max(floor, 1e-9)
               for g in new.faces):
        return None
    mid = p.a.centroid + (offset - p.a.offset) / 2 * p.n
    if old.inside(mid):
        return None
    return offset


def _boss_height(side: Side, plane, plane_index: int) -> tuple[float, np.ndarray, object] | None:
    """(height, axis point, cylinder) if this flat face is the top of a round boss."""
    for k, c in enumerate(side.faces):
        if c.type != "cylinder" or c.axis is None or _angle(c.axis, plane.axis) > _PARALLEL:
            continue
        if _lateral(c.origin, plane.centroid, c.axis) > max(1e-3, 1e-3 * c.radius):
            continue
        disc = math.pi * c.radius ** 2
        if not 0.3 * disc <= plane.area <= 1.02 * disc:
            continue
        if not _convex_round(c):
            continue
        lo, hi = _axial_span(c)
        top = plane.offset * float(np.dot(plane.axis, c.axis))
        if min(abs(lo - top), abs(hi - top)) > max(1e-6, 1e-6 * side.scale):
            continue
        return hi - lo, c.origin, c
    return None


def _is_body(side: Side, c) -> bool:
    """Whether a round face is the part's own outside (a shaft, a pin), not a boss standing on a larger body."""
    axis = axis_index(c.axis)
    if axis is None:
        return False
    dims = side.box[1] - side.box[0]
    return all(2 * c.radius >= 0.95 * dims[k] for k in range(3) if k != axis)


def _rim(side: Side, f, s: int, offset: float, floor: float) -> float | None:
    """The nearest parallel face of the same direction further out than `offset`: a recess's rim."""
    best = None
    for k, g in enumerate(side.faces):
        if g is f or g.type != "plane" or _angle(g.axis, f.axis) > _PARALLEL or side.side_of(k) != s:
            continue
        ahead = (g.offset - offset) * s
        if ahead > max(floor, 1e-9) and (best is None or ahead < best):
            best = ahead
    return best


_ELONGATED = 2.5  # a recess walled all round this much longer than wide is a (closed) slot, not a pocket


@dataclass
class _Recess:
    noun: str  # pocket | slot | step | gap | opening
    centre: np.ndarray
    depth_dir: np.ndarray | None  # the floor's normal: dropped from the location ("at (50, 25)")
    length: float | None = None  # along the walls, when walled at both ends

    def at(self) -> str:
        return where(self.centre, self.depth_dir)


def _in_plane(n: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    axis = axis_index(n)
    if axis is not None:
        u, v = np.eye(3)[[k for k in range(3) if k != axis]]
        return u, v
    u = np.cross(n, [1.0, 0, 0] if abs(n[0]) < 0.9 else [0, 1.0, 0])
    u /= np.linalg.norm(u)
    return u, np.cross(n, u)


def _probe(side: Side, start: np.ndarray, d: np.ndarray) -> float | None:
    """How far from `start` (in empty space) along d the material begins; None if it never does."""
    reach = side.scale
    for t in range(1, _PROBE_STEPS + 1):
        if side.inside(start + d * reach * t / _PROBE_STEPS):
            lo, hi = reach * (t - 1) / _PROBE_STEPS, reach * t / _PROBE_STEPS
            while hi - lo > 1e-6 * reach:  # to where the wall really is: the centre is quoted from it
                mid = (lo + hi) / 2
                lo, hi = (lo, mid) if side.inside(start + d * mid) else (mid, hi)
            return (lo + hi) / 2
    return None


def _walled_noun(a: float, b: float) -> str:
    return "slot" if max(a, b) >= _ELONGATED * max(min(a, b), 1e-9) else "pocket"


def _floor_recess(side: Side, f, s: int, depth: float) -> _Recess:
    """The recess above a floor: a 'pocket' (walled all round), 'slot' (walled on two opposite sides, or
    all round and long and narrow) or 'step'; centred between its walls."""
    from theseus.diff.brep import inside_points

    points = inside_points(f) or [f.centroid]
    start = points[0] + s * f.axis * depth / 2
    u, v = _in_plane(f.axis)
    hu, hv = (_probe(side, start, u), _probe(side, start, -u)), (_probe(side, start, v), _probe(side, start, -v))
    centre = np.array(f.centroid, dtype=float)
    for d, (plus, minus) in ((u, hu), (v, hv)):
        if plus is not None and minus is not None:
            centre = centre + (float(np.dot(start - centre, d)) + (plus - minus) / 2) * d
    closed_u, closed_v = None not in hu, None not in hv
    if closed_u and closed_v:
        return _Recess(_walled_noun(sum(hu), sum(hv)), centre, f.axis)
    return _Recess("slot" if closed_u or closed_v else "step", centre if closed_u or closed_v else f.centroid, f.axis)


def _gap_recess(side: Side, n: np.ndarray, lo: float, hi: float, hint: np.ndarray) -> _Recess:
    """The empty space between two facing walls (offsets lo < hi along n), near `hint`: whether it has a
    floor, whether it is walled at both ends, and its centre."""
    c = np.asarray(hint, dtype=float) + ((lo + hi) / 2 - float(np.dot(hint, n))) * n
    width = hi - lo
    probes = []
    for d in _in_plane(n):
        plus, minus = _probe(side, c, d), _probe(side, c, -d)
        if plus is not None and minus is not None:
            c = c + (plus - minus) / 2 * d
        probes.append((d, plus, minus))
    # The floor: material on one side, the open mouth on the other. (A slot open at one end has that
    # pattern twice; the floor is the nearer, as a slot is longer than it is deep.)
    floors = [(min(x for x in (plus, minus) if x is not None), d) for d, plus, minus in probes
              if (plus is None) != (minus is None)]
    floor_dir = min(floors, key=lambda t: t[0])[1] if floors else None
    ends = [(d, plus, minus) for d, plus, minus in probes if floor_dir is None or d is not floor_dir]
    walled = [plus + minus for d, plus, minus in ends if plus is not None and minus is not None]
    open_through = [d for d, plus, minus in probes if plus is None and minus is None]
    if floor_dir is not None:
        length = walled[0] if walled else None
        noun = _walled_noun(width, length) if length is not None else "slot"
        return _Recess(noun, c, floor_dir, length)
    if not open_through:
        return _Recess(_CAVITY, c, None)  # material every way: a hollow closed inside the part
    # No floor (a gap through the part, or between two walls of a frame): a slot, measured across.
    return _Recess("slot", c, open_through[0])


_CAVITY = "inner cavity"


def _recess_feature(noun: str) -> str:
    return {"pocket": "pocket", _CAVITY: "cavity"}.get(noun, "slot")


def _cavity_finding(what: str, magnitude: float, at, recess: _Recess, lower: _Plane, upper: _Plane, old: Side,
                    new: Side, step: float | None) -> Finding:
    """A closed hollow's two facing walls moved: its size across them, and the wall left on each side
    (as far as the part's outside, where the solid between is unbroken)."""
    n = lower.n
    axis = axis_index(n)
    label = "XYZ"[axis] if axis is not None else direction(n)
    old_w, new_w = upper.a.offset - lower.a.offset, upper.b.offset - lower.b.offset
    walls = []
    for side, lo_face, hi_face in ((old, lower.a, upper.a), (new, lower.b, upper.b)):
        lo, hi = side.span(n)
        pair = (lo_face.offset - lo, hi - hi_face.offset)
        solid = all(side.inside(c + d * w / 2 * n) for c, d, w in
                    ((lo_face.centroid, -1, pair[0]), (hi_face.centroid, 1, pair[1])))
        walls.append(pair if solid and min(pair) > 0 else None)
    noun_at = f"{recess.noun} at {recess.at()}"
    word = _change_words(new_w - old_w, "bigger", "smaller")
    f = _recess_finding(what, magnitude, at, noun_at,
                        f"{num(abs(new_w - old_w), step)} mm {word} in {label} ({num(old_w, step)} → {num(new_w, step)} mm)",
                        "cavity", _recess_key(recess, old))
    f._cavity = {"dims": [(label, old_w, new_w)],  # noqa: SLF001 — read by _merge_recesses only
                 "walls": [w for pair in zip(*walls) for w in pair] if None not in walls else None}
    f.plain = _cavity_text(noun_at, f._cavity)  # noqa: SLF001
    return f


def _cavity_text(noun_at: str, info: dict) -> str:
    """'inner cavity at (20, 20, 20) got smaller: 34 × 34 × 34 → 32 × 32 × 32 mm (walls 3 → 4 mm thick)'."""
    dims = sorted(info["dims"])
    deltas = [b - a for _, a, b in dims]
    step = min((abs(d) for d in deltas if d), default=None)
    word = "bigger" if all(d > 0 for d in deltas) else "smaller" if all(d < 0 for d in deltas) else "a different size"
    if len(dims) == 1:
        (label, a, b), = dims
        text = f"{noun_at} got {num(abs(b - a), step)} mm {word} in {label} ({num(a, step)} → {num(b, step)} mm)"
    elif [d[0] for d in dims] == ["X", "Y", "Z"]:
        text = (f"{noun_at} got {word}: {' × '.join(num(a, step) for _, a, _ in dims)} → "
                f"{' × '.join(num(b, step) for _, _, b in dims)} mm")
    else:
        text = f"{noun_at} got {word}: " + ", ".join(f"{num(a, step)} → {num(b, step)} mm in {label}" for label, a, b in dims)
    walls = info["walls"]
    if walls:
        olds, news = walls[0::2], walls[1::2]
        tol = 1e-6 * max(max(olds), max(news), 1.0)
        if max(olds) - min(olds) <= tol and max(news) - min(news) <= tol and abs(news[0] - olds[0]) > tol:
            wstep = abs(news[0] - olds[0])
            text += f" (walls {num(olds[0], wstep)} → {num(news[0], wstep)} mm thick)"
    return text


def _recess_finding(what: str, magnitude: float, at, noun_at: str, tail: str, feature: str, key) -> Finding:
    """A change to a pocket or slot, kept mergeable: one recess changing two ways is one line."""
    f = _finding(what, magnitude, at, "surface", f"{noun_at} got {tail}", feature)
    f._recess = (key, noun_at, tail)  # noqa: SLF001 — read by _merge_recesses only
    return f


def _recess_key(r: _Recess, side: Side) -> tuple:
    return (r.noun, r.centre, r.depth_dir, side.scale)


def _same_recess(k1: tuple, k2: tuple) -> bool:
    (n1, c1, d1, scale), (n2, c2, d2, _) = k1, k2
    if n1 != n2 or (d1 is None) != (d2 is None):
        return False
    gap = np.asarray(c2) - np.asarray(c1)
    if d1 is not None:
        if _angle(d1, d2) > 1e-3:
            return False
        gap = gap - np.dot(gap, d1) * np.asarray(d1)
    return float(np.linalg.norm(gap)) <= 1e-4 * scale


def _single_plane(p: _Plane, old: Side, new: Side, floor: float) -> Finding:
    f = p.finding
    step = abs(p.delta) or None
    axis = axis_index(p.n)
    tol = max(10 * floor, 1e-6 * old.scale)

    boss_old = _boss_height(old, p.a, p.i)
    if boss_old and _is_body(old, boss_old[2]):
        boss_old = None  # the round face is the part itself (a shaft): its end is the part's end
    boss_new = _boss_height(new, p.b, p.j) if boss_old else None
    if boss_old and boss_new:
        h0, h1 = boss_old[0], boss_new[0]
        word = _change_words(h1 - h0, "taller", "shorter")
        return _finding(f.what, f.magnitude_mm, f.at, f.kind,
                        f"boss at {where(boss_old[1], boss_old[2].axis)} got {num(abs(h1 - h0), step)} mm {word} "
                        f"({num(h0, step)} → {num(h1, step)} mm)", "boss")

    if p.s:
        partner = _facing_partner(p, old, new, floor)
        if partner is not None:
            w0, w1 = abs(partner - p.a.offset), abs(partner - p.b.offset)
            recess = _gap_recess(old, p.n, min(partner, p.a.offset), max(partner, p.a.offset), p.a.centroid)
            long_way = recess.length is not None and w0 > recess.length
            word = _change_words(w1 - w0, "longer", "shorter") if long_way else _change_words(w1 - w0, "wider", "narrower")
            if axis is not None:
                wall = f"the {'+' if (p.a.offset - partner) * p.n[axis] > 0 else '-'}{'XYZ'[axis]} wall"
            else:
                wall = "one wall"
            across = f" {_dir_name(old, p.n)}" if long_way else ""
            return _recess_finding(f.what, f.magnitude_mm, f.at, f"{recess.noun} at {recess.at()}",
                                   f"{num(abs(w1 - w0), step)} mm {word}{across} ({num(w0, step)} → {num(w1, step)} mm); "
                                   f"{wall} moved {moved(p.delta * p.n, step)}",
                                   _recess_feature(recess.noun), _recess_key(recess, old))

        if _at_end(old, p.a, p.s, tol):
            lo0, hi0 = old.span(p.n)
            lo1, hi1 = new.span(p.n)
            d0, d1 = hi0 - lo0, hi1 - lo1
            if abs((d1 - d0) - p.delta * p.s) <= max(tol, 1e-3 * abs(p.delta)):
                # Only this end moved (the other end of the part is a different face): say which.
                word = _size_word(old, axis, d1 - d0)
                end = _end_name(old, p.n, p.s)
                if word in ("thicker", "thinner"):
                    end = end.replace(" end", " side")
                return _finding(f.what, f.magnitude_mm, f.at, f.kind,
                                f"part got {num(abs(d1 - d0), step)} mm {word} "
                                f"{_dir_name(old, p.n)} ({num(d0, step)} → {num(d1, step)} mm); "
                                f"{end} moved {_end_move(p, step)}", "size")

    legs0, legs1 = chamfer_legs(old, p.i), chamfer_legs(new, p.j)
    if legs0 and legs1:
        (a0, b0), corner, e = legs0
        (a1, b1), _, _ = legs1
        size_step = abs(max(a1, b1) - max(a0, b0)) or None

        def legs(x: float, y: float) -> str:
            return num(x, size_step) if abs(x - y) <= max(1e-3 * max(x, y), floor) else \
                f"{num(x, size_step)} × {num(y, size_step)}"

        return _finding(f.what, f.magnitude_mm, tuple(map(float, corner)), f.kind,
                        f"chamfer {legs(a0, b0)} → {legs(a1, b1)} mm {_corner_text(corner, e)}", "chamfer")

    if p.s:
        h0 = _rim(old, p.a, p.s, p.a.offset, floor)
        h1 = _rim(new, p.b, p.s, p.b.offset, floor)
        if h0 and h1:
            recess = _floor_recess(old, p.a, p.s, h0)
            word = _change_words(h1 - h0, "deeper", "shallower")
            return _recess_finding(f.what, f.magnitude_mm, f.at, f"{recess.noun} at {recess.at()}",
                                   f"{num(abs(h1 - h0), step)} mm {word} ({num(h0, step)} → {num(h1, step)} mm)",
                                   recess.noun if recess.noun in ("pocket", "slot", "step") else "slot",
                                   _recess_key(recess, old))
    return _finding(f.what, f.magnitude_mm, f.at, f.kind, _generic_plane(p), "face")


def _generic_plane(p: _Plane) -> str:
    axis = axis_index(p.n)
    if axis is not None:
        c = "xyz"[axis]
        step = abs(p.delta) or None
        sign = p.n[axis]
        return (f"a flat face moved {moved(p.delta * p.n, step)} "
                f"({c} {num(p.a.offset * sign, step)} → {num(p.b.offset * sign, step)})")
    outward = p.delta * p.s
    # Side unknown: the signed direction it moved in, never the bare axis (which may point backwards).
    how = ("outward" if outward > 0 else "inward") if p.s else f"along {direction(p.delta * p.n)}"
    return f"a sloped face near {plain_point(p.b.centroid)} moved {plain_len(abs(p.delta))} {how}"


# --- other faces ------------------------------------------------------------------------------


def _round_noun(f) -> str:
    if f.type != "cylinder":
        return {"torus": "rounded edge", "sphere": "ball-shaped face", "cone": "cone-shaped face"}.get(f.type, "curved face")
    full = _sweep(f) >= math.radians(179)
    if _convex_round(f):
        return "boss" if full else "rounded face"
    return "hole" if full else "rounded face"


def _surface_text(a, b, floor: float) -> tuple[str, str]:
    """(plain text, feature) for a changed non-plane analytic face."""
    from theseus.diff.brep import _surface_changes

    changes = [(w, m) for w, m in _surface_changes(a, b) if abs(m) > floor]
    noun = _round_noun(a)
    feature = "boss" if noun == "boss" else "hole" if noun == "hole" else "face"
    at_axis = a.axis if a.type in ("cylinder", "torus") else None
    here = where(a.origin if a.origin is not None else a.centroid, at_axis)
    parts = []
    for w, m in changes:
        step = abs(m) or None
        if w.startswith("tilted"):
            parts.append(f"{noun} at {here} {w}")
        elif w == "radius" and a.type == "cylinder" and noun in ("boss", "hole"):
            parts.append(f"{noun} at {here} got {_change_words(m, 'wider', 'narrower')}: "
                         f"Ø{num(2 * a.radius, step)} → Ø{num(2 * b.radius, step)} mm")
        elif w == "radius" and a.type == "sphere":
            parts.append(f"{noun} at {here} got {_change_words(m, 'bigger', 'smaller')}: "
                         f"Ø{num(2 * a.radius, step)} → Ø{num(2 * b.radius, step)} mm")
        elif w == "radius" and a.type == "torus":
            parts.append(f"{noun} at {here}: ring radius R{num(a.radius, step)} → R{num(b.radius, step)} mm")
        elif w in ("radius", "minor radius"):
            r0, r1 = (a.radius2, b.radius2) if w == "minor radius" else (a.radius, b.radius)
            parts.append(f"{noun} at {here}: radius R{num(r0, step)} → R{num(r1, step)} mm")
        elif w in ("axis", "centre", "apex"):
            if a.origin is not None and b.origin is not None:
                d = np.asarray(b.origin) - np.asarray(a.origin)
                if a.axis is not None and w == "axis":
                    d = d - np.dot(d, a.axis) * a.axis
                parts.append(f"{noun} moved {moved(d, step)}: {here} → "
                             f"{where(b.origin if b.origin is not None else b.centroid, at_axis, step)}")
            else:
                parts.append(f"{noun} moved {plain_len(m)}")
        elif w == "half-angle":
            parts.append(f"{noun} at {here}: angle {num(math.degrees(2 * a.radius2))}° → "
                         f"{num(math.degrees(2 * b.radius2))}°")
    return "; ".join(dict.fromkeys(parts)) or f"{noun} at {here} changed", feature


def _face_noun(f) -> str:
    axis = axis_index(f.axis) if f.axis is not None else None
    area = f"{grouped(f.area, 0 if f.area >= 10 else 2)} mm²"
    if f.type == "plane":
        if axis is not None:
            return f"a flat face at {'xyz'[axis]} = {num(f.offset * f.axis[axis])} ({area})"
        return f"a sloped flat face near {plain_point(f.centroid)} ({area})"
    if f.type == "cylinder" and f.origin is not None:
        return f"a round face Ø{num(2 * f.radius)} at {where(f.origin, f.axis)} ({area})"
    return f"a curved face near {plain_point(f.centroid)} ({area})"


def _boss_groups(items: list[tuple[Finding, int | None, int | None]], side: Side, index: int) -> list[tuple[list, str]]:
    """Added (or removed) round bosses: a convex round face plus the flat top on its axis.
    Returns [(the findings it accounts for, plain text)]."""
    out = []
    taken: set[int] = set()
    for x, (f, *ids) in enumerate(items):
        k = ids[index]
        c = side.faces[k]
        if x in taken or c.type != "cylinder" or not _convex_round(c):
            continue
        members = [x]
        sweep = _sweep(c)
        for y, (g, *gids) in enumerate(items):
            other = side.faces[gids[index]]
            if y != x and y not in taken and other.type == "cylinder" and abs(other.radius - c.radius) < 1e-6 \
                    and _angle(other.axis, c.axis) <= _PARALLEL and _lateral(c.origin, other.origin, c.axis) < 1e-6:
                members.append(y)
                sweep += _sweep(other)
        if sweep < math.radians(359):
            continue
        tops = [y for y, (g, *gids) in enumerate(items) if y not in taken and y not in members
                and side.faces[gids[index]].type == "plane"
                and (h := _boss_height(side, side.faces[gids[index]], gids[index])) is not None
                and abs(h[2].radius - c.radius) < 1e-6 and _lateral(h[1], c.origin, c.axis) < 1e-6]
        lo, hi = _axial_span(c)
        for y in members[1:]:
            l2, h2 = _axial_span(side.faces[items[y][1 + index]])
            lo, hi = min(lo, l2), max(hi, h2)
        members += tops[:1]
        taken |= set(members)
        out.append(([items[y][0] for y in members],
                    f"Ø{num(2 * c.radius)} boss, {num(hi - lo)} mm tall, at {where(c.origin, c.axis)}"))
    return out


@dataclass
class Opening:
    """A rectangular cutout or pocket recognised from its flat walls (see _opening_groups)."""
    centre: np.ndarray
    axis: np.ndarray  # the direction it's cut in
    sizes: tuple[float, float]
    depth: float
    through: bool

    def noun(self) -> str:
        a, b = self.sizes
        shape = "square" if abs(a - b) <= 1e-6 * max(a, b, 1.0) else "rectangular"
        return f"{num(a)} × {num(b)} mm {shape} " + ("through cutout" if self.through else
                                                      f"pocket, {num(self.depth)} mm deep,")

    def at(self) -> str:
        return f"at {where(self.centre, self.axis)}"


_MAX_OPENING_PAIRS = 400  # facing wall pairs searched for rectangular cutouts (the search grows as their square)


def _opening_groups(items: list[tuple[Finding, int | None, int | None]], side: Side,
                    index: int) -> list[tuple[list, str, Opening]]:
    """Added (or removed) rectangular cutouts and pockets: four flat walls facing into one box of
    empty space, two pairs at right angles, each wall exactly as long as the other pair is far apart
    (so nothing else is cut into them), plus the floor if it's a pocket. [(findings, text, opening)]."""
    walls = []
    for x, (f, *ids) in enumerate(items):
        k = ids[index]
        g = side.faces[k]
        s = side.side_of(k)
        if g.type == "plane" and g.axis is not None and s:
            walls.append((x, g, s))
    if len(walls) > 2 * _MAX_OPENING_PAIRS:
        return []
    pairs = []  # (x of the lower wall, x of the upper, normal, lower offset, upper offset)
    for a in range(len(walls)):
        for b in range(a + 1, len(walls)):
            (xa, ga, sa), (xb, gb, sb) = walls[a], walls[b]
            if _angle(ga.axis, gb.axis) > _PARALLEL or sa == sb:
                continue
            (xl, gl, sl), (xu, gu, su) = sorted((walls[a], walls[b]), key=lambda w: w[1].offset)
            if sl > 0 > su and gu.offset - gl.offset > 1e-9:  # each looks across the empty space at the other
                pairs.append((xl, xu, gl, gu))
    if len(pairs) > _MAX_OPENING_PAIRS:
        return []  # a part reworked wholesale: its faces are listed as they are, not grouped into cutouts
    axes = [tuple(float(v) for v in pair[2].axis) for pair in pairs]
    out, taken = [], set()
    for p in range(len(pairs)):
        for q in range(p + 1, len(pairs)):
            (a1, b1, l1, u1), (a2, b2, l2, u2) = pairs[p], pairs[q]
            if a1 in taken or b1 in taken or a2 in taken or b2 in taken or len({a1, b1, a2, b2}) < 4:
                continue
            x1, y1, z1 = axes[p]
            x2, y2, z2 = axes[q]
            if abs(x1 * x2 + y1 * y2 + z1 * z2) > 1e-6:
                continue
            w1, w2 = u1.offset - l1.offset, u2.offset - l2.offset
            depth = l1.area / w2
            tol = 1e-3 * max(depth, w1, w2)
            if any(abs(g.area / w - depth) > tol for g, w in ((u1, w2), (l2, w1), (u2, w1))):
                continue  # not four plain walls of one box: something else cuts into them
            members = {a1, b1, a2, b2}
            n1, n2 = l1.axis, l2.axis
            d = np.cross(n1, n2)
            d /= np.linalg.norm(d)
            # Every wall stands within the other pair's span, all at the same depth.
            if not all(l2.offset - tol <= float(np.dot(g.centroid, n2)) <= u2.offset + tol for g in (l1, u1)) or \
                    not all(l1.offset - tol <= float(np.dot(g.centroid, n1)) <= u1.offset + tol for g in (l2, u2)):
                continue
            mids = [float(np.dot(g.centroid, d)) for g in (l1, u1, l2, u2)]
            if max(mids) - min(mids) > tol:
                continue
            centre = (l1.offset + w1 / 2) * n1 + (l2.offset + w2 / 2) * n2 + mids[0] * d
            reach = depth / 2 + max(1e-3, 1e-3 * depth)
            ends = [side.inside(centre + sign * reach * d) for sign in (1, -1)]
            if all(ends):
                continue  # closed both ways: a hollow, not an opening
            floor = []
            if any(ends):
                sign = 1 if ends[0] else -1
                end = float(np.dot(centre, d)) + sign * depth / 2
                floor = [x for x, g, s in walls if x not in members and abs(float(np.dot(g.axis, d))) > 1 - 1e-9
                         and abs(float(np.dot(g.centroid, d)) - end) <= tol and abs(g.area - w1 * w2) <= tol * (w1 + w2)
                         and _lateral(g.centroid, centre, d) <= tol]
            sizes = (w1, w2) if (axis_index(n1) or 0) <= (axis_index(n2) or 0) else (w2, w1)
            opening = Opening(centre, d, sizes, depth, not any(ends))
            members |= set(floor[:1])
            taken |= members
            out.append(([items[x][0] for x in sorted(members)], f"{opening.noun()} {opening.at()}", opening))
    return out


def replaced(findings: list[Finding]) -> list[Finding]:
    """A hole removed and a rectangular cutout added round the same axis (or the other way) is one
    change: 'Ø10 through hole at (50, 25) replaced by a 10 × 10 mm square through cutout'."""
    holes = [f for f in findings if getattr(f, "_hole", None) is not None]
    openings = [f for f in findings if getattr(f, "_opening", None) is not None]
    gone: set[int] = set()
    out = []
    for o in openings:
        op: Opening = o._opening  # noqa: SLF001
        for h in holes:
            hole = h._hole  # noqa: SLF001
            if id(h) in gone or {h.kind, o.kind} != {"added", "removed"} or _angle(hole.axis, op.axis) > 1e-6 \
                    or _lateral(hole.origin, op.centre, op.axis) > 0.25 * min(op.sizes):
                continue
            from theseus.diff.features import _hole_at

            hole_words = f"Ø{num(hole.diameter)} {hole.kind} {_hole_at(hole)}"
            box_words = f"a {op.noun().rstrip(',')}"
            plain = f"{hole_words} replaced by {box_words}" if h.kind == "removed" else \
                f"{box_words[2:]} {op.at()} replaced by a Ø{num(hole.diameter)} {hole.kind}"
            out.append(Finding(f"{h.what}; {o.what}" if h.kind == "removed" else f"{o.what}; {h.what}",
                               max(h.magnitude_mm, o.magnitude_mm), tuple(map(float, op.centre)), "surface",
                               plain=plain, feature="pocket"))
            gone |= {id(h), id(o)}
            break
    if not out:
        return findings
    return [f for f in findings if id(f) not in gone] + out


# --- entry point ------------------------------------------------------------------------------


def describe(face_findings: list[tuple[Finding, int | None, int | None]], old_faces: list, new_faces: list,
             old_shape, new_shape, floor: float, frame: np.ndarray | None = None) -> list[Finding]:
    """Findings from compare_breps' face findings ((finding, old face, new face) each), worded
    plainly. Pairs that are one change (a slot's two walls) become one finding; every other
    finding keeps its technical `what` and gains `plain` and `feature`.
    frame: the rotation the old version was lined up by, if any (see Side)."""
    from theseus.diff.brep import _surface_changes

    old, new = Side(old_faces, old_shape, frame), Side(new_faces, new_shape, frame)
    out: list[Finding] = []
    planes: list[_Plane] = []
    added, removed = [], []
    for f, i, j in face_findings:
        try:
            if f.kind == "added" and j is not None:
                added.append((f, None, j))
                continue
            if f.kind == "removed" and i is not None:
                removed.append((f, i, None))
                continue
            if i is None or j is None:
                out.append(f)
                continue
            a, b = old_faces[i], new_faces[j]
            if a.type == "plane" and b.type == "plane":
                tilt = [m for w, m in _surface_changes(a, b) if w.startswith("tilted") and abs(m) > floor]
                if not tilt:
                    planes.append(_Plane(f, i, j, a, b, old.side_of(i)))
                    continue
                f.plain = f"a flat face near {plain_point(b.centroid)} tilted " \
                          f"{num(math.degrees(_angle(a.axis, b.axis)), decimals=3)}° " \
                          f"(its far edge moves {plain_len(tilt[0])})"
                f.feature = "face"
            elif a.type in ("cylinder", "cone", "sphere", "torus"):
                f.plain, f.feature = _surface_text(a, b, floor)
            elif not f.plain:
                f.plain = f"a curved surface near {plain_point(f.at) if f.at else plain_point(b.centroid)} " \
                          f"is up to {plain_len(f.magnitude_mm)} off"
                f.feature = "face"
        except Exception:  # noqa: BLE001 — wording must never cost a finding
            pass
        out.append(f)

    paired: set[int] = set()
    try:
        merged = []
        for p, q in _pair_planes(planes):
            merged.append(_pair_text(p, q, old, new, floor))
            paired |= {id(p), id(q)}
        out += merged
    except Exception:  # noqa: BLE001 — unpaired, each plane still gets its own line
        paired = set()
    for p in planes:
        if id(p) in paired:
            continue
        try:
            out.append(_single_plane(p, old, new, floor))
        except Exception:  # noqa: BLE001
            p.finding.plain = _generic_plane(p)
            p.finding.feature = "face"
            out.append(p.finding)

    for group, side, index, verb in ((added, new, 2, "added"), (removed, old, 1, "removed")):
        accounted: set[int] = set()
        try:
            for members, text in _boss_groups(group, side, index - 1):
                out.append(_finding("; ".join(m.what for m in members), max(m.magnitude_mm for m in members),
                                    members[0].at, verb, f"{verb} {text}", "boss"))
                accounted |= {id(m) for m in members}
            rest = [item for item in group if id(item[0]) not in accounted]
            for members, text, opening in _opening_groups(rest, side, index - 1):
                f = _finding("; ".join(m.what for m in members), max(m.magnitude_mm for m in members),
                             tuple(map(float, opening.centre)), verb, f"{verb} {text}", "pocket")
                f._opening = opening  # noqa: SLF001 — read by replaced()
                out.append(f)
                accounted |= {id(m) for m in members}
        except Exception:  # noqa: BLE001
            accounted = set()
        for f, *ids in group:
            if id(f) in accounted:
                continue
            try:
                k = ids[index - 1]
                chamfer = chamfer_legs(side, k) if side.faces[k].type == "plane" else None
                if chamfer:
                    (a, b), corner, e = chamfer
                    size = num(a) if abs(a - b) <= max(1e-3 * max(a, b), floor) else f"{num(a)} × {num(b)}"
                    f.plain = f"{verb} {size} mm chamfer {_corner_text(corner, e)}"
                    f.feature = "chamfer"
                    f.at = tuple(map(float, corner))
                else:
                    f.plain = f"{verb} {_face_noun(side.faces[k])}"
                    f.feature = "face"
            except Exception:  # noqa: BLE001
                pass
            out.append(f)
    return _merge_same(_merge_recesses(out))


def describe_cheap(face_findings: list[tuple[Finding, int | None, int | None]], old_faces: list,
                   new_faces: list, floor: float) -> list[Finding]:
    """Plain wording without reading the shapes (for quick first looks): faces only."""
    out = []
    for f, i, j in face_findings:
        try:
            if i is not None and j is not None and old_faces[i].type == new_faces[j].type == "plane" \
                    and _angle(old_faces[i].axis, new_faces[j].axis) <= _PARALLEL:
                a, b = old_faces[i], new_faces[j]
                f.plain, f.feature = _generic_plane(_Plane(f, i, j, a, b, 0)), "face"
            elif f.kind in ("added", "removed"):
                face = new_faces[j] if f.kind == "added" else old_faces[i]
                f.plain, f.feature = f"{f.kind} {_face_noun(face)}", "face"
        except Exception:  # noqa: BLE001
            pass
        out.append(f)
    return out


def _merge_recesses(findings: list[Finding]) -> list[Finding]:
    """One line per pocket or slot: 'pocket at (50, 25) got 6 mm longer in X (30 → 36 mm) and 3 mm
    deeper (5 → 8 mm)', not the pocket twice under two names."""
    out: list[Finding] = []
    seen: list[tuple[tuple, Finding]] = []
    for f in findings:
        info = getattr(f, "_recess", None)
        if info is None:
            out.append(f)
            continue
        key, noun_at, tail = info
        first = next((g for k, g in seen if _same_recess(k, key)), None)
        if first is None:
            seen.append((key, f))
            out.append(f)
            continue
        _, _, tails = first._recess  # noqa: SLF001
        tails = f"{tails} and {tail}"
        first._recess = (key, noun_at, tails)  # noqa: SLF001
        a, b = getattr(first, "_cavity", None), getattr(f, "_cavity", None)
        if a is not None and b is not None:
            # A hollow's walls moving three ways is one line, with every size once, not a phrase per pair.
            a["dims"] += [d for d in b["dims"] if d[0] not in {x[0] for x in a["dims"]}]
            a["walls"] = a["walls"] + b["walls"] if a["walls"] is not None and b["walls"] is not None else None
            first.plain = _cavity_text(noun_at, a)
        else:
            first.plain = f"{noun_at} got {tails}"
        first.what = f"{first.what}; {f.what}"
        first.magnitude_mm = max(first.magnitude_mm, f.magnitude_mm)
    return out


# Wordings that name one feature by where it is ("hole at (50, 25) got wider", "part got 2 mm longer"):
# two findings with the same such words are one change seen on two faces (a hole split into halves).
_ONE_FEATURE = ("hole", "boss", "slot", "pocket", "step", "cavity", "fillet", "chamfer", "size", "wall")


def _merge_same(findings: list[Finding]) -> list[Finding]:
    """One line per plain change: a hole split into two half faces still widened once. Only a named
    feature's line merges silently; equal words about bare faces ("added a flat face at z = 10 (25 mm²)")
    may be two separate faces, so the line says how many ("(×2)") rather than undercounting."""
    out: list[Finding] = []
    seen: dict[tuple, Finding] = {}
    counts: dict[int, int] = {}
    for f in findings:
        key = (f.plain, f.feature, f.kind) if f.plain else None
        if key and key in seen:
            first = seen[key]
            first.what = f"{first.what}; {f.what}"
            first.magnitude_mm = max(first.magnitude_mm, f.magnitude_mm)
            if first.feature not in _ONE_FEATURE:
                counts[id(first)] = counts.get(id(first), 1) + 1
            continue
        if key:
            seen[key] = f
        out.append(f)
    for f in out:
        if id(f) in counts:
            f.plain = f"{f.plain} (×{counts[id(f)]})"
    return out
