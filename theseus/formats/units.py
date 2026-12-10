"""Length units: the user-facing names --units accepts, and their size in millimetres."""

from __future__ import annotations

from theseus.model import LoadError

MM_PER_UNIT = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "ft": 304.8, "um": 0.001}

# Plain-English name of each unit, for messages ("its numbers look like inches"). The one table:
# compare.py and analyze.py both use it.
UNIT_WORDS = {"mm": "millimetres", "cm": "centimetres", "m": "metres", "in": "inches", "ft": "feet", "um": "microns"}

# Every spelling of a unit seen in files and notes (trimesh's 3MF/glTF metadata, units notes),
# mapped onto our short names.
UNIT_ALIASES = {
    "millimeter": "mm", "millimeters": "mm", "millimetre": "mm", "millimetres": "mm", "mm": "mm",
    "centimeter": "cm", "centimeters": "cm", "centimetre": "cm", "centimetres": "cm", "cm": "cm",
    "meter": "m", "meters": "m", "metre": "m", "metres": "m", "m": "m",
    "inch": "in", "inches": "in", "in": "in",
    "foot": "ft", "feet": "ft", "ft": "ft",
    "micron": "um", "microns": "um", "micrometer": "um", "micrometers": "um", "micrometre": "um",
    "micrometres": "um", "um": "um",
}


def unit_word(units: str | None, default: str = "millimetres") -> str:
    """"in" -> "inches"; an unknown or missing unit gives `default`."""
    return UNIT_WORDS.get(short_unit_name(units) or "", default)


def short_unit_name(name: str | None) -> str | None:
    """Any spelling of a unit ("Millimetre", "inches", "mm") as our short name, or None."""
    if not name:
        return None
    return UNIT_ALIASES.get(name.strip().lower())


def to_mm_factor(units: str) -> float:
    try:
        return MM_PER_UNIT[units]
    except KeyError:
        raise LoadError(f"unknown unit {units!r} (expected one of {', '.join(MM_PER_UNIT)})") from None


def from_trimesh_name(name: str | None) -> str | None:
    return short_unit_name(name)
