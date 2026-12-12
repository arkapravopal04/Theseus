"""Shared triangulation: turn an OCP shape into a plain (vertices, faces) mesh.

Used by both render.py (matplotlib PNG) and export.py (glTF/STL for real 3D viewers).
"""

from __future__ import annotations

import numpy as np

from OCP.BRep import BRep_Tool
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Shape

from theseus.model import Model


def extract_mesh(source: Model | TopoDS_Shape, deflection: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    """Returns (vertices, faces): vertices is (N,3) float, faces is (M,3) int indices into it.

    A mesh Model is returned as-is (it already is triangles). A B-rep is tessellated, with no
    vertex deduplication across triangles — much simpler than welding shared edges between
    OCCT's per-face triangulations.
    """
    if isinstance(source, Model) and source.kind == "mesh":
        return np.asarray(source.mesh.vertices, dtype=float), np.asarray(source.mesh.faces, dtype=int)
    shape = source.shape if isinstance(source, Model) else source
    vertices, faces, _, _ = tessellate(shape, deflection)
    return vertices, faces


def _face_triangles(face) -> np.ndarray | None:
    """One face's triangles as an (M, 3, 3) array of corner points, wound outward; None if unmeshed."""
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None or tri.NbTriangles() == 0:
        return None
    # Each node once (a triangle shares its corners with its neighbours), then indexed.
    nodes = np.array([tri.Node(i).Coord() for i in range(1, tri.NbNodes() + 1)], dtype=float)
    if not loc.IsIdentity():
        trsf = loc.Transformation()
        rows = np.array([[trsf.Value(r, c) for c in range(1, 5)] for r in range(1, 4)])
        nodes = nodes @ rows[:, :3].T + rows[:, 3]
    corners = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], dtype=int) - 1
    if face.Orientation() == TopAbs_REVERSED:
        # OCCT stores triangulation node order in the face's natural (FORWARD) sense regardless
        # of topological orientation — a REVERSED face needs its winding flipped or its outward
        # normal points the wrong way, which breaks anything relying on consistent winding (mesh
        # volume, backface culling in some viewers).
        corners = corners[:, [0, 2, 1]]
    return nodes[corners]


def tessellate(shape: TopoDS_Shape, deflection: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, list]:
    """Like extract_mesh for a B-rep, plus which B-rep face each triangle came from:
    (vertices, faces, face_index per triangle, list of TopoDS_Face). Every triangle has its own
    three vertices (no welding across triangles)."""
    BRepMesh_IncrementalMesh(shape, deflection, False, 0.5, True)  # every core: meshing is per face

    pieces: list[np.ndarray] = []
    owners: list[np.ndarray] = []
    brep_faces: list = []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face(exp.Current())
        exp.Next()
        triangles = _face_triangles(face)
        if triangles is None:
            continue
        pieces.append(triangles)
        owners.append(np.full(len(triangles), len(brep_faces), dtype=int))
        brep_faces.append(face)

    if not pieces:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=int), np.zeros(0, dtype=int), []
    vertices = np.concatenate(pieces).reshape(-1, 3)
    faces = np.arange(len(vertices), dtype=int).reshape(-1, 3)
    return vertices, faces, np.concatenate(owners), brep_faces


def _trsf_rows(trsf) -> np.ndarray:
    return np.array([[trsf.Value(r, c) for c in range(1, 5)] for r in range(1, 4)])


def assembly_bodies(model: Model) -> list[tuple[object, list]]:
    """[(a definition's body, [the gp_Trsf of each copy])] for an assembly: what to draw, each
    definition once. As for one shape (see part_of), only solids when there are any."""
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopoDS import TopoDS_Compound

    has_solids = TopExp_Explorer(model.shape, TopAbs_SOLID).More()
    out: dict[str, tuple[object, list]] = {}
    for part in model.parts:
        if part.definition not in out:
            body = part.local
            if has_solids:
                body = TopoDS_Compound()
                builder = BRep_Builder()
                builder.MakeCompound(body)
                exp = TopExp_Explorer(part.local, TopAbs_SOLID)
                while exp.More():
                    builder.Add(body, exp.Current())
                    exp.Next()
            out[part.definition] = (body, [])
        out[part.definition][1].append(part.trsf)
    return list(out.values())


def assembly_pieces(model: Model, deflection: float) -> list[tuple[object, np.ndarray, np.ndarray]]:
    """[(a definition's body, its triangles' vertices in its own coordinates, (copies, 3, 4) placements)]:
    each part definition meshed and read once, for drawing at every place it's used."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    bodies = assembly_bodies(model)
    everything = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(everything)
    for body, _ in bodies:
        builder.Add(everything, body)
    BRepMesh_IncrementalMesh(everything, deflection, False, 0.5, True)  # all definitions at once, every core
    out = []
    for body, placements in bodies:
        local, _, _, _ = tessellate(body, deflection)  # already meshed: this only reads it
        out.append((body, local, np.array([_trsf_rows(trsf) for trsf in placements]).reshape(-1, 3, 4)))
    return out


def placed(local: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """Points (..., 3) in a definition's own coordinates, at each of its placements, one after another."""
    flat = local.reshape(-1, 3)
    return np.concatenate([flat @ r[:, :3].T + r[:, 3] for r in rows]).reshape(-1, *local.shape[1:]) \
        if len(rows) else np.zeros((0, *local.shape[1:]))

