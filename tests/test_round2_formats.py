"""Round-2 format fixes: each test pins one thing a part did and what theseus must say about it."""

import math
import os
import subprocess
import sys

import numpy as np
import pytest
import trimesh
from OCP.BRep import BRep_Builder
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopoDS import TopoDS_Compound

import theseus.analyze as analyze
from theseus.analyze import analyze_models, analyze_pair, settle_requested_units
from theseus.compare import DEFAULT_THRESHOLDS, file_section
from theseus.diff import motion
from theseus.formats import load_model, unreadable_reason
from theseus.model import LoadError, Model


def step_file(shape, path) -> str:
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(path))
    return str(path)


def box(x, y, z, dx=20.0, dy=20.0, dz=20.0):
    return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), dx, dy, dz).Shape()


def compound(*shapes):
    c = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(c)
    for s in shapes:
        b.Add(c, s)
    return c


def mesh_file(mesh: trimesh.Trimesh, path) -> str:
    mesh.export(str(path))
    return str(path)


def headline(r: dict, name="b") -> str:
    return file_section(name, r["old"], r["new"], DEFAULT_THRESHOLDS, None, r["precise"], False, r["warnings"]).headline


def codes(r: dict) -> list[str]:
    return [w["code"] for w in r["warnings"]]


# 1. One body of an assembly replaced by a different block: told as that body, not "the part".

def test_replaced_body_in_step_assembly_is_told_as_that_body(tmp_path):
    a = step_file(compound(box(0, 0, 0), box(40, 0, 0)), tmp_path / "a.step")
    b = step_file(compound(box(0, 0, 0), box(40, 0, 0, 30, 10, 10)), tmp_path / "b.step")
    r, _ = analyze_pair(a, b)
    primary = [f for f in r["precise"]["findings"] if not f.get("side_effect") and f["kind"] not in ("vertices", "retrim")]
    assert len(primary) == 1
    text = primary[0]["plain"]
    assert text.startswith("one of 2 bodies (20 × 20 × 20 mm at (50, 10, 10))")
    assert "20 × 20 × 20 → 30 × 10 × 10 mm" in text
    assert "part got" not in headline(r)


def test_replaced_body_in_stl_assembly_is_told_as_that_body(tmp_path):
    def two(second):
        return trimesh.util.concatenate([trimesh.creation.box((20, 20, 20)), second])

    first = trimesh.creation.box((20, 20, 20))
    first.apply_translation((40, 0, 0))
    second = trimesh.creation.box((30, 10, 10))
    second.apply_translation((40, 0, 0))
    a = mesh_file(two(first), tmp_path / "a.stl")
    b = mesh_file(two(second), tmp_path / "b.stl")
    r, _ = analyze_pair(a, b)
    h = headline(r)
    assert "one of 2 bodies" in h and "30 × 10 × 10" in h and "part changed size" not in h


# 2. A body turned in place moved material: its magnitude is not its (zero) centre-of-mass shift.

def test_body_rotated_in_place_has_a_real_magnitude(tmp_path):
    turned = box(40, 0, 0, 30, 10, 10)
    t = gp_Trsf()
    t.SetRotation(gp_Ax1(gp_Pnt(55, 5, 5), gp_Dir(0, 0, 1)), math.radians(90))
    turned = BRepBuilderAPI_Transform(turned, t, True).Shape()
    a = step_file(compound(box(0, 0, 0), box(40, 0, 0, 30, 10, 10)), tmp_path / "a.step")
    b = step_file(compound(box(0, 0, 0), turned), tmp_path / "b.step")
    r, _ = analyze_pair(a, b)
    moved = [f for f in r["precise"]["findings"] if f["kind"] == "moved"]
    assert len(moved) == 1 and "rotated" in moved[0]["plain"] and "90°" in moved[0]["plain"]
    # The +X end of a 30 mm block turned 90° about its centre travels 15·√2 ≈ 21 mm.
    assert moved[0]["magnitude_mm"] == pytest.approx(math.hypot(15, 5) * math.sqrt(2), rel=1e-3)
    assert file_section("b", r["old"], r["new"], DEFAULT_THRESHOLDS, None, r["precise"], False,
                        r["warnings"]).status == "changed"


def test_max_corner_shift_of_a_pure_translation():
    m = {"bbox": (0, 0, 0, 10, 10, 10)}
    assert motion._max_corner_shift({"kind": "translation", "translation": [3, 4, 0], "angle_deg": 0}, m) == 5


# 3. --units with a 3MF/GLB: rescale only when the other file shows exactly that factor.

def _mesh_model(fmt, size, mm_per_unit=1.0, declares=True, requested=None):
    return Model(f"x.{fmt}", fmt, "mesh", mesh=trimesh.creation.box((size, size, size)),
                 mm_per_file_unit=mm_per_unit, declares_units=declares, requested_units=requested,
                 bodies=[trimesh.creation.box((size, size, size))])


def test_units_flag_leaves_same_size_files_alone():
    # The 3MF already says inches, --units in agrees: same-size files must not be "re-read".
    old = _mesh_model("3mf", 20, mm_per_unit=25.4, requested="in")
    new = _mesh_model("3mf", 20, mm_per_unit=25.4, requested="in")
    assert settle_requested_units(old, new) == (old, new)
    old = _mesh_model("3mf", 20, requested="in")
    new = _mesh_model("3mf", 20, requested="in")
    out = settle_requested_units(old, new)
    assert out[0] is old and out[1] is new


def test_units_flag_overrides_a_wrong_declared_unit_when_the_other_file_shows_it():
    old = _mesh_model("3mf", 1.0, requested="in")  # says mm, numbers are inches
    new = _mesh_model("stl", 25.4, declares=False, requested="in")
    new.requested_units = "in"
    fixed, same = settle_requested_units(old, new)
    assert same is new and fixed is not old and "because of --units in" in fixed.units_note


# 4. Units-rescaled comparisons hand the compared (possibly aligned) models to the pictures.

def test_rescaled_comparison_propagates_its_models(monkeypatch):
    old = _mesh_model("stl", 1.0, declares=False)
    new = _mesh_model("stl", 25.4, declares=False)
    aligned = _mesh_model("stl", 25.4, declares=False)

    def fake_compare(o, n, result, models):
        assert models is not None
        models["old"] = aligned
        result["precise"] = {"identical": False, "motion": None, "alignment": {}, "findings": [], "floor_mm": 0.0}

    monkeypatch.setattr(analyze, "_compare", fake_compare)
    models = {"old": old, "new": new}
    r = analyze_models(old, new, models)
    assert "units_rescaled" in codes(r)
    assert models["old"] is aligned


# 5. An open mesh says so.

def test_open_mesh_warns(tmp_path):
    whole = trimesh.creation.box((40, 30, 10))
    holed = trimesh.Trimesh(whole.vertices, whole.faces[2:], process=False)
    r, _ = analyze_pair(mesh_file(whole, tmp_path / "a.stl"), mesh_file(holed, tmp_path / "b.stl"))
    w = next(w for w in r["warnings"] if w["code"] == "open_mesh")
    assert w["file"] == "new" and w["open_edges"] > 0
    assert "isn't closed" in w["message"] and "volume" in w["message"]
    assert "open_mesh" not in codes(analyze_pair(mesh_file(whole, tmp_path / "c.stl"),
                                                 mesh_file(whole, tmp_path / "d.stl"))[0])


# 6. An inside-out mesh says so (and still reads as the same shape).

def test_inside_out_mesh_is_noted(tmp_path):
    whole = trimesh.creation.box((40, 30, 10))
    flipped = whole.copy()
    flipped.invert()
    r, _ = analyze_pair(mesh_file(whole, tmp_path / "a.stl"), mesh_file(flipped, tmp_path / "b.stl"))
    w = next(w for w in r["warnings"] if w["code"] == "inside_out_mesh")
    assert w["file"] == "new" and w["bodies"] == 1
    assert r["new"]["volume_mm3"] == pytest.approx(12000)


# 7. A GLB whose numbers are millimetres (read as metres) gets the units hint.

def test_glb_in_metres_gets_a_scale_warning(tmp_path):
    a = mesh_file(trimesh.creation.box((40, 30, 10)), tmp_path / "a.glb")
    b = mesh_file(trimesh.creation.box((40, 30, 12)), tmp_path / "b.glb")
    r, _ = analyze_pair(a, b)
    w = next(w for w in r["warnings"] if w["code"] == "glb_scale")
    assert "metres" in w["message"] and w["largest_mm"] == pytest.approx(40000)


# 8. A damaged STL gets a plain reason, never the reader's internal error.

def test_corrupt_stl_error_is_plain(tmp_path):
    path = tmp_path / "bad.stl"
    path.write_bytes(bytes(np.random.default_rng(1).integers(0, 256, 500, dtype=np.uint8)))
    with pytest.raises(LoadError) as e:
        load_model(str(path))
    msg = str(e.value)
    # plain either way: "couldn't read this STL ..." or "... holds no triangles. Re-export it ..."
    assert "re-export" in msg.lower() and ("couldn't read this STL" in msg or "no triangles" in msg)
    assert "module" not in msg.lower() and "charset" not in msg


# 9. Zip detection uses the real zip signature.

def test_zip_signature(tmp_path):
    import zipfile

    z = tmp_path / "model.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("part.step", "x")
    assert "zip archive" in unreadable_reason(str(z))
    text = tmp_path / "notes.txt"
    text.write_bytes(b"PKG notes, not an archive\n")
    assert "zip archive" not in unreadable_reason(str(text))


# 10. One unit-word table.

def test_one_unit_word_table():
    from theseus.formats.units import UNIT_WORDS, short_unit_name, unit_word

    assert UNIT_WORDS["in"] == "inches" and unit_word("Millimetre") == "millimetres"
    assert short_unit_name("inches") == "in" and short_unit_name("micrometre") == "um"
    assert not hasattr(analyze, "_UNIT_WORDS")


# 11. B-rep reading doesn't pay for trimesh or scipy.

def test_brep_modules_do_not_import_trimesh_or_scipy():
    code = ("import sys, theseus.metrics, theseus.formats.brep, theseus.diff.motion; "
            "print(sorted(m for m in ('trimesh', 'scipy') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert out.stdout.strip() == "[]"


# 12. Booleans started early are picked up by diff_visual, and give the same picture.

def test_booleans_started_early_are_used():
    from theseus.diff import visual
    from theseus.diff.brep import compare_breps

    old = Model("a", "brep", "brep", shape=BRepPrimAPI_MakeBox(20, 20, 20).Shape())
    new = Model("b", "brep", "brep", shape=BRepPrimAPI_MakeBox(20, 20, 30).Shape())
    precise = compare_breps(old, new).to_dict()
    visual.start_booleans(old, new, precise)
    assert len(visual._pending) == 1
    picture = visual.diff_visual(old, new, precise)
    assert visual._pending == []
    assert picture.mode == "boolean" and picture.added_mm3 == pytest.approx(4000, rel=1e-6)
    # Nothing is started for an identical pair.
    visual.start_booleans(old, old, compare_breps(old, old).to_dict())
    assert visual._pending == []
