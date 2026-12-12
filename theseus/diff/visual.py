"""What the "difference" picture shows.

Two ways to show a change, chosen per file:
  - material booleans: the new part as a translucent ghost, material that was added in green,
    material that was removed in red. Exact for B-reps (OpenCascade booleans), and for closed
    meshes via manifold3d. Best for real design changes.
  - a signed deviation map: the new surface coloured by how far it sits from the old one (green
    outward — material added, red inward — removed, grey within the detection limit), with a
    scale bar. Used for micro-changes (a 2 µm change is an invisible sliver as a boolean), for
    open meshes, and whenever a boolean fails.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from matplotlib.colors import LinearSegmentedColormap

from theseus._cut import brep_cut as _brep_cut  # noqa: F401 — kept importable from here
from theseus.fmt import fmt_len
from theseus.model import Model, part_of
from theseus.render.scene import (
    GREY,
    Layer,
    ScaleBar,
    brep_edges,
    default_deflection,
    mesh_feature_edges,
    model_bounds,
    model_layer,
)

ADDED = (0.18, 0.66, 0.30)
REMOVED = (0.86, 0.22, 0.20)
UNCHANGED = (0.86, 0.87, 0.90)
DEVIATION_GAMMA = 0.5  # colour ∝ |deviation|^γ: a change 1/5 the size of the largest still gets ~44% colour
DEVIATION_DEAD_ZONE = 0.01  # share of the scale kept plain grey around 0


def _deviation_map(gamma: float = DEVIATION_GAMMA, dead: float = DEVIATION_DEAD_ZONE) -> LinearSegmentedColormap:
    """red ← grey → green, compressed so small deviations next to a large one stay visible.
    Values are still placed linearly (scale bar ticks stay true); only the colour along it bends.
    The small dead zone keeps unchanged surfaces grey: colormaps are looked up in 256 steps, so 0
    lands half a step off centre, where the steep start of the curve would already tint it."""
    linear = LinearSegmentedColormap.from_list("linear", [REMOVED, UNCHANGED, ADDED])
    x = np.concatenate([np.linspace(-1, -dead, 128), [0.0], np.linspace(dead, 1, 128)])
    bent = np.sign(x) * (np.clip((np.abs(x) - dead) / (1 - dead), 0, 1) ** gamma)
    return LinearSegmentedColormap.from_list("theseus-deviation", list(zip((x + 1) / 2, linear((bent + 1) / 2))))


DEVIATION_MAP = _deviation_map()
GHOST_OPACITY = 0.22
MICRO_FRACTION = 0.01  # changes smaller than this share of the part's size are shown as a deviation map


DETAIL_BELOW = 0.04  # a change smaller than this share of the part gets a zoomed detail inset
BOOLEAN_TIMEOUT_S = 60  # past this, show a deviation map instead of waiting for material booleans


@dataclass
class DiffVisual:
    layers: list[Layer]
    mode: str  # "boolean" | "deviation" | "identical"
    legend: list[tuple[tuple, str]] = field(default_factory=list)
    scale_bar: ScaleBar | None = None
    added_mm3: float | None = None
    removed_mm3: float | None = None
    notes: list[str] = field(default_factory=list)
    detail: tuple[tuple[float, float, float], float] | None = None  # (point, radius) to zoom in on


def _detail(precise: dict | None, size: float) -> tuple[tuple[float, float, float], float] | None:
    """Where to zoom: the largest located finding, when the change is small next to the part."""
    if not precise:
        return None
    located = [f for f in precise["findings"] if f.get("at") and f.get("kind") != "retrim"]
    if not located or precise["max_deviation_mm"] >= DETAIL_BELOW * size:
        return None
    top = max(located, key=lambda f: f["magnitude_mm"])
    return tuple(top["at"]), max(size * 0.04, top["magnitude_mm"] * 20)


def union_bounds(*models: Model | None) -> tuple[np.ndarray, np.ndarray]:
    boxes = [model_bounds(m) for m in models if m is not None]
    return np.min([b[0] for b in boxes], axis=0), np.max([b[1] for b in boxes], axis=0)


# --- booleans --------------------------------------------------------------------------


class _Cuts:
    """B-rep material booleans (a - b, b - a) running in a child process (theseus._boolean_worker),
    where a kernel crash or hang costs only the material picture. The inputs are written here, in
    the calling thread; only the wait for the child runs in a background thread, so the caller
    can go on with other work (rendering the before/after pictures) while the child cuts."""

    def __init__(self, a, b, fuzzy: float) -> None:
        import os
        import sys
        import tempfile
        import threading

        from OCP.BRepTools import BRepTools

        import theseus
        from theseus.isolate import run_with_timeout

        env = dict(os.environ)
        package_parent = os.path.dirname(os.path.dirname(os.path.abspath(theseus.__file__)))
        env["PYTHONPATH"] = os.pathsep.join(p for p in (package_parent, env.get("PYTHONPATH")) if p)
        self._tmp = tempfile.TemporaryDirectory()
        a_path, b_path, self._a_b, self._b_a = (os.path.join(self._tmp.name, f"{name}.brep")
                                                for name in ("a", "b", "a_b", "b_a"))
        BRepTools.Write_s(a, a_path)
        BRepTools.Write_s(b, b_path)
        cmd = [sys.executable, "-m", "theseus._boolean_worker", a_path, b_path, self._a_b, self._b_a, repr(fuzzy)]
        self._outcome: list = []

        def run() -> None:
            try:
                self._outcome.append(run_with_timeout(cmd, BOOLEAN_TIMEOUT_S, env))
            except BaseException as e:  # noqa: BLE001 — handed to result()
                self._outcome.append(e)

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()

    def result(self) -> tuple[object, object]:
        import subprocess

        from OCP.BRep import BRep_Builder
        from OCP.BRepTools import BRepTools
        from OCP.TopoDS import TopoDS_Shape

        try:
            self._thread.join()
            outcome = self._outcome[0] if self._outcome else RuntimeError("the boolean child process didn't run")
            if isinstance(outcome, subprocess.TimeoutExpired):
                raise RuntimeError(f"took over {BOOLEAN_TIMEOUT_S} s") from None
            if isinstance(outcome, BaseException):
                raise outcome
            if outcome.returncode != 0:
                raise RuntimeError("the geometry kernel could not cut these shapes")
            results = []
            for path in (self._a_b, self._b_a):
                shape = TopoDS_Shape()
                if not BRepTools.Read_s(shape, path, BRep_Builder()):
                    raise RuntimeError("boolean result could not be read")
                results.append(shape)
            return results[0], results[1]
        finally:
            self.close()

    def close(self) -> None:
        self._thread.join()
        self._tmp.cleanup()


def _brep_cuts_isolated(a, b, fuzzy: float) -> tuple[object, object]:
    """(a - b, b - a), cut in a child process: a crash or hang there raises here, and costs only
    the material picture (see theseus._boolean_worker)."""
    return _Cuts(a, b, fuzzy).result()


def _compound(shapes: list):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    for shape in shapes:
        builder.Add(compound, shape)
    return compound


def _assembly_material(old: Model, new: Model) -> dict | None:
    """Which parts of two assemblies are material that came or went (see theseus.diff.assembly):
    only the reshaped ones need cutting, instead of the whole assembly against the whole other."""
    material = new.cache.get("assembly_material")
    return material if material is not None and material["old"] is old else None


def _cut_inputs(old: Model, new: Model) -> tuple[object, object] | None:
    """The two shapes to cut, or None when nothing needs cutting (an assembly with no reshaped part)."""
    material = _assembly_material(old, new)
    if material is None:
        return part_of(old.shape), part_of(new.shape)
    if not material["old_cut"]:
        return None
    return _compound(material["old_cut"]), _compound(material["new_cut"])


# Booleans started early by start_booleans(), waiting to be picked up by diff_visual().
_pending: list[tuple[Model, Model, _Cuts]] = []


def _wants_booleans(old: Model, new: Model, precise: dict | None, size: float) -> bool:
    if precise and precise["identical"]:
        return False
    max_dev = precise["max_deviation_mm"] if precise else None
    return max_dev is None or max_dev >= MICRO_FRACTION * size


def start_booleans(old: Model | None, new: Model | None, precise: dict | None) -> None:
    """Start the material booleans diff_visual(old, new, precise) will need, in the background,
    so the child process (its start-up, the kernel import and the cut: ~2 s) overlaps whatever the
    caller does next, such as drawing the before and after pictures. Does nothing when the picture
    won't use B-rep booleans; diff_visual works the same whether or not this was called."""
    if old is None or new is None or not (old.kind == new.kind == "brep"):
        return
    lo, hi = union_bounds(old, new)
    size = float(np.linalg.norm(hi - lo))
    if not _wants_booleans(old, new, precise, size) or any(o is old and n is new for o, n, _ in _pending):
        return
    inputs = _cut_inputs(old, new)
    if inputs is None:
        return
    try:
        _pending.append((old, new, _Cuts(*inputs, _fuzzy(size))))
    except Exception:  # noqa: BLE001 — diff_visual will try again, and fall back if it must
        pass


def _take_pending(old: Model, new: Model) -> _Cuts | None:
    for k, (o, n, cuts) in enumerate(_pending):
        if o is old and n is new:
            del _pending[k]
            return cuts
    return None


def _fuzzy(scale: float) -> float:
    return max(scale * 1e-6, 1e-6)


def _solid_pieces(shape, min_thickness: float) -> tuple[object, float]:
    """The solids of a boolean result that are real material, not fuzzy-tolerance slivers:
    (compound of them, their total volume)."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Compound

    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    total = 0.0
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        solid = exp.Current()
        vol, area = GProp_GProps(), GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, vol, True)
        BRepGProp.SurfaceProperties_s(solid, area)
        volume = abs(vol.Mass())
        # A slab of thickness t and footprint F has volume tF and area ≈ 2F: thickness = 2V/A.
        if area.Mass() > 0 and 2 * volume / area.Mass() > min_thickness:
            builder.Add(compound, solid)
            total += volume
        exp.Next()
    return compound, total


def _parts_layer(model: Model, parts: list, deflection: float, colour) -> Layer | None:
    """Whole parts of an assembly (ones that came, went or moved) as one layer, drawn from the
    model's own part-by-part mesh: each definition once, at just these parts' placements."""
    whole = model_layer(model, deflection)
    if whole.pieces is None:
        return None
    where, slots = {}, {}  # each part's (definition, copy) in the mesh's order (see theseus.mesh.assembly_bodies)
    for part in model.parts:
        k = slots.setdefault(part.definition, [len(slots), 0])
        where[id(part)] = (k[0], k[1])
        k[1] += 1
    chosen: dict[int, list[int]] = {}
    for part in parts:
        k, j = where[id(part)]
        chosen.setdefault(k, []).append(j)
    from theseus.mesh import placed

    pieces = [(whole.pieces[k][0], whole.pieces[k][1], whole.pieces[k][2][sorted(js)]) for k, js in sorted(chosen.items())]
    triangles = [placed(local, rows) for local, _, rows in pieces]
    lines = [placed(edges, rows) for _, edges, rows in pieces]
    vertices = np.concatenate(triangles) if triangles else np.zeros((0, 3))
    if not len(vertices):
        return None
    return Layer(vertices, np.arange(len(vertices), dtype=int).reshape(-1, 3), colour, 1.0,
                 np.concatenate(lines) if lines else np.zeros((0, 2, 3)), pieces=pieces)


def _brep_booleans(old: Model, new: Model, scale: float, cuts: _Cuts | None = None) -> tuple[list[Layer], float, float]:
    from OCP.BRepTools import BRepTools

    fuzzy = _fuzzy(scale)
    deflection = default_deflection(*union_bounds(old, new))
    inputs = _cut_inputs(old, new)
    if cuts is not None:
        removed_shape, added_shape = cuts.result()
    elif inputs is not None:
        removed_shape, added_shape = _brep_cuts_isolated(*inputs, fuzzy)
    else:
        removed_shape, added_shape = _compound([]), _compound([])
    removed, removed_vol = _solid_pieces(removed_shape, 4 * fuzzy)
    added, added_vol = _solid_pieces(added_shape, 4 * fuzzy)
    layers = []
    for shape, colour in ((removed, REMOVED), (added, ADDED)):
        # Drawn at the pictures' own detail: the parts compared one by one were meshed far finer to
        # measure them, and OpenCascade would keep that mesh (a million triangles on a big assembly).
        BRepTools.Clean_s(shape)
        layer = model_layer(Model(path="", format="brep", kind="brep", shape=shape), deflection, colour=colour)
        if len(layer.faces):
            layers.append(layer)
    material = _assembly_material(old, new)
    if material is not None:  # whole parts that moved, came or went: drawn from the parts' own meshes
        for model, parts, colour in ((old, material["removed"], REMOVED), (new, material["added"], ADDED)):
            if not parts:
                continue
            _, volume = _solid_pieces(_compound([p.shape for p in parts]), 4 * fuzzy)
            if colour is REMOVED:
                removed_vol += volume
            else:
                added_vol += volume
            layer = _parts_layer(model, parts, deflection, colour)
            if layer is not None:
                layers.append(layer)
    layers.sort(key=lambda layer: layer.colour is ADDED)  # removed first, then added, as before
    return layers, added_vol, removed_vol


def _mesh_booleans(old: Model, new: Model) -> tuple[list[Layer], float, float]:
    import manifold3d

    def to_manifold(mesh):
        m = manifold3d.Manifold(manifold3d.Mesh(vert_properties=np.asarray(mesh.vertices, np.float32),
                                                tri_verts=np.asarray(mesh.faces, np.uint32)))
        if m.is_empty() and len(mesh.faces):
            raise RuntimeError("mesh is not a closed manifold")
        return m

    a, b = to_manifold(old.mesh), to_manifold(new.mesh)
    layers, volumes = [], []
    for result, colour in ((a - b, REMOVED), (b - a, ADDED)):
        out = result.to_mesh()
        volumes.append(result.volume())
        if len(out.tri_verts):
            vertices = np.asarray(out.vert_properties)[:, :3].astype(float)
            faces = np.asarray(out.tri_verts, dtype=int)
            import trimesh

            piece = trimesh.Trimesh(vertices, faces)
            layers.append(Layer(vertices, faces, colour, edges=mesh_feature_edges(piece)))
    return layers, volumes[1], volumes[0]


def _ghost(model: Model, deflection: float) -> Layer:
    return model_layer(model, deflection, colour=GREY, opacity=GHOST_OPACITY)


# --- deviation map ---------------------------------------------------------------------


def _deviation_layers(old: Model, new: Model, size: float, floor: float) -> tuple[list[Layer], ScaleBar, float]:
    from theseus.diff.surface import signed_deviation

    # Fine tessellation (vertices on the true surface) and short edges (local colours).
    deflection = max(size * 1e-4, 1e-4)
    mesh, signed, limit = signed_deviation(old, new, deflection, max_edge=size / 150)
    signed = np.where(np.abs(signed) <= np.maximum(limit, floor), 0.0, signed)
    span = max(float(np.abs(signed).max(initial=0)), floor * 3, 1e-9)
    edges = brep_edges(part_of(new.shape), deflection) if new.kind == "brep" else mesh_feature_edges(mesh)
    layer = Layer(np.asarray(mesh.vertices), np.asarray(mesh.faces), edges=edges, scalars=signed,
                  colormap=DEVIATION_MAP, value_range=(-span, span))
    bar = ScaleBar(DEVIATION_MAP, (-span, span), "deviation",
                   tick_format=lambda v: "0" if v == 0 else fmt_len(v, signed=True))
    return [layer], bar, span


# --- choosing ----------------------------------------------------------------------------


def diff_visual(old: Model, new: Model, precise: dict | None) -> DiffVisual:
    lo, hi = union_bounds(old, new)
    size = float(np.linalg.norm(hi - lo))
    deflection = default_deflection(lo, hi)
    floor = precise["floor_mm"] if precise else 0.0

    cuts = _take_pending(old, new)  # started early by start_booleans(), if the caller did
    try:
        if precise and precise["identical"]:
            return DiffVisual([model_layer(new, deflection)], "identical",
                              notes=["identical within the detection limit — nothing to highlight"])

        notes = []
        if _wants_booleans(old, new, precise, size):
            try:
                if old.kind == new.kind == "brep":
                    layers, added, removed = _brep_booleans(old, new, size, cuts)
                elif old.kind == new.kind == "mesh" and old.mesh.is_watertight and new.mesh.is_watertight:
                    layers, added, removed = _mesh_booleans(old, new)
                else:
                    raise RuntimeError("mixed B-rep/mesh or open mesh")
                if layers:
                    return DiffVisual(
                        [_ghost(new, deflection), *layers], "boolean",
                        legend=[(ADDED, f"added ({added:.3f} mm³)"), (REMOVED, f"removed ({removed:.3f} mm³)")],
                        added_mm3=added, removed_mm3=removed,
                    )
                notes.append("no material added or removed beyond the boolean tolerance — showing deviation instead")
            except Exception as e:  # noqa: BLE001 — fall back to the deviation map, never lose the image
                notes.append(f"material comparison unavailable ({e}) — showing deviation instead")

        layers, bar, span = _deviation_layers(old, new, size, floor)
        return DiffVisual(layers, "deviation", scale_bar=bar,
                          legend=[(ADDED, "outward (added)"), (REMOVED, "inward (removed)")], notes=notes,
                          detail=_detail(precise, size))
    finally:
        if cuts is not None:
            cuts.close()  # a pending cut that went unused: wait for it and clean up
