"""Round-2 trust fixes in the exact B-rep path: each case is a pair of parts built here with a known
change, and theseus must report exactly that change (scratch/test-pass/round2: n08, n10, n13, n14,
n15, n19, the far-from-origin box, the IGES hole, the many-body textconv hang)."""

from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "tests", "truth")):
    if p not in sys.path:
        sys.path.insert(0, p)

from generate import (  # noqa: E402
    box,
    cut,
    cyl,
    fuse,
    moved,
    plate,
    plate_hole,
    rotated_z,
    scaled,
    through_hole,
    write_step,
)

from theseus.analyze import analyze_pair  # noqa: E402
from theseus.diff import Finding, plain_text, report_order  # noqa: E402


def _compare(tmp_path, old_shape, new_shape, old_name="old.step", new_name="new.step"):
    old = write_step(old_shape, str(tmp_path / old_name))
    new = write_step(new_shape, str(tmp_path / new_name))
    result, _ = analyze_pair(old, new)
    return result["precise"]


def _changes(precise) -> list[dict]:
    return [f for f in report_order(precise["findings"]) if f["kind"] not in ("vertices", "retrim")
            and not f.get("side_effect")]


def _texts(precise) -> list[str]:
    return [plain_text(f) for f in _changes(precise)]


# --- 1. uniform scaling ---------------------------------------------------------------------------


@pytest.mark.parametrize("k, dims", [(2.0, "100 × 50 × 20 → 200 × 100 × 40 mm"),
                                     (1.01, "100 × 50 × 20 → 101 × 50.5 × 20.2 mm")])
def test_uniformly_scaled_part_reads_as_scaled_not_as_unrelated_changes(tmp_path, k, dims):
    precise = _compare(tmp_path, plate_hole(), scaled(plate_hole(), k))
    texts = _texts(precise)
    assert len(texts) == 1, texts
    assert f"part scaled ×{k:g}" in texts[0] and dims in texts[0], texts[0]
    assert "removed" not in texts[0] and "added" not in texts[0]


def test_scaled_and_edited_is_not_called_a_pure_scale(tmp_path):
    """A hole that didn't scale with the rest: not every face lands once scaled, so no scale story."""
    precise = _compare(tmp_path, plate_hole(d=8), through_hole(scaled(plate(), 2.0), 100, 50, 8, 40))
    assert not any("scaled" in t for t in _texts(precise))


# --- 2. a symmetric part turned and edited ---------------------------------------------------------


def test_symmetric_plate_turned_180_and_hole_widened_reads_as_turn_plus_wider_hole(tmp_path):
    old = plate_hole(d=8, cx=20)
    new = rotated_z(plate_hole(d=10, cx=20), 180, about=(50, 25, 0))
    precise = _compare(tmp_path, old, new)
    alignment = precise.get("alignment")
    assert alignment and alignment["kind"] == "rotation" and abs(abs(alignment["rotation_deg"]) - 180) < 1e-6
    texts = _texts(precise)
    assert len(texts) == 1 and "got wider" in texts[0] and "Ø8 → Ø10" in texts[0], texts


def test_symmetric_plate_edited_in_place_is_not_turned(tmp_path):
    """Turned, the widened centre hole explains nothing more simply: no turn is invented."""
    precise = _compare(tmp_path, plate_hole(d=8), plate_hole(d=10))
    assert not precise.get("alignment")
    texts = _texts(precise)
    assert len(texts) == 1 and "got wider" in texts[0]


# --- 3. a closed cavity -------------------------------------------------------------------------


def _shell(wall: float):
    return cut(box(40, 40, 40), box(40 - 2 * wall, 40 - 2 * wall, 40 - 2 * wall, at=(wall, wall, wall)))


def test_closed_cavity_walls_thicker_is_one_cavity_line(tmp_path):
    precise = _compare(tmp_path, _shell(3), _shell(4))
    texts = _texts(precise)
    assert len(texts) == 1, texts
    t = texts[0]
    assert t.startswith("inner cavity at (20, 20, 20) got smaller"), t
    assert "34 × 34 × 34 → 32 × 32 × 32 mm" in t and "walls 3 → 4 mm thick" in t, t
    assert "slot" not in t and t.count("narrower") == 0


# --- 4. a boss replaced by a hole ---------------------------------------------------------------


def test_boss_replaced_by_hole_names_both(tmp_path):
    old = fuse(plate(), cyl(50, 25, 20, 12, 8))
    new = through_hole(plate(), 50, 25, 12, 20)
    texts = _texts(_compare(tmp_path, old, new))
    assert any(t.startswith("removed Ø12 boss, 8 mm tall, at (50, 25)") for t in texts), texts
    assert any(t.startswith("added Ø12 through hole at (50, 25)") for t in texts), texts
    assert not any("flat face" in t for t in texts), texts


# --- 5. a round hole replaced by a square cutout ------------------------------------------------


def test_round_hole_to_square_cutout_is_one_replacement(tmp_path):
    old = plate_hole(d=10)
    new = cut(plate(), box(10, 10, 40, at=(45, 20, -10)))
    texts = _texts(_compare(tmp_path, old, new))
    assert texts == ["Ø10 through hole at (50, 25) replaced by a 10 × 10 mm square through cutout"], texts


def test_added_rectangular_pocket_is_named_not_five_faces(tmp_path):
    texts = _texts(_compare(tmp_path, plate(), cut(plate(), box(20, 10, 30, at=(40, 20, 12)))))
    assert texts == ["added 20 × 10 mm rectangular pocket, 8 mm deep, at (50, 25)"], texts


# --- 6/7. plain wording helpers -------------------------------------------------------------------


def test_equal_words_for_two_bare_faces_are_counted_not_merged():
    from theseus.diff.plain import _merge_same

    a = Finding("added face: plane z = 10 #1", 1.0, (0, 0, 10), "added", plain="added a flat face at z = 10 (25 mm²)",
                feature="face")
    b = Finding("added face: plane z = 10 #2", 1.0, (50, 0, 10), "added", plain="added a flat face at z = 10 (25 mm²)",
                feature="face")
    out = _merge_same([a, b])
    assert len(out) == 1 and out[0].plain.endswith("(×2)")


def test_one_hole_seen_on_two_half_faces_merges_silently():
    from theseus.diff.plain import _merge_same

    words = "hole at (50, 25) got wider: Ø8 → Ø10 mm"
    out = _merge_same([Finding("half 1", 1.0, plain=words, feature="hole"),
                       Finding("half 2", 1.0, plain=words, feature="hole")])
    assert [f.plain for f in out] == [words]


def test_sloped_face_of_unknown_side_keeps_the_sign_of_its_move():
    from theseus.diff.plain import _generic_plane

    n = np.array([0.6, 0.8, 0.0])
    p = SimpleNamespace(n=n, s=0, delta=-2.0, a=SimpleNamespace(offset=10.0),
                        b=SimpleNamespace(offset=8.0, centroid=np.array([1.0, 2.0, 3.0])))
    text = _generic_plane(p)
    assert "along (-0.6, -0.8, 0)" in text, text


# --- 8. far from the origin -------------------------------------------------------------------


@pytest.mark.parametrize("offset", [1e5, 1e6])
def test_real_change_far_from_origin_is_not_called_identical(tmp_path, offset):
    precise = _compare(tmp_path, moved(box(40, 30, 10), offset, offset, offset),
                       moved(box(40, 30, 12), offset, offset, offset))
    assert not precise["identical"]
    texts = _texts(precise)
    assert any("2 mm thicker" in t for t in texts), texts


def test_round_numbers_at_one_magnitude_are_not_a_truncating_writer(tmp_path):
    from theseus.diff.brep import step_precision_mm

    path = tmp_path / "far.step"
    path.write_text("ISO-10303-21;\nDATA;\n#1 = CARTESIAN_POINT('',(1.0003E+05,1.0004E+05,1.0001E+05));\n"
                    "#2 = CARTESIAN_POINT('',(1.0002E+05,1.E+05,1.E+05));\nENDSEC;\n", encoding="utf-8")
    limit, why = step_precision_mm(str(path), 1.0)
    assert limit < 1e-6 and "kernel" in why


# --- 9. IGES holes ------------------------------------------------------------------------------


def _iges(shape, path) -> str:
    from OCP.IGESControl import IGESControl_Writer

    w = IGESControl_Writer("MM", 0)
    w.AddShape(shape)
    w.Write(str(path))
    return str(path)


def test_iges_hole_widened_reads_as_a_hole(tmp_path):
    result, _ = analyze_pair(_iges(plate_hole(d=8), tmp_path / "a.igs"), _iges(plate_hole(d=10), tmp_path / "b.igs"))
    texts = _texts(result["precise"])
    assert texts == ["through hole at (50, 25) got wider: Ø8 → Ø10 mm"], texts


# --- 10/11. speed -------------------------------------------------------------------------------


def test_probing_a_hole_end_loads_only_the_bodies_it_can_be_in():
    from OCP.TopAbs import TopAbs_SOLID

    from theseus.diff.brep import _unique
    from theseus.diff.features import _classifiers, _in_material
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    builder, comp = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(comp)
    for k in range(40):
        builder.Add(comp, box(10, 10, 10, at=(20 * k, 0, 0)))
    entries = _classifiers(_unique(comp, TopAbs_SOLID))
    assert _in_material(entries, np.array([405.0, 5.0, 5.0]))
    assert not _in_material(entries, np.array([415.0, 5.0, 5.0]))
    assert sum(e[2] is not None for e in entries) == 1


def test_many_bodies_with_holes_find_their_holes_quickly(tmp_path):
    import time

    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS, TopoDS_Compound

    from theseus.diff.brep import _describe_face, _in_bodies
    from theseus.diff.features import find_holes

    builder, comp = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(comp)
    for k in range(300):
        x, y = (k % 20) * 30.0, (k // 20) * 30.0
        builder.Add(comp, through_hole(box(20, 20, 10, at=(x, y, 0)), x + 10, y + 10, 6, 10))
    faces = [_describe_face(TopoDS.Face(f)) for f in _in_bodies(comp, TopAbs_FACE)]
    start = time.perf_counter()
    holes = find_holes(faces, comp)
    assert len(holes) == 300 and all(h.kind == "through hole" for h in holes)
    assert time.perf_counter() - start < 30  # was holes x bodies classifier runs: minutes at this size


def test_brep_diff_does_not_import_scipy_up_front():
    code = "import sys, theseus.diff.brep, theseus.diff.features; print('scipy.spatial' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, check=True)
    assert out.stdout.strip() == "False"
