"""Was the part just moved? A part that was translated or rotated but not reshaped shouldn't
read as "changed everywhere" — it should read "moved +5 mm in X, shape unchanged".

A rigid move preserves volume, surface area and the principal moments of inertia, so those
must match first. Candidate transforms are then tried — the plain translation between centres
of mass, and the rotations that line up the principal axes — each refined by point matching
(Kabsch/ICP on the part's vertices). A candidate is accepted only if the exact comparison of
the moved old version against the new one says identical: "moved" is a proof, not a guess.
"""

from __future__ import annotations

import itertools
import math

import numpy as np

from theseus.model import Model

_INVARIANT_REL = 1e-6  # volume, area and principal moments must agree this closely
_ICP_ITERATIONS = 30
_SNAP = 1e-6  # a direction component this small is fit noise


def _key_points(model: Model) -> np.ndarray:
    """Points that move with the part and match one-to-one when it's only moved: B-rep vertices,
    or mesh vertices. (Sampled tessellation points wouldn't correspond across versions.)"""
    if model.kind == "mesh":
        return np.asarray(model.mesh.vertices)
    from theseus.diff.brep import _vertices

    points, _ = _vertices(model.shape)
    return points


def _kabsch(src: np.ndarray, dst: np.ndarray, mirrored: bool = False) -> tuple[np.ndarray, np.ndarray]:
    """Best rotation R (or, if mirrored, improper rotation) and translation t with
    R @ src + t ≈ dst (rows correspond)."""
    cs, cd = src.mean(axis=0), dst.mean(axis=0)
    u, _, vt = np.linalg.svd((src - cs).T @ (dst - cd))
    d = np.sign(np.linalg.det(vt.T @ u.T)) * (-1 if mirrored else 1)
    rot = vt.T @ np.diag([1, 1, d]) @ u.T
    return rot, cd - rot @ cs


def _icp(src: np.ndarray, dst: np.ndarray, rot: np.ndarray, t: np.ndarray,
         mirrored: bool = False) -> tuple[np.ndarray, np.ndarray, float]:
    from scipy.spatial import cKDTree  # lazy: scipy costs ~1 s to import, and textconv never needs it

    tree = cKDTree(dst)
    err = math.inf
    for _ in range(_ICP_ITERATIONS):
        dist, idx = tree.query(src @ rot.T + t)
        new_err = float(dist.max())
        rot, t = _kabsch(src, dst[idx], mirrored)
        if new_err >= err - 1e-15:
            break
        err = new_err
    dist, _ = tree.query(src @ rot.T + t)
    return rot, t, float(dist.max())


def _principal_axes(inertia) -> tuple[np.ndarray, np.ndarray]:
    moments, axes = np.linalg.eigh(np.asarray(inertia, dtype=float))
    return moments, axes


def _candidates(old: dict, new: dict, mirrored: bool = False):
    """Starting transforms (R, t) taking old to new: proper rotations, or if mirrored, the
    reflections and rotation-reflections."""
    c_old, c_new = np.asarray(old["com"]), np.asarray(new["com"])
    if not mirrored:
        yield np.eye(3), c_new - c_old
    if old.get("inertia") is None or new.get("inertia") is None:
        return
    _, e_old = _principal_axes(old["inertia"])
    _, e_new = _principal_axes(new["inertia"])
    for signs in itertools.product((1, -1), repeat=3):
        rot = e_new @ np.diag(signs) @ e_old.T
        if (np.linalg.det(rot) < 0) == mirrored:
            yield rot, c_new - rot @ c_old


def _invariants_match(old: dict, new: dict) -> bool:
    def close(a, b) -> bool:
        return abs(a - b) <= _INVARIANT_REL * max(abs(a), abs(b), 1e-12)

    if old.get("volume_mm3") is None or new.get("volume_mm3") is None:
        return False
    if old.get("com") is None or new.get("com") is None:
        return False
    if not close(old["volume_mm3"], new["volume_mm3"]) or not close(old["area_mm2"], new["area_mm2"]):
        return False
    if old["solid_count"] != new["solid_count"]:
        return False
    if old.get("inertia") is not None and new.get("inertia") is not None:
        mo, _ = _principal_axes(old["inertia"])
        mn, _ = _principal_axes(new["inertia"])
        return all(close(a, b) for a, b in zip(mo, mn))
    return True


def _transformed(model: Model, rot: np.ndarray, t: np.ndarray) -> Model:
    if model.kind == "mesh":
        moved = model.mesh.copy()
        matrix = np.eye(4)
        matrix[:3, :3], matrix[:3, 3] = rot, t
        moved.apply_transform(matrix)
        return Model(model.path, model.format, "mesh", mesh=moved, units_note=model.units_note,
                     mm_per_file_unit=model.mm_per_file_unit)
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf

    trsf = gp_Trsf()
    trsf.SetValues(*rot[0], t[0], *rot[1], t[1], *rot[2], t[2])
    shape = BRepBuilderAPI_Transform(model.shape, trsf, True).Shape()
    return Model(model.path, model.format, "brep", shape=shape, units_note=model.units_note,
                 mm_per_file_unit=model.mm_per_file_unit)


def _rotation_axis_angle(rot: np.ndarray) -> tuple[np.ndarray, float]:
    """(unit axis, angle in degrees). atan2 rather than acos: acos is ill-conditioned near 0°,
    where a pure translation would otherwise show a spurious ~1e-6° rotation."""
    axis = np.array([rot[2, 1] - rot[1, 2], rot[0, 2] - rot[2, 0], rot[1, 0] - rot[0, 1]])
    sin2 = np.linalg.norm(axis)  # 2·sin θ
    angle = math.degrees(math.atan2(sin2 / 2, (np.trace(rot) - 1) / 2))
    # Near 180° the antisymmetric part is mostly noise, even at noise levels an alignment can
    # have: take the axis from the symmetric part. (Near 0° there's no axis to speak of.)
    if sin2 < 1e-9 or (sin2 < 1e-3 and angle > 90):
        w, v = np.linalg.eigh((rot + np.eye(3)) / 2)
        axis = v[:, np.argmax(w)]
    else:
        axis = axis / sin2
    if axis[np.argmax(np.abs(axis))] < 0:
        axis = -axis
        angle = -angle if 0 < angle < 180 else angle
    return axis, angle


def mirror_description(rot: np.ndarray, t: np.ndarray) -> dict:
    """Describe an improper rotation x → R x + t as a reflection in a plane, plus whatever turn
    and slide along that plane is left over (both zero for a plain mirror image)."""
    normal, angle = _rotation_axis_angle(-rot)  # -R is a rotation by 180° + the left-over turn
    normal = np.array([0.0 if abs(v) < _SNAP else v for v in normal])  # fit noise, not a tilted plane
    normal = normal / np.linalg.norm(normal)
    turn = 180.0 - abs(angle)
    return {"normal": [float(v) for v in normal], "offset": float(np.dot(t, normal) / 2),
            "turn_deg": float(turn) if turn > 1e-4 else 0.0,
            "slide": [float(v) for v in t - np.dot(t, normal) * normal]}


def _detect_mirror(old: Model, new: Model, old_metrics: dict, new_metrics: dict, src: np.ndarray,
                   dst: np.ndarray, compare, size: float) -> dict | None:
    """The plainest reflection of `old` that exactly equals `new`, or None. Only called once no
    rigid move fits: a part with a symmetry plane is its own mirror image, and is just "moved"."""
    best = None  # (left-over turn, mirror description)
    for rot, t in _candidates(old_metrics, new_metrics, mirrored=True):
        rot, t, err = _icp(src, dst, rot, t, mirrored=True)
        if err > size * 1e-6 + 1e-6:
            continue
        mirror = mirror_description(rot, t)
        if best is not None and mirror["turn_deg"] >= best[0]:
            continue
        if compare(_transformed(old, rot, t), new).identical:
            best = (mirror["turn_deg"], mirror)
    return best[1] if best else None


def _snap(v: np.ndarray, scale: float) -> list[float]:
    """Fit noise to exact zeros (a centre at x = 3e-13 is at x = 0)."""
    return [0.0 if abs(float(x)) < _SNAP * max(scale, 1.0) else float(x) for x in v]


def rigid_motion(rot: np.ndarray, t: np.ndarray, com_shift=None) -> dict:
    """Describe a proper rigid move x -> R x + t the way an engineer would do it.

    Every such move is a turn about some axis line plus a slide along that line (Chasles), so:

      {"kind": "translation", "translation": [dx, dy, dz], "rotation_deg": 0.0, "angle_deg": 0.0,
       "axis": [0, 0, 1], "center": None, "com_shift": [...]}
      {"kind": "rotation", "rotation_deg": θ, "angle_deg": θ,
       "axis": [ax, ay, az],           # unit vector, largest component positive
       "center": [cx, cy, cz],         # the point on the turning axis nearest the origin
       "translation": [sx, sy, sz],    # what's left after the turn: a slide along the axis (often 0)
       "com_shift": [...]}             # where the centre of mass went (for reference only)

    translation is therefore NOT the centre-of-mass shift for a rotation: a part turned 90° about
    the origin has translation (0, 0, 0) and center (0, 0, 0).
    """
    rot, t = np.asarray(rot, float), np.asarray(t, float)
    axis, angle = _rotation_axis_angle(rot)
    scale = float(np.abs(t).max()) if len(t) else 1.0
    extra = {"com_shift": None if com_shift is None else [float(v) for v in com_shift]}
    if abs(angle) <= 1e-9:
        return {"kind": "translation", "translation": [float(v) for v in t], "rotation_deg": 0.0,
                "angle_deg": 0.0, "axis": [0.0, 0.0, 1.0], "center": None, **extra}
    axis = np.array([0.0 if abs(v) < _SNAP else float(v) for v in axis])  # fit noise, not a tilted axis
    axis /= np.linalg.norm(axis)
    slide = float(np.dot(t, axis)) * axis
    # (I - R) c = t - slide has a line of solutions (the axis); lstsq gives the one nearest the origin.
    center = np.linalg.lstsq(np.eye(3) - rot, t - slide, rcond=None)[0]
    center -= np.dot(center, axis) * axis
    return {"kind": "rotation", "translation": _snap(slide, scale), "rotation_deg": float(angle),
            "angle_deg": float(angle), "axis": [float(v) for v in axis],
            "center": _snap(center, max(scale, float(np.abs(center).max()))), **extra}


def detect_motion(old: Model, new: Model, old_metrics: dict, new_metrics: dict) -> dict | None:
    """If `new` is `old` moved rigidly (verified exactly): rigid_motion()'s dict, with kind
    "translation" or "rotation". If `new` is its mirror image instead (verified exactly):
    {"kind": "mirror", "mirror": mirror_description(...)}. Else None."""
    if old.kind != new.kind or not _invariants_match(old_metrics, new_metrics):
        return None
    src, dst = _key_points(old), _key_points(new)
    if len(src) != len(dst) or not len(src):
        return None

    from theseus.diff.brep import compare_breps
    from theseus.diff.surface import compare_surfaces

    def compare(a: Model, b: Model):
        return compare_breps(a, b, name_features=False) if old.kind == "brep" else compare_surfaces(a, b)

    size = float(np.ptp(np.vstack([src, dst]), axis=0).max()) or 1.0
    best = None  # (|angle|, rot, t)
    fits = []  # every candidate whose points land: (rot, t)
    for rot, t in _candidates(old_metrics, new_metrics):
        rot, t, err = _icp(src, dst, rot, t)
        if err > size * 1e-6 + 1e-6:
            continue
        fits.append((rot, t))
        _, angle = _rotation_axis_angle(rot)
        if best is not None and abs(angle) >= best[0]:
            continue
        # A symmetric part matches several rotations (a plate turned 90° is also the plate
        # flipped 180° about a diagonal): keep the smallest one that verifies.
        if compare(_transformed(old, rot, t), new).identical:
            best = (abs(angle), rot, t)
    if best is not None:
        # Symmetric part: another, different turn lands it exactly too. Then the files can't say
        # which was done (a plate flipped upside down is the same geometry as the plate moved), so
        # the report says so instead of stating the simplest move as fact.
        for rot, t in fits:
            if np.abs(rot - best[1]).max() > 1e-3 and compare(_transformed(old, rot, t), new).identical:
                symmetric = True
                break
        else:
            symmetric = False
    if best is None:
        mirror = _detect_mirror(old, new, old_metrics, new_metrics, src, dst, compare, size)
        return {"kind": "mirror", "mirror": mirror} if mirror else None
    shift = np.asarray(new_metrics["com"]) - np.asarray(old_metrics["com"])
    motion = rigid_motion(best[1], best[2], shift)
    if motion["kind"] == "translation":
        # The fitted t and the centre-of-mass shift agree; the latter is the less noisy figure.
        motion["translation"] = [float(v) for v in shift]
    if symmetric:
        motion["symmetric"] = True
    return motion


# --- several bodies ---------------------------------------------------------------------------
#
# A file with several bodies (an assembly exported as one STEP or STL) can't be compared face by
# face as one shape: a body that only moved would have its faces paired with another body's into a
# fake size change. So bodies are matched first, each to the one with the same shape (volume, area,
# principal moments) and, among those, the nearest; then each matched pair is compared on its own.

MAX_BODIES = 64
_BODY_REL = 1e-6


def split_bodies(model: Model) -> list[Model] | None:
    """Each closed body of the model as its own Model, or None when the model has open geometry
    (loose surfaces, an open mesh) that per-body matching would silently drop."""
    if model.kind == "mesh":
        bodies = model.bodies or [model.mesh]
        if not all(b.is_watertight for b in bodies):
            return None
        return [Model(model.path, model.format, "mesh", mesh=b, units_note=model.units_note,
                      mm_per_file_unit=model.mm_per_file_unit, bodies=[b]) for b in bodies]
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    from theseus.model import part_of

    shape = part_of(model.shape)
    if TopExp_Explorer(shape, TopAbs_SHELL, TopAbs_SOLID).More() or TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SHELL).More():
        return None
    solids, exp = [], TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        solids.append(exp.Current())
        exp.Next()
    return [Model(model.path, model.format, "brep", shape=s, units_note=model.units_note,
                  mm_per_file_unit=model.mm_per_file_unit) for s in solids]


def _same_shape(a: dict, b: dict, rel: float = _BODY_REL) -> bool:
    """Same volume, area and principal moments: the same body, wherever it sits."""
    def close(x, y) -> bool:
        return abs(x - y) <= rel * max(abs(x), abs(y), 1e-12)

    if not (a.get("volume_mm3") and b.get("volume_mm3")):
        return False
    if not close(a["volume_mm3"], b["volume_mm3"]) or not close(a["area_mm2"], b["area_mm2"]):
        return False
    if a.get("inertia") is None or b.get("inertia") is None:
        return True
    ma, mb = _principal_axes(a["inertia"])[0], _principal_axes(b["inertia"])[0]
    scale = max(abs(ma).max(), abs(mb).max(), 1e-12)
    return bool(np.all(np.abs(ma - mb) <= rel * scale))


def _box(m: dict) -> tuple[np.ndarray, np.ndarray]:
    b = np.asarray(m["bbox"], dtype=float)
    return b[3:] - b[:3], (b[3:] + b[:3]) / 2


def _body_text(m: dict) -> str:
    from theseus.fmt import num, plain_point

    dims, centre = _box(m)
    return " × ".join(num(d) for d in dims) + f" mm at {plain_point(centre)}"


def _axis_name(axis) -> str:
    for i, name in enumerate("XYZ"):
        if abs(abs(axis[i]) - 1.0) < 1e-6:
            return name
    return "(" + ", ".join(f"{a:.3f}" for a in axis) + ")"


def _motion_words(motion: dict) -> str:
    """'moved 15 mm in +Y', 'rotated 30° about Z, around (10, 10)'."""
    from theseus.diff.plain import moved, where
    from theseus.fmt import num

    if motion.get("kind") == "mirror":
        return "was replaced by its mirror image"
    angle = motion.get("angle_deg") or 0.0
    t = [0.0 if abs(v) < 1e-9 else v for v in motion.get("translation") or [0, 0, 0]]
    if angle:
        text = f"rotated {num(angle, decimals=3)}° about {_axis_name(motion['axis'])}"
        center = motion.get("center")
        if center is not None and any(abs(c) > 1e-6 for c in center):  # "around (0, 0)" says nothing
            text += f", around {where(center, motion['axis'])}"
        return text + (f", and moved {moved(t)}" if any(t) else "")
    return f"moved {moved(t)}" if any(t) else "was repositioned"


def _max_corner_shift(motion: dict, m: dict) -> float:
    """How far a moved body's material travelled: the largest displacement of its bounding-box
    corners. Not the centre-of-mass shift, which is ~0 for a body turned in place."""
    lo, hi = np.asarray(m["bbox"][:3], float), np.asarray(m["bbox"][3:], float)
    corners = np.array([[(lo, hi)[k][i] for i, k in enumerate(bits)] for bits in itertools.product((0, 1), repeat=3)])
    if motion.get("kind") == "mirror":
        return float(np.linalg.norm(hi - lo))  # flipped over: of the order of the body's own size
    t = np.asarray(motion.get("translation") or [0.0, 0.0, 0.0], float)
    angle = math.radians(motion.get("angle_deg") or 0.0)
    if not angle:
        return float(np.linalg.norm(t))
    a = np.asarray(motion["axis"], float)
    a = a / np.linalg.norm(a)
    k = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    rot = np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * (k @ k)
    c = np.asarray(motion.get("center") or [0.0, 0.0, 0.0], float)
    moved = (corners - c) @ rot.T + c + t
    return float(np.linalg.norm(moved - corners, axis=1).max())


def _with_body_context(f, technical: str, plain: str):
    """A finding of one body in a multi-body file, saying which body: "part got ..." would
    wrongly speak of the whole file."""
    import dataclasses

    def tell(context: str, text: str) -> str:
        if not text:
            return text
        return f"{context}: {text[len('part '):] if text.startswith('part ') else text}"

    return dataclasses.replace(f, what=tell(technical, f.what), plain=tell(plain, f.plain))


def _verify(old: Model, new: Model):
    from theseus.diff.brep import compare_breps
    from theseus.diff.surface import compare_surfaces

    return compare_breps(old, new, name_features=False) if old.kind == "brep" else compare_surfaces(old, new)


def compare_bodies(old: Model, new: Model) -> dict | None:
    """Per-body comparison of two multi-body versions, or None when it doesn't apply (one body on
    each side, open geometry, different kinds, too many bodies) or the bodies can't be paired up
    without guessing. Result: a PreciseDiff.to_dict() with extra "bodies" key:

      {"old": 2, "new": 3, "same": 1, "moved": [{"old": i, "new": j, "motion": {...}}],
       "added": [j, ...], "removed": [i, ...], "changed": [{"old": i, "new": j}]}

    Findings: one per moved body ("one of 2 bodies (20 × 20 × 20 mm at (50, 10, 10)) moved 15 mm
    in +Y"), one for the bodies added and one for those removed, and each reshaped body's own
    findings (compared body to body, never across bodies)."""
    from scipy.optimize import linear_sum_assignment

    from theseus.diff import Finding, PreciseDiff
    from theseus.metrics import compute_metrics

    if old.kind != new.kind:
        return None
    old_b, new_b = split_bodies(old), split_bodies(new)
    if not old_b or not new_b or max(len(old_b), len(new_b)) < 2 or max(len(old_b), len(new_b)) > MAX_BODIES:
        return None
    om = [compute_metrics(b) for b in old_b]
    nm = [compute_metrics(b) for b in new_b]
    size = max(float(np.max(_box(m)[0])) for m in om + nm) or 1.0

    # Pair same-shape bodies, nearest first (identical bodies side by side pair with their own copy).
    cost = np.full((len(om), len(nm)), 1e18)
    for i, a in enumerate(om):
        for j, b in enumerate(nm):
            if _same_shape(a, b):
                cost[i, j] = float(np.linalg.norm(_box(a)[1] - _box(b)[1]))
    rows, cols = linear_sum_assignment(cost)
    pairs = [(int(i), int(j)) for i, j in zip(rows, cols) if cost[i, j] < 1e17]
    same, moved = [], []
    for i, j in pairs:
        if _verify(old_b[i], new_b[j]).identical:
            same.append((i, j))
            continue
        motion = detect_motion(old_b[i], new_b[j], om[i], nm[j])
        if motion is None:
            return None  # same measurements, but neither in place nor a clean move: don't guess
        moved.append((i, j, motion))
    left_old = [i for i in range(len(om)) if i not in {p[0] for p in pairs}]
    left_new = [j for j in range(len(nm)) if j not in {p[1] for p in pairs}]

    # Reshaped bodies: only when the leftovers pair up one to one, each with the nearest.
    changed = []
    if left_old and left_new:
        if len(left_old) != len(left_new):
            return None
        near = np.array([[np.linalg.norm(_box(om[i])[1] - _box(nm[j])[1]) for j in left_new] for i in left_old])
        r, c = linear_sum_assignment(near)
        for a, b in zip(r, c):
            i, j = int(left_old[a]), int(left_new[b])
            # Their boxes must overlap: a reshaped body stays where it was.
            (di, ci), (dj, cj) = _box(om[i]), _box(nm[j])
            if np.any(np.abs(ci - cj) > (di + dj) / 2):
                return None
            changed.append((i, j))
        left_old, left_new = [], []

    if not moved and not changed and not left_old and not left_new:
        return None  # nothing to say per body: the whole-file comparison stands

    findings, floors, notes = [], [], []
    n_new = len(nm)
    for i, j, motion in moved:
        what = (f"body {j + 1} of {n_new} ({_body_text(om[i])}) {_motion_words(motion)}; its shape is unchanged")
        findings.append(Finding(what, _max_corner_shift(motion, om[i]), tuple(map(float, _box(nm[j])[1])), "moved",
                                plain=f"one of {n_new} bodies ({_body_text(om[i])}) {_motion_words(motion)}",
                                feature="body"))
    for side, idx, metrics, word in (("new", left_new, nm, "added"), ("old", left_old, om, "removed")):
        if not idx:
            continue
        listed = " and ".join(_body_text(metrics[k]) for k in idx[:4]) + (" and more" if len(idx) > 4 else "")
        head = f"{len(idx)} bodies {word}" if len(idx) > 1 else f"a body was {word}"
        findings.append(Finding(f"{len(idx)} bod{'ies' if len(idx) > 1 else 'y'} {word}: {listed}",
                                max(float(np.max(_box(metrics[k])[0])) for k in idx),
                                tuple(map(float, _box(metrics[idx[0]])[1])), word,
                                plain=f"{head}: {listed}", feature="body"))
    for i, j in changed:
        result = _verify_full(old_b[i], new_b[j])
        floors.append(result.floor_mm)
        notes.extend(result.notes)
        findings.extend(_changed_body_findings(result.findings, om[i], nm[j], j, n_new))
    if not findings:
        return None
    precise = PreciseDiff(f"per body ({len(om)} → {n_new} bodies, matched by shape)",
                          max(floors, default=0.0), "per body", identical=False,
                          max_deviation_mm=max(f.magnitude_mm for f in findings), findings=findings,
                          notes=notes).to_dict()
    precise["bodies"] = {"old": len(om), "new": n_new, "same": len(same),
                         "moved": [{"old": i, "new": j, "motion": m} for i, j, m in moved],
                         "added": [int(j) for j in left_new], "removed": [int(i) for i in left_old],
                         "changed": [{"old": i, "new": j} for i, j in changed]}
    return precise


def _changed_body_findings(found: list, old_m: dict, new_m: dict, j: int, n_new: int) -> list:
    """One reshaped body's findings, told as that body's. When all its body-level findings are
    about its overall size (no hole, slot or other feature of its own changed: it was resized or
    replaced by a different block), they become one finding, "one of 2 bodies (20 × 20 × 20 mm at
    (50, 10, 10)) changed size: 20 × 20 × 20 → 30 × 10 × 10 mm", instead of "part got 10 mm
    shorter in Y", which would speak of the whole file."""
    from theseus.diff import Finding
    from theseus.fmt import num

    primary = [f for f in found if not f.side_effect and f.kind not in ("vertices", "retrim")]
    mine = {id(f) for f in primary}
    context = f"one of {n_new} bodies ({_body_text(old_m)})"
    technical = f"body {j + 1} of {n_new} ({_body_text(old_m)})"
    if primary and all(f.feature == "size" for f in primary):
        (d_old, _), (d_new, c_new) = _box(old_m), _box(new_m)
        dims = lambda d: " × ".join(num(v) for v in d)  # noqa: E731
        text = f"changed size: {dims(d_old)} → {dims(d_new)} mm"
        summary = Finding(f"{technical} {text}", max(f.magnitude_mm for f in primary), tuple(map(float, c_new)),
                          "surface", plain=f"{context} {text}", feature="body")
        return [summary, *(f for f in found if id(f) not in mine)]
    return [_with_body_context(f, technical, context) if id(f) in mine else f for f in found]


def _verify_full(old: Model, new: Model):
    """The full (reportable) comparison of one reshaped body against its counterpart."""
    from theseus.diff.brep import compare_breps
    from theseus.diff.surface import compare_surfaces

    return compare_breps(old, new) if old.kind == "brep" else compare_surfaces(old, new)
