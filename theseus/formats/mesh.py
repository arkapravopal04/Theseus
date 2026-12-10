"""Triangle-mesh readers (STL, OBJ, PLY, OFF, 3MF, GLB) via trimesh.

Meshes are kept as meshes rather than converted to B-rep: volume and centre of mass come
straight from the divergence theorem over the triangles, which is exact for the mesh and
fast even for multi-million-triangle 3D-print files.
"""

from __future__ import annotations

import numpy as np
import trimesh

from theseus.formats.units import from_trimesh_name, to_mm_factor
from theseus.model import LoadError, Model

# Ends the load warning for bodies turned right way out (theseus.analyze counts them from it).
INSIDE_OUT_SUFFIX = " flipped to face outward"


def _orient_bodies(mesh: trimesh.Trimesh) -> tuple[trimesh.Trimesh, list[trimesh.Trimesh], int]:
    """Split into connected bodies and make every closed body face outward.

    An inside-out body (common from some exporters) has negative signed volume; left alone it
    would cancel out real material in the totals. Returns (mesh, bodies, flipped_count).
    """
    # repair=False: trimesh's default fills holes while splitting, which would invent material
    # and report a volume for a mesh that is really open.
    bodies = list(mesh.split(only_watertight=False, repair=False)) if len(mesh.faces) else []
    flipped = 0
    rewound = False
    for body in bodies:
        if not body.is_watertight:
            continue
        if not body.is_winding_consistent:
            trimesh.repair.fix_winding(body)
            rewound = True
        if body.volume < 0:
            body.invert()
            flipped += 1
    if flipped or rewound:
        mesh = trimesh.util.concatenate(bodies)
    return mesh, bodies, flipped


def _damage_reason(path: str, fmt: str) -> str:
    """Why a mesh file didn't parse, in plain words. The reader's own exception text is internal
    (a numpy index error, or an optional module it reached for while guessing a text encoding)
    and means nothing to the user, so it is never shown."""
    if fmt == "stl":
        import os
        import struct

        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(84)
        if size >= 84 and not head.lstrip().lower().startswith(b"solid"):
            (count,) = struct.unpack("<I", head[80:84])
            return (f"it isn't a text STL, and as a binary STL its header promises {count:,} triangles "
                    f"({84 + 50 * count:,} bytes) but the file is {size:,} bytes")
        return "its contents aren't valid STL (neither text nor binary)"
    return f"its contents aren't valid {fmt.upper()} data"


def load_mesh(path: str, fmt: str, assume_units: str | None) -> Model:
    try:
        loaded = trimesh.load(path, file_type=fmt, force="mesh")
    except Exception as e:  # noqa: BLE001 — trimesh raises a wide variety of parse errors
        raise LoadError(f"{path}: couldn't read this {fmt.upper()}: {_damage_reason(path, fmt)}. It looks "
                        f"incomplete or damaged; re-export it from your CAD app.") from e
    if not isinstance(loaded, trimesh.Trimesh) or len(loaded.faces) == 0:
        raise LoadError(f"{path} was read but holds no triangles. Re-export it with the solid selected.")

    file_units = from_trimesh_name(getattr(loaded, "units", None))
    if file_units is not None:
        units, note = file_units, f"file units: {file_units}" + ("" if file_units == "mm" else ", converted to mm")
    elif assume_units is not None:
        units, note = assume_units, f"unitless format, declared {assume_units}"
    else:
        units, note = "mm", "unitless format, assumed mm"
    if units != "mm":
        loaded.apply_scale(to_mm_factor(units))

    if not np.isfinite(loaded.vertices).all():
        raise LoadError(f"{path} has corrupt vertex coordinates (NaN or infinite). Re-export it from your CAD app.")

    mesh, bodies, flipped = _orient_bodies(loaded)
    model = Model(path, fmt, "mesh", mesh=mesh, units_note=note, bodies=bodies,
                  mm_per_file_unit=to_mm_factor(units), declares_units=file_units is not None)
    if flipped:
        model.warnings.append(f"{flipped} inside-out bod{'y' if flipped == 1 else 'ies'}{INSIDE_OUT_SUFFIX}")
    return model
