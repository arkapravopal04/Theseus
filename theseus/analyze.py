"""Everything the report needs about one file's change: metrics for each version and the
precise geometric comparison between them.

The CLI calls analyze_models() in-process; the GitHub Action calls analyze_pair() inside a
child process (theseus.isolate), where a crash or hang in the geometry kernel can't take the
whole run down. The result is plain JSON-serialisable data either way.
"""

from __future__ import annotations

import os

import numpy as np

from theseus.diff import precise_diff
from theseus.diff.motion import detect_motion
from theseus.formats import detect
from theseus.formats.units import UNIT_WORDS
from theseus.load import LoadError, load_model
from theseus.metrics import compute_metrics
from theseus.model import Model


def _try_alignment(old: Model, new: Model, result: dict, models: dict | None) -> None:
    """If the part was moved or mirrored as well as edited, report the edit: replace the
    comparison, and the old version's metrics and model, with their lined-up equivalents."""
    from theseus.diff.align import compare_aligned

    aligned = compare_aligned(old, new, len(result["precise"]["findings"]), result["precise"]["max_deviation_mm"])
    if aligned is None:
        return
    moved, precise, alignment = aligned
    if precise.identical:
        # Only a move after all, one a little too rough for detect_motion's exact fit.
        result["precise"]["motion"] = alignment.to_dict()
        _drop_world_findings(result["precise"])
        return
    result["precise"] = {**precise.to_dict(), "motion": None, "alignment": alignment.to_dict()}
    result["old"] = compute_metrics(moved)
    if models is not None:
        models["old"] = moved


def _drop_world_findings(precise: dict) -> None:
    """The part only moved (or was mirrored), verified exactly: relative to the lined-up shape
    nothing changed, so the face-by-face differences in world coordinates are the move itself,
    not findings. The motion dict is the one finding."""
    precise["findings"] = []
    precise["max_deviation_mm"] = 0.0


# Linear scales that mean "same part, different length unit" rather than a real resize.
_UNIT_SCALE_REL = 1e-3


def _dims(metrics: dict) -> np.ndarray:
    b = metrics["bbox"]
    return np.array([b[3] - b[0], b[4] - b[1], b[5] - b[2]], dtype=float)


def _units_warning(old: Model, new: Model, old_m: dict, new_m: dict) -> dict | None:
    """The two versions are the same shape at a length-unit ratio apart (25.4, 10, 1000, ...):
    almost always one file's numbers were saved or read in the wrong unit, not a real resize."""
    from theseus.formats.units import MM_PER_UNIT

    d_old, d_new = _dims(old_m), _dims(new_m)
    if not (d_old.max() > 0 and d_new.max() > 0):
        return None
    big = max(d_old.max(), d_new.max())
    axes = (d_old > big * 1e-6) & (d_new > big * 1e-6)
    if not axes.any() or ((d_old > big * 1e-6) != (d_new > big * 1e-6)).any():
        return None
    ratios = d_new[axes] / d_old[axes]
    scale = float(np.exp(np.log(ratios).mean()))
    if not np.allclose(ratios, scale, rtol=_UNIT_SCALE_REL) or abs(scale - 1.0) < 0.5:
        return None
    v_old, v_new = old_m.get("volume_mm3"), new_m.get("volume_mm3")
    if v_old and v_new and abs(v_new / v_old / scale ** 3 - 1.0) > 10 * _UNIT_SCALE_REL:
        return None
    # Which unit would the smaller file have to be in for the two to agree?
    grow = scale if scale > 1 else 1 / scale
    smaller, side = (old, "old") if scale > 1 else (new, "new")
    here = smaller.mm_per_file_unit or 1.0
    pairs = [(a, ma / mb) for a, ma in MM_PER_UNIT.items() for b, mb in MM_PER_UNIT.items()
             if abs(ma / mb / grow - 1.0) < _UNIT_SCALE_REL and (mb == here or not any(
                 abs(mc / here / grow - 1.0) < _UNIT_SCALE_REL for mc in MM_PER_UNIT.values()))]
    if not pairs:
        return None
    suggest, nominal = pairs[0]
    shown = f"{nominal:g}"
    other = "new" if side == "old" else "old"
    word = UNIT_WORDS.get(suggest, suggest)
    if not smaller.declares_units:
        fix = (f"The {side} file ({smaller.format.upper()}) stores no unit and was read as millimetres; its numbers "
               f"look like {word}. Re-export it in millimetres, or compare with --units {suggest} "
               f"(applied to the {side} file only).")
    elif smaller.format in _OVERRIDABLE:
        fix = (f"The {side} file says its numbers are {UNIT_WORDS.get(_unit_of(smaller), 'millimetres')}, but they "
               f"look like {word}: re-export it in the right units, or compare with --units {suggest} to read it "
               f"as {word}.")
    else:
        fix = f"Check whether the {side} file's numbers are really {word}, and re-export it in the right units."
    return {
        "code": "units_mismatch",
        "message": (f"The {other} file is {shown} times the {side} one on every axis, which looks like the same part "
                    f"saved in different units, not a resize. {fix}"),
        "scale": float(nominal if scale > 1 else 1 / nominal),
        "measured_scale": scale,
        "suggest_units": suggest,
        "file": side,
    }


# Mesh formats whose declared unit --units may override, when the other file shows it is wrong.
_OVERRIDABLE = ("3mf", "glb")


def _unit_of(model: Model) -> str:
    from theseus.formats.units import MM_PER_UNIT

    return next((u for u, mm in MM_PER_UNIT.items() if abs(mm / model.mm_per_file_unit - 1.0) < 1e-9), "mm")


def _assembly_warning(old_m: dict | None, new_m: dict | None, precise: dict | None = None) -> dict | None:
    counts = [m["solid_count"] for m in (old_m, new_m) if m]
    # One body against none is a surface model (or an empty file), not an assembly.
    if not counts or max(counts) <= 1:
        return None
    old_n = old_m["solid_count"] if old_m else None
    new_n = new_m["solid_count"] if new_m else None
    if precise and precise.get("assembly"):
        return None  # compared part by part, by name: nothing to warn about
    if precise and precise.get("bodies"):
        message = ("These files hold more than one body. Bodies were matched by shape and position, since part "
                   "names aren't tracked yet: two identical bodies that swapped places read as unchanged.")
    else:
        message = ("These files hold more than one body (or a different number of bodies), and assembly support "
                   "is limited: part names and per-part moves are not tracked yet, so faces can be paired across "
                   "different parts; review each part on its own if a finding looks wrong.")
    return {
        "code": "assembly",
        "message": message,
        "old_bodies": old_n,
        "new_bodies": new_n,
    }


_UNSET = object()


def analysis_warnings(old: Model | None, new: Model | None, result: dict, units=_UNSET,
                      models: dict | None = None) -> list[dict]:
    """Structured warnings about the comparison as a whole (result["warnings"]); each is
    {"code": str, "message": str (one plain sentence, ending with the next step), ...data}:

      {"code": "units_mismatch", "message": ..., "scale": 25.4 (new size / old size, nominal),
       "measured_scale": 25.4000001, "suggest_units": "in" (what the smaller file's numbers look like),
       "file": "old" (which file that is)}
      {"code": "units_rescaled", "message": ..., "file": "old", "factor": 25.4}  (added by analyze_models:
       the comparison is of that file rescaled by factor)
      {"code": "assembly", "message": ..., "old_bodies": 2, "new_bodies": 3}  (None for a missing side)
      {"code": "glb_scale", "message": ..., "files": ["old", "new"], "largest_mm": 40000.0}
    """
    warnings = []
    if units is _UNSET:
        units = None
        if old and new and result["old"] and result["new"]:
            try:
                units = _units_warning(old, new, result["old"], result["new"])
            except Exception:  # noqa: BLE001 — a warning we can't work out is just not given
                units = None
    if units:
        warnings.append(units)
    if old and new:
        w = _assembly_warning(result["old"], result["new"], result.get("precise"))
        if w:
            warnings.append(w)
    w = _glb_scale_warning(models or {"old": old, "new": new}, {"old": result["old"], "new": result["new"]})
    if w:
        warnings.append(w)
    warnings.extend(_mesh_health_warnings({"old": old, "new": new}, {"old": result["old"], "new": result["new"]}))
    return warnings


def _boundary_edges(mesh) -> int:
    """Edges used by only one triangle: the rims of the gaps in an open mesh."""
    if mesh is None or not len(mesh.faces):
        return 0
    import trimesh

    return len(trimesh.grouping.group_rows(mesh.edges_sorted, require_count=1))


def _mesh_health_warnings(models: dict[str, Model | None], metrics: dict[str, dict | None]) -> list[dict]:
    """Meshes that aren't sound solids, which the numbers alone don't explain:
      {"code": "open_mesh", "message": ..., "file": "new", "open_bodies": 1, "closed_bodies": 0, "open_edges": 40}
        (not watertight: its volume can't be measured, so it reads n/a)
      {"code": "inside_out_mesh", "message": ..., "file": "new", "bodies": 1}
        (triangles faced inward; turned right way out before measuring)"""
    out = []
    for side in ("old", "new"):
        m, mm = models.get(side), metrics.get(side)
        if m is None or mm is None or m.kind != "mesh":
            continue
        if mm.get("open_bodies"):
            try:
                edges = _boundary_edges(m.mesh)
            except Exception:  # noqa: BLE001 — the count is a detail; the warning stands without it
                edges = 0
            gap = f": {edges:,} triangle edges border a gap" if edges else ""
            if mm.get("solid_count"):
                what = (f"{mm['open_bodies']} of its {mm['open_bodies'] + mm['solid_count']} bodies "
                        f"{'is' if mm['open_bodies'] == 1 else 'are'} not closed (not watertight{gap}), so "
                        f"{'that body is' if mm['open_bodies'] == 1 else 'those bodies are'} left out of the volume")
            else:
                what = f"isn't closed (not watertight{gap}), so its volume can't be measured"
            out.append({
                "code": "open_mesh",
                "message": (f"The {side} file's mesh {what}. It has holes or missing triangles: repair it, or "
                            "re-export it as a closed solid."),
                "file": side,
                "open_bodies": mm["open_bodies"],
                "closed_bodies": mm.get("solid_count", 0),
                "open_edges": edges,
            })
        flipped = sum(_flipped_count(w) for w in m.warnings)
        if flipped:
            out.append({
                "code": "inside_out_mesh",
                "message": (f"The {side} file's mesh was inside out ({'its' if flipped == 1 else str(flipped)} "
                            f"bod{'y' if flipped == 1 else 'ies'} had every triangle facing inward); theseus turned "
                            "it right way out before measuring. Some slicers and CAD apps reject such files: "
                            "fix the normals or re-export it."),
                "file": side,
                "bodies": flipped,
            })
    return out


def _flipped_count(warning: str) -> int:
    """How many bodies theseus.formats.mesh turned right way out, from its load warning."""
    from theseus.formats.mesh import INSIDE_OUT_SUFFIX

    if not warning.endswith(INSIDE_OUT_SUFFIX):
        return 0
    try:
        return int(warning.split(" ", 1)[0])
    except ValueError:
        return 0


def _per_body(old: Model, new: Model, result: dict) -> bool:
    """Several bodies: compare them body by body (see theseus.diff.motion.compare_bodies) instead
    of as one shape. True when that comparison replaced result["precise"]."""
    if max(result["old"]["solid_count"], result["new"]["solid_count"]) < 2:
        return False
    from theseus.diff.motion import compare_bodies

    try:
        bodies = compare_bodies(old, new)
    except Exception:  # noqa: BLE001 — the whole-file comparison still stands
        return False
    if bodies is None:
        return False
    if not bodies["floor_mm"]:
        bodies["floor_mm"], bodies["floor_note"] = result["precise"]["floor_mm"], result["precise"]["floor_note"]
    bodies["motion"] = None
    result["precise"] = bodies
    return True


def _compare_assembly(old: Model, new: Model, result: dict) -> bool:
    """Two assemblies: compare them part by part (see theseus.diff.assembly). True when that
    comparison is the result; False to fall back on comparing them as one shape each."""
    from theseus.diff import _sha256
    from theseus.diff.assembly import compare_assembly

    try:
        if _sha256(old.path) == _sha256(new.path):
            return False  # the usual "byte-for-byte identical", which is instant
        precise = compare_assembly(old, new)
    except Exception:  # noqa: BLE001 — the whole-file comparison still stands
        return False
    if precise is None:
        return False
    result["precise"] = precise
    return True


def _compare(old: Model, new: Model, result: dict, models: dict | None) -> None:
    # A quick first look decides what to compare: measuring every spline face of a part that
    # turns out to have moved takes minutes, all thrown away. Only what's reported is measured finely.
    exact = old.kind == new.kind == "brep"
    if exact and old.parts and new.parts and _compare_assembly(old, new, result):
        return
    try:
        result["precise"] = precise_diff(old, new, coarse=exact).to_dict()
    except Exception as e:  # noqa: BLE001 — the metrics diff still stands without it
        result["precise_error"] = f"precise comparison failed: {type(e).__name__}: {e}"
    if not result["precise"] or result["precise"]["method"] == "byte-identical":
        return
    first_look_differs = not result["precise"]["identical"]
    if first_look_differs:
        try:
            result["precise"]["motion"] = detect_motion(old, new, result["old"], result["new"])
        except Exception:  # noqa: BLE001 — not knowing it moved just means reporting it as changed
            result["precise"]["motion"] = None
        if result["precise"]["motion"]:
            _drop_world_findings(result["precise"])
            return
        if _per_body(old, new, result):
            return
        try:
            _try_alignment(old, new, result, models)
        except Exception:  # noqa: BLE001 — the unaligned comparison still stands
            pass
    if exact and "alignment" not in result["precise"]:
        try:
            result["precise"] = precise_diff(old, new).to_dict()
        except Exception as e:  # noqa: BLE001 — as above
            result["precise"], result["precise_error"] = None, f"precise comparison failed: {type(e).__name__}: {e}"
        else:
            if first_look_differs:
                result["precise"]["motion"] = None


def rescaled(model: Model, factor: float, note: str) -> Model:
    """A copy of the model scaled about the origin (as a unit conversion on load would be)."""
    import dataclasses

    if model.kind == "mesh":
        mesh = model.mesh.copy()
        mesh.apply_scale(factor)
        bodies = []
        for b in model.bodies:
            b = b.copy()
            b.apply_scale(factor)
            bodies.append(b)
        return dataclasses.replace(model, mesh=mesh, bodies=bodies, units_note=note, warnings=list(model.warnings),
                                   mm_per_file_unit=model.mm_per_file_unit * factor, cache={})
    from theseus.formats.brep import scale_shape

    return dataclasses.replace(model, shape=scale_shape(model.shape, factor), units_note=note, parts=None,
                               warnings=list(model.warnings), mm_per_file_unit=model.mm_per_file_unit * factor,
                               cache={})


def _size(model: Model) -> np.ndarray:
    if model.kind == "mesh":
        return np.ptp(model.mesh.bounds, axis=0)
    from theseus.metrics import bounding_box
    from theseus.model import part_of

    b = bounding_box(part_of(model.shape))
    return np.array([b[3] - b[0], b[4] - b[1], b[5] - b[2]])


def _ratio_is(small: Model, big: Model, factor: float) -> bool:
    """big is small scaled by factor on every axis."""
    a, b = _size(small), _size(big)
    if not (a > 0).all():
        return False
    return bool(np.allclose(b / a, factor, rtol=_UNIT_SCALE_REL))


def settle_requested_units(old: Model, new: Model) -> tuple[Model, Model]:
    """--units names the unit of the file that has none. Two cases need the other file to say which:
      - both files have no unit (two STLs) and are exactly that factor apart: the smaller one is the
        one in those units; the bigger one is already millimetres, so it's left as it was read.
      - a 3MF/GLB declares a unit but the other file shows it's wrong by exactly the --units factor:
        the user's --units wins for that file (and the units note says so)."""
    from theseus.formats.units import MM_PER_UNIT

    units = old.requested_units if old.requested_units == new.requested_units else None
    if not units or units not in MM_PER_UNIT or MM_PER_UNIT[units] == 1.0:
        return old, new
    f = MM_PER_UNIT[units]
    if not old.declares_units and not new.declares_units:
        for small, big, side in ((old, new, "new"), (new, old, "old")):
            if _ratio_is(small, big, f):
                undone = rescaled(big, 1 / f, f"unitless format, assumed mm (--units {units} applied to the other "
                                              f"file only: this one is already {f:g} times bigger)")
                return (old, undone) if side == "new" else (undone, new)
        return old, new
    for target, other, side in ((old, new, "old"), (new, old, "new")):
        if not target.declares_units or target.format not in _OVERRIDABLE:
            continue
        factor = f / target.mm_per_file_unit
        # Read as --units, the file would be `factor` times bigger: do it only when that's exactly
        # what the other file shows (other = target x factor). factor 1 means --units changes nothing.
        if abs(factor - 1.0) > 1e-9 and _ratio_is(target, other, factor):
            declared = _unit_of(target)
            fixed = rescaled(target, factor, f"file units: {units} (the file says {declared}; read as {units} "
                                             f"because of --units {units})")
            return (fixed, new) if side == "old" else (old, fixed)
    return old, new


def _rescale_for_units(w: dict, old: Model, new: Model) -> tuple[str, Model, float]:
    """Which file to rescale for the comparison after a units warning, and by how much: the one
    without a unit of its own if there is one, else the smaller one."""
    small, big = (old, new) if w["file"] == "old" else (new, old)
    factor = w["scale"] if w["file"] == "old" else 1 / w["scale"]  # small × factor = big
    if small.declares_units and not big.declares_units:
        return ("new" if w["file"] == "old" else "old"), big, 1 / factor
    return w["file"], small, factor


def _glb_scale_warning(models: dict[str, Model | None], metrics: dict[str, dict | None]) -> dict | None:
    """GLB is metres by definition. A desk-sized part exported with millimetre numbers reads 1000x
    too big (a 40 mm plate as 40 m); one exported in metres from a tiny part reads too small."""
    odd = []
    for side in ("old", "new"):
        m, mm = models.get(side), metrics.get(side)
        if m is None or mm is None or m.format != "glb":
            continue
        biggest = float(_dims(mm).max())
        if biggest > 10_000 or 0 < biggest < 1:
            odd.append((side, biggest))
    if not odd:
        return None
    side, biggest = odd[0]
    which = "both files are" if len(odd) == 2 else f"the {side} file is"
    size = f"{biggest / 1000:.3g} m" if biggest > 10_000 else f"{biggest:.3g} mm"
    return {
        "code": "glb_scale",
        "message": (f"{which[0].upper() + which[1:]} GLB, whose numbers are metres by the glTF standard, so the "
                    f"part is {size} across. If that's not its real size, the exporter wrote the wrong unit: "
                    "re-export it with the right scale (or as STEP or STL)."),
        "files": [s for s, _ in odd],
        "largest_mm": biggest,
    }


def analyze_models(old: Model | None, new: Model | None, models: dict | None = None) -> dict:
    """models: if given, models["old"] is replaced when the old version gets aligned to the new
    one (or models[side] when one is rescaled for a units mismatch), so the pictures show the same
    comparison as the text.

    Result: {"old": metrics, "new": metrics, "precise": PreciseDiff.to_dict() + "motion"/"alignment",
    "precise_error": str | None, "warnings": [see analysis_warnings]}.

    precise["motion"], when the part only moved (shape verified identical once moved back), is
    theseus.diff.motion.rigid_motion()'s dict ({"kind": "translation" | "rotation", "translation",
    "rotation_deg", "angle_deg", "axis", "center", "com_shift"}) or {"kind": "mirror", "mirror": ...};
    precise["findings"] is then empty and max_deviation_mm 0: the motion is the one finding.
    precise["alignment"] (moved and edited) carries the same keys plus vertex/surface shares.
    precise["bodies"] (several bodies, compared body by body): see theseus.diff.motion.compare_bodies.

    After a units_mismatch warning the comparison is of the files with one rescaled to match (a
    "units_rescaled" warning says which and by how much); "old"/"new" stay the files as read."""
    if old and new:
        old, new = settle_requested_units(old, new)
        if models is not None:
            models["old"], models["new"] = old, new
    result = {
        "old": compute_metrics(old) if old else None,
        "new": compute_metrics(new) if new else None,
        "precise": None,
        "precise_error": None,
        "warnings": [],
    }
    units_w = None
    if old and new:
        try:
            units_w = _units_warning(old, new, result["old"], result["new"])
        except Exception:  # noqa: BLE001 — a warning we can't work out is just not given
            units_w = None
    rescale_w = None
    if units_w:
        side, model, factor = _rescale_for_units(units_w, old, new)
        word = UNIT_WORDS.get(units_w["suggest_units"], units_w["suggest_units"]) if side == units_w["file"] else \
            "millimetres"
        fixed = rescaled(model, factor, f"{model.units_note}; rescaled x{factor:g} for the comparison "
                                        f"(read as {word}: an assumption)")
        pair = {"old": old, "new": new, side: fixed}
        scaled = {"old": result["old"], "new": result["new"], side: compute_metrics(fixed), "precise": None,
                  "precise_error": None}
        # The compared pair: alignment (moved and edited) may replace pair["old"] with the lined-up
        # model, and the pictures must show that same comparison.
        _compare(pair["old"], pair["new"], scaled, pair)
        result["precise"], result["precise_error"] = scaled["precise"], scaled["precise_error"]
        if models is not None:
            models["old"], models["new"] = pair["old"], pair["new"]
        if (scaled["precise"] or {}).get("alignment") and side != "old":
            result["old"] = scaled["old"]  # the lined-up old version, still in its own units
        p = scaled["precise"]
        if p is None:
            outcome = "the comparison itself failed"
        elif p.get("motion"):
            outcome = "the shapes are the same, only moved"
        elif p["identical"]:
            outcome = "the shapes are the same"
        else:
            outcome = "the differences listed are what's left"
        rescale_w = {
            "code": "units_rescaled",
            "message": (f"Comparing after rescaling: the {side} file was scaled x{factor:g} (its numbers read as "
                        f"{word}, an assumption) to match the other; {outcome}."),
            "file": side,
            "factor": factor,
        }
    elif old and new:
        _compare(old, new, result, models)
    result["warnings"] = analysis_warnings(old, new, result, units_w, models)
    if rescale_w:
        result["warnings"].insert(1, rescale_w)
    return result


def _measure_now(model: Model, alone: bool = True) -> None:
    """Measure the model now. alone=False: the other file is being measured in a second process at
    the same time, so this one keeps to one core (more processes would only slow both down)."""
    from theseus.metrics import measuring_on_one_core

    try:
        if alone:
            compute_metrics(model)  # kept in model.cache for analyze_models
        else:
            with measuring_on_one_core():
                compute_metrics(model)
    except Exception:  # noqa: BLE001 — analyze_models measures it again and reports the problem
        pass


PARALLEL_LOAD_MIN_MB = 1.0  # below this a file loads in about the time a second process takes to start
_PARALLEL_FORMATS = ("step", "iges")


class _LoadAside:
    """Loads (and measures) a file in a child process (theseus._load_worker) while this one loads
    the other file. model() waits for it; None means load it here after all (the child failed,
    or it's a mesh, which loads fast anyway)."""

    def __init__(self, path: str, units: str | None):
        import subprocess
        import sys
        import tempfile

        import theseus

        self._tmp = tempfile.TemporaryDirectory(prefix="theseus-load-")
        env = dict(os.environ)
        parent = os.path.dirname(os.path.dirname(os.path.abspath(theseus.__file__)))
        env["PYTHONPATH"] = os.pathsep.join(p for p in (parent, env.get("PYTHONPATH")) if p)
        env["THESEUS_NO_PARALLEL_MEASURE"] = "1"  # this process measures the other file meanwhile
        cmd = [sys.executable, "-m", "theseus._load_worker", path, self._tmp.name] + ([units] if units else [])
        self._proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def model(self) -> Model | None:
        from theseus._load_worker import read

        try:
            if self._proc.wait() != 0 or not os.path.exists(os.path.join(self._tmp.name, "model.pickle")):
                return None
            return read(self._tmp.name)
        except LoadError:
            raise
        except Exception:  # noqa: BLE001 — loading it here gives the same answer, just later
            return None
        finally:
            self._tmp.cleanup()

    def close(self) -> None:
        if self._proc.poll() is None:
            self._proc.kill()
            self._proc.wait()
        self._tmp.cleanup()


def _load_aside(old_path: str | None, new_path: str | None, units: str | None) -> _LoadAside | None:
    """Start loading the old file in a child process, when both files are big exact-geometry files."""
    if not (old_path and new_path and os.path.isfile(old_path) and os.path.isfile(new_path)):
        return None
    if os.environ.get("THESEUS_NO_PARALLEL_LOAD"):
        return None
    fmt = detect(old_path)
    if fmt is None or fmt.name not in _PARALLEL_FORMATS or os.path.getsize(old_path) < PARALLEL_LOAD_MIN_MB * 1e6:
        return None
    try:
        return _LoadAside(old_path, units)
    except Exception:  # noqa: BLE001 — load both here, one after the other
        return None


def analyze_pair(old_path: str | None, new_path: str | None, units: str | None = None,
                 progress=None) -> tuple[dict, dict[str, Model | None]]:
    """Load whichever versions exist and analyze them. Load failures are reported per version
    in old_error/new_error; not_cad is set when no version present is CAD content at all.

    Returns (result, models): the models are for render_images, kept separate so a caller can
    save the result before drawing — pictures must never cost the text report.
    progress(stage): called with "loading" and then "comparing", so a timeout can say which was slow."""
    if progress:
        progress("loading")
    models: dict[str, Model | None] = {"old": None, "new": None}
    errors: dict[str, str | None] = {"old": None, "new": None}
    present = not_cad = 0
    aside = _load_aside(old_path, new_path, units)
    try:
        # The new file here while the old one loads in the child; then the old one, from the child.
        for side, path in (("new", new_path), ("old", old_path)):
            if path is None:
                continue
            present += 1
            try:
                if os.path.isfile(path) and detect(path) is None:
                    not_cad += 1
                    errors[side] = f"{path} is not a recognised CAD file"
                    continue
                if side == "old" and aside is not None:
                    models[side] = aside.model()
                    aside = None
                if models[side] is None:
                    models[side] = load_model(path, units)
                if side == "new" and old_path and models[side].kind == "brep":
                    _measure_now(models[side], alone=aside is None)  # while the child is busy with the old file
            except LoadError as e:
                errors[side] = str(e)
            except Exception as e:  # noqa: BLE001 — any loader bug should become one skipped file
                errors[side] = f"unexpected {type(e).__name__}: {e}"
    finally:
        if aside is not None:
            aside.close()

    if progress:
        progress("comparing")
    result = analyze_models(models["old"], models["new"], models)
    result.update(old_error=errors["old"], new_error=errors["new"], not_cad=bool(present) and not_cad == present,
                  images={}, images_error=None)
    return result, models


def render_images(result: dict, models: dict[str, Model | None], image_dir: str, title: str,
                  views_sheet: bool = True) -> None:
    """Draw the file's images into image_dir (see theseus.images), recording their names in
    result["images"] or why they couldn't be drawn in result["images_error"]."""
    if result["old_error"] or result["new_error"] or not (models["old"] or models["new"]):
        return
    try:
        from theseus.images import render_file_images

        result["images"] = render_file_images(models["old"], models["new"], result["precise"], image_dir, title=title,
                                              views_sheet=views_sheet)
    except Exception as e:  # noqa: BLE001 — the text report stands without pictures
        result["images_error"] = f"{type(e).__name__}: {e}"
