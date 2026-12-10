"""Render CAD geometry to PNG images, headless, in a CAD-like style.

The drawing code lives in theseus.render.compose; it is loaded on first use, so importing
theseus.render.display (the backend probe) or theseus.render.scene never pulls in matplotlib,
pyplot or OCP.
"""

from __future__ import annotations

import importlib

__all__ = ["Camera", "Layer", "Marker", "ScaleBar", "draw", "render_preview", "render_scene", "render_views",
           "reserved_right"]


def __getattr__(name: str):
    if name in __all__:
        return getattr(importlib.import_module("theseus.render.compose"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
