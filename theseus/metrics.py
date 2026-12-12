"""Geometric metrics for a loaded model: volume, surface area, bounding box, centre of mass,
body counts, and validity.

Note: "volume", not "mass" — we have no density, so don't call this mass anywhere.
All lengths are millimetres: every reader converts to mm on load (see Model.units_note for
whether that was a real conversion or an assumption about a unitless format).

Volume and centre of mass only mean something for closed bodies. Open geometry (a surface,
or a mesh with holes) is counted in open_bodies and excluded, and if nothing is closed both
are None rather than a meaningless number.
"""

from __future__ import annotations

import contextlib
import copy

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus

from theseus.model import Model, part_of

METRICS_SCHEMA = 2


# Requested relative accuracy of the volume integral. OCCT's adaptive integration reports the
# error it actually achieved, which sets how small a volume change can be told from noise.
VOLUME_EPS = 1e-9
# For each part of an assembly: 1e-7 moves a part's volume by under 1e-6 of itself, far below the
# integration error OCCT reports for such parts anyway, and takes a third less time.
ASSEMBLY_VOLUME_EPS = 1e-7
_EXACT_BOX_SURFACES = (GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone, GeomAbs_Sphere, GeomAbs_Torus)


def _volume_props(shape: TopoDS_Shape, eps: float = VOLUME_EPS) -> tuple[GProp_GProps, float]:
    props = GProp_GProps()
    # OnlyClosed: an open shell's signed "volume" is an artefact of where its boundary
    # happens to sit, not material — only closed shells contribute.
    rel_error = BRepGProp.VolumeProperties_s(shape, props, eps, True)
    return props, abs(rel_error)


def volume(shape: TopoDS_Shape) -> float:
    return _volume_props(shape)[0].Mass()  # for VolumeProperties, "mass" is the volume magnitude


def surface_area(shape: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return props.Mass()


BOX_MESH_REL = 1e-4  # free-form faces are boxed by a mesh this fine, relative to the shape's size
ASSEMBLY_BOX_MESH_REL = 1e-3  # for each part of an assembly: hundreds of parts, each boxed to 0.1 % of its size


def bounding_box(shape: TopoDS_Shape, relative: float = BOX_MESH_REL,
                 keep_mesh: bool = True) -> tuple[float, float, float, float, float, float]:
    """The shape's extent, within `relative` × its size on free-form faces (exact on planes,
    cylinders and the like). keep_mesh=False removes the mesh made for it afterwards, so a later,
    coarser mesh (for pictures) isn't stuck with this fine one."""
    box = Bnd_Box()
    # The geometry's own extent. The default Add_s pads the box by every sub-shape's tolerance,
    # so a re-export with different tolerances would look like a size change. Free-form faces are
    # measured by their mesh: their box covers the whole surface a face was trimmed from, which
    # can reach far outside the part.
    # Solids only, when there are any: files also carry annotation and construction geometry.
    deflection = None
    for body in _unique_bodies(shape):
        free = []
        faces = TopExp_Explorer(body, TopAbs_FACE)
        while faces.More():
            face = TopoDS.Face(faces.Current())
            faces.Next()
            if BRep_Tool.Surface_s(face) is None:  # tessellated: triangles are all there is
                BRepBndLib.AddOptimal_s(face, box, True, False)
            elif BRepAdaptor_Surface(face, True).GetType() in _EXACT_BOX_SURFACES:
                BRepBndLib.AddOptimal_s(face, box, False, False)
            else:
                free.append(face)
        if free:
            if deflection is None:
                rough = Bnd_Box()
                BRepBndLib.Add_s(shape, rough)
                deflection = max(rough.CornerMin().Distance(rough.CornerMax()) * relative, 1e-3)
            BRepMesh_IncrementalMesh(body, deflection, False, 0.5, True)  # the whole body at once, every core
            for face in free:
                BRepBndLib.AddOptimal_s(face, box, True, False)
            if not keep_mesh:
                BRepTools.Clean_s(body)
    if box.IsVoid():
        BRepBndLib.AddOptimal_s(shape, box, True, False)
    if box.IsVoid():
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    return (box.GetXMin(), box.GetYMin(), box.GetZMin(), box.GetXMax(), box.GetYMax(), box.GetZMax())


def _unique_bodies(shape: TopoDS_Shape) -> list:
    """The solids, or if there are none, the whole shape."""
    solids, exp = [], TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        solids.append(exp.Current())
        exp.Next()
    return solids or [shape]


def center_of_mass(shape: TopoDS_Shape) -> tuple[float, float, float]:
    com = _volume_props(shape)[0].CentreOfMass()
    return (com.X(), com.Y(), com.Z())


def _count(shape: TopoDS_Shape, kind, avoid=None) -> int:
    exp = TopExp_Explorer(shape, kind, avoid) if avoid is not None else TopExp_Explorer(shape, kind)
    count = 0
    while exp.More():
        count += 1
        exp.Next()
    return count


def solid_count(shape: TopoDS_Shape) -> int:
    return _count(shape, TopAbs_SOLID)


def _definition_metrics(shape: TopoDS_Shape) -> dict:
    """What an assembly's metrics are summed from, for one part definition in its own coordinates."""
    solids = solid_count(shape)
    props, error = _volume_props(shape, ASSEMBLY_VOLUME_EPS)
    c = props.CentreOfMass()
    m = props.MatrixOfInertia()
    open_bodies = _count(shape, TopAbs_SHELL, TopAbs_SOLID) + _count(shape, TopAbs_FACE, TopAbs_SHELL)
    area_faces = surface_area(shape)
    return {
        "solids": solids,
        "open": open_bodies,
        "volume": props.Mass() if solids else 0.0,
        "error": error,
        "com": np.array([c.X(), c.Y(), c.Z()]),
        "inertia": np.array([[m.Value(i, j) for j in (1, 2, 3)] for i in (1, 2, 3)]),
        # With no surfaces outside the solids, the solids' area is all of it: no need to integrate twice.
        "area_solids": (surface_area(part_of(shape)) if open_bodies else area_faces) if solids else 0.0,
        "area_faces": area_faces,
        "box": np.array(bounding_box(shape, ASSEMBLY_BOX_MESH_REL, keep_mesh=False)).reshape(2, 3),
        "valid": BRepCheck_Analyzer(shape).IsValid(),
    }


def definition_metrics(model: Model, part) -> dict:
    """_definition_metrics for this part's definition, measured once per model and kept: the
    part-by-part comparison needs the same numbers (theseus.diff.assembly)."""
    key = ("definition", part.definition)
    if key not in model.cache:
        model.cache[key] = _definition_metrics(part.local)
    return model.cache[key]


_one_core = False


@contextlib.contextmanager
def measuring_on_one_core():
    """Measure in this process only, without child processes: for when another process is busy
    measuring too (a comparison measures its two files at once)."""
    global _one_core
    before, _one_core = _one_core, True
    try:
        yield
    finally:
        _one_core = before


def _measure_definitions_at_once(model: Model) -> None:
    """Measure the definitions not yet measured in child processes, one batch per core, when there
    are enough to be worth it. Whatever a child fails to measure is left to definition_metrics."""
    import os

    from theseus._measure_worker import PARALLEL_MEASURE_MIN, PARALLEL_MEASURE_MIN_FACES, measure_in_parallel

    todo: dict[str, TopoDS_Shape] = {}
    for part in model.parts:
        if ("definition", part.definition) not in model.cache:
            todo.setdefault(part.definition, part.local)
    if len(todo) < PARALLEL_MEASURE_MIN or _one_core or os.environ.get("THESEUS_NO_PARALLEL_MEASURE"):
        return
    if sum(_count(shape, TopAbs_FACE) for shape in todo.values()) < PARALLEL_MEASURE_MIN_FACES:
        return
    try:
        measured = measure_in_parallel(list(todo.values()))
    except Exception:  # noqa: BLE001 — measured here instead, one by one
        return
    for definition, metrics in zip(todo, measured):
        if metrics is not None:
            model.cache[("definition", definition)] = metrics


def _axis_aligned(rot: np.ndarray) -> bool:
    """A turn that maps axes onto axes (90° steps): a box stays a box, exactly."""
    return bool(np.all(np.isclose(np.abs(rot), 0.0, atol=1e-12) | np.isclose(np.abs(rot), 1.0, atol=1e-12)))


def _assembly_metrics(model: Model) -> dict:
    """The same metrics as _brep_metrics, for an assembly, computed once per part definition and
    summed over its copies with their placements. Measuring the assembly as one shape integrates
    every copy of every bolt again: minutes on a real assembly, where this takes seconds."""
    _measure_definitions_at_once(model)
    defs: dict[str, dict] = {}
    placed = []
    for part in model.parts:
        if part.definition not in defs:
            defs[part.definition] = definition_metrics(model, part)
        d = defs[part.definition]
        rot = np.array([[part.trsf.Value(i, j) for j in (1, 2, 3)] for i in (1, 2, 3)])
        t = np.array([part.trsf.Value(i, 4) for i in (1, 2, 3)])
        placed.append((part, d, rot, t))

    solids = sum(d["solids"] for _, d, _, _ in placed)
    open_bodies = sum(d["open"] for _, d, _, _ in placed)
    vol = sum(d["volume"] for _, d, _, _ in placed) if solids else None
    com = inertia = None
    if vol:
        centre = sum(d["volume"] * (rot @ d["com"] + t) for _, d, rot, t in placed) / vol
        total = np.zeros((3, 3))
        for _, d, rot, t in placed:
            if not d["volume"]:
                continue
            offset = rot @ d["com"] + t - centre  # parallel axis theorem, from each part's own centre
            total += rot @ d["inertia"] @ rot.T + d["volume"] * (offset @ offset * np.eye(3) - np.outer(offset, offset))
        com, inertia = tuple(float(v) for v in centre), [[float(v) for v in row] for row in total]

    # As for one shape: when there are solids, they are the part (see part_of), and only they count.
    counted = [p for p in placed if p[1]["solids"]] if solids else placed
    area = sum(d["area_solids"] if solids else d["area_faces"] for _, d, _, _ in counted)
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    meshed: set[str] = set()
    for part, d, rot, t in counted:
        if _axis_aligned(rot):
            corners = np.array([[d["box"][k][0], d["box"][l][1], d["box"][n][2]]
                                for k in (0, 1) for l in (0, 1) for n in (0, 1)]) @ rot.T + t
            box = np.array([corners.min(axis=0), corners.max(axis=0)])
        else:  # turned at an angle: the copy's own box (its mesh is shared by every copy, so kept till the end)
            box = np.array(bounding_box(part.shape, ASSEMBLY_BOX_MESH_REL)).reshape(2, 3)
            meshed.add(part.definition)
        lo, hi = np.minimum(lo, box[0]), np.maximum(hi, box[1])
    for part in model.parts:
        if part.definition in meshed:
            meshed.discard(part.definition)
            BRepTools.Clean_s(part.local)  # leave pictures free to mesh it as coarsely as they need
    bbox = tuple(float(v) for v in (*lo, *hi)) if np.all(np.isfinite(lo)) else (0.0,) * 6

    valid = all(d["valid"] for d in defs.values())
    warnings = []
    if not valid:
        warnings.append("geometry fails the OpenCascade validity check (may break CAM/meshing downstream)")
    if not solids:
        warnings.append("no closed solids (surface or wireframe geometry) — volume not applicable")
    elif open_bodies:
        warnings.append(f"{open_bodies} open surface bod{'y' if open_bodies == 1 else 'ies'} excluded from volume "
                        "and from the comparison (often annotation geometry)")
    return {
        "volume_mm3": vol,
        "volume_rel_error": max(d["error"] for d in defs.values()),
        "area_mm2": area,
        "bbox": bbox,
        "com": com,
        "inertia": inertia,
        "solid_count": solids,
        "open_bodies": open_bodies,
        "valid": valid,
        "warnings": warnings,
    }


def _brep_metrics(model: Model) -> dict:
    if model.parts:
        try:
            return _assembly_metrics(model)
        except Exception:  # noqa: BLE001 — measured as one shape instead: slower, same numbers
            pass
    shape = model.shape
    solids = solid_count(shape)
    # Shells that aren't part of any solid, plus loose faces that aren't in any shell:
    # surface geometry with no enclosed volume.
    open_bodies = _count(shape, TopAbs_SHELL, TopAbs_SOLID) + _count(shape, TopAbs_FACE, TopAbs_SHELL)

    props, volume_error = _volume_props(shape)
    vol = props.Mass() if solids else None
    com = inertia = None
    if vol:
        c = props.CentreOfMass()
        com = (c.X(), c.Y(), c.Z())
        m = props.MatrixOfInertia()  # about the centre of mass, for unit density
        inertia = [[m.Value(i, j) for j in (1, 2, 3)] for i in (1, 2, 3)]

    valid = BRepCheck_Analyzer(shape).IsValid()
    warnings = []
    if not valid:
        warnings.append("geometry fails the OpenCascade validity check (may break CAM/meshing downstream)")
    if not solids:
        warnings.append("no closed solids (surface or wireframe geometry) — volume not applicable")
    elif open_bodies:
        warnings.append(f"{open_bodies} open surface bod{'y' if open_bodies == 1 else 'ies'} excluded from volume "
                        "and from the comparison (often annotation geometry)")

    return {
        "volume_mm3": vol,
        "volume_rel_error": volume_error,
        "area_mm2": surface_area(part_of(shape)),
        "bbox": bounding_box(shape),
        "com": com,
        "inertia": inertia,
        "solid_count": solids,
        "open_bodies": open_bodies,
        "valid": valid,
        "warnings": warnings,
    }


def _mesh_metrics(model: Model) -> dict:
    bodies = model.bodies or [model.mesh]
    closed = [b for b in bodies if b.is_watertight]
    open_count = len(bodies) - len(closed)

    vol = sum(b.volume for b in closed) if closed else None
    com = inertia = None
    if vol:
        weighted = sum(b.volume * b.center_mass for b in closed)
        com = tuple(float(c) for c in weighted / vol)
        import trimesh

        whole = closed[0] if len(closed) == 1 else trimesh.util.concatenate(closed)
        inertia = whole.moment_inertia.tolist()  # about the combined centre of mass, unit density

    warnings = []
    if not closed:
        warnings.append("open mesh (not watertight) — volume not applicable")
    elif open_count:
        warnings.append(f"{open_count} open (non-watertight) bod{'y' if open_count == 1 else 'ies'} excluded from volume")

    return {
        "volume_mm3": float(vol) if vol is not None else None,
        "volume_rel_error": 1e-12,  # a closed-form sum over the triangles: float rounding only
        "area_mm2": float(model.mesh.area),
        "bbox": tuple(float(v) for v in model.mesh.bounds.ravel()),
        "com": com,
        "inertia": inertia,
        "solid_count": len(closed),
        "open_bodies": open_count,
        "valid": None,  # no B-rep validity notion for a triangle soup
        "warnings": warnings,
    }


def compute_metrics(model: Model | TopoDS_Shape) -> dict:
    """Metrics for a Model (or a bare TopoDS_Shape, treated as an exact B-rep)."""
    if isinstance(model, TopoDS_Shape):
        model = Model(path="", format="brep", kind="brep", shape=model)
    if "metrics" in model.cache:  # measured already (perhaps by the process that loaded it)
        return copy.deepcopy(model.cache["metrics"])

    metrics = _brep_metrics(model) if model.kind == "brep" else _mesh_metrics(model)
    metrics["warnings"] = [*model.warnings, *metrics["warnings"]]
    model.cache["metrics"] = result = {
        "schema": METRICS_SCHEMA,
        "format": model.format,
        "kind": model.kind,
        "units": model.units,
        "units_note": model.units_note,
        **metrics,
    }
    return copy.deepcopy(result)
