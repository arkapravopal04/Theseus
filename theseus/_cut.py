"""The boolean cut itself, kept free of matplotlib/trimesh/render imports so the isolated child
process (theseus._boolean_worker) starts fast."""

from __future__ import annotations


def brep_cut(a, b, fuzzy: float):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.OCP.collections import List_TopoDS_Shape

    args, tools = List_TopoDS_Shape(), List_TopoDS_Shape()
    args.Append(a)
    tools.Append(b)
    op = BRepAlgoAPI_Cut()
    op.SetArguments(args)
    op.SetTools(tools)
    op.SetFuzzyValue(fuzzy)
    op.SetRunParallel(True)
    op.Build()
    if not op.IsDone():
        raise RuntimeError("boolean operation failed")
    return op.Shape()
