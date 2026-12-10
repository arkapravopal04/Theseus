"""Format detection, every reader, units, and open/inside-out geometry."""

import os
import shutil

import pytest
import trimesh
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepTools import BRepTools
from OCP.gp import gp_Pln

from theseus.formats import detect, is_candidate, paths_filter
from theseus.load import LoadError, load_model, load_shape
from theseus.metrics import compute_metrics

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    return os.path.join(FIXTURES, name)


def cube_mesh(size: float = 20.0) -> trimesh.Trimesh:
    m = trimesh.creation.box((size, size, size))
    m.apply_translation((size / 2, size / 2, size / 2))
    return m


def metrics_of(path, **kw) -> dict:
    return compute_metrics(load_model(str(path), **kw))


# --- units -----------------------------------------------------------------------------


def test_inch_step_is_converted_to_mm_and_says_so():
    m = metrics_of(fixture("cube20inch.step"))
    assert m["bbox"][3] - m["bbox"][0] == pytest.approx(508, abs=1e-3)  # 20 in
    assert "inch" in m["units_note"] and "converted" in m["units_note"]


def test_mm_step_reports_mm():
    assert metrics_of(fixture("cube20.step"))["units_note"] == "file units: mm"


def test_inch_iges_is_converted_to_mm():
    m = metrics_of(fixture("cube1inch.igs"))
    assert m["bbox"][3] - m["bbox"][0] == pytest.approx(25.4, abs=1e-3)
    assert "inch" in m["units_note"]


def test_iges_cube_volume():
    m = metrics_of(fixture("cube20.igs"))
    assert m["format"] == "iges"
    assert m["volume_mm3"] == pytest.approx(8000, rel=1e-6)
    assert m["solid_count"] == 1


def test_declared_units_scale_unitless_mesh():
    m = metrics_of(fixture("cube20.stl"), assume_units="in")
    assert m["bbox"][3] - m["bbox"][0] == pytest.approx(508, rel=1e-6)
    assert "declared in" in m["units_note"]


def test_declared_units_ignored_for_formats_with_their_own_units():
    m = metrics_of(fixture("cube20.step"), assume_units="in")
    assert m["bbox"][3] - m["bbox"][0] == pytest.approx(20, abs=1e-3)


def test_unknown_unit_rejected():
    with pytest.raises(LoadError):
        load_model(fixture("cube20.stl"), assume_units="furlong")


def test_unitless_mesh_says_mm_is_an_assumption():
    assert metrics_of(fixture("cube20.stl"))["units_note"] == "unitless format, assumed mm"


# --- mesh formats ----------------------------------------------------------------------


@pytest.mark.parametrize("ext", ["obj", "ply", "off", "3mf", "stl"])
def test_mesh_formats_load_with_exact_volume(tmp_path, ext):
    path = tmp_path / f"cube.{ext}"
    cube_mesh().export(path)
    m = metrics_of(path)
    assert m["kind"] == "mesh"
    assert m["volume_mm3"] == pytest.approx(8000, rel=1e-9)
    assert m["com"] == pytest.approx((10, 10, 10), abs=1e-9)
    assert m["area_mm2"] == pytest.approx(2400, rel=1e-9)


def test_glb_metres_are_converted_to_mm(tmp_path):
    path = tmp_path / "cube.glb"
    cube_mesh(0.02).export(path)  # glTF is defined in metres: a 20 mm cube is 0.02 m
    m = metrics_of(path)
    assert m["bbox"][3] - m["bbox"][0] == pytest.approx(20, rel=1e-6)
    assert m["volume_mm3"] == pytest.approx(8000, rel=1e-5)


def test_inside_out_mesh_is_flipped_not_negative(tmp_path):
    inverted = cube_mesh()
    inverted.invert()
    path = tmp_path / "inverted.stl"
    inverted.export(path)
    m = metrics_of(path)
    assert m["volume_mm3"] == pytest.approx(8000, rel=1e-9)
    assert any("inside-out" in w for w in m["warnings"])


def test_open_mesh_has_no_volume(tmp_path):
    cube = cube_mesh()
    path = tmp_path / "open.stl"
    trimesh.Trimesh(cube.vertices, cube.faces[:-2]).export(path)
    m = metrics_of(path)
    # trimesh's split() fills holes by default; this guards against that sneaking back in.
    assert m["volume_mm3"] is None
    assert m["com"] is None
    assert m["solid_count"] == 0 and m["open_bodies"] == 1
    assert any("open mesh" in w for w in m["warnings"])
    assert m["bbox"] == pytest.approx((0, 0, 0, 20, 20, 20))


def test_mesh_with_closed_and_open_bodies_counts_only_closed_volume(tmp_path):
    closed = cube_mesh(10)
    opened = cube_mesh(10)
    opened.apply_translation((30, 0, 0))
    opened = trimesh.Trimesh(opened.vertices, opened.faces[:-2])
    path = tmp_path / "mixed.stl"
    trimesh.util.concatenate([closed, opened]).export(path)
    m = metrics_of(path)
    assert m["volume_mm3"] == pytest.approx(1000, rel=1e-9)
    assert m["solid_count"] == 1 and m["open_bodies"] == 1


def test_surface_only_brep_has_no_volume(tmp_path):
    face = BRepBuilderAPI_MakeFace(gp_Pln(), 0, 10, 0, 10).Face()
    path = str(tmp_path / "sheet.brep")
    BRepTools.Write_s(face, path)
    m = metrics_of(path)
    assert m["volume_mm3"] is None
    assert m["solid_count"] == 0 and m["open_bodies"] == 1
    assert any("no closed solids" in w for w in m["warnings"])


def test_valid_brep_is_reported_valid():
    assert metrics_of(fixture("bracket_fillets.step"))["valid"] is True


def test_load_shape_rejects_mesh_formats():
    with pytest.raises(LoadError):
        load_shape(fixture("cube20.stl"))


# --- detection -------------------------------------------------------------------------


def test_uppercase_extension(tmp_path):
    path = tmp_path / "PART.STEP"
    shutil.copy(fixture("cube20.step"), path)
    assert detect(str(path)).name == "step"
    assert is_candidate("cad/PART.STEP")


def test_content_wins_over_wrong_extension(tmp_path):
    path = tmp_path / "actually_step.stl"
    shutil.copy(fixture("cube20.step"), path)
    assert metrics_of(path)["format"] == "step"


def test_unknown_extension_detected_by_content(tmp_path):
    path = tmp_path / "part.step.bak"
    shutil.copy(fixture("cube20.step"), path)
    assert metrics_of(path)["volume_mm3"] == pytest.approx(8000, abs=1e-3)


def test_binary_stl_with_solid_header_is_binary(tmp_path):
    path = tmp_path / "cube.stl"
    cube_mesh().export(path, file_type="stl")  # binary
    data = bytearray(path.read_bytes())
    data[:5] = b"solid"  # many exporters do this; the size check must still win
    path.write_bytes(bytes(data))
    assert metrics_of(path)["volume_mm3"] == pytest.approx(8000, rel=1e-9)


def test_compiled_object_file_is_not_cad(tmp_path):
    path = tmp_path / "main.obj"
    path.write_bytes(b"\x4c\x01\x03\x00" + bytes(200))  # COFF header, not Wavefront OBJ
    assert detect(str(path)) is None
    with pytest.raises(LoadError, match="isn't a CAD format"):
        load_model(str(path))


def test_corrupt_step_is_a_load_error(tmp_path):
    path = tmp_path / "broken.step"
    path.write_text("ISO-10303-21;\nthis is not a STEP file\n")
    with pytest.raises(LoadError):
        load_model(str(path))


@pytest.mark.parametrize("content, start", [
    (b"this is not a STEP file\r\n", "it starts with 'this is not a STEP file'"),
    (b"", "the file is empty"),
    (b"\x00\x01\x02\xff binary", "it starts with binary data"),
    (b"x" * 100, "it starts with '" + "x" * 40 + "…'"),
])
def test_step_without_header_says_so(tmp_path, content, start):
    path = tmp_path / "not_cad.step"
    path.write_bytes(content)
    with pytest.raises(LoadError) as e:
        load_model(str(path))
    message = str(e.value)
    assert "is not a STEP file" in message
    assert "ISO-10303-21 header" in message
    assert start in message


def test_step_header_check_allows_bom_and_leading_whitespace(tmp_path):
    path = tmp_path / "bom.step"
    path.write_bytes(b"\xef\xbb\xbf\r\n  ISO-10303-21;\ngarbage\n")
    with pytest.raises(LoadError) as e:
        load_model(str(path))
    assert "is not a STEP file" not in str(e.value)  # header found: the reader's own error


def test_empty_mesh_is_a_load_error(tmp_path):
    path = tmp_path / "empty.obj"
    path.write_text("v 0 0 0\n")
    with pytest.raises(LoadError):
        load_model(str(path))


def test_paths_filter_matches_any_case():
    import fnmatch

    globs = paths_filter()
    for name in ("a/part.step", "a/PART.STEP", "a/Part.Step", "x.3MF", "y.stp"):
        # fnmatch understands the same [xX] classes GitHub's filter does
        assert any(fnmatch.fnmatchcase(name, g.replace("**", "*")) for g in globs), name
    assert not any(fnmatch.fnmatchcase("notes.txt", g.replace("**", "*")) for g in globs)


# --- plain-words errors ---

@pytest.mark.parametrize("name, app", [("part.sldprt", "SolidWorks"), ("a.SLDASM", "SolidWorks"),
                                       ("x.ipt", "Inventor"), ("x.iam", "Inventor"), ("x.f3d", "Fusion"),
                                       ("x.CATPart", "CATIA"), ("x.prt", "Creo"), ("x.dwg", "AutoCAD"),
                                       ("x.skp", "SketchUp"), ("x.3dm", "Rhino"), ("x.par", "Solid Edge")])
def test_native_cad_files_say_which_app_and_how_to_export(tmp_path, name, app):
    p = tmp_path / name
    p.write_bytes(b"\x00native cad\x00")
    with pytest.raises(LoadError) as e:
        load_model(str(p))
    assert app in str(e.value) and "STEP" in str(e.value)


def test_zip_archive_is_named(tmp_path):
    import zipfile

    p = tmp_path / "bundle.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("a.txt", "x")
    with pytest.raises(LoadError, match="zip archive"):
        load_model(str(p))


def test_folder_is_not_no_such_file(tmp_path):
    with pytest.raises(LoadError, match="folder, not a file"):
        load_model(str(tmp_path))


def test_truncated_step_uses_plain_words_and_is_quiet(tmp_path, capfd):
    data = open(os.path.join(os.path.dirname(__file__), "fixtures", "cube20.step"), "rb").read()
    p = tmp_path / "cut.step"
    p.write_bytes(data[:1500])
    with pytest.raises(LoadError) as e:
        load_model(str(p))
    msg = str(e.value)
    assert "incomplete or damaged" in msg and "re-export" in msg.lower() and "IFSelect" not in msg
    captured = capfd.readouterr()
    assert "StepFile" not in captured.out + captured.err


def test_unreadable_reason_for_plain_text(tmp_path):
    from theseus.formats import unreadable_reason

    p = tmp_path / "notes.txt"
    p.write_text("hello")
    assert "isn't a CAD format" in unreadable_reason(str(p))


# --- IGES surfaces, unit mix-ups between files, GLB scale (formats test pass, F1 and F6) ---------


def _plate_with_hole():
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    b = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 40, 30, 10).Shape()
    c = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 15, -1), gp_Dir(0, 0, 1)), 4, 12).Shape()
    return BRepAlgoAPI_Cut(b, c).Shape()


def _write_step(shape, path) -> str:
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(path))
    return str(path)


def _write_iges(shape, path) -> str:
    from OCP.IGESControl import IGESControl_Writer

    w = IGESControl_Writer("MM", 0)  # 0: faces, not a solid — how most IGES files arrive
    w.AddShape(shape)
    w.Write(str(path))
    return str(path)


def test_iges_surfaces_are_sewn_into_a_solid(tmp_path):
    m = metrics_of(_write_iges(_plate_with_hole(), tmp_path / "p.igs"))
    assert m["solid_count"] == 1 and m["open_bodies"] == 0
    assert m["volume_mm3"] == pytest.approx(40 * 30 * 10 - 3.141592653589793 * 16 * 10, rel=1e-6)


def test_step_vs_iges_of_the_same_part_is_the_same_shape(tmp_path):
    from theseus.analyze import analyze_pair

    shape = _plate_with_hole()
    r, _ = analyze_pair(_write_step(shape, tmp_path / "p.step"), _write_iges(shape, tmp_path / "p.igs"))
    # Same geometry; at most the faces are divided differently (IGES splits the bore), never a change.
    assert not [f for f in r["precise"]["findings"] if f["kind"] != "retrim"]
    assert r["old"]["volume_mm3"] == pytest.approx(r["new"]["volume_mm3"], rel=1e-6)
    assert not r["warnings"]


def test_iges_surface_that_cant_close_says_so_and_is_not_an_assembly(tmp_path):
    from theseus.analyze import analyze_pair

    face = BRepBuilderAPI_MakeFace(gp_Pln(), 0, 10, 0, 10).Face()
    m = load_model(_write_iges(face, tmp_path / "s.igs"))
    assert any("stores surfaces, not a closed solid" in w for w in m.warnings)
    r, _ = analyze_pair(_write_step(_plate_with_hole(), tmp_path / "p.step"), str(tmp_path / "s.igs"))
    assert "assembly" not in [w["code"] for w in r["warnings"]]


def _cube(path, size):
    trimesh.creation.box((size, size, size)).export(str(path))
    return str(path)


def test_unit_mix_up_is_compared_after_rescaling(tmp_path):
    from theseus.analyze import analyze_pair

    r, _ = analyze_pair(_cube(tmp_path / "a.stl", 1), _cube(tmp_path / "b.stl", 25.4))
    codes = [w["code"] for w in r["warnings"]]
    assert codes[:2] == ["units_mismatch", "units_rescaled"]
    assert r["precise"]["identical"] and not r["precise"]["findings"]  # no 25.4x "changes"
    rescale = r["warnings"][1]
    assert rescale["file"] == "old" and rescale["factor"] == pytest.approx(25.4)
    assert "Comparing after rescaling" in rescale["message"] and "assumption" in rescale["message"]
    # The files as read are still reported as they are: 1 mm and 25.4 mm.
    assert r["old"]["bbox"][3] - r["old"]["bbox"][0] == pytest.approx(1)


def test_units_flag_applies_to_the_file_the_warning_named(tmp_path):
    """Two STLs a factor 25.4 apart: --units in reads the smaller one as inches; the bigger one is
    already millimetres. Following the warning's advice must settle it, not repeat it."""
    from theseus.analyze import analyze_pair

    r, _ = analyze_pair(_cube(tmp_path / "a.stl", 1), _cube(tmp_path / "b.stl", 25.4), units="in")
    assert not r["warnings"]
    assert r["precise"]["identical"]
    assert r["new"]["bbox"][3] - r["new"]["bbox"][0] == pytest.approx(25.4)
    assert "other file only" in r["new"]["units_note"]


def test_units_flag_still_applies_to_both_unitless_files_of_one_size(tmp_path):
    from theseus.analyze import analyze_pair

    r, _ = analyze_pair(_cube(tmp_path / "a.stl", 1), _cube(tmp_path / "b.stl", 1.5), units="in")
    assert r["old"]["bbox"][3] - r["old"]["bbox"][0] == pytest.approx(25.4)
    assert r["new"]["bbox"][3] - r["new"]["bbox"][0] == pytest.approx(38.1)


def test_units_flag_reaches_a_3mf_that_declares_the_wrong_unit(tmp_path):
    from theseus.analyze import analyze_pair

    r, _ = analyze_pair(_cube(tmp_path / "a.3mf", 1), _cube(tmp_path / "b.3mf", 25.4), units="in")
    assert not [w for w in r["warnings"] if w["code"] == "units_mismatch"]
    assert r["precise"]["identical"]
    assert "--units in" in r["old"]["units_note"]


def test_3mf_unit_warning_doesnt_claim_the_file_has_no_unit(tmp_path):
    from theseus.analyze import analyze_pair

    r, _ = analyze_pair(_cube(tmp_path / "a.3mf", 1), _cube(tmp_path / "b.3mf", 25.4))
    (w,) = [w for w in r["warnings"] if w["code"] == "units_mismatch"]
    assert "says its numbers are millimetres" in w["message"] and "stores no unit" not in w["message"]


def test_stl_against_inch_step_names_the_unitless_file(tmp_path):
    from theseus.analyze import analyze_pair

    stl = fixture("cube20.stl")
    r, _ = analyze_pair(stl, fixture("cube20inch.step"))
    (w,) = [w for w in r["warnings"] if w["code"] == "units_mismatch"]
    assert "(STL) stores no unit" in w["message"] and "--units in" in w["message"]
    r, _ = analyze_pair(stl, fixture("cube20inch.step"), units="in")
    assert not r["warnings"] and r["precise"]["identical"]


def test_glb_of_absurd_size_gets_a_units_hint(tmp_path):
    from theseus.analyze import analyze_pair

    a = trimesh.creation.box((40, 30, 10))  # 40 "units": a GLB says metres
    a.export(str(tmp_path / "a.glb"))
    r, _ = analyze_pair(str(tmp_path / "a.glb"), str(tmp_path / "a.glb"))
    (w,) = [w for w in r["warnings"] if w["code"] == "glb_scale"]
    assert "40 m" in w["message"] and "metres" in w["message"]
    trimesh.creation.box((0.04, 0.03, 0.01)).export(str(tmp_path / "b.glb"))
    r, _ = analyze_pair(str(tmp_path / "b.glb"), str(tmp_path / "b.glb"))
    assert not r["warnings"]
