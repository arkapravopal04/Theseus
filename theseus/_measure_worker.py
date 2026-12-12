"""Measure an assembly's part definitions on every core (theseus.metrics._assembly_metrics).
OpenCascade holds Python's lock while it integrates, so threads can't share this work; child
processes can. Each child gets a batch of definitions in OpenCascade's binary format and sends
back their measurements.

Usage: python -m theseus._measure_worker <shapes.bin> <out.pickle>
"""

from __future__ import annotations

import os
import pickle
import subprocess
import sys
import tempfile
import time

PARALLEL_MEASURE_MIN = 12  # definitions; below this, starting the children costs more than it saves
PARALLEL_MEASURE_MIN_FACES = 4000  # nor with fewer faces than this in all: a few seconds' work
MEASURE_TIMEOUT_S = 900


def _shapes_of(compound) -> list:
    from OCP.TopoDS import TopoDS_Iterator

    shapes, it = [], TopoDS_Iterator(compound)
    while it.More():
        shapes.append(it.Value())
        it.Next()
    return shapes


def _write(shapes: list, path: str) -> None:
    from OCP.BinTools import BinTools, BinTools_FormatVersion
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    for shape in shapes:
        builder.Add(compound, shape)
    # No triangles: each child meshes what it needs, exactly as measuring here would.
    BinTools.Write_s(compound, path, False, False, BinTools_FormatVersion.BinTools_FormatVersion_CURRENT)


def _batches(shapes: list, count: int) -> list[list[int]]:
    """Indices of `shapes` in `count` batches of about equal work (judged by face count),
    biggest first so no batch ends up with two giants."""
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer

    def faces(shape) -> int:
        exp, n = TopExp_Explorer(shape, TopAbs_FACE), 0
        while exp.More():
            n += 1
            exp.Next()
        return n

    work = sorted(((faces(s) + 1, i) for i, s in enumerate(shapes)), reverse=True)
    batches: list[list[int]] = [[] for _ in range(count)]
    loads = [0] * count
    for weight, i in work:
        k = loads.index(min(loads))
        batches[k].append(i)
        loads[k] += weight
    return [b for b in batches if b]


def measure_in_parallel(shapes: list, workers: int | None = None) -> list[dict | None]:
    """theseus.metrics._definition_metrics of each shape, measured in child processes. An entry is
    None where its child failed; the caller measures those itself."""
    import theseus

    if workers is None:
        workers = max(2, min(8, (os.cpu_count() or 4) - 2))  # leave the machine some room
    results: list[dict | None] = [None] * len(shapes)
    env = dict(os.environ)
    parent = os.path.dirname(os.path.dirname(os.path.abspath(theseus.__file__)))
    env["PYTHONPATH"] = os.pathsep.join(p for p in (parent, env.get("PYTHONPATH")) if p)
    with tempfile.TemporaryDirectory(prefix="theseus-measure-") as tmp:
        running = []
        try:
            for k, batch in enumerate(_batches(shapes, min(workers, len(shapes)))):
                src, out = os.path.join(tmp, f"{k}.bin"), os.path.join(tmp, f"{k}.pickle")
                _write([shapes[i] for i in batch], src)
                proc = subprocess.Popen([sys.executable, "-m", "theseus._measure_worker", src, out], env=env,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                running.append((proc, batch, out))
            deadline = time.monotonic() + MEASURE_TIMEOUT_S
            for proc, batch, out in running:
                try:
                    if proc.wait(timeout=max(1.0, deadline - time.monotonic())) != 0:
                        continue
                    with open(out, "rb") as f:
                        measured = pickle.load(f)  # noqa: S301 — written by our own child, in our own temp folder
                except Exception:  # noqa: BLE001 — a hung or broken child: its batch is measured here instead
                    continue
                for i, metrics in zip(batch, measured):
                    results[i] = metrics
        finally:
            for proc, _, _ in running:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
    return results


def main(argv: list[str]) -> int:
    from OCP.BinTools import BinTools
    from OCP.TopoDS import TopoDS_Shape

    from theseus.metrics import _definition_metrics

    compound = TopoDS_Shape()
    BinTools.Read_s(compound, argv[0])
    measured = [_definition_metrics(shape) for shape in _shapes_of(compound)]
    with open(argv[1], "wb") as f:
        pickle.dump(measured, f, protocol=pickle.HIGHEST_PROTOCOL)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
