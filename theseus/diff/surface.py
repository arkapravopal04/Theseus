"""Comparison when at least one side is a triangle mesh (STL, 3MF, ...).

Same triangulation on both sides (the common "re-exported from the same CAD, one dimension
changed" case): exact per-vertex deltas, limited only by the file's float precision.

Otherwise: the distance from each side's vertices to the other side's surface, both ways
(a symmetric, vertex-sampled Hausdorff distance). Vertices lie *on* the true surface, but the
flat triangles between them cut corners on curved geometry (chord error) — so a coarse STL of
an unchanged part differs from its STEP by up to that chord error. Each triangle's chord
error is estimated from its own shape (height × bend angle to its neighbours ÷ 8, exact for a
tessellated circle), and a distance measured *to* a triangle only counts as a difference when
it exceeds that triangle's error. Flat regions keep float-precision sensitivity; coarsely
meshed curves get the looser limit they need.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import trimesh
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.GeomAbs import GeomAbs_Plane
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.gp import gp_Pnt
from scipy.spatial import cKDTree

from theseus.diff import Finding, PreciseDiff
from theseus.diff.brep import KERNEL_PRECISION_MM
from theseus.fmt import fmt_len, fmt_point, num, plain_len, plain_point
from theseus.mesh import tessellate
from theseus.model import Model, part_of

MAX_SAMPLES = 50_000
MAX_REGIONS = 5
_FLOAT32_REL = 2.0**-22  # two float32 ulps, relative — most mesh formats store float32
# Bends sharper than this between neighbouring triangles are taken as real edges, not a
# tessellated curve. Coarse exports of small fillets bend ~40° per triangle; CAD edges are
# usually 90°.
_SMOOTH_BEND = np.radians(60)


@dataclass
class _Side:
    """One version as triangles, plus — for an exact B-rep — which face each triangle belongs
    to, so distances to it can be measured on the true surface instead of the tessellation."""

    mesh: trimesh.Trimesh
    owners: np.ndarray | None = None
    surfaces: list | None = None  # Geom_Surface per B-rep face; None where the face is planar


def _side(model: Model, deflection: float) -> _Side:
    if model.kind == "mesh":
        return _Side(model.mesh)
    # Mesh a copy: triangulations attach to the shape, and this fine one would otherwise be
    # inherited by previews and exports of the same model (slow to draw, huge to export).
    shape = BRepBuilderAPI_Copy(part_of(model.shape), False, False).Shape()
    vertices, faces, owners, brep_faces = tessellate(shape, deflection)
    # process=True welds the per-face vertex copies; it keeps the face order, so owners still line up.
    surfaces = [None if BRepAdaptor_Surface(f, True).GetType() == GeomAbs_Plane else BRep_Tool.Surface_s(f)
                for f in brep_faces]
    return _Side(trimesh.Trimesh(vertices, faces), owners, surfaces)


def _exact_distance(points: np.ndarray, dist: np.ndarray, tri: np.ndarray, side: _Side,
                    tessellation_error: np.ndarray, floor: float) -> tuple[np.ndarray, np.ndarray]:
    """Refine tessellation distances to a B-rep by projecting onto the true surface of the face
    each point landed on. Returns (distances, per-point limits)."""
    dist = dist.copy()
    limit = np.full(len(points), floor + KERNEL_PRECISION_MM)
    for k in np.nonzero(dist > floor)[0]:
        surface = side.surfaces[side.owners[tri[k]]]
        if surface is None:
            continue  # planar faces tessellate exactly
        proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*points[k]), surface)
        exact = proj.LowerDistance() if proj.NbPoints() else None
        # The untrimmed surface extends past the face; only trust a projection that agrees with
        # the tessellation to within the tessellation's own error.
        if exact is not None and abs(exact - dist[k]) <= tessellation_error[tri[k]] + floor:
            dist[k] = exact
        else:
            limit[k] = tessellation_error[tri[k]] + floor
    return dist, limit


def chord_errors(mesh: trimesh.Trimesh) -> np.ndarray:
    """Per-triangle estimate of how far the mesh strays from the smooth surface it approximates.

    Across an edge where neighbouring triangles bend by θ (a tessellated curve rather than a
    real sharp edge), the true surface bulges out of the triangle of height h by about h·θ/8.
    Each triangle also takes its neighbours' values: the nearest triangle to a point isn't
    always the one carrying the bulge.
    """
    err = np.zeros(len(mesh.faces))
    if not len(mesh.face_adjacency):
        return err
    f1, f2 = mesh.face_adjacency.T
    theta = mesh.face_adjacency_angles
    edges = mesh.face_adjacency_edges
    length = np.maximum(np.linalg.norm(mesh.vertices[edges[:, 0]] - mesh.vertices[edges[:, 1]], axis=1), 1e-12)
    longest = np.linalg.norm(mesh.vertices[mesh.faces] - np.roll(mesh.vertices[mesh.faces], 1, axis=1), axis=2).max(axis=1)
    # Height of each triangle across the shared edge (never more than its longest edge, which
    # tames slivers). Take the smaller of the two: a long fillet strip meeting a small corner
    # patch across its short end doesn't curve along its length.
    height = np.minimum(np.minimum(2 * mesh.area_faces[f1] / length, longest[f1]),
                        np.minimum(2 * mesh.area_faces[f2] / length, longest[f2]))
    sag = np.where(theta < _SMOOTH_BEND, height * theta / 8, 0.0)
    # Summed over a triangle's edges: on a cylinder only one edge bends, but a doubly curved
    # patch (a sphere-like fillet corner) bends across two and bulges out roughly twice as far.
    np.add.at(err, f1, sag)
    np.add.at(err, f2, sag)
    spread = err.copy()
    np.maximum.at(spread, f1, err[f2])
    np.maximum.at(spread, f2, err[f1])
    return spread * 1.5  # margin: h·θ/8 is an estimate, not a bound


def _sample(count: int, rng: np.random.Generator) -> np.ndarray:
    """Indices of the vertices to measure (all of them, up to MAX_SAMPLES)."""
    if count <= MAX_SAMPLES:
        return np.arange(count)
    return np.sort(rng.choice(count, MAX_SAMPLES, replace=False))


def _distance(points: np.ndarray, mesh: trimesh.Trimesh) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(closest point on the surface, distance to it, index of the nearest triangle) for each point."""
    if not len(points):
        return np.zeros((0, 3)), np.zeros(0), np.zeros(0, dtype=int)
    closest, dist, tri = trimesh.proximity.closest_point(mesh, points)
    return closest, dist, tri


# --- what a deviating area is: a cylinder that changed, or a surface that moved -----------------


@dataclass
class _Cylinder:
    """A cylindrical patch recognised in a mesh (trimesh has no feature tree: it's fitted)."""

    centre: np.ndarray  # on the axis, halfway along the patch
    axis: np.ndarray  # unit vector
    radius: float
    half_length: float
    hole: bool  # concave (material outside the circle): a hole or bore, not a boss
    full: bool  # goes all the way round (not a fillet or a partial arc)

    def holds(self, points: np.ndarray) -> np.ndarray:
        rel = points - self.centre
        along = rel @ self.axis
        radial = np.linalg.norm(rel - np.outer(along, self.axis), axis=1)
        tol = 0.01 * self.radius + 1e-6
        return (np.abs(radial - self.radius) <= tol) & (np.abs(along) <= self.half_length + tol)

    def coaxial(self, other: "_Cylinder") -> bool:
        if abs(abs(float(self.axis @ other.axis)) - 1.0) > 1e-4:
            return False
        rel = other.centre - self.centre
        off = np.linalg.norm(rel - (rel @ self.axis) * self.axis)
        return bool(off <= 0.01 * min(self.radius, other.radius) + 1e-6)


def _cylinders(mesh: trimesh.Trimesh) -> list[_Cylinder]:
    """Smooth patches of the mesh (neighbouring triangles bending less than a real edge) that a
    cylinder fits to within 1% of its radius."""
    if not len(mesh.face_adjacency):
        return []
    smooth = mesh.face_adjacency[mesh.face_adjacency_angles < _SMOOTH_BEND]
    groups = trimesh.graph.connected_components(smooth, nodes=np.arange(len(mesh.faces)), min_len=6)
    found = []
    for group in groups:
        normals, weights = mesh.face_normals[group], mesh.area_faces[group]
        if weights.sum() <= 0:
            continue
        scatter = (normals * weights[:, None]).T @ normals / weights.sum()
        values, vectors = np.linalg.eigh(scatter)
        axis = vectors[:, 0]
        # A cylinder's normals all lie in one plane (across the axis), and spread out within it.
        if values[1] < 0.02 or np.abs(normals @ axis).max() > 0.02:
            continue
        points = mesh.vertices[np.unique(mesh.faces[group])]
        u = np.cross(axis, [1.0, 0, 0] if abs(axis[0]) < 0.9 else [0, 1.0, 0])
        u /= np.linalg.norm(u)
        v = np.cross(axis, u)
        xy = np.stack([points @ u, points @ v], axis=1)
        a = np.column_stack([2 * xy, np.ones(len(xy))])
        (cx, cy, c), *_ = np.linalg.lstsq(a, (xy ** 2).sum(axis=1), rcond=None)
        r2 = c + cx * cx + cy * cy
        if r2 <= 0:
            continue
        radius = float(np.sqrt(r2))
        if np.abs(np.linalg.norm(xy - (cx, cy), axis=1) - radius).max() > 0.01 * radius + 1e-6:
            continue
        along = points @ axis
        mid = (along.max() + along.min()) / 2
        centre = cx * u + cy * v + mid * axis
        centroids = mesh.triangles_center[group]
        rel = centroids - centre
        radial = rel - np.outer(rel @ axis, axis)
        hole = float(np.einsum("ij,ij->i", radial, normals).mean()) < 0
        angles = np.sort(np.arctan2(xy[:, 1] - cy, xy[:, 0] - cx))
        gaps = np.diff(np.concatenate([angles, angles[:1] + 2 * np.pi]))
        found.append(_Cylinder(centre, axis, radius, float((along.max() - along.min()) / 2), hole,
                               bool(gaps.max() < np.radians(60))))
    return found


def _on_cylinder(points: np.ndarray, cylinders: list[_Cylinder]) -> _Cylinder | None:
    """The cylinder most of these points lie on, if any."""
    if not len(points):
        return None
    best, count = None, 0
    for cyl in cylinders:
        n = int(cyl.holds(points).sum())
        if n > count:
            best, count = cyl, n
    return best if count >= 0.5 * len(points) else None


def _components(n: int, edges: np.ndarray, points: np.ndarray, link: float) -> list[np.ndarray]:
    """Connected areas: points joined by a mesh edge, or closer than `link`."""
    pairs = cKDTree(points).query_pairs(link, output_type="ndarray") if n > 1 else np.zeros((0, 2), dtype=int)
    joined = np.vstack([edges.reshape(-1, 2), pairs]) if len(pairs) or len(edges) else np.zeros((0, 2), dtype=int)
    return trimesh.graph.connected_components(joined, nodes=np.arange(n), min_len=1)


def _cylinder_text(old: _Cylinder, new: _Cylinder) -> tuple[str, str, str] | None:
    """(technical, plain, feature) for a recognised hole or boss that changed, else None."""
    from theseus.diff.plain import moved, where

    if old.hole != new.hole or not (old.full and new.full):
        return None
    noun = "hole" if old.hole else "round boss"
    d_old, d_new = 2 * old.radius, 2 * new.radius
    axis_name = next((n for i, n in enumerate("XYZ") if abs(abs(old.axis[i]) - 1) < 1e-4), None)
    along = f"along {axis_name}" if axis_name else "on a tilted axis"
    resized = abs(d_new - d_old) > 1e-3 * max(d_old, d_new)
    if old.coaxial(new) and resized:
        step = abs(d_new - d_old)
        word = ("wider" if d_new > d_old else "narrower") if old.hole else ("thicker" if d_new > d_old else "thinner")
        return (f"cylinder (fitted to the mesh) Ø{d_old:.3f} → Ø{d_new:.3f} {along} at {fmt_point(old.centre)}",
                f"{noun} at {where(old.centre, old.axis)} got {word}: about Ø{num(d_old, step)} → Ø{num(d_new, step)} mm",
                "hole" if old.hole else "boss")
    parallel = abs(abs(float(old.axis @ new.axis)) - 1.0) <= 1e-4
    if parallel and not resized and not old.coaxial(new):
        rel = new.centre - old.centre
        shift = rel - (rel @ old.axis) * old.axis
        size = f"Ø{num(d_old)} " if old.hole else f"Ø{num(d_old)} "
        return (f"cylinder (fitted to the mesh) Ø{d_old:.3f} {along} moved from {fmt_point(old.centre)} "
                f"to {fmt_point(new.centre)}",
                f"{size}{noun} moved {moved(shift)}: {where(old.centre, old.axis)} → {where(new.centre, old.axis)}",
                "hole" if old.hole else "boss")
    return None


def _regions(nodes: dict, edges: np.ndarray, link: float, old_mesh: trimesh.Trimesh,
             new_mesh: trimesh.Trimesh) -> list[Finding]:
    """Group out-of-tolerance points into connected areas, worst first, and say what each is.

    nodes: arrays over the deviating points: "at" (where to report), "dev" (how far off),
    "sign" (+1 the surface moved outward there — material added, -1 inward — removed),
    "old"/"new" (the point on each version's surface). edges: pairs of node indices joined by a
    mesh edge."""
    at, dev, sign = nodes["at"], nodes["dev"], nodes["sign"]
    groups = sorted(_components(len(at), edges, at, link), key=lambda g: -float(dev[g].max()))
    old_cyl = new_cyl = None
    findings = []
    for g in groups[:MAX_REGIONS]:
        worst = g[int(np.argmax(dev[g]))]
        p, d = at[worst], float(dev[worst])
        if old_cyl is None:
            old_cyl, new_cyl = _cylinders(old_mesh), _cylinders(new_mesh)
        oc, nc = _on_cylinder(nodes["old"][g], old_cyl), _on_cylinder(nodes["new"][g], new_cyl)
        if oc is not None and nc is None:
            nc = next((c for c in new_cyl if c.coaxial(oc)), None)
        elif nc is not None and oc is None:
            oc = next((c for c in old_cyl if c.coaxial(nc)), None)
        text = _cylinder_text(oc, nc) if oc is not None and nc is not None else None
        if text is not None:
            findings.append(Finding(text[0], d, tuple(map(float, oc.centre)), "region", plain=text[1], feature=text[2]))
            continue
        outward = float((sign[g] > 0).mean())
        if outward >= 0.8 or outward <= 0.2:
            way = "outward" if outward >= 0.8 else "inward"
            hint = ""
            if oc is not None and oc.hole and oc.full:
                hint = " (looks like a hole got wider)" if way == "inward" else " (looks like a hole got smaller)"
            plain = f"the surface around {plain_point(p)} moved {way}, up to {plain_len(d)} off{hint}"
        else:
            plain = f"the surface around {plain_point(p)} changed shape, up to {plain_len(d)} off"
        what = f"surfaces differ by up to {fmt_len(d)} near {fmt_point(p)}"
        findings.append(Finding(what, d, tuple(map(float, p)), "region", plain=plain, feature="region"))
    rest = groups[MAX_REGIONS:]
    if rest:
        worst = max(float(dev[g].max()) for g in rest)
        findings.append(Finding(f"…and {len(rest)} more differing areas elsewhere", worst, None, "region",
                                plain=f"…and {len(rest)} more places differ elsewhere (up to {plain_len(worst)})",
                                feature="region"))
    return findings


def _edges_among(mesh: trimesh.Trimesh, picked: np.ndarray, node_of: np.ndarray) -> np.ndarray:
    """Mesh edges whose two ends are both deviating points, as node index pairs."""
    e = mesh.edges_unique
    keep = picked[e[:, 0]] & picked[e[:, 1]]
    return node_of[e[keep]]


def _measure(old_side: _Side, new_side: _Side, float_floor: float, rng: np.random.Generator) -> dict:
    """Both ways: every (sampled) vertex of each version against the other version's surface."""
    out = {k: [] for k in ("at", "dev", "limit", "sign", "old", "new", "src", "index")}
    for s, (src, dst) in enumerate(((new_side, old_side), (old_side, new_side))):  # new→old surface, then old→new
        index = _sample(len(src.mesh.vertices), rng)
        pts = np.asarray(src.mesh.vertices)[index]
        closest, dist, tri = _distance(pts, dst.mesh)
        # A mesh surface is only as accurate as its chord error; a B-rep is measured exactly.
        error = chord_errors(dst.mesh)
        if dst.surfaces is not None:
            dist, limit = _exact_distance(pts, dist, tri, dst, error, float_floor)
        else:
            limit = error[tri] + float_floor
        side = np.sign(np.einsum("ij,ij->i", pts - closest, dst.mesh.face_normals[tri])) if len(pts) else np.zeros(0)
        out["at"].append(pts)
        out["dev"].append(dist)
        out["limit"].append(limit)
        # A new point outside the old surface: material added (+). An old point outside the new one: removed (-).
        out["sign"].append(side if s == 0 else -side)
        out["new"].append(pts if s == 0 else closest)
        out["old"].append(closest if s == 0 else pts)
        out["src"].append(np.full(len(pts), s))
        out["index"].append(index)
    return {k: (np.vstack(v) if k in ("at", "old", "new") else np.concatenate(v)) for k, v in out.items()}


def _deviating_regions(m: dict, off: np.ndarray, old_side: _Side, new_side: _Side, link: float) -> list[Finding]:
    nodes = {k: m[k][off] for k in ("at", "dev", "sign", "old", "new")}
    src, index = m["src"][off], m["index"][off]
    edges = []
    base = 0
    for s, side in enumerate((new_side, old_side)):
        mine = np.nonzero(src == s)[0]
        picked = np.zeros(len(side.mesh.vertices), dtype=bool)
        picked[index[mine]] = True
        node_of = np.full(len(side.mesh.vertices), -1)
        node_of[index[mine]] = mine
        edges.append(_edges_among(side.mesh, picked, node_of))
        base += len(mine)
    return _regions(nodes, np.vstack(edges), link, old_side.mesh, new_side.mesh)


# --- the whole part got bigger or smaller -----------------------------------------------------


def _size_change(old_side: _Side, new_side: _Side, float_floor: float, old: Model, new: Model) -> Finding | None:
    """The new version is the old one stretched along X/Y/Z (a cube grown 20 → 22 mm): one change,
    "part got bigger", rather than a deviation at every corner. Verified by measuring the stretched
    old version against the new one; anything else that changed rules it out."""
    from theseus.diff.plain import moved

    a, b = old_side.mesh, new_side.mesh
    lo_a, hi_a = a.bounds
    lo_b, hi_b = b.bounds
    da, db = hi_a - lo_a, hi_b - lo_b
    if (da <= 0).any() or (db <= 0).any():
        return None
    s = db / da
    changed = np.abs(s - 1.0) > 1e-6
    if not changed.any():
        return None
    if a.is_watertight and b.is_watertight and a.volume and \
            abs(b.volume / a.volume / np.prod(s) - 1.0) > 1e-3:
        return None  # the volume didn't scale with the box: something else changed
    ca, cb = (lo_a + hi_a) / 2, (lo_b + hi_b) / 2
    stretched = trimesh.Trimesh(cb + (np.asarray(a.vertices) - ca) * s, a.faces, process=False)
    m = _measure(_Side(stretched), _Side(b, new_side.owners, new_side.surfaces), float_floor,
                 np.random.default_rng(0))
    if (m["dev"] > m["limit"]).any():
        return None

    def dims(d: np.ndarray, step: float) -> str:
        return " × ".join(num(x, step) for x in d)

    delta = db - da
    step = float(np.abs(delta[changed]).min())
    sizes = f"{dims(da, step)} → {dims(db, step)} mm"
    if changed.sum() == 1:
        k = int(np.nonzero(changed)[0][0])
        grew = delta[k] > 0
        word = ("taller" if grew else "shorter") if k == 2 else f"{'longer' if grew else 'shorter'} in {'XYZ'[k]}"
        plain = f"part got {plain_len(abs(delta[k]))} {word}: {sizes}"
    elif (delta[changed] > 0).all():
        plain = f"part got bigger: {sizes}"
    elif (delta[changed] < 0).all():
        plain = f"part got smaller: {sizes}"
    else:
        plain = f"part changed size: {sizes}"
    box_like = a.is_watertight and abs(abs(a.volume) / np.prod(da) - 1.0) < 1e-6
    if not box_like:
        if np.allclose(s, s[0], rtol=1e-6):
            plain += f" (the whole shape scaled ×{num(s[0], decimals=4)}, every feature with it)"
        else:
            plain += " (the whole shape stretched ×(" + ", ".join(num(x, decimals=4) for x in s) + "), every feature with it)"
    shift = cb - ca
    if np.linalg.norm(shift) > max(float_floor, 1e-9) * 10:
        plain += f", and its centre moved {moved(shift)}"
    what = (f"scaled ×({', '.join(f'{x:.6g}' for x in s)}) about the bounding-box centre: "
            f"{' × '.join(f'{x:.3f}' for x in da)} → {' × '.join(f'{x:.3f}' for x in db)} mm")
    corner = float(np.linalg.norm(np.maximum(np.abs(lo_b - lo_a), np.abs(hi_b - hi_a))))
    return Finding(what, corner, tuple(map(float, cb)), "surface", plain=plain, feature="size")


def compare_surfaces(old: Model, new: Model) -> PreciseDiff:
    bounds = [m.mesh.bounds if m.kind == "mesh" else None for m in (old, new)]
    deflection = 1e-3
    if old.kind == "brep" or new.kind == "brep":
        from theseus.metrics import bounding_box

        boxes = [np.array(bounding_box(m.shape)).reshape(2, 3) if b is None else b for m, b in zip((old, new), bounds)]
        diag = max(float(np.linalg.norm(b[1] - b[0])) for b in boxes)
        deflection = max(diag * 1e-4, 1e-4)  # fine tessellation of the exact side
    old_side, new_side = _side(old, deflection), _side(new, deflection)
    a, b = old_side.mesh, new_side.mesh
    scale = max(float(np.abs(a.vertices).max(initial=0)), float(np.abs(b.vertices).max(initial=0)), 1.0)
    float_floor = max(scale * _FLOAT32_REL, 1e-9)
    diag = max(float(np.linalg.norm(np.ptp(m.vertices, axis=0))) for m in (a, b))
    link = 0.02 * diag

    same_mesh = old.kind == new.kind == "mesh" and len(a.vertices) == len(b.vertices) and np.array_equal(a.faces, b.faces)
    if same_mesh:
        dev = np.linalg.norm(b.vertices - a.vertices, axis=1)
        off = dev > float_floor
        method, why, limit_max = ("mesh vertices (same triangulation)",
                                  f"float precision of the mesh coordinates ({fmt_len(float_floor)})", float_floor)
        notes = [f"{int(off.sum())} of {len(dev)} vertices moved"] if off.any() else []
        identical, max_dev = not off.any(), float(dev.max(initial=0))
    else:
        m = _measure(old_side, new_side, float_floor, np.random.default_rng(0))
        off = m["dev"] > m["limit"]
        limits = m["limit"]
        floor_min, floor_max = float(limits.min(initial=float_floor)), float(limits.max(initial=float_floor))
        if floor_max > 2 * floor_min:
            why = (f"tessellation: {fmt_len(floor_min)} on flat areas, up to {fmt_len(floor_max)} where "
                   "curves are coarsely meshed")
        elif floor_max > 10 * float_floor:
            why = f"tessellation accuracy ({fmt_len(floor_max)})"
        else:
            why = f"float precision ({fmt_len(floor_max)})"
        kinds = "exact B-rep vs mesh" if "brep" in (old.kind, new.kind) else "mesh vs mesh"
        method, limit_max, notes = f"surface deviation ({kinds})", floor_max, []
        identical, max_dev = not off.any(), float(m["dev"].max(initial=0))

    findings: list[Finding] = []
    if not identical:
        grown = _size_change(old_side, new_side, float_floor, old, new)
        if grown is not None:
            findings = [grown]
        elif same_mesh:
            moved_by = b.vertices - a.vertices
            normals = a.vertex_normals
            nodes = {"at": np.asarray(b.vertices)[off], "dev": dev[off],
                     "sign": np.sign(np.einsum("ij,ij->i", moved_by, normals))[off],
                     "old": np.asarray(a.vertices)[off], "new": np.asarray(b.vertices)[off]}
            node_of = np.full(len(dev), -1)
            node_of[off] = np.arange(int(off.sum()))
            findings = _regions(nodes, _edges_among(a, off, node_of), link, a, b)
        else:
            findings = _deviating_regions(m, off, old_side, new_side, link)
    return PreciseDiff(method, limit_max, why, identical=identical, max_deviation_mm=max_dev, findings=findings,
                       notes=notes)


MAX_COLOURED_VERTICES = 200_000
_MAX_REFINE_PASSES = 24  # 2-way splits: each pass halves a face's longest edge


def _snap(vertices: np.ndarray, owners: np.ndarray, side: _Side) -> np.ndarray:
    """Project points onto the true surface of the B-rep face each came from (a midpoint of a
    chord across a curved face would otherwise read as a deviation)."""
    out = vertices.copy()
    for k, owner in enumerate(owners):
        surface = side.surfaces[owner]
        if surface is None:
            continue  # planar: the midpoint is already on the face
        proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*vertices[k]), surface)
        if proj.NbPoints():
            p = proj.NearestPoint()
            out[k] = (p.X(), p.Y(), p.Z())
    return out


def _bisect_longest(vertices: np.ndarray, faces: np.ndarray, pick: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Split each picked triangle in two across the middle of its longest edge. Unlike a 4-way
    split this doesn't also halve a sliver's short side, so long thin triangles (a hole wall)
    refine to the needed size with ~log2 instead of ~4^n pieces. Faces sharing a split edge share
    its midpoint. Returns (vertices, faces): unpicked faces first in order, then each picked
    face's two children in order, winding kept."""
    tri = faces[pick]
    lengths = np.stack([np.linalg.norm(vertices[tri[:, (k + 1) % 3]] - vertices[tri[:, k]], axis=1)
                        for k in range(3)], axis=1)
    k = lengths.argmax(axis=1)
    rows = np.arange(len(pick))
    a, b, c = tri[rows, k], tri[rows, (k + 1) % 3], tri[rows, (k + 2) % 3]
    edges = np.sort(np.stack([a, b], axis=1), axis=1)
    unique, mid_index = np.unique(edges, axis=0, return_inverse=True)
    mid_index = mid_index.ravel()
    mids = (vertices[unique[:, 0]] + vertices[unique[:, 1]]) / 2
    m = len(vertices) + mid_index
    children = np.stack([np.stack([a, m, c], axis=1), np.stack([m, b, c], axis=1)], axis=1).reshape(-1, 3)
    kept = np.ones(len(faces), dtype=bool)
    kept[pick] = False
    return np.vstack([vertices, mids]), np.vstack([faces[kept], children])


def signed_deviation(old: Model, new: Model, deflection: float,
                     max_edge: float | None = None) -> tuple[trimesh.Trimesh, np.ndarray, np.ndarray]:
    """The new surface as triangles, with each vertex's signed distance from the old surface
    (positive outside it — material added; negative inside — material removed) and the
    per-vertex limit below which that distance is noise. Used to colour deviation maps.

    With max_edge, triangles whose colour would change across them are split (down to edges of
    max_edge) so colours stay where the deviation is instead of smearing across long flat
    triangles. Unchanged areas — most of a part — are left alone.
    """
    old_side, new_side = _side(old, deflection), _side(new, deflection)
    scale = max(float(np.abs(new_side.mesh.vertices).max(initial=0)),
                float(np.abs(old_side.mesh.vertices).max(initial=0)), 1.0)
    float_floor = max(scale * _FLOAT32_REL, 1e-9)
    old_error = chord_errors(old_side.mesh)

    def measure(points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        sample = np.arange(len(points))
        if len(points) > MAX_COLOURED_VERTICES:
            # Very large meshes: measure a sample; every other point takes its nearest sample's value.
            sample = np.sort(np.random.default_rng(0).choice(len(points), MAX_COLOURED_VERTICES, replace=False))
        pts = points[sample]
        closest, dist, tri = trimesh.proximity.closest_point(old_side.mesh, pts)
        if old_side.surfaces is not None:
            dist, limit = _exact_distance(pts, dist, tri, old_side, old_error, float_floor)
        else:
            limit = old_error[tri] + float_floor
        sign = np.sign(np.einsum("ij,ij->i", pts - closest, old_side.mesh.face_normals[tri]))
        signed = np.where(sign < 0, -dist, dist)
        if len(sample) < len(points):
            _, nearest = cKDTree(pts).query(points)
            signed, limit = signed[nearest], limit[nearest]
        return signed, limit

    vertices, faces = np.asarray(new_side.mesh.vertices), np.asarray(new_side.mesh.faces)
    owners = new_side.owners if new_side.surfaces is not None else None
    signed, limit = measure(vertices)
    probed = np.zeros(len(faces), dtype=bool)
    for _ in range(_MAX_REFINE_PASSES if max_edge else 0):
        values = signed[faces]
        varies = values.max(axis=1) - values.min(axis=1) > limit[faces].max(axis=1)
        tri = vertices[faces]
        longest = np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2).max(axis=1)
        long = longest > max_edge
        # Corners can agree while the inside differs: a widened straight hole's wall has vertices
        # only on its rims, which lie on the old part's faces and read 0. Probe each long face's
        # centre once (on the true surface) and split it if the centre disagrees with its corners.
        probe = np.nonzero(long & ~varies & ~probed)[0]
        if len(probe):
            centres = tri[probe].mean(axis=1)
            if owners is not None:
                centres = _snap(centres, owners[probe], new_side)
            c_signed, c_limit = measure(centres)
            off = np.abs(c_signed - values[probe].mean(axis=1)) > np.maximum(c_limit, limit[faces[probe]].max(axis=1))
            varies[probe[off]] = True
            probed[probe] = True
        pick = np.nonzero(varies & long)[0]
        if not len(pick):
            break
        new_vertices, new_faces = _bisect_longest(vertices, faces, pick)
        added = np.arange(len(vertices), len(new_vertices))
        # Unpicked faces keep their order; each picked face's 2 children are appended in order.
        kept = np.ones(len(faces), dtype=bool)
        kept[pick] = False
        probed = np.concatenate([probed[kept], np.zeros(2 * len(pick), dtype=bool)])
        if owners is not None:
            owners = np.concatenate([owners[kept], np.repeat(owners[pick], 2)])
            vertex_owner = np.empty(len(new_vertices), dtype=int)
            vertex_owner[new_faces.ravel()] = np.repeat(owners, 3)
            new_vertices[added] = _snap(new_vertices[added], vertex_owner[added], new_side)
        more_signed, more_limit = measure(new_vertices[added])
        vertices, faces = new_vertices, new_faces
        signed, limit = np.concatenate([signed, more_signed]), np.concatenate([limit, more_limit])
    return trimesh.Trimesh(vertices, faces, process=False), signed, limit
