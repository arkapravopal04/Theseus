"""Number formatting for reports: lengths in a unit that fits their size, and coordinates
with enough decimals to actually show a change."""

from __future__ import annotations

import math


def fmt_len(mm: float, signed: bool = False) -> str:
    """0.19 -> "0.190 mm", 0.002 -> "2.0 µm", 3e-7 -> "0.3 nm"... so a 2 µm change never
    prints as "0.000 mm"."""
    sign = "+" if signed else ""
    a = abs(mm)
    if a >= 0.1 or a == 0:
        return f"{mm:{sign}.3f} mm"
    if a >= 1e-4:
        return f"{mm * 1e3:{sign}.1f} µm"
    return f"{mm * 1e6:{sign}.1f} nm"


def decimals_for(delta: float, minimum: int = 3, maximum: int = 7) -> int:
    """Decimal places needed for two coordinates `delta` apart to print differently."""
    if delta <= 0:
        return minimum
    return max(minimum, min(maximum, math.ceil(-math.log10(delta)) + 1))


def fmt_point(p, decimals: int = 3) -> str:
    return "(" + ", ".join(f"{c:.{decimals}f}" for c in p) + ")"


# --- plain wording: numbers a person would write ---------------------------------------------


def num(value: float, step: float | None = None, decimals: int = 2) -> str:
    """A length or coordinate as a person writes it: 77.0000002 -> "77", 21.5 -> "21.5",
    4e-16 -> "0", never "-0". `step`: a change this number is shown next to, so 100 -> 100.01
    keeps the digits that show it (100.01, not 100). A change itself (a value about as big as
    its step) never prints as "0": 5e-7 with step 5e-7 -> "0.0000005"."""
    if step:
        decimals = max(decimals, decimals_for(abs(step), 0, 9))
    value = float(value)
    if not math.isfinite(value):
        return str(value)
    if step and value and abs(value) >= 0.5 * abs(step) and abs(value) < 0.5 * 10.0 ** -decimals:
        decimals = min(15, math.ceil(-math.log10(abs(value))) + 1)
    if abs(value) < 0.5 * 10.0 ** -decimals:
        return "0"
    text = f"{value:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def grouped(value: float, decimals: int = 0) -> str:
    """Big quantities (volumes) with thousands separators: 121333.39 -> "121,333". A small one
    keeps three significant digits (0.0995 -> "0.0995"), so a real change never prints as "0"."""
    if 0 < abs(value) < 1:
        decimals = max(decimals, min(12, 2 - math.floor(math.log10(abs(value)))))
    if abs(value) < 0.5 * 10.0 ** -decimals:
        return "0"
    text = f"{value:,.{decimals}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def plain_len(mm: float, signed: bool = False) -> str:
    """A length in mm only, rounded to what matters: "2 mm", "0.05 mm", "+1.5 mm",
    "under 0.001 mm" (never µm or nm in plain text)."""
    a = abs(mm)
    if 0 < a < 0.0005:
        return "under 0.001 mm"
    decimals = 2 if a >= 0.1 or a == 0 else min(3, max(2, decimals_for(a, 0, 3)))
    text = num(a, decimals=decimals)
    if signed and text != "0":
        text = ("+" if mm > 0 else "-") + text
    return f"{text} mm"


def plain_point(p, step: float | None = None) -> str:
    """'(50, 25)' or '(98.18, 48.18, 10)'."""
    return "(" + ", ".join(num(c, step) for c in p) + ")"


# A volume change bigger than this is almost always a unit mix-up, not an edit: every surface
# (CLI, reports, CI, MCP) shows it as VOLUME_PERCENT_CAP_TEXT instead of a number.
VOLUME_PERCENT_CAP = 1000.0
VOLUME_PERCENT_CAP_TEXT = f"over {VOLUME_PERCENT_CAP:g}%"
MAX_PERCENT = VOLUME_PERCENT_CAP  # old name


def percent(delta: float, base: float) -> str:
    """'+4.0%', '-0.04%', '-99.99%', 'over 1000%' ('n/a' without a base)."""
    if not base:
        return "n/a"
    p = delta / abs(base) * 100.0
    if abs(p) > VOLUME_PERCENT_CAP:
        return VOLUME_PERCENT_CAP_TEXT
    a = abs(p)
    decimals = 0 if a >= 10 else 1 if a >= 0.1 else max(1, decimals_for(a, 1, 4) - 1)
    text = f"{a:.{decimals}f}"
    while float(text) == 100 and a != 100 and decimals < 4:  # 8,000 -> 1 is -99.99%, not "nothing left"
        decimals += 1
        text = f"{a:.{decimals}f}"
    if float(text) == 0:
        return "0%"
    return ("+" if p > 0 else "-") + text + "%"
