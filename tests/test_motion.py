"""A part that was only moved reads as "moved", with the motion, and only when that's provably true."""

import math

import pytest
import trimesh
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from theseus.analyze import analyze_models
from theseus.compare import diff_one_file
from theseus.load import load_model


def plate(hole_r=4.0):
    box = BRepPrimAPI_MakeBox(200, 50, 10).Shape()
    hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(50, 25, -1), gp_Dir(0, 0, 1)), hole_r, 12).Shape()
    return BRepAlgoAPI_Cut(box, hole).Shape()


def moved(shape, offset=(0, 0, 0), degrees=0.0, axis=(0, 0, 1)):
    t = gp_Trsf()
    t.SetTranslation(gp_Vec(*offset))
    shape = BRepBuilderAPI_Transform(shape, t, True).Shape()
    if degrees:
        r = gp_Trsf()
        r.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(*axis)), math.radians(degrees))
        shape = BRepBuilderAPI_Transform(shape, r, True).Shape()
    return shape


def step(shape, path) -> str:
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(path))
    return str(path)


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    return step(plate(), tmp_path_factory.mktemp("base") / "plate.step")


def analyze(a, b):
    return analyze_models(load_model(str(a)), load_model(str(b)))


def test_translation(tmp_path, base):
    r = analyze(base, step(moved(plate(), (5, 0, 0)), tmp_path / "n.step"))
    motion = r["precise"]["motion"]
    assert motion["translation"] == pytest.approx([5, 0, 0], abs=1e-9)
    assert motion["rotation_deg"] == 0
    section = diff_one_file("plate.step", r["old"], r["new"], precise=r["precise"])
    assert "— moved\n- The whole part moved 5 mm in +X; its shape is unchanged." in section
    # The plate (hole on its centre line) looks the same flipped over, so the detail says so.
    assert "- The part is symmetric: flipping it over" in section
    technical = diff_one_file("plate.step", r["old"], r["new"], precise=r["precise"], technical=True)
    assert "— moved (+5.000 mm X; shape unchanged)" in technical


def test_one_micron_move_is_still_a_move(tmp_path, base):
    r = analyze(base, step(moved(plate(), (0.001, 0, 0)), tmp_path / "n.step"))
    assert r["precise"]["motion"]["translation"] == pytest.approx([0.001, 0, 0], abs=1e-9)


def test_rotation_about_an_oblique_axis(tmp_path, base):
    r = analyze(base, step(moved(plate(), (10, 0, 0), 30, (1, 1, 1)), tmp_path / "n.step"))
    motion = r["precise"]["motion"]
    assert motion["rotation_deg"] == pytest.approx(30, abs=1e-6)
    assert motion["axis"] == pytest.approx([1 / math.sqrt(3)] * 3, abs=1e-6)


def test_symmetric_part_reports_the_smallest_rotation(tmp_path, base):
    """The plate turned 90° about Z also equals it flipped 180° about a diagonal; say 90°."""
    r = analyze(base, step(moved(plate(), degrees=90), tmp_path / "n.step"))
    motion = r["precise"]["motion"]
    assert abs(motion["rotation_deg"]) == pytest.approx(90, abs=1e-6)
    assert motion["axis"] == pytest.approx([0, 0, 1], abs=1e-9)
    assert "rotated 90° about Z" in diff_one_file("p", r["old"], r["new"], precise=r["precise"])


def test_moved_and_modified_is_not_a_move(tmp_path, base):
    r = analyze(base, step(moved(plate(hole_r=4.2), (5, 0, 0)), tmp_path / "n.step"))
    assert r["precise"]["motion"] is None
    assert "(changed)" in diff_one_file("p", r["old"], r["new"], precise=r["precise"])


def chiral():
    """A plate with one corner notched: no symmetry plane, so its mirror image is a different part."""
    notch = BRepPrimAPI_MakeBox(gp_Pnt(-1, -1, 5), gp_Pnt(20, 10, 11)).Shape()
    return BRepAlgoAPI_Cut(plate(), notch).Shape()


def mirrored(shape, plane_point=(0, 0, 0), normal=(0, 0, 1)):
    t = gp_Trsf()
    t.SetMirror(gp_Ax2(gp_Pnt(*plane_point), gp_Dir(*normal)))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def test_mirror_image_gets_a_mirror_verdict(tmp_path):
    r = analyze(step(chiral(), tmp_path / "a.step"), step(mirrored(chiral()), tmp_path / "b.step"))
    mirror = r["precise"]["motion"]["mirror"]
    assert mirror["normal"] == pytest.approx([0, 0, 1], abs=1e-9)
    assert mirror["turn_deg"] == 0
    section = diff_one_file("p", r["old"], r["new"], precise=r["precise"])
    assert "— mirrored\n- The new part is the mirror image of the old one through z = 0 (opposite hand); " \
        "its shape is otherwise identical." in section
    technical = diff_one_file("p", r["old"], r["new"], precise=r["precise"], technical=True)
    assert "— mirrored (about XY; opposite hand)" in technical


def test_mirror_plane_away_from_the_origin_is_located(tmp_path):
    r = analyze(step(chiral(), tmp_path / "a.step"),
                step(mirrored(chiral(), (0, 0, 7)), tmp_path / "b.step"))
    assert r["precise"]["motion"]["mirror"]["offset"] == pytest.approx(7, abs=1e-6)
    assert "mirror image of the old one through z = 7 (opposite hand)" in \
        diff_one_file("p", r["old"], r["new"], precise=r["precise"])
    assert "about XY at z = 7.000" in diff_one_file("p", r["old"], r["new"], precise=r["precise"], technical=True)


def test_mirrored_and_moved_is_still_a_mirror(tmp_path):
    r = analyze(step(chiral(), tmp_path / "a.step"),
                step(moved(mirrored(chiral()), (5, 3, 0), 30, (0, 0, 1)), tmp_path / "b.step"))
    assert r["precise"]["motion"]["mirror"]
    assert "— mirrored\n- The new part is the mirror image of the old one through z = 0 (opposite hand), " \
        "then turned 30°, then moved 2.83 mm in +X and 5.1 mm in +Y" in \
        diff_one_file("p", r["old"], r["new"], precise=r["precise"])
    assert "— mirrored (" in diff_one_file("p", r["old"], r["new"], precise=r["precise"], technical=True)


def test_mirrored_and_slid_says_so(tmp_path):
    r = analyze(step(chiral(), tmp_path / "a.step"), step(moved(mirrored(chiral()), (5, 3, 0)), tmp_path / "b.step"))
    assert "mirror image of the old one through z = 0 (opposite hand), then moved 5 mm in +X and 3 mm in +Y" in \
        diff_one_file("p", r["old"], r["new"], precise=r["precise"])
    assert "mirrored (about XY, then moved by (+5.000, +3.000, +0.000) mm; opposite hand)" in \
        diff_one_file("p", r["old"], r["new"], precise=r["precise"], technical=True)


def test_symmetric_part_mirrored_reads_as_moved_not_mirrored(tmp_path, base):
    """The holed plate has a symmetry plane, so its mirror image is the same part, relocated."""
    r = analyze(base, step(mirrored(plate()), tmp_path / "n.step"))
    assert "mirror" not in r["precise"]["motion"]


def test_mirrored_and_modified_is_not_a_mirror_verdict(tmp_path):
    other = BRepAlgoAPI_Cut(mirrored(chiral()), BRepPrimAPI_MakeCylinder(
        gp_Ax2(gp_Pnt(150, 25, -11), gp_Dir(0, 0, 1)), 3, 12).Shape()).Shape()
    r = analyze(step(chiral(), tmp_path / "a.step"), step(other, tmp_path / "b.step"))
    assert not (r["precise"].get("motion") or {}).get("mirror")


def test_mirrored_mesh(tmp_path):
    mesh = trimesh.creation.box((40, 20, 10))
    corner = trimesh.creation.box((5, 5, 5))
    corner.apply_translation((18, 8, 4))
    chiral_mesh = trimesh.util.concatenate([mesh, corner])
    chiral_mesh.export(tmp_path / "a.stl")
    flipped = chiral_mesh.copy()
    flipped.apply_transform(trimesh.transformations.reflection_matrix((0, 0, 0), (0, 0, 1)))
    flipped.export(tmp_path / "b.stl")
    assert (analyze(tmp_path / "a.stl", tmp_path / "b.stl")["precise"]["motion"] or {}).get("mirror")


def test_mesh_move(tmp_path):
    box = trimesh.creation.box((40, 20, 10))
    box.export(tmp_path / "a.stl")
    box.apply_translation((3, 0, 0))
    box.apply_transform(trimesh.transformations.rotation_matrix(math.radians(45), (0, 0, 1)))
    box.export(tmp_path / "b.stl")
    motion = analyze(tmp_path / "a.stl", tmp_path / "b.stl")["precise"]["motion"]
    assert motion["rotation_deg"] == pytest.approx(45, abs=1e-4)


def test_a_pure_move_has_no_face_findings(tmp_path, base):
    """The motion is the one finding: the world-space face differences are just the move."""
    r = analyze(base, step(moved(plate(), (5, 3, 0)), tmp_path / "n.step"))
    assert r["precise"]["motion"]["kind"] == "translation"
    assert r["precise"]["findings"] == [] and r["precise"]["max_deviation_mm"] == 0.0


def test_rotation_is_reported_about_a_point_not_as_a_centre_of_mass_shift(tmp_path, base):
    """Turned 90° about the vertical line through (10, 20): a rotation about that point, no slide."""
    t = gp_Trsf()
    t.SetRotation(gp_Ax1(gp_Pnt(10, 20, 0), gp_Dir(0, 0, 1)), math.radians(90))
    r = analyze(base, step(BRepBuilderAPI_Transform(plate(), t, True).Shape(), tmp_path / "n.step"))
    motion = r["precise"]["motion"]
    assert motion["kind"] == "rotation"
    assert motion["angle_deg"] == pytest.approx(90, abs=1e-6) == motion["rotation_deg"]
    assert motion["axis"] == pytest.approx([0, 0, 1], abs=1e-9)
    assert motion["center"] == pytest.approx([10, 20, 0], abs=1e-6)
    assert motion["translation"] == pytest.approx([0, 0, 0], abs=1e-6)
    assert r["precise"]["findings"] == []


def test_mirror_motion_has_a_kind(tmp_path):
    r = analyze(step(chiral(), tmp_path / "a.step"), step(mirrored(chiral()), tmp_path / "b.step"))
    assert r["precise"]["motion"]["kind"] == "mirror"
    assert r["precise"]["findings"] == []


def test_same_part_in_different_units_is_flagged(tmp_path):
    """2 × 1 × 0.5 and 50.8 × 25.4 × 12.7: the same numbers in mm and in inches, not a resize."""
    small = step(BRepPrimAPI_MakeBox(2, 1, 0.5).Shape(), tmp_path / "a.step")
    big = step(BRepPrimAPI_MakeBox(50.8, 25.4, 12.7).Shape(), tmp_path / "b.step")
    r = analyze(small, big)
    (w,) = [w for w in r["warnings"] if w["code"] == "units_mismatch"]
    assert w["scale"] == pytest.approx(25.4) and w["suggest_units"] == "in" and w["file"] == "old"
    assert w["message"]
    r = analyze(big, small)
    (w,) = [w for w in r["warnings"] if w["code"] == "units_mismatch"]
    assert w["scale"] == pytest.approx(1 / 25.4) and w["file"] == "new"


def test_a_real_resize_is_not_a_units_mix_up(tmp_path):
    r = analyze(step(BRepPrimAPI_MakeBox(20, 10, 5).Shape(), tmp_path / "a.step"),
                step(BRepPrimAPI_MakeBox(40, 20, 10).Shape(), tmp_path / "b.step"))
    assert not [w for w in r["warnings"] if w["code"] == "units_mismatch"]


def test_more_than_one_body_warns_about_assembly_support(tmp_path):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    builder, both = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(both)
    builder.Add(both, BRepPrimAPI_MakeBox(10, 10, 10).Shape())
    builder.Add(both, BRepPrimAPI_MakeBox(gp_Pnt(20, 0, 0), 10, 10, 10).Shape())
    r = analyze(step(BRepPrimAPI_MakeBox(10, 10, 10).Shape(), tmp_path / "a.step"), step(both, tmp_path / "b.step"))
    (w,) = [w for w in r["warnings"] if w["code"] == "assembly"]
    assert (w["old_bodies"], w["new_bodies"]) == (1, 2) and w["message"]
    single = analyze(step(BRepPrimAPI_MakeBox(10, 10, 10).Shape(), tmp_path / "c.step"),
                     step(BRepPrimAPI_MakeBox(10, 10, 12).Shape(), tmp_path / "d.step"))
    assert single["warnings"] == []


def lopsided():
    """A plate whose hole is off its centre lines: no flip or turn lands it on itself."""
    box = BRepPrimAPI_MakeBox(200, 50, 10).Shape()
    hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(50, 15, -1), gp_Dir(0, 0, 1)), 4.0, 12).Shape()
    return BRepAlgoAPI_Cut(box, hole).Shape()


def test_flipped_symmetric_plate_says_it_may_have_been_flipped(tmp_path, base):
    flipped = step(moved(plate(), degrees=180.0, axis=(1, 0, 0)), tmp_path / "flipped.step")
    r = analyze(base, flipped)
    assert r["precise"]["motion"].get("symmetric") is True
    section = diff_one_file("plate.step", r["old"], r["new"], precise=r["precise"])
    assert "may have been moved that way instead" in section


def test_a_lopsided_part_states_its_move_plainly(tmp_path):
    a = step(lopsided(), tmp_path / "a.step")
    r = analyze(a, step(moved(lopsided(), (5, 0, 0)), tmp_path / "b.step"))
    assert not r["precise"]["motion"].get("symmetric")
    section = diff_one_file("plate.step", r["old"], r["new"], precise=r["precise"])
    assert "The whole part moved 5 mm in +X; its shape is unchanged." in section
    assert "symmetric" not in section
