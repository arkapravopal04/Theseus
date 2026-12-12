"""Load one CAD file and measure it in a child process, so a comparison can load both of its files
at once (theseus.analyze.analyze_pair). OpenCascade holds Python's lock while it reads, so threads
can't do this; a second process can.

Usage: python -m theseus._load_worker <file> <out dir> [units]

Writes <out dir>/shapes.bin (every shape, in OpenCascade's binary format, which reads back in a
fraction of the time a STEP file takes) and <out dir>/model.pickle (everything else: names,
placements, measurements). A failure to load is written there too, as the message to report.
"""

from __future__ import annotations

import os
import pickle
import sys

_FIELDS = ("path", "format", "kind", "units", "units_note", "mm_per_file_unit", "declares_units",
           "requested_units", "warnings")


def _trsf_rows(trsf) -> list[list[float]]:
    return [[trsf.Value(r, c) for c in range(1, 5)] for r in range(1, 4)]


def _trsf(rows):
    from OCP.gp import gp_Trsf

    trsf = gp_Trsf()
    trsf.SetValues(*rows[0], *rows[1], *rows[2])
    return trsf


def save(model, out_dir: str) -> None:
    """Write a loaded B-rep model to out_dir. Shapes go in one file, so the copies of a definition
    still share it when read back."""
    from OCP.BinTools import BinTools
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    builder.Add(compound, model.shape)
    for part in model.parts or []:
        builder.Add(compound, part.local)
    BinTools.Write_s(compound, os.path.join(out_dir, "shapes.bin"))
    data = {"fields": {k: getattr(model, k) for k in _FIELDS},
            "parts": None if model.parts is None else [
                (p.path, p.name, p.definition, p.definition_name, _trsf_rows(p.trsf)) for p in model.parts],
            "cache": {k: v for k, v in model.cache.items() if isinstance(k, tuple) and k[0] == "definition"},
            "metrics": model.cache.get("metrics")}
    with open(os.path.join(out_dir, "model.pickle"), "wb") as f:
        pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)


def read(out_dir: str):
    """The model save() wrote (raising LoadError with the child's message if it failed to load)."""
    from OCP.BinTools import BinTools
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS_Iterator, TopoDS_Shape

    from theseus.model import LoadError, Model, Part

    with open(os.path.join(out_dir, "model.pickle"), "rb") as f:
        data = pickle.load(f)  # noqa: S301 — written by our own child process, in our own temp folder
    if "error" in data:
        raise LoadError(data["error"])
    compound = TopoDS_Shape()
    BinTools.Read_s(compound, os.path.join(out_dir, "shapes.bin"))
    shapes = []
    it = TopoDS_Iterator(compound)
    while it.More():
        shapes.append(it.Value())
        it.Next()
    model = Model(shape=shapes[0], **data["fields"])
    if data["parts"] is not None:
        model.parts = []
        for (path, name, definition, definition_name, rows), local in zip(data["parts"], shapes[1:]):
            trsf = _trsf(rows)
            model.parts.append(Part(path=path, name=name, definition=definition, definition_name=definition_name,
                                    shape=local.Moved(TopLoc_Location(trsf)), local=local, trsf=trsf))
    model.cache.update(data["cache"])
    if data["metrics"] is not None:
        model.cache["metrics"] = data["metrics"]
    return model


def main(argv: list[str]) -> int:
    path, out_dir = argv[0], argv[1]
    units = argv[2] if len(argv) > 2 else None
    from theseus.formats import load_model
    from theseus.metrics import compute_metrics
    from theseus.model import LoadError

    try:
        model = load_model(path, units)
    except LoadError as e:
        with open(os.path.join(out_dir, "model.pickle"), "wb") as f:
            pickle.dump({"error": str(e)}, f)
        return 0
    if model.kind != "brep":
        return 2  # meshes load fast; the parent loads them itself
    try:
        compute_metrics(model)  # measured here, in parallel with the other file
    except Exception:  # noqa: BLE001 — the parent measures it again and reports any problem
        pass
    save(model, out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
