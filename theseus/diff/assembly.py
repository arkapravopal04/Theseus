"""Compare two versions of an assembly part by part, the way an engineer reads one.

Comparing an assembly as one shape pairs faces across different parts (a block moved 15 mm
reads as "plane y = 0 → 35"), and measures every face against the whole other assembly, which
takes hours on a real one. Instead:

  1. Parts are matched between the versions: by their path in the assembly tree, then by
     their own name (a renamed sub-assembly above them doesn't matter), then by shape (a
     renamed part), nearest first among copies.
  2. Each matched pair is classified from cheap measurements of its definition (volume, area,
     inertia, vertices), computed once per definition, however many copies it has:
       - unchanged: same shape, same place. Most parts of most edits; nothing more is done.
       - moved: same shape, other place. The move comes from the two placements, and is checked.
       - edited: the shape changed. Only these get the detailed face comparison, each part
         against its own counterpart, in the part's own coordinates, once per definition.
  3. Parts left over are added, removed, or replaced (a different part in the same spot).

Every finding names its part ("Plate:1: hole at (50, 25) got wider: Ø8 → Ø10 mm"), and the
result carries a summary for the headline: "53 → 54 parts: 1 edited, 1 added; 52 unchanged".
"""

from __future__ import annotations

import dataclasses
import re

import numpy as np

from theseus.model import Model, Part

_COPY_NUMBER = re.compile(r" #\d+$")  # theseus.formats.brep numbers unnamed copies in file order
MAX_LISTED_PARTS = 500  # per-part statuses kept in the result
_REL = 1e-6  # volume, area and principal moments must agree this closely for "same shape"
_REPLACED_OVERLAP = 0.5  # a removed and an added part sharing this much of their boxes: one replaced the other


@dataclasses.dataclass
class _Def:
    """Measurements of one part definition, in its own coordinates."""

    volume: float
    area: float
    com: np.ndarray
    moments: np.ndarray  # principal moments of inertia, sorted
    vertices: np.ndarray  # (N, 3)
    box: np.ndarray  # (2, 3): min corner, max corner
    faces: int


def _measure(model: Model, part: Part) -> _Def:
    from OCP.TopAbs import TopAbs_FACE

    from theseus.diff.brep import _in_bodies, _vertices
    from theseus.metrics import definition_metrics
    from theseus.model import part_of

    m = definition_metrics(model, part)  # usually already measured for the file's own metrics
    body = part_of(part.local)
    inertia = m["inertia"]
    return _Def(volume=abs(m["volume"]), area=m["area_solids"] if m["solids"] else m["area_faces"], com=m["com"],
                moments=np.sort(np.linalg.eigvalsh((inertia + inertia.T) / 2)), vertices=_vertices(body)[0],
                box=m["box"], faces=len(_in_bodies(body, TopAbs_FACE)))


def _close(a: float, b: float, rel: float = _REL) -> bool:
    return abs(a - b) <= rel * max(abs(a), abs(b), 1e-12)


def _same_shape(a: _Def, b: _Def) -> bool:
    """The same body, wherever it sits: volume, area, principal moments and counts agree."""
    if len(a.vertices) != len(b.vertices) or a.faces != b.faces:
        return False
    if not (_close(a.volume, b.volume) and _close(a.area, b.area)):
        return False
    scale = max(float(np.abs(a.moments).max()), float(np.abs(b.moments).max()), 1e-12)
    return bool(np.all(np.abs(a.moments - b.moments) <= _REL * scale))


def _rt(trsf) -> tuple[np.ndarray, np.ndarray]:
    rot = np.array([[trsf.Value(i, j) for j in (1, 2, 3)] for i in (1, 2, 3)])
    return rot, np.array([trsf.Value(i, 4) for i in (1, 2, 3)])


class _Placed:
    """One part with its definition's measurements carried to where it sits."""

    def __init__(self, part: Part, d: _Def):
        self.part, self.d = part, d
        self.rot, self.t = _rt(part.trsf)
        self.com = self.rot @ d.com + self.t
        corners = np.array([[d.box[k][0], d.box[l][1], d.box[n][2]] for k in (0, 1) for l in (0, 1) for n in (0, 1)])
        world = corners @ self.rot.T + self.t
        self.box = np.array([world.min(axis=0), world.max(axis=0)])
        self._vertices = None

    @property
    def vertices(self) -> np.ndarray:
        if self._vertices is None:
            self._vertices = self.d.vertices @ self.rot.T + self.t
        return self._vertices

    @property
    def name(self) -> str:
        return self.part.name

    @property
    def leaf(self) -> str:
        return self.part.path.rsplit("/", 1)[-1]

    @property
    def size(self) -> float:
        return float(np.linalg.norm(self.box[1] - self.box[0]))


def _placed(model: Model) -> list[_Placed]:
    cache: dict[str, _Def] = {}
    out = []
    for part in model.parts:
        if part.definition not in cache:
            cache[part.definition] = _measure(model, part)
        out.append(_Placed(part, cache[part.definition]))
    return out


def _points_match(a: np.ndarray, b: np.ndarray, tol: float) -> bool:
    from scipy.spatial import cKDTree

    if len(a) != len(b):
        return False
    if not len(a):
        return True
    dist, _ = cKDTree(b).query(a)
    return float(dist.max()) <= tol


# --- matching ------------------------------------------------------------------------------


def _assign(old: list[int], new: list[int], cost) -> list[tuple[int, int]]:
    """Cheapest one-to-one pairing of old with new; cost(i, j) is None for a pair that can't be."""
    from scipy.optimize import linear_sum_assignment

    if not old or not new:
        return []
    big = 1e18
    matrix = np.full((len(old), len(new)), big)
    for a, i in enumerate(old):
        for b, j in enumerate(new):
            c = cost(i, j)
            if c is not None:
                matrix[a, b] = c
    rows, cols = linear_sum_assignment(matrix)
    return [(old[a], new[b]) for a, b in zip(rows, cols) if matrix[a, b] < big]


def _match(old: list[_Placed], new: list[_Placed]) -> tuple[list[tuple[int, int, str]], list[int], list[int]]:
    """(pairs (old index, new index, how matched), old left over, new left over)."""
    pairs: list[tuple[int, int, str]] = []
    left_old, left_new = set(range(len(old))), set(range(len(new)))

    def near(i: int, j: int) -> float:
        # Same shape first, then nearest: copies of a part pair with the copy that stayed put.
        penalty = 0.0 if _same_shape(old[i].d, new[j].d) else 1e9
        return penalty + float(np.linalg.norm(old[i].com - new[j].com))

    def by(key, how: str) -> None:
        groups: dict[str, tuple[list[int], list[int]]] = {}
        for i in sorted(left_old):
            groups.setdefault(key(old[i]), ([], []))[0].append(i)
        for j in sorted(left_new):
            groups.setdefault(key(new[j]), ([], []))[1].append(j)
        for olds, news in groups.values():
            for i, j in _assign(olds, news, near):
                pairs.append((i, j, how))
                left_old.discard(i)
                left_new.discard(j)

    by(lambda p: _COPY_NUMBER.sub("", p.part.path), "path")
    by(lambda p: _COPY_NUMBER.sub("", p.leaf), "name")
    # Renamed: same shape, whatever it's called now, nearest first.
    for i, j in _assign(sorted(left_old), sorted(left_new),
                        lambda i, j: float(np.linalg.norm(old[i].com - new[j].com))
                        if _same_shape(old[i].d, new[j].d) else None):
        pairs.append((i, j, "shape"))
        left_old.discard(i)
        left_new.discard(j)
    return pairs, sorted(left_old), sorted(left_new)


def _overlap(a: np.ndarray, b: np.ndarray) -> float:
    """Shared volume of two boxes over the smaller one's (thin boxes count by their extent)."""
    size_a, size_b = np.maximum(a[1] - a[0], 1e-9), np.maximum(b[1] - b[0], 1e-9)
    shared = np.maximum(np.minimum(a[1], b[1]) - np.maximum(a[0], b[0]), 0.0)
    return float(np.prod(shared / np.minimum(size_a, size_b)))


# --- wording -------------------------------------------------------------------------------


def _where(p: _Placed) -> str:
    from theseus.fmt import num, plain_point

    dims = p.box[1] - p.box[0]
    return " × ".join(num(float(d)) for d in dims) + f" mm at {plain_point((p.box[0] + p.box[1]) / 2)}"


def _named(f, name: str):
    """One part's finding, saying which part: "part got ..." would speak of the whole assembly."""
    def tell(text: str) -> str:
        if not text:
            return text
        return f"{name}: {text[len('part '):] if text.startswith('part ') else text}"

    return dataclasses.replace(f, what=tell(f.what), plain=tell(f.plain), part=name)


def _group_name(items: list[_Placed]) -> str:
    if len(items) == 1:
        return items[0].name
    return f"{items[0].part.definition_name} ({len(items)} copies)"


def _motion(o: _Placed, n: _Placed, tol: float) -> dict | None:
    """How a same-shape part moved, from its two placements: checked by its vertices landing on
    the new ones, or fitted from the vertices when the move is baked into the geometry."""
    from theseus.diff.motion import _icp, rigid_motion

    if _points_match(o.d.vertices, n.d.vertices, tol):
        rot = n.rot @ o.rot.T
        t = n.t - rot @ o.t
        if _points_match(o.vertices @ rot.T + t, n.vertices, tol):
            return {**rigid_motion(rot, t, n.com - o.com), "_rt": (rot, t)}
    # The move is baked into the part's own geometry (a plain multi-body STEP, or a re-based
    # part): fit it from the vertices, starting from the centre-of-mass shift.
    if not len(o.vertices) or len(o.vertices) != len(n.vertices):
        return None
    rot, t, err = _icp(o.vertices, n.vertices, np.eye(3), n.com - o.com)
    if err > tol or not _points_match(o.vertices @ rot.T + t, n.vertices, tol):
        return None
    return {**rigid_motion(rot, t, n.com - o.com), "_rt": (rot, t)}


def _angle_text(angle: float) -> str:
    """'180°', '90°', '12.5°': whole degrees when it's that within a tenth (179.945° is 180°)."""
    a = abs(angle)
    return f"{round(a):.0f}°" if abs(a - round(a)) <= 0.1 else f"{a:.1f}°"


def _plain_axis(axis) -> str:
    """'X'/'Y'/'Z' for an axis within a few degrees of one, else 'a tilted axis'."""
    k = int(np.argmax(np.abs(axis)))
    return "XYZ"[k] if abs(axis[k]) >= 0.999 else "a tilted axis"


def _motion_plain(motion: dict) -> str:
    """How a part moved, the way someone looking at it would say it: where it went (its centre)
    and how far it turned — not the pivot line a rotation is technically about, which for a small
    turn lies far outside the model. 'moved 176 mm in +Y and turned 180° about Y'."""
    from theseus.diff.plain import moved as moved_text

    angle = motion.get("angle_deg") or 0.0
    shift = np.asarray(motion.get("com_shift") or motion.get("translation") or [0, 0, 0], float)
    went = float(np.linalg.norm(shift)) > 1e-6
    turned = abs(angle) >= 0.05
    if turned and went:
        return f"moved {moved_text(shift)} and turned {_angle_text(angle)} about {_plain_axis(motion['axis'])}"
    if turned:
        return f"turned {_angle_text(angle)} in place about {_plain_axis(motion['axis'])}"
    return f"moved {moved_text(shift)}" if went else "was repositioned"


def _same_motion(a: dict, b: dict, tol: float) -> bool:
    if abs((a.get("angle_deg") or 0.0) - (b.get("angle_deg") or 0.0)) > 1e-6:
        return False
    for key in ("translation", "axis", "center"):
        va, vb = a.get(key), b.get(key)
        if (va is None) != (vb is None):
            return False
        if va is not None and np.linalg.norm(np.subtract(va, vb)) > tol:
            return False
    return True


def _shift(motion: dict, p: _Placed) -> float:
    from theseus.diff.motion import _max_corner_shift

    return _max_corner_shift(motion, {"bbox": [*p.box[0], *p.box[1]]})


# --- the comparison ------------------------------------------------------------------------


def compare_assembly(old: Model, new: Model) -> dict | None:
    """Per-part comparison of two assemblies, or None when it doesn't apply (either file has no
    assembly tree). Result: a PreciseDiff.to_dict() with an extra "assembly" key:

      {"old_parts": 53, "new_parts": 54, "unchanged": 50, "moved": 1, "edited": 1, "added": 1,
       "removed": 0, "renamed": 0, "replaced": 0, "summary": "53 → 54 parts: ...",
       "parts": [{"name": ..., "old_name": ..., "status": "moved" | ...}, ...]}  (changed parts only)
    """
    from theseus.diff import Finding, PreciseDiff
    from theseus.diff.brep import compare_breps, detection_limit

    if not old.parts or not new.parts or old.kind != "brep" or new.kind != "brep":
        return None
    floor, floor_note = detection_limit(old, new)
    tol = max(2 * floor, 1e-5)
    po, pn = _placed(old), _placed(new)
    pairs, gone, came = _match(po, pn)

    unchanged: list[tuple[int, int]] = []
    moved: list[tuple[int, int, dict]] = []
    edited: list[tuple[int, int]] = []
    renamed: list[tuple[int, int]] = []
    for i, j, how in pairs:
        o, n = po[i], pn[j]
        if how == "shape" and o.leaf != n.leaf:
            renamed.append((i, j))
        if _same_shape(o.d, n.d):
            if _points_match(o.vertices, n.vertices, tol):
                unchanged.append((i, j))
                continue
            motion = _motion(o, n, tol)
            if motion is not None:
                moved.append((i, j, motion))
                continue
        edited.append((i, j))

    # Removed and added parts in the same spot: one replaced the other.
    replaced = _assign(gone, came, lambda i, j: (1.0 - _overlap(po[i].box, pn[j].box))
                       if _overlap(po[i].box, pn[j].box) >= _REPLACED_OVERLAP else None)
    gone = [i for i in gone if i not in {r[0] for r in replaced}]
    came = [j for j in came if j not in {r[1] for r in replaced}]

    findings: list = []
    notes: list[str] = []
    statuses: list[dict] = []
    movers: list = []  # (finding, rot, t, old parts, motion): moves that may have been together

    # Moves. Every part moved the same way and nothing else changed: the whole assembly moved.
    whole = (moved and len(moved) == len(pairs) and not gone and not came and not replaced
             and all(_same_motion(m, moved[0][2], tol * 10) for _, _, m in moved))
    if whole:
        from theseus.diff.motion import _motion_words

        motion = moved[0][2]
        words = _motion_words(motion)
        biggest = max(moved, key=lambda m: _shift(m[2], po[m[0]]))
        findings.append(Finding(f"whole assembly {words}; every part's shape and place in it are unchanged",
                                _shift(motion, po[biggest[0]]), tuple(map(float, pn[biggest[1]].com)), "moved",
                                plain=f"the whole assembly {words}; nothing changed within it", feature="part"))
    else:
        for found in _move_findings(po, pn, moved, tol):
            findings.append(found[0])
            if found[1] is not None:
                movers.append(found)
    for i, j, _ in moved:
        statuses.append({"name": pn[j].name, "old_name": po[i].name, "status": "moved"})

    for i, j in renamed:
        o, n = po[i], pn[j]
        findings.append(Finding(f"{o.name} renamed to {n.name}", 0.0, tuple(map(float, n.com)), "renamed",
                                plain=f"{o.name} renamed to {n.name}", feature="part", part=n.name))
    for i, j in renamed:
        if not any(s["old_name"] == po[i].name for s in statuses):
            statuses.append({"name": pn[j].name, "old_name": po[i].name, "status": "renamed"})

    # Edits: each definition pair once, however many copies share it.
    floors = [floor]
    reshaped: list[tuple[int, int]] = []  # edited parts whose shape really changed (not just re-based)
    groups: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for i, j in edited:
        groups.setdefault((po[i].part.definition, pn[j].part.definition), []).append((i, j))
    for members in groups.values():
        i, j = members[0]
        o, n = po[i], pn[j]
        name = _group_name([pn[b] for _, b in members])
        try:
            result = compare_breps(dataclasses.replace(old, shape=o.part.local, parts=None, cache={}),
                                   dataclasses.replace(new, shape=n.part.local, parts=None, cache={}))
        except Exception as e:  # noqa: BLE001 — still say which part changed
            findings.append(Finding(f"{name}: shape changed (couldn't measure how: {type(e).__name__})", n.size,
                                    tuple(map(float, n.com)), "surface", plain=f"{name} changed shape",
                                    feature="part", part=name))
            result = None
        if result is not None:
            floors.append(result.floor_mm)
            notes.extend(f"{name}: {note}" for note in result.notes if not note.startswith("file contents differ"))
            if result.identical:
                # Same shape in its own coordinates, but not where its placement says: re-based.
                result = None
                for a, b in members:
                    unchanged.append((a, b))
                continue
            reshaped.extend(members)
            for f in result.findings:
                f = _named(f, name)
                if f.at is not None:  # markers go where the part sits in the assembly
                    f = dataclasses.replace(f, at=tuple(map(float, n.rot @ np.asarray(f.at) + n.t)))
                findings.append(f)
        if not (o.rot.shape == n.rot.shape and np.allclose(o.rot, n.rot) and np.allclose(o.t, n.t, atol=tol)):
            from theseus.diff.motion import _motion_words, rigid_motion

            rot = n.rot @ o.rot.T
            motion = rigid_motion(rot, n.t - rot @ o.t, n.com - o.com)
            also = Finding(f"{name}: also {_motion_words(motion)}", _shift(motion, o), tuple(map(float, n.com)),
                           "moved", plain=f"{name} also {_motion_plain(motion)}", feature="part", part=name)
            findings.append(also)
            movers.append((also, rot, n.t - rot @ o.t, [po[a] for a, _ in members], motion))
        for a, b in members:
            statuses.append({"name": pn[b].name, "old_name": po[a].name, "status": "edited"})
    edited_count = sum(1 for s in statuses if s["status"] == "edited")

    for i, j in replaced:
        o, n = po[i], pn[j]
        findings.append(Finding(f"{o.name} replaced by {n.name} ({_where(o)} → {_where(n)})",
                                max(o.size, n.size), tuple(map(float, n.com)), "replaced",
                                plain=f"{o.name} replaced by {n.name} ({_where(n)})", feature="part", part=n.name))
        statuses.append({"name": n.name, "old_name": o.name, "status": "replaced"})

    for word, side, idx in (("added", pn, came), ("removed", po, gone)):
        by_def: dict[str, list[_Placed]] = {}
        for k in idx:
            by_def.setdefault(side[k].part.definition, []).append(side[k])
        for items in by_def.values():
            name = _group_name(items)
            findings.append(Finding(f"{name} {word} ({_where(items[0])})", max(p.size for p in items),
                                    tuple(map(float, items[0].com)), word,
                                    plain=f"{name} {word} ({_where(items[0])})", feature="part", part=name))
            for p in items:
                statuses.append({"name": p.name if word == "added" else None,
                                 "old_name": p.name if word == "removed" else None, "status": word})

    findings = _together(findings, movers, po)

    # What the difference picture needs, so it cuts only the reshaped parts rather than the whole
    # assembly: moved, removed and added parts are all removed or added material as they stand.
    new.cache["assembly_material"] = {
        "old": old, "old_cut": [po[i].part.shape for i, _ in reshaped], "new_cut": [pn[j].part.shape for _, j in reshaped],
        "removed": [po[i].part for i in [*gone, *(m[0] for m in moved), *(r[0] for r in replaced)]],
        "added": [pn[j].part for j in [*came, *(m[1] for m in moved), *(r[1] for r in replaced)]]}

    renamed_only = {i for i, _ in renamed} & {i for i, _ in unchanged}
    counts = {"old_parts": len(po), "new_parts": len(pn), "unchanged": len(unchanged) - len(renamed_only),
              "moved": len(moved),
              "edited": edited_count, "renamed": len(renamed), "replaced": len(replaced), "added": len(came),
              "removed": len(gone)}
    summary = assembly_summary(counts)
    method = f"per part ({len(po)} → {len(pn)} parts, matched by name, then shape)"
    if not findings:
        return {**PreciseDiff(method, max(floors), floor_note, identical=True,
                              notes=["every part has the same shape and place (re-export or metadata change)"]
                              ).to_dict(), "assembly": {**counts, "summary": summary, "parts": []}}
    precise = PreciseDiff(method, max(floors), floor_note, identical=False,
                          max_deviation_mm=max(f.magnitude_mm for f in findings), findings=findings,
                          notes=notes).to_dict()
    precise["assembly"] = {**counts, "summary": summary, "parts": statuses[:MAX_LISTED_PARTS]}
    return precise


def _move_findings(po: list[_Placed], pn: list[_Placed], moved: list, tol: float) -> list:
    """One finding per move; copies of a part that moved the same way share one; two same-shape
    parts that traded places are said to have swapped."""
    from theseus.diff import Finding
    from theseus.diff.motion import _motion_words

    out, done = [], set()
    for a, (i, j, m) in enumerate(moved):
        if a in done:
            continue
        for b in range(a + 1, len(moved)):
            k, l, _ = moved[b]
            if b in done:
                continue
            # Each now sits where the other was: by its centre (same shape), or by its placement.
            by_centre = (_same_shape(po[i].d, po[k].d) and np.linalg.norm(pn[j].com - po[k].com) <= tol * 10
                         and np.linalg.norm(pn[l].com - po[i].com) <= tol * 10)
            by_place = (np.allclose(pn[j].rot, po[k].rot, atol=1e-9) and np.allclose(pn[l].rot, po[i].rot, atol=1e-9)
                        and np.linalg.norm(pn[j].t - po[k].t) <= tol and np.linalg.norm(pn[l].t - po[i].t) <= tol)
            if by_centre or by_place:
                text = f"{pn[j].name} and {pn[l].name} swapped places"
                out.append((Finding(text, float(np.linalg.norm(po[i].com - po[k].com)), tuple(map(float, pn[j].com)),
                                    "moved", plain=text, feature="part", part=pn[j].name), None, None, [], None))
                done |= {a, b}
                break
    groups: dict[tuple[str, str], list[int]] = {}
    for a, (i, j, m) in enumerate(moved):
        if a not in done:
            groups.setdefault((pn[j].part.definition, _motion_words(m)), []).append(a)
    for (_, words), members in groups.items():
        items = [pn[moved[a][1]] for a in members]
        name = _group_name(items)
        a = members[0]
        i, j, m = moved[a]
        rot, t = m["_rt"]
        found = Finding(f"{name} {words}; its shape is unchanged",
                        max(_shift(moved[b][2], po[moved[b][0]]) for b in members), tuple(map(float, pn[j].com)),
                        "moved", plain=f"{name} {_motion_plain(m)}", feature="part", part=name)
        out.append((found, rot, t, [po[moved[b][0]] for b in members], m))
    return out


TOGETHER_MIN = 3  # this many parts moving as one are told as one move
TOGETHER_REL = 0.002  # of the assembly's size: how closely their moves must agree


def _corners(p: _Placed) -> np.ndarray:
    return np.array([[p.box[k][0], p.box[l][1], p.box[n][2]] for k in (0, 1) for l in (0, 1) for n in (0, 1)])


def _together(findings: list, movers: list, po: list[_Placed]) -> list:
    """Parts that moved as one (a sub-assembly picked up and put elsewhere, or the frame flipped)
    become one finding instead of one per part: '7 parts moved together (Shell, Top Plate, ...)'."""
    from theseus.diff import Finding
    from theseus.diff.motion import _motion_words

    if len(movers) < TOGETHER_MIN:
        return findings
    lo = np.min([p.box[0] for p in po], axis=0)
    hi = np.max([p.box[1] for p in po], axis=0)
    tol = TOGETHER_REL * float(np.linalg.norm(hi - lo))
    # Biggest parts lead: their move is the one the others are compared with and told by.
    order = sorted(range(len(movers)), key=lambda a: -max(p.size for p in movers[a][3]))
    used: set[int] = set()
    replace: dict[int, Finding | None] = {}  # id(finding) -> its group's finding (first member) or None
    for a in order:
        if a in used:
            continue
        _, rot, t, _, motion = movers[a]
        group = [a]
        for b in order:
            if b == a or b in used:
                continue
            _, rot_b, t_b, olds, _ = movers[b]
            if all(np.abs((c @ rot.T + t) - (c @ rot_b.T + t_b)).max() <= tol for c in map(_corners, olds)):
                group.append(b)
        count = sum(len(movers[b][3]) for b in group)
        if count < TOGETHER_MIN or len(group) < 2:
            continue
        used.update(group)
        names = [movers[b][0].part for b in group]
        shown = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
        lead = movers[a][0]
        subject = f"{names[0]} and {count - 1} other part{'s' if count > 2 else ''}"
        replace[id(lead)] = Finding(f"{count} parts moved together ({shown}): {_motion_words(motion)}",
                                    max(movers[b][0].magnitude_mm for b in group), lead.at, "moved",
                                    plain=f"{subject} {_motion_plain(motion)} together ({shown})", feature="part",
                                    part=f"{count} parts")
        for b in group[1:]:
            replace[id(movers[b][0])] = None
    out = []
    for f in findings:
        if id(f) in replace:
            if replace[id(f)] is not None:
                out.append(replace[id(f)])
        else:
            out.append(f)
    return out


def assembly_summary(counts: dict) -> str:
    """'53 → 54 parts: 1 edited, 1 moved, 1 added; 51 unchanged'."""
    n_old, n_new = counts["old_parts"], counts["new_parts"]
    head = f"{n_new} parts" if n_old == n_new else f"{n_old} → {n_new} parts"
    changed = [f"{counts[k]} {k}" for k in ("edited", "moved", "renamed", "replaced", "added", "removed") if counts[k]]
    if not changed:
        return f"{head}, all unchanged"
    return f"{head}: {', '.join(changed)}" + (f"; {counts['unchanged']} unchanged" if counts["unchanged"] else "")
