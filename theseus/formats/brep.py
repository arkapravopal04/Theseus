"""Exact B-rep readers: STEP, IGES, and OpenCascade's native BREP, via OCP."""

from __future__ import annotations

import re

import numpy as np
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepTools import BRepTools
from OCP.gp import gp_Pnt, gp_Trsf
from OCP.IFSelect import IFSelect_RetDone
from OCP.IGESControl import IGESControl_Reader
from OCP.OCP.collections import Sequence_TCollection_AsciiString
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Shape

from theseus.model import LoadError, Model, Part

_MM_SPELLINGS = {"mm", "millimetre", "millimeter", "millimetres", "millimeters"}
# Checked in order: "millimetre" contains "metre".
_UNIT_NAME_MM = (("inch", 25.4), ("foot", 304.8), ("feet", 304.8), ("milli", 1.0), ("micro", 1e-3),
                 ("centi", 10.0), ("kilo", 1e6), ("metre", 1000.0), ("meter", 1000.0), ("mm", 1.0))


def _silence_occ() -> None:
    """OpenCascade prints parse complaints straight to the console; we report errors ourselves."""
    try:
        from OCP.Message import Message

        messenger = Message.DefaultMessenger_s()
        for printer in list(messenger.Printers()):
            messenger.RemovePrinter(printer)
    except Exception:  # noqa: BLE001 — noise is cosmetic; never fail a load over it
        pass


_silence_occ()


def _mm_per_unit(file_unit: str | None) -> float:
    name = (file_unit or "").lower()
    return next((mm for key, mm in _UNIT_NAME_MM if key in name), 1.0)


def _units_note(file_unit: str | None) -> str:
    """STEP and IGES carry their own length unit, and OCCT's readers convert everything to
    millimetres on import — so the numbers are always mm, but an inch part should say so."""
    if not file_unit:
        return "converted to mm by the reader"
    if file_unit.strip().lower() in _MM_SPELLINGS:
        return "file units: mm"
    return f"file units: {file_unit.lower()}, converted to mm"


def _transfer(reader, path: str) -> TopoDS_Shape:
    status = reader.ReadFile(path)
    if status != IFSelect_RetDone:
        kind = "IGES" if isinstance(reader, IGESControl_Reader) else "STEP"
        raise LoadError(f"failed to parse {path}: this {kind} file looks incomplete or damaged — "
                        f"re-export it from your CAD app.")
    _silence_occ()
    reader.TransferRoots()
    return reader.OneShape()


def triangles_only(shape: TopoDS_Shape) -> tuple[np.ndarray, np.ndarray] | None:
    """(vertices, faces) if the shape's faces are all triangles with no exact surface behind them
    (AP242 tessellated geometry), else None. Such a "B-rep" has nothing for exact maths to work on."""
    vertices, faces = [], []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face(exp.Current())
        exp.Next()
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if BRep_Tool.Surface_s(face) is not None or tri is None:
            return None
        trsf = loc.Transformation()
        base = len(vertices)
        for i in range(1, tri.NbNodes() + 1):
            p = tri.Node(i).Transformed(trsf)
            vertices.append((p.X(), p.Y(), p.Z()))
        for i in range(1, tri.NbTriangles() + 1):
            n1, n2, n3 = tri.Triangle(i).Get()
            if face.Orientation() == TopAbs_REVERSED:
                n2, n3 = n3, n2
            faces.append((base + n1 - 1, base + n2 - 1, base + n3 - 1))
    return (np.array(vertices), np.array(faces, dtype=int)) if faces else None


MAX_PARTS = 20_000  # a tree bigger than this is read as one shape (it'd be a scan or a site, not an assembly)


# Instance names some exporters fill in when the CAD program gave none: placeholders, not names.
# Numbered in file order, they'd pair unrelated parts across versions; the part's own name is used.
_PLACEHOLDER = re.compile(r"^(NAUO_?NAME|NAUO|NEXT_ASSEMBLY_USAGE_OCCURRENCE|SOLID|BODY|COMPONENT)?[\s_#-]*\d*$",
                          re.IGNORECASE)


_WRITER_DEFAULT = re.compile(r"^Open CASCADE STEP translator\b", re.IGNORECASE)


def _meaningful(name: str) -> str:
    return "" if _PLACEHOLDER.match(name) or _WRITER_DEFAULT.match(name) else name


def _label_name(label) -> str:
    from OCP.TDataStd import TDataStd_Name

    attr = TDataStd_Name()
    if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
        return attr.Get().ToExtString().strip()
    return ""


def _label_entry(label) -> str:
    from OCP.TCollection import TCollection_AsciiString
    from OCP.TDF import TDF_Tool

    text = TCollection_AsciiString()
    TDF_Tool.Entry_s(label, text)
    return text.ToCString()


def _assembly_parts(tool, free_labels) -> list[Part] | None:
    """Every placed part in the assembly tree, or None when the file has no tree to speak of (a
    single part, or loose bodies with no assembly above them)."""
    from OCP.OCP.collections import Sequence_TDF_Label
    from OCP.TDF import TDF_Label
    from OCP.TopLoc import TopLoc_Location

    if not any(tool.IsAssembly_s(label) for label in free_labels):
        return None
    leaves: list[tuple[list[str], str, str, object, TopLoc_Location]] = []

    def walk(label, names: list[str], location: TopLoc_Location) -> None:
        if len(leaves) > MAX_PARTS:
            return
        if tool.IsAssembly_s(label):
            components = Sequence_TDF_Label()
            tool.GetComponents_s(label, components, False)
            for component in components:
                target = TDF_Label()
                if not tool.GetReferredShape_s(component, target):
                    continue
                here = location.Multiplied(tool.GetLocation_s(component))
                name = _meaningful(_label_name(component)) or _meaningful(_label_name(target)) or "part"
                walk(target, [*names, name], here)
            return
        local = tool.GetShape_s(label)
        if local.IsNull() or not TopExp_Explorer(local, TopAbs_FACE).More():
            return  # sketches, axes and other construction geometry: not a part
        own = _meaningful(_label_name(label))
        leaves.append((names or [own or "part"], _label_entry(label), own, local, location))

    for label in free_labels:
        top = [] if tool.IsAssembly_s(label) else [_meaningful(_label_name(label)) or "part"]
        walk(label, top, TopLoc_Location())
    if len(leaves) < 2 or len(leaves) > MAX_PARTS:
        return None
    if all(not definition_name and set(names) == {"part"} for names, _, definition_name, *_ in leaves):
        return None  # nothing is named: a multi-body part, which the body-by-body comparison tells better

    # Paths must be unique to match parts by them: copies with no instance names of their own
    # ("Bolt", "Bolt") get "#2", "#3"... in the order the file lists them.
    seen: dict[str, int] = {}
    paths = []
    for names, *_ in leaves:
        path = "/".join(names)
        seen[path] = seen.get(path, 0) + 1
        paths.append(path if seen[path] == 1 else f"{path} #{seen[path]}")
    # The report's name for each: the leaf's own name, with parents added only where it's ambiguous.
    names_for = []
    for (names, *_), path in zip(leaves, paths):
        suffix = path[len("/".join(names)):]
        names_for.append([*names[:-1], names[-1] + suffix])
    short = [n[-1] for n in names_for]
    for depth in range(2, max(len(n) for n in names_for) + 1):
        counts: dict[str, int] = {}
        for s in short:
            counts[s] = counts.get(s, 0) + 1
        if all(c == 1 for c in counts.values()):
            break
        short = [" / ".join(n[-depth:]) if counts[s] > 1 else s for n, s in zip(names_for, short)]

    parts = []
    for (names, definition, definition_name, local, location), path, name in zip(leaves, paths, short):
        trsf = location.Transformation()
        parts.append(Part(path=path, name=name, definition=definition,
                          definition_name=definition_name or names[-1], shape=local.Moved(location),
                          local=local, trsf=trsf))
    return parts


def _read_step(path: str) -> tuple[TopoDS_Shape, list[Part] | None, str | None]:
    """(the whole shape, its parts or None, the file's length unit). One read gives both: the
    assembly tree costs nothing extra over reading the shape alone."""
    from OCP.BRep import BRep_Builder
    from OCP.OCP.collections import Sequence_TDF_Label
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopoDS import TopoDS_Compound
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(False)
    reader.SetLayerMode(False)
    if reader.ReadFile(path) != IFSelect_RetDone:
        raise LoadError(f"failed to parse {path}: this STEP file looks incomplete or damaged — "
                        f"re-export it from your CAD app.")
    _silence_occ()
    doc = TDocStd_Document(TCollection_ExtendedString("theseus"))
    reader.Transfer(doc)
    lengths = Sequence_TCollection_AsciiString()
    reader.Reader().FileUnits(lengths, Sequence_TCollection_AsciiString(), Sequence_TCollection_AsciiString())
    file_unit = next((s.ToCString() for s in lengths), None)

    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    free = Sequence_TDF_Label()
    tool.GetFreeShapes(free)
    labels = list(free)
    if len(labels) == 1:
        shape = tool.GetShape_s(labels[0])
    else:
        shape = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(shape)
        for label in labels:
            builder.Add(shape, tool.GetShape_s(label))
    try:
        parts = _assembly_parts(tool, labels)
    except Exception:  # noqa: BLE001 — without the tree, the file is still compared as one shape
        parts = None
    return shape, parts, file_unit


def load_step(path: str, fmt: str, assume_units: str | None) -> Model:
    shape, parts, file_unit = _read_step(path)
    triangles = triangles_only(shape)
    if triangles is not None:
        import trimesh

        from theseus.formats.mesh import _orient_bodies

        mesh, bodies, _ = _orient_bodies(trimesh.Trimesh(*triangles))
        model = Model(path, fmt, "mesh", mesh=mesh, units_note=_units_note(file_unit), bodies=bodies,
                      mm_per_file_unit=_mm_per_unit(file_unit), declares_units=True)
        model.warnings.append("this STEP file holds triangles only (tessellated), so it's compared as a mesh")
        return model
    return Model(path, fmt, "brep", shape=shape, units_note=_units_note(file_unit),
                 mm_per_file_unit=_mm_per_unit(file_unit), declares_units=True, parts=parts)


def load_iges(path: str, fmt: str, assume_units: str | None) -> Model:
    reader = IGESControl_Reader()
    shape = _transfer(reader, path)
    try:
        file_unit = reader.IGESModel().GlobalSection().UnitName().ToCString()
    except Exception:  # noqa: BLE001 — a missing/odd global section only costs the note
        file_unit = None
    model = Model(path, fmt, "brep", shape=shape, units_note=_units_note(file_unit),
                  mm_per_file_unit=_mm_per_unit(file_unit), declares_units=True)
    if not shape.IsNull() and not _has(shape, TopAbs_SOLID) and _has(shape, TopAbs_FACE):
        sewn = sew_into_solids(shape)
        if sewn is not None:
            model.shape = sewn
        else:
            model.warnings.append("this IGES file stores surfaces, not a closed solid, so its volume can't be "
                                  "measured or compared")
    return model


def _has(shape: TopoDS_Shape, kind) -> bool:
    return TopExp_Explorer(shape, kind).More()


def sew_into_solids(shape: TopoDS_Shape) -> TopoDS_Shape | None:
    """IGES files usually store a part as loose trimmed surfaces, not a solid: sew them edge to edge
    (as a CAD import does) and close each watertight shell into a solid. Returns a compound of
    the solids, or None when the surfaces don't close up (a real surface model: no volume)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopoDS import TopoDS_Compound

    from theseus.metrics import bounding_box

    box = np.array(bounding_box(shape)).reshape(2, 3)
    diag = float(np.linalg.norm(box[1] - box[0])) or 1.0
    # Tight first: a loose tolerance could stitch a narrow slot shut.
    for tol in (diag * 1e-7, diag * 1e-6, diag * 1e-5):
        sewing = BRepBuilderAPI_Sewing(max(tol, 1e-7))
        exp = TopExp_Explorer(shape, TopAbs_FACE)
        while exp.More():
            sewing.Add(exp.Current())
            exp.Next()
        try:
            sewing.Perform()
        except Exception:  # noqa: BLE001 — unsewable surfaces stay surfaces
            return None
        sewn = sewing.SewedShape()
        shells, closed = [], True
        exp = TopExp_Explorer(sewn, TopAbs_SHELL)
        while exp.More():
            shell = TopoDS.Shell(exp.Current())
            exp.Next()
            closed &= bool(shell.Closed())
            shells.append(shell)
        # Every face must have ended up in a closed shell; otherwise try a looser tolerance.
        if not shells or not closed or TopExp_Explorer(sewn, TopAbs_FACE, TopAbs_SHELL).More():
            continue
        compound = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(compound)
        for shell in shells:
            solid = ShapeFix_Solid().SolidFromShell(shell)
            if solid.IsNull():
                return None
            builder.Add(compound, solid)
        return compound
    return None


def scale_shape(shape: TopoDS_Shape, factor: float) -> TopoDS_Shape:
    trsf = gp_Trsf()
    trsf.SetScale(gp_Pnt(0, 0, 0), factor)
    return BRepBuilderAPI_Transform(shape, trsf, True).Shape()


def load_brep(path: str, fmt: str, assume_units: str | None) -> Model:
    from theseus.formats.units import to_mm_factor

    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, path, BRep_Builder()):
        raise LoadError(f"failed to parse {path}: this BREP file looks incomplete or damaged — "
                        f"re-export it from your CAD app.")
    # .brep has no unit field at all — the numbers are whatever the writer used.
    units = assume_units or "mm"
    if units != "mm" and not shape.IsNull():
        shape = scale_shape(shape, to_mm_factor(units))
    note = "unitless format, assumed mm" if assume_units is None else f"unitless format, declared {units}"
    return Model(path, fmt, "brep", shape=shape, units_note=note, mm_per_file_unit=to_mm_factor(units))
