"""A spur gear in two versions, plus a small gearbox assembly in two versions, for the README's
pictures. Usage: python make_parts.py OUT_DIR"""

import math
import os
import sys

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Vec


def box(x0, y0, z0, dx, dy, dz):
    return BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), dx, dy, dz).Shape()


def cyl(p, d, r, h):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*p), gp_Dir(*d)), r, h).Shape()


def fuse(a, *bs):
    for b in bs:
        a = BRepAlgoAPI_Fuse(a, b).Shape()
    return a


def cut(a, *bs):
    for b in bs:
        a = BRepAlgoAPI_Cut(a, b).Shape()
    return a


def prism(points, z0, h):
    poly = BRepBuilderAPI_MakePolygon()
    for x, y in points:
        poly.Add(gp_Pnt(x, y, z0))
    poly.Close()
    return BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(poly.Wire()).Face(), gp_Vec(0, 0, h)).Shape()


def gear_outline(teeth, module, steps=5):
    """Involute spur gear outline, 20° pressure angle, as a closed list of (x, y)."""
    r = teeth * module / 2
    rb = r * math.cos(math.radians(20))
    ra = r + module
    rf = r - 1.25 * module
    inv = lambda a: math.tan(a) - a
    half = math.pi / (2 * teeth) + inv(math.acos(rb / r))  # half tooth angle at the base circle
    t_max = math.sqrt((ra / rb) ** 2 - 1)
    t_min = math.sqrt((rf / rb) ** 2 - 1) if rf > rb else 0.0
    flank = []
    for i in range(steps + 1):
        t = t_min + (t_max - t_min) * i / steps
        rr = rb * math.sqrt(1 + t * t)
        flank.append((rr, t - math.atan(t)))  # radius, involute polar angle
    pts = []
    for k in range(teeth):
        c = 2 * math.pi * k / teeth
        for rr, a in flank:
            pts.append((rr * math.cos(c - half + a), rr * math.sin(c - half + a)))
        for rr, a in reversed(flank):
            pts.append((rr * math.cos(c + half - a), rr * math.sin(c + half - a)))
    return pts


def smooth_gear(teeth, module, z0, h):
    """The gear blank with B-spline involute flanks (no facets)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
    from OCP.GC import GC_MakeArcOfCircle

    r = teeth * module / 2
    rb = r * math.cos(math.radians(20))
    ra, rf = r + module, r - 1.25 * module
    inv = lambda a: math.tan(a) - a
    half = math.pi / (2 * teeth) + inv(math.acos(rb / r))
    t0, t1 = math.sqrt(max((rf / rb) ** 2 - 1, 0)), math.sqrt((ra / rb) ** 2 - 1)
    flank = [(rb * math.sqrt(1 + t * t), t - math.atan(t)) for t in (t0 + (t1 - t0) * i / 12 for i in range(13))]
    P = lambda rr, a: gp_Pnt(rr * math.cos(a), rr * math.sin(a), z0)

    def spline(points):  # an arc through the flank's ends and middle: close to the involute
        return BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(points[0], points[len(points) // 2], points[-1]).Value()).Edge()

    wire = BRepBuilderAPI_MakeWire()
    for k in range(teeth):
        c = 2 * math.pi * k / teeth
        left = [P(rr, c - half + a) for rr, a in flank]
        right = [P(rr, c + half - a) for rr, a in reversed(flank)]
        wire.Add(spline(left))
        wire.Add(BRepBuilderAPI_MakeEdge(left[-1], right[0]).Edge())
        wire.Add(spline(right))
        n = 2 * math.pi * (k + 1) / teeth
        wire.Add(BRepBuilderAPI_MakeEdge(right[-1], P(flank[0][0], n - half + flank[0][1])).Edge())
    face = BRepBuilderAPI_MakeFace(wire.Wire()).Face()
    return BRepPrimAPI_MakePrism(face, gp_Vec(0, 0, h)).Shape()


def window(r_in, r_out, a0, a1, z0, h, steps=10):
    """A curved lightening window between two radii and two angles."""
    pts = [(r_out * math.cos(a), r_out * math.sin(a)) for a in
           (a0 + (a1 - a0) * i / steps for i in range(steps + 1))]
    pts += [(r_in * math.cos(a), r_in * math.sin(a)) for a in
            (a1 - (a1 - a0) * i / steps for i in range(steps + 1))]
    return prism(pts, z0, h)


def gear(teeth=48, module=2.5, face=14.0, bore=20.0, key=6.0, lighten=14.0, hub_h=26.0, bolt_d=6.0):
    rf = teeth * module / 2 - 1.25 * module
    body = smooth_gear(teeth, module, 0, face)
    body = cut(body, cyl((0, 0, -1), (0, 0, 1), rf - 6, face + 2))           # leaves the rim
    body = fuse(body, cyl((0, 0, 4), (0, 0, 1), rf - 5, 6),                  # web
                cyl((0, 0, 0), (0, 0, 1), 24, hub_h))                         # hub
    holes = [cyl((0, 0, -1), (0, 0, 1), bore / 2, hub_h + 2), box(-key / 2, bore / 2 - 2, -1, key, 5.5, hub_h + 2)]
    for k in range(6):
        a = 2 * math.pi * k / 6
        holes.append(cyl((38 * math.cos(a), 38 * math.sin(a), -1), (0, 0, 1), lighten / 2, face + 2))
        b = a + math.pi / 6
        holes.append(cyl((18 * math.cos(b), 18 * math.sin(b), -1), (0, 0, 1), bolt_d / 2, hub_h + 2))
    return cut(body, *holes)


def valid(shape):
    from OCP.BRepCheck import BRepCheck_Analyzer
    return BRepCheck_Analyzer(shape).IsValid()


def write(shape, path):
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    assert int(w.Write(path)) == 1


if __name__ == "__main__":
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    v1, v2 = gear(), gear(bore=22.0, key=8.0, lighten=18.0, hub_h=30.0, bolt_d=6.6)
    print("valid", valid(v1), valid(v2))
    write(v1, os.path.join(out, "gear_v1.step"))
    write(v2, os.path.join(out, "gear_v2.step"))
    print("ok")


# --- gearbox assembly ---------------------------------------------------------------------------

def loc(dx=0, dy=0, dz=0, rx=0):
    from OCP.TopLoc import TopLoc_Location
    from OCP.gp import gp_Ax1, gp_Trsf
    turn = gp_Trsf()
    if rx:
        turn.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), math.radians(rx))
    move = gp_Trsf()
    move.SetTranslation(gp_Vec(dx, dy, dz))
    return TopLoc_Location(move.Multiplied(turn))


def pinion(teeth):
    body = fuse(smooth_gear(teeth, 2.5, 0, 14), cyl((0, 0, 0), (0, 0, 1), 9, 22))
    return cut(body, cyl((0, 0, -1), (0, 0, 1), 4, 24))


def gearbox(v2=False):
    base = cut(box(-90, -95, 0, 230, 165, 10),
               *[cyl((x, y, -1), (0, 0, 1), 4.5, 12) for x in (-75, 125) for y in (-80, 55)])
    block = cut(fuse(box(-25, 0, 10, 50, 20, 70), cyl((0, 0, 80), (0, 1, 0), 25, 20)),
                cyl((0, -1, 80), (0, 1, 0), 10, 22))
    shaft = cyl((0, -45, 80), (0, 1, 0), 10, 120)
    mount = cut(box(-35, 0, 10, 70, 8, 105), cyl((0, -1, 80), (0, 1, 0), 6, 10),
                *[cyl((dx, -1, 80 + dz), (0, 1, 0), 2.5, 10) for dx, dz in ((-20, -20), (20, -20), (-20, 20), (20, 20))])
    motor = fuse(cyl((0, -60, 80), (0, 1, 0), 28, 60), cyl((0, -70, 80), (0, 1, 0), 18, 10),
                 cyl((0, 0, 80), (0, 1, 0), 4, 22))
    dx, dy = 80.0, (-5.0 if v2 else 0.0)
    g = gear(bore=22.0, key=8.0) if v2 else gear()
    parts = [
        ("Base plate", base, loc(), "base"),
        ("Bearing block", block, loc(0, -40, 0), "block"),
        ("Bearing block", block, loc(0, 45, 0), "block"),
        ("Output shaft", shaft, loc(), "shaft"),
        ("Gear", g, loc(0, 0, 80, rx=-90), "gear"),
        ("Motor mount", mount, loc(dx, -18 + dy, 0), "mount"),
        ("Motor", motor, loc(dx, -18 + dy, 0), "motor"),
        ("Pinion", pinion(16), loc(dx, dy, 80, rx=-90), "pinion"),
    ]
    if v2:
        spacer = cut(cyl((0, 0, 80), (0, 1, 0), 16, 10), cyl((0, -1, 80), (0, 1, 0), 10, 12))
        parts.append(("Spacer", spacer, loc(0, 33, 0), "spacer"))
    return parts


def write_gearbox(out):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tests"))
    from test_assembly import write_assembly
    write_assembly(os.path.join(out, "gearbox_v1.step"), gearbox(False), name="Gearbox")
    write_assembly(os.path.join(out, "gearbox_v2.step"), gearbox(True), name="Gearbox")


if __name__ == "__main__" and "--asm" in sys.argv:
    write_gearbox(sys.argv[1])
