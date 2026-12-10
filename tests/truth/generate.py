"""Ground-truth corpus for theseus: pairs of STEP files, each with a known, hand-specified change.

Run from repo root:  python tests/truth/generate.py

Every case is an old part and a new part built here from plain OCP primitives, so the true
change is known exactly. cases.json records, per case, what an engineer would say happened
(description_plain / plain_expected), the structured truth (changes: feature, change, amount,
direction, location), and whether the two files must read as identical.

Conventions for the truth record:
  - amount_mm is the number an engineer would quote: diameter change for a hole, width change
    for a slot, depth/height change for pockets and bosses, radius change for a fillet, leg
    change for a chamfer, length change for overall size, distance for a move.
  - surface_shift_mm is how far the furthest-moving surface moved (a Ø8 → Ø10 bore wall moves
    1 mm). Theseus may legitimately report either; the harness accepts both.
  - location is a point on the feature (hole/boss axis on the top face, slot/pocket centre on the
    top face, fillet/chamfer edge midpoint) in the NEW part's coordinates (the old ones for a
    removal).
  - reversed cases ("..._rev") are the same files swapped, with the opposite expectation.

The generator is deterministic: the STEP header's timestamp is pinned, so re-running it
reproduces the committed files byte for byte.
"""

from __future__ import annotations

import json
import os
import re

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.BRepAdaptor import BRepAdaptor_Curve

TRUTH_DIR = os.path.dirname(os.path.abspath(__file__))
FIXED_STAMP = "2026-12-09T00:00:00"

# --- writing ----------------------------------------------------------------------------------


def _pin_header(path: str, label: str = "theseus truth corpus") -> None:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    text = re.sub(r"FILE_NAME\('[^']*','[^']*'", f"FILE_NAME('{label}','{FIXED_STAMP}'", text, count=1)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def write_step(shape, filename: str, label: str = "theseus truth corpus") -> str:
    path = os.path.join(TRUTH_DIR, filename)
    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    status = writer.Write(path)
    assert int(status) == 1, f"STEP write failed for {filename}: {status}"
    _pin_header(path, label)
    return path


def write_inch_step(shape_in_inches, filename: str) -> str:
    """OCCT's writer always writes mm here, so write the inch-valued shape and swap the length
    unit entity for the AP214 conversion-based INCH unit (as tests/fixtures does)."""
    path = write_step(shape_in_inches, filename)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    mm_unit = re.search(r"#(\d+) = \( LENGTH_UNIT\(\) NAMED_UNIT\(\*\) SI_UNIT\(\.MILLI\.,\.METRE\.\) \);", text)
    n = mm_unit.group(1)
    inch = (
        f"#{n} = ( CONVERSION_BASED_UNIT('INCH',#9001) LENGTH_UNIT() NAMED_UNIT(#9003) );\n"
        "#9001 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#9002);\n"
        "#9002 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n"
        "#9003 = DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);"
    )
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text.replace(mm_unit.group(0), inch))
    return path


# --- building blocks --------------------------------------------------------------------------


def box(x, y, z, at=(0, 0, 0)):
    return BRepPrimAPI_MakeBox(gp_Pnt(*at), x, y, z).Shape()


def cyl(cx, cy, z0, d, h):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(cx, cy, z0), gp_Dir(0, 0, 1)), d / 2, h).Shape()


def cut(a, *tools):
    for t in tools:
        a = BRepAlgoAPI_Cut(a, t).Shape()
    return a


def fuse(a, *tools):
    for t in tools:
        a = BRepAlgoAPI_Fuse(a, t).Shape()
    return a


def through_hole(part, cx, cy, d, height):
    return cut(part, cyl(cx, cy, -1, d, height + 2))


def blind_hole(part, cx, cy, d, top, depth):
    return cut(part, cyl(cx, cy, top - depth, d, depth + 1))


def _edge_at(shape, point, tol=1e-6):
    """The edge whose midpoint is `point`."""
    exp = TopExp_Explorer(shape, TopAbs_EDGE)
    while exp.More():
        e = TopoDS.Edge(exp.Current())
        curve = BRepAdaptor_Curve(e)
        p = curve.Value((curve.FirstParameter() + curve.LastParameter()) / 2)
        if p.Distance(gp_Pnt(*point)) < tol:
            return e
        exp.Next()
    raise ValueError(f"no edge with midpoint {point}")


def fillet_edge(shape, mid, r):
    mk = BRepFilletAPI_MakeFillet(shape)
    mk.Add(r, _edge_at(shape, mid))
    return mk.Shape()


def chamfer_edge(shape, mid, d):
    mk = BRepFilletAPI_MakeChamfer(shape)
    mk.Add(d, _edge_at(shape, mid))
    return mk.Shape()


def moved(shape, dx=0.0, dy=0.0, dz=0.0):
    t = gp_Trsf()
    t.SetTranslation(gp_Vec(dx, dy, dz))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def rotated_z(shape, deg, about=(0, 0, 0)):
    import math

    t = gp_Trsf()
    t.SetRotation(gp_Ax1(gp_Pnt(*about), gp_Dir(0, 0, 1)), math.radians(deg))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def mirrored_x(shape, x0=0.0):
    """Mirror image through the plane x = x0."""
    t = gp_Trsf()
    t.SetMirror(gp_Ax2(gp_Pnt(x0, 0, 0), gp_Dir(1, 0, 0)))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    # Adaptive integration to a tight tolerance: the default rule is off by ~0.03% where two
    # cylinders cross (a cross hole in a shaft).
    BRepGProp.VolumeProperties_s(shape, props, 1e-9, True)
    return props.Mass()


def scaled(shape, k):
    t = gp_Trsf()
    t.SetScale(gp_Pnt(0, 0, 0), k)
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


# --- the parts --------------------------------------------------------------------------------
# Base plate: 100 x 50 x 20 mm, corner at the origin, top face at z = 20.

L, W, H = 100.0, 50.0, 20.0


def plate(length=L, width=W, height=H):
    return box(length, width, height)


def plate_hole(d=8.0, cx=50.0, cy=25.0, length=L):
    return through_hole(plate(length), cx, cy, d, H)


def plate_blind(depth):
    return blind_hole(plate(), 50, 25, 8, H, depth)


def plate_cbore(cbore_d):
    p = through_hole(plate(), 50, 25, 6, H)
    return cut(p, cyl(50, 25, H - 5, cbore_d, 6))  # counterbore 5 deep


def plate_slot(y_lo, y_hi, depth=8.0):
    """Slot along X from x = 20 to 80, walls at y_lo / y_hi, cut down from the top."""
    return cut(plate(), box(60, y_hi - y_lo, depth + 1, at=(20, y_lo, H - depth)))


def plate_pocket(depth):
    return cut(plate(), box(30, 20, depth + 1, at=(35, 15, H - depth)))


def plate_boss(height):
    return fuse(plate(), cyl(50, 25, H, 12, height))


EDGE_MID = (L, W, H / 2)  # the vertical edge at x = 100, y = 50


def plate_fillet(r):
    return fillet_edge(plate(), EDGE_MID, r)


def plate_chamfer(d):
    return chamfer_edge(plate(), EDGE_MID, d)


def plate_two_holes(order):
    holes = {"a": cyl(25, 25, -1, 8, H + 2), "b": cyl(75, 25, -1, 10, H + 2)}
    return cut(plate(), *(holes[k] for k in order))


def plate_pocket_lw(length, depth):
    """Pocket 20 wide in Y, `length` long in X, centred at (50, 25), cut down from the top."""
    return cut(plate(), box(length, 20, depth + 1, at=(50 - length / 2, 15, H - depth)))


def plate_cbore_depth(depth):
    p = through_hole(plate(), 50, 25, 6, H)
    return cut(p, cyl(50, 25, H - depth, 11, depth + 1))  # counterbore Ø11


def plate_csink(angle_deg, d=12.0):
    """Ø6 through hole at (50, 25) with a countersink, Ø`d` at the top face, of the given full angle."""
    import math

    p = through_hole(plate(), 50, 25, 6, H)
    r_top, r_bot = d / 2, 3.0
    h = (r_top - r_bot) / math.tan(math.radians(angle_deg / 2))
    cone = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(50, 25, H - h), gp_Dir(0, 0, 1)), r_bot, r_top, h).Shape()
    return cut(p, fuse(cone, cyl(50, 25, H, d, 1)))


def shaft(length, z0=0.0):
    return cyl(0, 0, z0, 30, length)


def cross_hole(part, z, d):
    """A Ø`d` hole along X through the shaft axis at height z."""
    return cut(part, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(-20, 0, z), gp_Dir(1, 0, 0)), d / 2, 40).Shape())


def long_plate(length):
    return through_hole(box(length, W, H), 20, 25, 8, H)


def chiral_part():
    """Plate with an off-centre through hole and an off-centre boss on top: no rotation maps it
    onto its mirror image, so mirroring is a real change of hand."""
    return fuse(through_hole(plate(), 20, 10, 8, H), cyl(70, 35, H, 12, 8))


# --- the cases --------------------------------------------------------------------------------


def C(id_, old, new, description_plain, plain_expected, changes, expect_identical=False, **extra):
    return {"id": id_, "old": old, "new": new, "description_plain": description_plain,
            "plain_expected": plain_expected, "changes": changes, "expect_identical": expect_identical, **extra}


def ch(feature, change, amount_mm, location=None, direction=None, surface_shift_mm=None, tol=2.0, along=None,
       **extra):
    """along: for an axial feature (hole, boss), the axis its location may slide along (the harness
    compares only across it). tol: how far from `location` a report may put the change."""
    d = {"feature": feature, "change": change, "amount_mm": amount_mm,
         "surface_shift_mm": amount_mm if surface_shift_mm is None else surface_shift_mm,
         "direction": direction, "location": None if location is None else list(map(float, location)),
         "location_tol_mm": tol, "location_along": along}
    d.update(extra)
    return d


def build() -> list[dict]:
    files: dict[str, object] = {}

    def f(name, shape):
        files[name] = shape
        return name

    cases = []

    # Holes ------------------------------------------------------------------------------------
    hole8, hole10 = f("hole_d8.step", plate_hole(8)), f("hole_d10.step", plate_hole(10))
    cases.append(C("hole_wider", hole8, hole10,
                   "The through hole at (50, 25) was opened up from Ø8 to Ø10.",
                   "through hole at (50, 25) got wider: Ø8 → Ø10 mm",
                   [ch("hole", "wider", 2.0, (50, 25, 10), "radial", along="Z", surface_shift_mm=1.0, old_value=8.0, new_value=10.0)]))
    cases.append(C("hole_wider_rev", hole10, hole8,
                   "The through hole at (50, 25) was reduced from Ø10 to Ø8.",
                   "through hole at (50, 25) got narrower: Ø10 → Ø8 mm",
                   [ch("hole", "narrower", 2.0, (50, 25, 10), "radial", along="Z", surface_shift_mm=1.0, old_value=10.0, new_value=8.0)],
                   reversed_of="hole_wider"))
    b10, b15 = f("blind_depth10.step", plate_blind(10)), f("blind_depth15.step", plate_blind(15))
    cases.append(C("blind_deeper", b10, b15,
                   "The Ø8 blind hole at (50, 25) was drilled deeper, 10 → 15 mm.",
                   "blind hole at (50, 25) got deeper: 10 → 15 mm",
                   [ch("hole", "deeper", 5.0, (50, 25, 10), "-Z", along="Z", old_value=10.0, new_value=15.0)]))
    h40, h60 = f("hole_at_x40.step", plate_hole(8, cx=40)), f("hole_at_x60.step", plate_hole(8, cx=60))
    cases.append(C("hole_moved", h40, h60,
                   "The Ø8 through hole moved 20 mm in +X, from (40, 25) to (60, 25).",
                   "hole moved 20 mm in +X: (40, 25) → (60, 25)",
                   [ch("hole", "moved", 20.0, (60, 25, 10), "+X", along="Z", from_location=[40.0, 25.0, 10.0])]))
    blank = f("plate.step", plate())
    cases.append(C("hole_added", blank, hole8,
                   "A Ø8 through hole was added at (50, 25).",
                   "added Ø8 through hole at (50, 25)",
                   [ch("hole", "added", 8.0, (50, 25, 10), "Z", along="Z", surface_shift_mm=4.0, diameter=8.0)]))
    cases.append(C("hole_removed", hole8, blank,
                   "The Ø8 through hole at (50, 25) was filled in (removed).",
                   "removed Ø8 through hole at (50, 25)",
                   [ch("hole", "removed", 8.0, (50, 25, 10), "Z", along="Z", surface_shift_mm=4.0, diameter=8.0)],
                   reversed_of="hole_added"))
    cb10, cb12 = f("cbore_d10.step", plate_cbore(10)), f("cbore_d12.step", plate_cbore(12))
    cases.append(C("cbore_wider", cb10, cb12,
                   "The counterbore on the Ø6 hole at (50, 25) was widened from Ø10 to Ø12 (depth 5 unchanged).",
                   "counterbore of hole at (50, 25) got wider: Ø10 → Ø12 mm",
                   [ch("hole", "wider", 2.0, (50, 25, 10), "radial", along="Z", surface_shift_mm=1.0, sub_feature="counterbore",
                       old_value=10.0, new_value=12.0)]))

    # Slots ------------------------------------------------------------------------------------
    s10, s7 = f("slot_w10.step", plate_slot(20, 30)), f("slot_w7_sym.step", plate_slot(21.5, 28.5))
    s7a, s14 = f("slot_w7_asym.step", plate_slot(20, 27)), f("slot_w14.step", plate_slot(18, 32))
    cases.append(C("slot_narrower_sym", s10, s7,
                   "The slot centred at y = 25 was narrowed from 10 to 7 mm; both walls moved in 1.5 mm.",
                   "slot at (50, 25) got 3 mm narrower (10 → 7 mm)",
                   [ch("slot", "narrower", 3.0, (50, 25, 16), "Y", tol=6.0, surface_shift_mm=1.5, old_value=10.0, new_value=7.0)]))
    cases.append(C("slot_narrower_sym_rev", s7, s10,
                   "The slot centred at y = 25 was widened from 7 to 10 mm; both walls moved out 1.5 mm.",
                   "slot at (50, 25) got 3 mm wider (7 → 10 mm)",
                   [ch("slot", "wider", 3.0, (50, 25, 16), "Y", tol=6.0, surface_shift_mm=1.5, old_value=7.0, new_value=10.0)],
                   reversed_of="slot_narrower_sym"))
    cases.append(C("slot_narrower_asym", s10, s7a,
                   "The slot was narrowed from 10 to 7 mm by moving its +Y wall from y = 30 to y = 27.",
                   "slot at (50, 25) got 3 mm narrower (10 → 7 mm); the +Y wall moved 3 mm in -Y",
                   [ch("slot", "narrower", 3.0, (50, 23.5, 16), "-Y", tol=6.0, surface_shift_mm=3.0, old_value=10.0, new_value=7.0)]))
    cases.append(C("slot_wider", s10, s14,
                   "The slot centred at y = 25 was widened from 10 to 14 mm; both walls moved out 2 mm.",
                   "slot at (50, 25) got 4 mm wider (10 → 14 mm)",
                   [ch("slot", "wider", 4.0, (50, 25, 16), "Y", tol=8.0, surface_shift_mm=2.0, old_value=10.0, new_value=14.0)]))

    # Pocket, boss -----------------------------------------------------------------------------
    p5, p8 = f("pocket_depth5.step", plate_pocket(5)), f("pocket_depth8.step", plate_pocket(8))
    cases.append(C("pocket_deeper", p5, p8,
                   "The 30 × 20 pocket at (50, 25) was cut deeper, 5 → 8 mm.",
                   "pocket at (50, 25) got 3 mm deeper (5 → 8 mm)",
                   [ch("pocket", "deeper", 3.0, (50, 25, 12), "-Z", old_value=5.0, new_value=8.0)]))
    boss8, boss12 = f("boss_h8.step", plate_boss(8)), f("boss_h12.step", plate_boss(12))
    cases.append(C("boss_added", blank, boss8,
                   "A Ø12 boss, 8 mm tall, was added on top at (50, 25).",
                   "added Ø12 boss, 8 mm tall, at (50, 25)",
                   [ch("boss", "added", 8.0, (50, 25, 24), "+Z", along="Z", diameter=12.0, height=8.0)]))
    cases.append(C("boss_added_rev", boss8, blank,
                   "The Ø12 × 8 mm boss at (50, 25) was removed.",
                   "removed Ø12 boss, 8 mm tall, at (50, 25)",
                   [ch("boss", "removed", 8.0, (50, 25, 24), "+Z", along="Z", diameter=12.0, height=8.0)],
                   reversed_of="boss_added"))
    cases.append(C("boss_taller", boss8, boss12,
                   "The Ø12 boss at (50, 25) was made taller, 8 → 12 mm.",
                   "boss at (50, 25) got 4 mm taller (8 → 12 mm)",
                   [ch("boss", "longer", 4.0, (50, 25, 32), "+Z", along="Z", old_value=8.0, new_value=12.0)]))

    # Overall size -----------------------------------------------------------------------------
    long200, long230 = f("block_200.step", box(200, 50, 20)), f("block_230.step", box(230, 50, 20))
    cases.append(C("block_longer", long200, long230,
                   "The block was lengthened from 200 to 230 mm in X (the +X end moved out 30 mm).",
                   "part got 30 mm longer in X (200 → 230 mm)",
                   [ch("overall_size", "longer", 30.0, (230, 25, 10), "+X", old_value=200.0, new_value=230.0)]))
    cases.append(C("block_longer_rev", long230, long200,
                   "The block was shortened from 230 to 200 mm in X.",
                   "part got 30 mm shorter in X (230 → 200 mm)",
                   [ch("overall_size", "shorter", 30.0, (200, 25, 10), "-X", old_value=230.0, new_value=200.0)],
                   reversed_of="block_longer"))
    thin = f("plate_h15.step", box(L, W, 15))
    cases.append(C("block_thinner", blank, thin,
                   "The plate was made thinner, 20 → 15 mm in Z (top face moved down 5 mm).",
                   "part got 5 mm thinner in Z (20 → 15 mm)",
                   [ch("overall_size", "shorter", 5.0, (50, 25, 15), "-Z", old_value=20.0, new_value=15.0)]))

    # Edge treatments --------------------------------------------------------------------------
    fr3, fr5 = f("fillet_r3.step", plate_fillet(3)), f("fillet_r5.step", plate_fillet(5))
    cases.append(C("fillet_bigger", fr3, fr5,
                   "The fillet on the vertical edge at (100, 50) went from R3 to R5.",
                   "fillet radius 3 → 5 mm on the edge at (100, 50)",
                   [ch("fillet", "radius", 2.0, EDGE_MID, None, tol=5.0, surface_shift_mm=2.0 * (2 ** 0.5 - 1),
                       old_value=3.0, new_value=5.0)]))
    c1, c2 = f("chamfer_1.step", plate_chamfer(1)), f("chamfer_2.step", plate_chamfer(2))
    cases.append(C("chamfer_bigger", c1, c2,
                   "The chamfer on the vertical edge at (100, 50) went from 1 to 2 mm.",
                   "chamfer 1 → 2 mm on the edge at (100, 50)",
                   [ch("chamfer", "wider", 1.0, EDGE_MID, None, tol=3.0, surface_shift_mm=0.5 ** 0.5,
                       old_value=1.0, new_value=2.0)]))
    cases.append(C("fillet_added", blank, fr3,
                   "An R3 fillet was added on the vertical edge at (100, 50).",
                   "added R3 fillet on the edge at (100, 50)",
                   [ch("fillet", "added", 3.0, EDGE_MID, None, tol=3.0, surface_shift_mm=3.0 * (2 ** 0.5 - 1), new_value=3.0)]))

    # Rigid motion -----------------------------------------------------------------------------
    hole8_moved = f("hole_d8_moved.step", moved(plate_hole(8), 10, 5, 0))
    cases.append(C("part_translated", hole8, hole8_moved,
                   "The whole part was moved +10 mm in X and +5 mm in Y; its shape did not change.",
                   "part moved +10 mm X, +5 mm Y; shape unchanged",
                   [ch("overall_size", "moved", (10 ** 2 + 5 ** 2) ** 0.5, None, [10.0, 5.0, 0.0])],
                   expect_status="moved", expect_motion={"translation": [10.0, 5.0, 0.0], "rotation_deg": 0.0}))
    hole8_rot = f("hole_d8_rot90z.step", rotated_z(plate_hole(8, cx=30), 90))
    hole8_off = f("hole_d8_x30.step", plate_hole(8, cx=30))
    cases.append(C("part_rotated", hole8_off, hole8_rot,
                   "The whole part was rotated 90° about Z (about the origin); its shape did not change.",
                   "part rotated 90° about Z; shape unchanged",
                   [ch("overall_size", "moved", 0.0, None, "Z")],
                   expect_status="moved", expect_motion={"rotation_deg": 90.0, "axis": [0.0, 0.0, 1.0]}))

    # Identical geometry -----------------------------------------------------------------------
    files["hole_d8_reexport.step"] = ("relabel", hole8)
    cases.append(C("reexport_identical", hole8, "hole_d8_reexport.step",
                   "Same part, exported again (only the file header differs).",
                   "identical (re-export)", [ch("face", "none", 0.0)], expect_identical=True))
    ab, ba = f("two_holes_ab.step", plate_two_holes("ab")), f("two_holes_ba.step", plate_two_holes("ba"))
    cases.append(C("reordered_identical", ab, ba,
                   "Same part built in a different order (holes cut in the opposite sequence), so entity order differs.",
                   "identical (re-export)", [ch("face", "none", 0.0)], expect_identical=True))
    files["plate_inch.step"] = ("inch", box(2.0, 1.0, 0.5))
    mm_twin = f("plate_inch_as_mm.step", box(50.8, 25.4, 12.7))
    cases.append(C("units_inch_vs_mm", mm_twin, "plate_inch.step",
                   "The same 2 × 1 × 0.5 in plate, saved once in mm and once in inches.",
                   "identical (different units: mm vs in)", [ch("face", "none", 0.0)], expect_identical=True))

    # Several changes / tiny -------------------------------------------------------------------
    two = f("hole_d10_plate_130.step", plate_hole(10, length=130))
    cases.append(C("hole_wider_and_longer", hole8, two,
                   "Two changes: the Ø8 hole at (50, 25) became Ø10, and the plate was lengthened 100 → 130 mm in X.",
                   "2 changes: through hole at (50, 25) got wider: Ø8 → Ø10 mm; part got 30 mm longer in X (100 → 130 mm)",
                   [ch("hole", "wider", 2.0, (50, 25, 10), "radial", along="Z", surface_shift_mm=1.0, old_value=8.0, new_value=10.0),
                    ch("overall_size", "longer", 30.0, (130, 25, 10), "+X", old_value=100.0, new_value=130.0)]))
    tiny = f("plate_l100_01.step", box(100.01, W, H))
    cases.append(C("tiny_longer", blank, tiny,
                   "The plate was lengthened by 0.01 mm in X (100 → 100.01).",
                   "part got 0.01 mm longer in X (100 → 100.01 mm)",
                   [ch("overall_size", "longer", 0.01, (100.01, 25, 10), "+X", old_value=100.0, new_value=100.01)]))

    tiny5 = f("plate_l100_05.step", box(100.05, W, H))
    cases.append(C("small_longer", blank, tiny5,
                   "The plate was lengthened by 0.05 mm in X (100 → 100.05).",
                   "part got 0.05 mm longer in X (100 → 100.05 mm)",
                   [ch("overall_size", "longer", 0.05, (100.05, 25, 10), "+X", old_value=100.0, new_value=100.05)]))
    mm_numbers = f("plate_2x1_mm.step", box(2.0, 1.0, 0.5))
    cases.append(C("units_mislabeled", mm_numbers, "plate_inch.step",
                   "Both files hold the numbers 2 × 1 × 0.5, one in mm and one in inches: almost certainly the same "
                   "part saved in different units, which reads as a 25.4x scale-up.",
                   "these look like different units (mm vs in); use --units",
                   [ch("overall_size", "longer", 50.8 - 2.0, None, "scale x25.4", scale=25.4)],
                   expect_units_warning=True))

    # Mirror -----------------------------------------------------------------------------------
    chiral, chiral_m = f("chiral.step", chiral_part()), f("chiral_mirrored.step", mirrored_x(chiral_part()))
    cases.append(C("mirrored", chiral, chiral_m,
                   "The new part is the mirror image of the old one, through the plane x = 0 (opposite hand).",
                   "mirror image through x = 0 (opposite hand); shape otherwise identical",
                   [ch("face", "none", 0.0, None, "X")],
                   expect_status="mirrored", expect_mirror_normal=[1.0, 0.0, 0.0]))

    # Found in the trust test pass of 2026-12-09 --------------------------------------------------
    pk30, pk36 = f("pocket_30x5.step", plate_pocket_lw(30, 5)), f("pocket_36x8.step", plate_pocket_lw(36, 8))
    cases.append(C("pocket_longer_deeper", pk30, pk36,
                   "The 30 × 20 pocket at (50, 25) was lengthened in X to 36 (3 mm each end) and cut deeper, 5 → 8 mm.",
                   "pocket at (50, 25) got 6 mm longer in X (30 → 36 mm) and 3 mm deeper (5 → 8 mm)",
                   [ch("pocket", "longer", 6.0, (50, 25, 15), "X", tol=3.0, surface_shift_mm=3.0, old_value=30.0, new_value=36.0)]))
    cases.append(C("pocket_longer_deeper_rev", pk36, pk30,
                   "The 36 × 20 pocket at (50, 25) was shortened in X to 30 and made shallower, 8 → 5 mm.",
                   "pocket at (50, 25) got 6 mm shorter in X (36 → 30 mm) and 3 mm shallower (8 → 5 mm)",
                   [ch("pocket", "shorter", 6.0, (50, 25, 15), "X", tol=3.0, surface_shift_mm=3.0, old_value=36.0, new_value=30.0)],
                   reversed_of="pocket_longer_deeper"))
    pk36s = f("pocket_36x5.step", plate_pocket_lw(36, 5))
    cases.append(C("pocket_longer", pk30, pk36s,
                   "The 30 × 20 pocket at (50, 25) was lengthened in X to 36 (3 mm each end); depth unchanged.",
                   "pocket at (50, 25) got 6 mm longer in X (30 → 36 mm)",
                   [ch("pocket", "longer", 6.0, (50, 25, 15), "X", tol=3.0, surface_shift_mm=3.0, old_value=30.0, new_value=36.0)]))
    cb5, cb7 = f("cbore_depth5.step", plate_cbore_depth(5)), f("cbore_depth7.step", plate_cbore_depth(7))
    cases.append(C("cbore_deeper", cb5, cb7,
                   "The Ø11 counterbore on the Ø6 hole at (50, 25) was cut deeper, 5 → 7 mm.",
                   "counterbore of hole at (50, 25) got deeper: 5 → 7 mm",
                   [ch("hole", "deeper", 2.0, (50, 25, 10), "-Z", along="Z", sub_feature="counterbore", old_value=5.0, new_value=7.0)]))
    cs90, cs82 = f("csink_90.step", plate_csink(90)), f("csink_82.step", plate_csink(82))
    import math as _m
    csink_depth = lambda a: 3.0 / _m.tan(_m.radians(a / 2))  # noqa: E731
    cases.append(C("csink_angle", cs90, cs82,
                   "The countersink on the Ø6 hole at (50, 25) went from 90° to 82° (still Ø12 at the top, so deeper).",
                   "countersink of hole at (50, 25): angle 90° → 82° (Ø12 at the top unchanged)",
                   [ch("hole", "countersink angle", round(csink_depth(82) - csink_depth(90), 6), (50, 25, 10), "-Z",
                       along="Z", sub_feature="countersink", old_value=90.0, new_value=82.0)]))
    ch2 = f("chamfer_corner_2.step", chamfer_edge(plate(), (0, 0, H / 2), 2))
    cases.append(C("chamfer_added", blank, ch2,
                   "A 2 mm chamfer was added on the vertical edge at (0, 0).",
                   "added 2 mm chamfer on the edge at (0, 0)",
                   [ch("chamfer", "added", 2.0, (0, 0, H / 2), None, tol=3.0, surface_shift_mm=2 ** 0.5, new_value=2.0)]))
    blind12 = f("blind_depth12.step", blind_hole(plate(), 50, 25, 8, H, 12))
    cases.append(C("through_to_blind", hole8, blind12,
                   "The Ø8 through hole at (50, 25) was made blind, 12 mm deep (its bottom 8 mm filled in).",
                   "hole at (50, 25) is no longer through: now 12 mm deep",
                   [ch("hole", "blind", 8.0, (50, 25, 10), "+Z", along="Z", old_value=None, new_value=12.0)]))
    cases.append(C("blind_to_through", blind12, hole8,
                   "The Ø8 blind hole (12 mm deep) at (50, 25) was drilled through.",
                   "blind hole at (50, 25) (12 mm deep) now goes through",
                   [ch("hole", "through", 8.0, (50, 25, 10), "-Z", along="Z", old_value=12.0, new_value=None)]))
    sh100, sh110 = f("shaft_100.step", shaft(100)), f("shaft_110.step", shaft(110))
    cases.append(C("shaft_longer", sh100, sh110,
                   "The Ø30 shaft was lengthened 100 → 110 mm at its top (+Z) end.",
                   "part got 10 mm longer in Z (100 → 110 mm); the +Z end moved 10 mm in +Z",
                   [ch("overall_size", "longer", 10.0, (0, 0, 110), "+Z", old_value=100.0, new_value=110.0)]))
    cases.append(C("shaft_longer_rev", sh110, sh100,
                   "The Ø30 shaft was shortened 110 → 100 mm at its top (+Z) end.",
                   "part got 10 mm shorter in Z (110 → 100 mm); the +Z end moved 10 mm in -Z",
                   [ch("overall_size", "shorter", 10.0, (0, 0, 100), "-Z", old_value=110.0, new_value=100.0)],
                   reversed_of="shaft_longer"))
    sh95 = f("shaft_95_from_bottom.step", shaft(95, z0=5))
    cases.append(C("shaft_shorter_bottom", sh100, sh95,
                   "The Ø30 shaft was shortened 100 → 95 mm by moving its bottom (-Z) end up 5 mm.",
                   "part got 5 mm shorter in Z (100 → 95 mm); the -Z end moved 5 mm in +Z",
                   [ch("overall_size", "shorter", 5.0, (0, 0, 5), "+Z", old_value=100.0, new_value=95.0)]))
    xh = f("shaft_cross_hole.step", cross_hole(shaft(100), 50, 6))
    cases.append(C("shaft_cross_hole", sh100, xh,
                   "A Ø6 cross hole was drilled through the Ø30 shaft along X, at z = 50.",
                   "added Ø6 through hole along X at (0, 0, 50)",
                   [ch("hole", "added", 6.0, (0, 0, 50), "X", along="X", diameter=6.0,
                       # the bore wall runs up to 15 mm deep inside the old shaft's surface
                       surface_shift_mm=15.0)]))
    files["hole_d8_shift_1nm.step"] = ("relabel_moved", hole8, 1e-6)
    cases.append(C("noise_1nm", hole8, "hole_d8_shift_1nm.step",
                   "Same part, re-exported 1 nm (0.000001 mm) off in X: floating-point noise, not a move.",
                   "identical (re-export)", [ch("face", "none", 0.0)], expect_identical=True))
    lp100 = f("long_plate_100.step", long_plate(100))
    lp120r = f("long_plate_120_rot30.step", rotated_z(long_plate(120), 30))
    cases.append(C("rot30_longer", lp100, lp120r,
                   "The part was rotated 30° about Z (about the origin) and lengthened 100 → 120 mm at its own +X end.",
                   "part got 20 mm longer in its own X (100 → 120 mm)",
                   [ch("overall_size", "longer", 20.0, None, "own +X", old_value=100.0, new_value=120.0)],
                   expect_alignment={"rotation_deg": 30.0, "axis": [0.0, 0.0, 1.0]}))

    # Volumes in mm³, measured on the shapes as built (inch files: their mm equivalent).
    def mm_shape(name):
        shape = files[name]
        if isinstance(shape, tuple) and shape[0] in ("relabel", "relabel_moved"):
            return files[shape[1]]
        if isinstance(shape, tuple) and shape[0] == "inch":
            return scaled(shape[1], 25.4)
        return shape

    for c in cases:
        c["volume_delta_mm3"] = round(volume(mm_shape(c["new"])) - volume(mm_shape(c["old"])), 6)

    # Write ------------------------------------------------------------------------------------
    for name, shape in files.items():
        if isinstance(shape, tuple) and shape[0] == "relabel":
            src = shape[1]
            write_step(files[src], name, label="theseus truth corpus (re-exported)")
        elif isinstance(shape, tuple) and shape[0] == "relabel_moved":
            write_step(moved(files[shape[1]], shape[2]), name, label="theseus truth corpus (re-exported, float noise)")
        elif isinstance(shape, tuple) and shape[0] == "inch":
            write_inch_step(shape[1], name)
        else:
            write_step(shape, name)
    return cases


if __name__ == "__main__":
    cases = build()
    with open(os.path.join(TRUTH_DIR, "cases.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"_doc": "Ground truth for tests/test_truth.py; see tests/truth/generate.py for conventions.",
                   "cases": cases}, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    print(f"wrote {len(cases)} cases to {TRUTH_DIR}")
