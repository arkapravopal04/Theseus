"""Meshes and multi-body files: what a change is, said the way a person would say it.

Regressions from the formats test pass: a grown cube read "6 changes, 1.73 mm off", a widened
mesh hole "6 changes, surface 1 mm off", a body moved in a two-body file "part got 40 mm shorter
in Y (20 → -20 mm)", and bodies added to a part "added flat face"."""

import numpy as np
import pytest
import trimesh
from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.StlAPI import StlAPI_Writer
from OCP.TopoDS import TopoDS_Compound

from theseus.analyze import analyze_pair


def _primary(r: dict) -> list[dict]:
    return [f for f in r["precise"]["findings"] if not f.get("side_effect") and f.get("kind") != "retrim"]


def _codes(r: dict) -> list[str]:
    return [w["code"] for w in r["warnings"]]


def mesh_file(mesh: trimesh.Trimesh, path) -> str:
    mesh.export(str(path))
    return str(path)


def step_file(shape, path) -> str:
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(path))
    return str(path)


def stl_file(shape, path) -> str:
    BRepMesh_IncrementalMesh(shape, 0.1, False, 0.5, True)
    w = StlAPI_Writer()
    w.ASCIIMode = False
    w.Write(shape, str(path))
    return str(path)


def mesh_plate(hole: float) -> trimesh.Trimesh:
    b = trimesh.creation.box((40, 30, 10))
    b.apply_translation([20, 15, 5])
    c = trimesh.creation.cylinder(radius=hole / 2, height=14, sections=96)
    c.apply_translation([20, 15, 5])
    return trimesh.boolean.difference([b, c], engine="manifold")


def brep_plate(hole: float):
    b = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 40, 30, 10).Shape()
    c = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 15, -1), gp_Dir(0, 0, 1)), hole / 2, 12).Shape()
    return BRepAlgoAPI_Cut(b, c).Shape()


def box(x, y, z, size=20.0):
    return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), size, size, size).Shape()


def compound(*shapes):
    c, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(c)
    for s in shapes:
        b.Add(c, s)
    return c


# --- the whole part got bigger ------------------------------------------------------------------


def test_grown_cube_is_one_size_change(tmp_path):
    r, _ = analyze_pair(mesh_file(trimesh.creation.box((20, 20, 20)), tmp_path / "a.stl"),
                        mesh_file(trimesh.creation.box((22, 22, 22)), tmp_path / "b.stl"))
    (f,) = _primary(r)
    assert f["feature"] == "size"
    assert f["plain"] == "part got bigger: 20 × 20 × 20 → 22 × 22 × 22 mm"


def test_cube_grown_along_one_axis_says_which(tmp_path):
    r, _ = analyze_pair(mesh_file(trimesh.creation.box((20, 20, 20)), tmp_path / "a.stl"),
                        mesh_file(trimesh.creation.box((20, 20, 24)), tmp_path / "b.stl"))
    (f,) = _primary(r)
    assert f["plain"] == "part got 4 mm taller: 20 × 20 × 20 → 20 × 20 × 24 mm"


def test_a_local_edit_is_not_called_a_size_change(tmp_path):
    r, _ = analyze_pair(mesh_file(mesh_plate(8), tmp_path / "a.stl"), mesh_file(mesh_plate(10), tmp_path / "b.stl"))
    assert all(f["feature"] != "size" for f in _primary(r))


# --- holes and other areas in meshes --------------------------------------------------------------


@pytest.mark.parametrize("ext", ["stl", "obj", "ply", "3mf"])
def test_widened_mesh_hole_is_one_hole_change(tmp_path, ext):
    r, _ = analyze_pair(mesh_file(mesh_plate(8), tmp_path / f"a.{ext}"), mesh_file(mesh_plate(10), tmp_path / f"b.{ext}"))
    (f,) = _primary(r)
    assert f["feature"] == "hole"
    assert f["plain"] == "hole at (20, 15) got wider: about Ø8 → Ø10 mm"


def test_hole_widened_between_step_and_stl(tmp_path):
    r, _ = analyze_pair(step_file(brep_plate(8), tmp_path / "a.step"), stl_file(brep_plate(10), tmp_path / "b.stl"))
    (f,) = _primary(r)
    assert f["plain"] == "hole at (20, 15) got wider: about Ø8 → Ø10 mm"


def test_area_that_is_not_a_hole_says_which_way_it_moved(tmp_path):
    plate = trimesh.creation.box((40, 30, 10))
    plate.apply_translation([20, 15, 5])
    cut = trimesh.creation.box((10, 10, 4))
    cut.apply_translation([10, 10, 10])  # a pocket 2 mm deep in the top face
    pocketed = trimesh.boolean.difference([plate, cut], engine="manifold")
    r, _ = analyze_pair(mesh_file(plate, tmp_path / "a.stl"), mesh_file(pocketed, tmp_path / "b.stl"))
    (f,) = _primary(r)
    assert "moved inward, up to 2 mm off" in f["plain"]


def test_far_apart_changes_are_separate_areas(tmp_path):
    plate = trimesh.creation.box((100, 30, 10))
    plate.apply_translation([50, 15, 5])
    cuts = []
    for x in (10, 90):
        c = trimesh.creation.box((6, 6, 4))
        c.apply_translation([x, 15, 10])
        cuts.append(c)
    edited = trimesh.boolean.difference([plate, *cuts], engine="manifold")
    r, _ = analyze_pair(mesh_file(plate, tmp_path / "a.stl"), mesh_file(edited, tmp_path / "b.stl"))
    assert len(_primary(r)) == 2


# --- several bodies ------------------------------------------------------------------------------


@pytest.mark.parametrize("writer", [step_file, stl_file])
def test_one_of_two_bodies_moved(tmp_path, writer):
    ext = "step" if writer is step_file else "stl"
    r, _ = analyze_pair(writer(compound(box(0, 0, 0), box(40, 0, 0)), tmp_path / f"a.{ext}"),
                        writer(compound(box(0, 0, 0), box(40, 15, 0)), tmp_path / f"b.{ext}"))
    (f,) = _primary(r)
    assert f["plain"] == "one of 2 bodies (20 × 20 × 20 mm at (50, 10, 10)) moved 15 mm in +Y"
    assert r["precise"]["bodies"]["moved"][0]["motion"]["translation"] == pytest.approx([0, 15, 0], abs=1e-6)
    assert "shorter" not in f["plain"]


def test_one_of_two_trimesh_bodies_moved(tmp_path):
    def two(dy):
        b = trimesh.creation.box((20, 20, 20))
        return trimesh.util.concatenate([b, b.copy().apply_translation([40, dy, 0])])

    r, _ = analyze_pair(mesh_file(two(0), tmp_path / "a.stl"), mesh_file(two(15), tmp_path / "b.stl"))
    (f,) = _primary(r)
    assert f["plain"].startswith("one of 2 bodies") and f["plain"].endswith("moved 15 mm in +Y")


@pytest.mark.parametrize("writer", [step_file, stl_file])
def test_bodies_added_to_a_part(tmp_path, writer):
    ext = "step" if writer is step_file else "stl"
    r, _ = analyze_pair(writer(box(0, 0, 0), tmp_path / f"a.{ext}"),
                        writer(compound(box(0, 0, 0), box(40, 0, 0), box(0, 40, 0)), tmp_path / f"b.{ext}"))
    (f,) = _primary(r)
    assert f["plain"] == "2 bodies added: 20 × 20 × 20 mm at (50, 10, 10) and 20 × 20 × 20 mm at (10, 50, 10)"
    assert r["precise"]["bodies"]["added"] == [1, 2] or len(r["precise"]["bodies"]["added"]) == 2


def test_body_removed(tmp_path):
    r, _ = analyze_pair(step_file(compound(box(0, 0, 0), box(40, 0, 0)), tmp_path / "a.step"),
                        step_file(box(0, 0, 0), tmp_path / "b.step"))
    (f,) = _primary(r)
    assert f["plain"] == "a body was removed: 20 × 20 × 20 mm at (50, 10, 10)"


def test_reshaped_body_is_compared_with_its_own_counterpart(tmp_path):
    r, _ = analyze_pair(step_file(compound(box(0, 0, 0), box(40, 0, 0)), tmp_path / "a.step"),
                        step_file(compound(box(0, 0, 0), BRepPrimAPI_MakeBox(gp_Pnt(40, 0, 0), 25, 20, 20).Shape()),
                                  tmp_path / "b.step"))
    findings = _primary(r)
    assert findings and r["precise"]["bodies"]["changed"] == [{"old": 1, "new": 1}]
    assert max(f["magnitude_mm"] for f in findings) == pytest.approx(5, abs=1e-6)


def test_unchanged_assembly_still_identical(tmp_path):
    shape = compound(box(0, 0, 0), box(40, 0, 0))
    r, _ = analyze_pair(step_file(shape, tmp_path / "a.step"), stl_file(shape, tmp_path / "b.stl"))
    assert r["precise"]["identical"]


def test_per_body_result_is_json(tmp_path):
    import json

    r, _ = analyze_pair(step_file(compound(box(0, 0, 0), box(40, 0, 0)), tmp_path / "a.step"),
                        step_file(compound(box(0, 0, 0), box(40, 15, 0), box(0, 40, 0)), tmp_path / "b.step"))
    json.dumps(r)
