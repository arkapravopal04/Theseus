"""Assemblies: read the STEP assembly tree, then compare part by part (theseus.diff.assembly)."""

from __future__ import annotations

import math

import pytest
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.TopLoc import TopLoc_Location

from theseus.analyze import analyze_models
from theseus.compare import file_section
from theseus.formats import load_model


def _box(x, y, z):
    return BRepPrimAPI_MakeBox(x, y, z).Shape()


def _plate(hole_d=6.0, w=40, h=30, t=5):
    cut = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(w / 2, h / 2, -1), gp_Dir(0, 0, 1)), hole_d / 2, t + 2).Shape()
    return BRepAlgoAPI_Cut(_box(w, h, t), cut).Shape()


def _pin(r=8, h=20):
    return BRepPrimAPI_MakeCylinder(r, h).Shape()


def _loc(dx=0, dy=0, dz=0, rz=0):
    turn = gp_Trsf()
    if rz:
        turn.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), math.radians(rz))
    move = gp_Trsf()
    move.SetTranslation(gp_Vec(dx, dy, dz))
    return TopLoc_Location(move.Multiplied(turn))


def write_assembly(path, parts, name="ASM") -> str:
    """parts: (instance name, shape, location, definition key); one key = one shared definition."""
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.STEPControl import STEPControl_AsIs
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFApp import XCAFApp_Application
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    app = XCAFApp_Application.GetApplication_s()
    doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    app.InitDocument(doc)
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    top = tool.NewShape()
    TDataStd_Name.Set_s(top, TCollection_ExtendedString(name))
    defs = {}
    for part_name, shape, location, key in parts:
        if key not in defs:
            defs[key] = tool.AddShape(shape, False)
            TDataStd_Name.Set_s(defs[key], TCollection_ExtendedString(part_name))
        component = tool.AddComponent(top, defs[key], location)
        TDataStd_Name.Set_s(component, TCollection_ExtendedString(part_name))
    tool.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    writer.SetNameMode(True)
    writer.Transfer(doc, STEPControl_AsIs)
    assert writer.Write(str(path))
    return str(path)


def _base(hole_d=6.0):
    return [("Plate", _plate(hole_d), _loc(), "plate"), ("Block", _box(20, 20, 20), _loc(50, 0, 0), "block"),
            ("Pin", _pin(), _loc(100, 0, 0), "pin")]


def _compare(tmp_path, old_parts, new_parts):
    old = load_model(write_assembly(tmp_path / "old.step", old_parts))
    new = load_model(write_assembly(tmp_path / "new.step", new_parts))
    result = analyze_models(old, new)
    section = file_section("asm.step", result["old"], result["new"], precise=result["precise"],
                           warnings=result["warnings"])
    return result, section


# --- reading the tree ---------------------------------------------------------------------------


def test_parts_are_read_with_names_and_shared_definitions(tmp_path):
    path = write_assembly(tmp_path / "a.step", [*_base(), ("Pin", _pin(), _loc(100, 50, 0), "pin")])
    model = load_model(path)
    assert [p.name for p in model.parts] == ["Plate", "Block", "Pin", "Pin #2"]
    pins = [p for p in model.parts if p.definition_name == "Pin"]
    assert len(pins) == 2 and pins[0].definition == pins[1].definition


def test_a_single_part_has_no_parts_list(tmp_path):
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    writer.Transfer(_box(10, 10, 10), STEPControl_AsIs)
    writer.Write(str(tmp_path / "box.step"))
    assert load_model(str(tmp_path / "box.step")).parts is None


# --- comparing part by part ---------------------------------------------------------------------


def test_one_part_moved(tmp_path):
    new = _base()
    new[1] = ("Block", _box(20, 20, 20), _loc(50, 15, 0), "block")
    result, section = _compare(tmp_path, _base(), new)
    assert result["precise"]["assembly"]["moved"] == 1
    assert section.headline.startswith("3 parts: 1 moved; 2 unchanged")
    assert "Block moved 15 mm in +Y" in section.headline


def test_hole_widened_in_one_part_names_the_part(tmp_path):
    result, section = _compare(tmp_path, _base(), _base(hole_d=8.0))
    assert "Plate: through hole" in section.headline and "Ø6 → Ø8 mm" in section.headline
    assert all(f["part"] == "Plate" for f in result["precise"]["findings"])


def test_part_added_and_removed(tmp_path):
    _, added = _compare(tmp_path, _base(), [*_base(), ("Washer", _pin(12, 2), _loc(150, 0, 0), "washer")])
    assert added.headline.startswith("3 → 4 parts: 1 added") and "Washer added" in added.headline
    _, removed = _compare(tmp_path, _base(), _base()[:2])
    assert removed.headline.startswith("3 → 2 parts: 1 removed") and "Pin removed" in removed.headline


def test_reordered_tree_is_identical(tmp_path):
    result, section = _compare(tmp_path, _base(), list(reversed(_base())))
    assert result["precise"]["identical"] and section.status == "identical"


def test_shared_definition_edited_is_reported_once_for_all_copies(tmp_path):
    old = [("Pin", _pin(), _loc(0, 0, 0), "pin"), ("Pin", _pin(), _loc(0, 40, 0), "pin")]
    new = [("Pin", _pin(10), _loc(0, 0, 0), "pin"), ("Pin", _pin(10), _loc(0, 40, 0), "pin")]
    result, section = _compare(tmp_path, old, new)
    assert result["precise"]["assembly"]["edited"] == 2
    assert section.headline.startswith("2 parts: 2 edited") and "Pin (2 copies)" in section.headline


def test_whole_assembly_moved(tmp_path):
    new = [(n, s, _loc(100, 50, 20).Multiplied(loc), k) for n, s, loc, k in _base()]
    _, section = _compare(tmp_path, _base(), new)
    assert "the whole assembly moved" in section.headline and "nothing changed within it" in section.headline


def test_two_parts_swapped_places(tmp_path):
    new = _base()
    new[0] = ("Plate", _plate(), _loc(100, 0, 0), "plate")
    new[2] = ("Pin", _pin(), _loc(), "pin")
    _, section = _compare(tmp_path, _base(), new)
    assert "Plate and Pin swapped places" in section.headline


def test_parts_that_moved_together_are_one_change(tmp_path):
    # A sub-assembly of four parts turned and moved as one; a fifth part stayed put.
    group = [(f"Arm_{k}", _box(10, 10, 40), _loc(30 * k, 0, 0), f"arm{k}") for k in range(4)]
    still = [("Base", _box(200, 200, 5), _loc(0, 100, 0), "base")]
    turned = [(n, s, _loc(300, 0, 0, rz=90).Multiplied(loc), k) for n, s, loc, k in group]
    result, section = _compare(tmp_path, group + still, turned + still)
    assert result["precise"]["assembly"]["moved"] == 4
    moves = [f for f in result["precise"]["findings"] if f["kind"] == "moved"]
    assert len(moves) == 1 and moves[0]["part"] == "4 parts"
    assert "and 3 other parts moved" in moves[0]["plain"] and "turned 90° about Z together" in moves[0]["plain"]
    assert "(Arm_" in moves[0]["plain"]  # every part named in the list
    assert "and 3 other parts moved" in section.headline and "(Arm_" not in section.headline


def test_a_small_turn_is_told_without_a_far_away_pivot(tmp_path):
    new = _base()
    new[1] = ("Block", _box(20, 20, 20), _loc(50, 0, 0).Multiplied(_loc(10, 10, 0, rz=2)).Multiplied(_loc(-10, -10, 0)),
              "block")
    result, _ = _compare(tmp_path, _base(), new)
    (move,) = [f for f in result["precise"]["findings"] if f["kind"] == "moved"]
    assert move["plain"] == "Block turned 2° in place about Z"


def test_part_renamed_only(tmp_path):
    new = _base()
    new[1] = ("Spacer", _box(20, 20, 20), _loc(50, 0, 0), "block")
    result, section = _compare(tmp_path, _base(), new)
    assert section.status == "changed"
    assert section.headline == "3 parts: 1 renamed; 2 unchanged — Block renamed to Spacer"


def test_many_parts_only_the_edited_one_is_reported(tmp_path):
    def parts(edited: bool):
        return [(f"Part_{k:03d}", _plate(8.0 if edited and k == 10 else 6.0), _loc(60 * k, 0, 0), f"p{k}")
                for k in range(30)]

    result, section = _compare(tmp_path, parts(False), parts(True))
    assert result["precise"]["assembly"]["unchanged"] == 29
    assert section.headline.startswith("30 parts: 1 edited; 29 unchanged — Part_010:")


# --- timeouts name the slow step ----------------------------------------------------------------


@pytest.mark.parametrize("stage, words", [("loading", "while loading the files"),
                                           ("comparing", "while comparing the shapes"),
                                           ("drawing", "while drawing the pictures")])
def test_timeout_names_the_step(tmp_path, stage, words):
    from theseus.isolate import _stage_text

    out = str(tmp_path / "result.json")
    (tmp_path / "result.json.stage").write_text(stage, encoding="utf-8")
    assert _stage_text(out) == words


# --- loading both files at once -----------------------------------------------------------------


def test_loading_the_old_file_in_a_second_process_gives_the_same_answer(tmp_path, monkeypatch):
    import theseus.analyze as analyze

    new = _base(hole_d=8.0)
    new[1] = ("Block", _box(20, 20, 20), _loc(50, 15, 0), "block")
    old_path = write_assembly(tmp_path / "old.step", [*_base(), ("Pin", _pin(), _loc(100, 50, 0), "pin")])
    new_path = write_assembly(tmp_path / "new.step", new)

    monkeypatch.setenv("THESEUS_NO_PARALLEL_LOAD", "1")
    alone, _ = analyze.analyze_pair(old_path, new_path)
    monkeypatch.delenv("THESEUS_NO_PARALLEL_LOAD")
    monkeypatch.setattr(analyze, "PARALLEL_LOAD_MIN_MB", 0.0)
    started = []
    real = analyze._LoadAside
    monkeypatch.setattr(analyze, "_LoadAside", lambda *a: started.append(a) or real(*a))
    together, models = analyze.analyze_pair(old_path, new_path)

    assert started  # it really did load in a second process
    assert [p.name for p in models["old"].parts] == ["Plate", "Block", "Pin", "Pin #2"]
    assert together["old"] == alone["old"] and together["new"] == alone["new"]
    assert together["precise"]["assembly"] == alone["precise"]["assembly"]
    assert [f["plain"] for f in together["precise"]["findings"]] == [f["plain"] for f in alone["precise"]["findings"]]


def test_a_broken_old_file_loaded_aside_reports_the_same_error(tmp_path, monkeypatch):
    import theseus.analyze as analyze

    broken = tmp_path / "old.step"
    broken.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1=GARBAGE(;\nENDSEC;\nEND-ISO-10303-21;\n")
    new_path = write_assembly(tmp_path / "new.step", _base())
    monkeypatch.setenv("THESEUS_NO_PARALLEL_LOAD", "1")
    alone, _ = analyze.analyze_pair(str(broken), new_path)
    monkeypatch.delenv("THESEUS_NO_PARALLEL_LOAD")
    monkeypatch.setattr(analyze, "PARALLEL_LOAD_MIN_MB", 0.0)
    together, _ = analyze.analyze_pair(str(broken), new_path)
    assert alone["old_error"] and together["old_error"] == alone["old_error"]
    assert together["new"] == alone["new"]


def test_measuring_parts_in_child_processes_gives_the_same_numbers(tmp_path, monkeypatch):
    import theseus._measure_worker as worker
    from theseus.metrics import compute_metrics

    parts = [(f"Plate {k}", _plate(4.0 + k), _loc(60 * k, 0, 0), f"plate{k}") for k in range(5)]
    path = write_assembly(tmp_path / "a.step", [*parts, *_base()])

    monkeypatch.setenv("THESEUS_NO_PARALLEL_MEASURE", "1")
    alone = compute_metrics(load_model(path))
    monkeypatch.delenv("THESEUS_NO_PARALLEL_MEASURE")
    monkeypatch.setattr(worker, "PARALLEL_MEASURE_MIN", 2)
    monkeypatch.setattr(worker, "PARALLEL_MEASURE_MIN_FACES", 0)
    calls = []
    real = worker.measure_in_parallel
    monkeypatch.setattr(worker, "measure_in_parallel", lambda shapes, workers=None: calls.append(len(shapes)) or
                        real(shapes, 3))
    together = compute_metrics(load_model(path))

    assert calls == [8]  # every definition, measured in the children
    assert together["volume_mm3"] == pytest.approx(alone["volume_mm3"], rel=1e-9)
    assert together["area_mm2"] == pytest.approx(alone["area_mm2"], rel=1e-9)
    assert together["bbox"] == pytest.approx(alone["bbox"], abs=1e-6)
    assert together["solid_count"] == alone["solid_count"] and together["valid"] == alone["valid"]


def test_the_3d_page_stores_each_part_definition_once(tmp_path):
    import base64
    import json
    import re

    import numpy as np

    from theseus.render.scene import model_layer
    from theseus.viewer import triangle_count, write_viewer

    pins = [(f"Pin {k}", _pin(), _loc(30 * k, 60, 0, rz=15 * k), "pin") for k in range(6)]
    model = load_model(write_assembly(tmp_path / "a.step", [*_base(), *pins]))
    layer = model_layer(model)
    write_viewer(str(tmp_path / "v.html"), "a.step", {"after": [layer]}, (layer.vertices.min(0), layer.vertices.max(0)), [], [])
    page = (tmp_path / "v.html").read_text(encoding="utf-8")
    data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1))

    pieces = data["views"]["after"][0]["pieces"]
    assert len(pieces) == len(data["shapes"]) == 3  # plate, block, pin: the seven pins are one
    placed, stored = [], 0
    for piece in pieces:
        local = np.frombuffer(base64.b64decode(data["shapes"][piece["shape"]]["positions"]), dtype=np.float32).reshape(-1, 3)
        rows = np.frombuffer(base64.b64decode(piece["placements"]), dtype=np.float32).reshape(-1, 3, 4)
        stored += len(local) // 3
        placed += [local @ r[:, :3].T + r[:, 3] for r in rows]
    assert stored == triangle_count([layer]) < len(layer.faces)
    everything = np.concatenate(placed)
    assert everything.shape == layer.vertices.shape
    assert np.allclose(np.sort(everything, axis=0), np.sort(layer.vertices, axis=0), atol=1e-3)


def test_views_of_the_same_parts_share_them_on_the_3d_page(tmp_path):
    import json
    import re

    from theseus.render.scene import model_layer
    from theseus.viewer import write_viewer

    path = write_assembly(tmp_path / "a.step", _base())
    old, new = load_model(path), load_model(path)  # a re-export: two loads, the same parts
    views = {"before": [model_layer(old)], "after": [model_layer(new)], "diff": [model_layer(new)]}
    write_viewer(str(tmp_path / "v.html"), "a.step", views, ((0, 0, 0), (130, 30, 20)), [], [])
    page = (tmp_path / "v.html").read_text(encoding="utf-8")
    data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1))
    assert len(data["shapes"]) == 3
    assert all(len(layers[0]["pieces"]) == 3 for layers in data["views"].values())


def test_a_part_that_came_is_drawn_from_its_own_mesh_and_counted(tmp_path):
    from theseus.diff.visual import ADDED, diff_visual

    old = load_model(write_assembly(tmp_path / "old.step", _base()))
    new = load_model(write_assembly(tmp_path / "new.step", [*_base(), ("Pin", _pin(), _loc(100, 50, 0), "pin")]))
    result = analyze_models(old, new)
    visual = diff_visual(old, new, result["precise"])
    added = [layer for layer in visual.layers if layer.colour is ADDED]
    assert len(added) == 1 and added[0].pieces is not None
    assert [len(rows) for _, _, rows in added[0].pieces] == [1]  # just the new pin, not the old one
    assert visual.added_mm3 == pytest.approx(math.pi * 8 ** 2 * 20, rel=1e-3)
    assert not visual.removed_mm3
