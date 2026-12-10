"""Format registry: the one place that knows which files theseus reads and how.

Every other module (CLI, GitHub Action, workflow path filter, tests) gets its list of
supported extensions from here, so adding a format is one entry in FORMATS.

Detection checks the file's content, not just its extension: PART.STEP, a STEP file saved as
.stp.bak, or a binary STL with a "solid" header all resolve correctly, and a non-CAD file
that happens to share an extension (a compiled .obj object file) is recognised as not CAD.
"""

from __future__ import annotations

import importlib
import os
import re
import struct
import zipfile
from dataclasses import dataclass
from typing import Callable

from theseus.formats.units import MM_PER_UNIT
from theseus.model import LoadError, Model


def _lazy(module: str, name: str) -> Callable[[str, str, str | None], Model]:
    """A loader that imports its module on first use, so that detecting a format (all the MCP
    server does in its own process) doesn't load the geometry kernel."""
    def load(path: str, fmt: str, assume_units: str | None) -> Model:
        return getattr(importlib.import_module(module), name)(path, fmt, assume_units)

    return load


_load_step = _lazy("theseus.formats.brep", "load_step")
_load_iges = _lazy("theseus.formats.brep", "load_iges")
_load_brep = _lazy("theseus.formats.brep", "load_brep")
_load_mesh = _lazy("theseus.formats.mesh", "load_mesh")

_HEAD_BYTES = 4096


def _sniff_step(path: str, head: bytes, size: int) -> bool:
    return head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"ISO-10303-21")


def _sniff_iges(path: str, head: bytes, size: int) -> bool:
    # Fixed 80-column records; column 73 holds the section letter, and a file opens with its
    # Start (S) section — or, when that's empty, the Global (G) section.
    first = head.split(b"\n", 1)[0].rstrip(b"\r")
    return len(first) >= 73 and first[72:73] in (b"S", b"G")


def _sniff_brep(path: str, head: bytes, size: int) -> bool:
    return b"DBRep_DrawableShape" in head or b"CASCADE Topology" in head


def _sniff_stl(path: str, head: bytes, size: int) -> bool:
    if size >= 84:
        (count,) = struct.unpack("<I", head[80:84]) if len(head) >= 84 else (None,)
        if count is not None and 84 + 50 * count == size:
            return True  # binary STL: the size check is exact, whatever the header says
    lowered = head.lstrip().lower()
    return lowered.startswith(b"solid") and b"facet" in lowered


def _sniff_3mf(path: str, head: bytes, size: int) -> bool:
    if not head.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(path) as z:
            return any(n.lower() == "3d/3dmodel.model" for n in z.namelist())
    except zipfile.BadZipFile:
        return False


def _sniff_obj(path: str, head: bytes, size: int) -> bool:
    return re.search(rb"^v[ \t]+[-+\d.]", head, re.MULTILINE) is not None


def _sniff_ply(path: str, head: bytes, size: int) -> bool:
    return head.startswith((b"ply\n", b"ply\r\n"))


def _sniff_off(path: str, head: bytes, size: int) -> bool:
    return re.match(rb"\s*[A-Z]{0,4}OFF\b", head) is not None


def _sniff_glb(path: str, head: bytes, size: int) -> bool:
    return head.startswith(b"glTF")


@dataclass(frozen=True)
class Format:
    name: str
    extensions: tuple[str, ...]
    kind: str  # "brep" | "mesh"
    loader: Callable[[str, str, str | None], Model]
    sniff: Callable[[str, bytes, int], bool]
    # The extension is also used by common non-CAD files, so require the content to match.
    ambiguous_extension: bool = False
    has_units: bool = False  # the file declares its own length unit
    # A header the format's standard requires every file to open with. A file with the extension
    # but without the header is refused with that reason, instead of handing it to the reader,
    # whose own error ("reader status IFSelect_RetFail") doesn't say what's wrong.
    required_header: str | None = None


FORMATS: tuple[Format, ...] = (
    Format("step", (".step", ".stp", ".p21"), "brep", _load_step, _sniff_step, has_units=True,
           required_header="ISO-10303-21"),
    Format("iges", (".iges", ".igs"), "brep", _load_iges, _sniff_iges, has_units=True),
    Format("brep", (".brep", ".brp"), "brep", _load_brep, _sniff_brep),
    Format("stl", (".stl",), "mesh", _load_mesh, _sniff_stl),
    Format("3mf", (".3mf",), "mesh", _load_mesh, _sniff_3mf, has_units=True),
    Format("glb", (".glb",), "mesh", _load_mesh, _sniff_glb, has_units=True),
    Format("ply", (".ply",), "mesh", _load_mesh, _sniff_ply),
    Format("obj", (".obj",), "mesh", _load_mesh, _sniff_obj, ambiguous_extension=True),
    Format("off", (".off",), "mesh", _load_mesh, _sniff_off, ambiguous_extension=True),
)

_BY_EXTENSION = {ext: f for f in FORMATS for ext in f.extensions}


def extensions() -> tuple[str, ...]:
    """Every supported extension, lowercase, with the leading dot."""
    return tuple(_BY_EXTENSION)


def is_candidate(path: str) -> bool:
    """Cheap, name-only check for whether a path might be a CAD file (case-insensitive)."""
    return os.path.splitext(path)[1].lower() in _BY_EXTENSION


def paths_filter() -> list[str]:
    """GitHub Actions `paths:` globs for every extension. Those globs are case-sensitive, and
    CAD exports are often uppercase (PART.STEP from SolidWorks), so each letter becomes a
    character class: '**.[sS][tT][eE][pP]' matches .step, .STEP and .Step alike."""
    return ["**." + "".join(f"[{c}{c.upper()}]" if c.isalpha() else c for c in ext[1:]) for ext in extensions()]


def _read_head(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read(_HEAD_BYTES)


def _describe_start(head: bytes) -> str:
    """What a file opens with, short and safe to print: its first line if that's plain text."""
    first = head.lstrip(b"\xef\xbb\xbf \t\r\n").split(b"\n", 1)[0].rstrip(b"\r")
    if not first:
        return "the file is empty" if not head.strip() else "it starts with blank lines only"
    try:
        text = first.decode("ascii")
    except UnicodeDecodeError:
        return "it starts with binary data"
    if not text.isprintable():
        return "it starts with binary data"
    return f"it starts with {text[:40] + ('…' if len(text) > 40 else '')!r}"


# Native CAD files theseus can't read, and how to get a STEP file out of the app they come from.
NATIVE_FORMATS: dict[str, str] = {
    ".sldprt": "a SolidWorks part: File > Save As > STEP AP214",
    ".sldasm": "a SolidWorks assembly: File > Save As > STEP AP214",
    ".ipt": "an Autodesk Inventor part: File > Export > CAD Format > STEP",
    ".iam": "an Autodesk Inventor assembly: File > Export > CAD Format > STEP",
    ".f3d": "a Fusion archive: File > Export > choose STEP",
    ".f3z": "a Fusion archive: File > Export > choose STEP",
    ".catpart": "a CATIA part: File > Save As > STEP",
    ".catproduct": "a CATIA assembly: File > Save As > STEP",
    ".prt": "a Creo, NX or SolidWorks part: File > Save As (or Export) > STEP",
    ".asm": "a Creo or Solid Edge assembly: File > Save As (or Export) > STEP",
    ".par": "a Solid Edge part: File > Save As > STEP",
    ".dwg": "an AutoCAD drawing: export the 3D solid as STEP (the EXPORT command), or save a mesh as STL",
    ".dxf": "a CAD drawing exchange file: export the 3D solid as STEP or STL from your CAD app",
    ".skp": "a SketchUp model: File > Export > 3D Model > STL (or OBJ)",
    ".3dm": "a Rhino model: File > Export Selected > STEP",
}


def unreadable_reason(path: str) -> str:
    """Why theseus can't read this file, in plain words with a next step. Used when detect()
    found no format (and for a folder, which can't be one)."""
    if os.path.isdir(path):
        return f"{path} is a folder, not a file. Pass the CAD file itself."
    ext = os.path.splitext(path)[1].lower()
    if ext in NATIVE_FORMATS:
        return (f"{path} is {NATIVE_FORMATS[ext]}. theseus reads open formats, not native ones: "
                f"export it as STEP (or STL) and compare those.")
    try:
        head = _read_head(path)
    except OSError as e:
        return f"{path} can't be opened ({e.strerror or e})."
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):  # zip: local header, empty, spanned
        return (f"{path} is a zip archive, not a CAD file. Unzip it and compare the STEP, STL or "
                f"other CAD file inside.")
    supported = ", ".join(e.lstrip(".").upper() for e in extensions())
    return (f"{path} isn't a CAD format theseus reads ({_describe_start(head)}). "
            f"It reads {supported}; export your model as STEP or STL.")


def detect(path: str) -> Format | None:
    """Work out a file's format. Returns None if it isn't a CAD file theseus can read."""
    head = _read_head(path)
    size = os.path.getsize(path)

    by_ext = _BY_EXTENSION.get(os.path.splitext(path)[1].lower())
    if by_ext is not None and by_ext.sniff(path, head, size):
        return by_ext
    # The content says otherwise (or there's no recognised extension): trust the content.
    for fmt in FORMATS:
        if fmt is not by_ext and fmt.sniff(path, head, size):
            return fmt
    if by_ext is not None and not by_ext.ambiguous_extension:
        return by_ext  # unrecognisable content: let the reader produce the real parse error
    return None


def load_model(path: str, assume_units: str | None = None) -> Model:
    """Load any supported CAD file. `assume_units` declares the length unit of files that don't
    record one (STL/OBJ/PLY/OFF/BREP, a 3MF without a unit); files that do record one ignore it.

    Raises LoadError on unreadable, unrecognised, or empty files.
    """
    if assume_units is not None and assume_units not in MM_PER_UNIT:
        raise LoadError(f"unknown unit {assume_units!r} (expected one of {', '.join(MM_PER_UNIT)})")
    if os.path.isdir(path):
        raise LoadError(unreadable_reason(path))
    if not os.path.isfile(path):
        raise LoadError(f"{path}: no such file. Check the spelling and the folder.")

    fmt = detect(path)
    if fmt is None:
        raise LoadError(unreadable_reason(path))
    if fmt.required_header is not None:
        head = _read_head(path)
        if not fmt.sniff(path, head, os.path.getsize(path)):
            raise LoadError(f"{path} is not a {fmt.name.upper()} file: it doesn't open with the "
                            f"{fmt.required_header} header every {fmt.name.upper()} file has "
                            f"({_describe_start(head)}). Re-export it from your CAD app.")
    # Readers apply assume_units only when the file itself declares no unit (a 3MF may omit it).
    model = fmt.loader(path, fmt.name, assume_units)
    model.requested_units = assume_units

    if model.kind == "brep" and (model.shape is None or model.shape.IsNull()):
        # A successful read status only means the file parsed, not that it produced geometry.
        raise LoadError(f"{path} was read but holds no solid shapes. The file may be incomplete or "
                            f"damaged, or hold only sketches or surfaces. Re-export it as a solid.")
    return model
