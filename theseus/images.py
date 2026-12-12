"""The images for one file's change: before, after, the difference, and a sheet of standard views.

All of a file's images share one camera (framing both versions), so they line up when shown
side by side. Markers on the difference image are numbered like the findings in the report.
"""

from __future__ import annotations

import os
import re

from theseus.diff import is_side_effect, report_order
from theseus.fmt import grouped
from theseus.diff.visual import REMOVED, diff_visual, start_booleans, union_bounds
from theseus.model import Model
from theseus.render import Camera, Marker, render_scene, render_views, reserved_right
from theseus.render.scene import default_deflection, model_layer
from theseus.viewer import MAX_TRIANGLES, triangle_count, write_viewer

MAX_MARKERS = 10  # matches the number of findings listed in the report


def _listed(precise: dict | None) -> list[dict]:
    """The findings the report's change list numbers, in its order (compare._primary): side
    effects and group summaries are not changes, so they get no number and no marker."""
    if not precise:
        return []
    findings = report_order(precise["findings"])
    return [f for f in findings if not is_side_effect(f) and f.get("kind") != "retrim"][:MAX_MARKERS]


COARSER = (4, 16, 64)  # how much coarser the 3D page's meshes may be drawn than the pictures


def _forget_mesh(model: Model) -> None:
    """Drop the model's triangles, so it can be meshed again more coarsely (OpenCascade keeps a
    finer mesh it already has)."""
    from OCP.BRepTools import BRepTools

    from theseus.mesh import assembly_bodies

    for body in ([b for b, _ in assembly_bodies(model)] if model.parts else [model.shape]):
        BRepTools.Clean_s(body)


def _within_viewer_budget(views: dict, models, deflection: float) -> dict | None:
    """The views, light enough for the 3D page. A big assembly's full-detail meshes are too heavy
    for a browser; then the models are drawn again, more coarsely, for the page alone (the pictures
    are already drawn). None if even the coarsest is too heavy."""
    if triangle_count(*views.values()) <= MAX_TRIANGLES:
        return views
    models = [m for m in models if m is not None and m.kind == "brep"]

    def drawn_from(layer):
        for model in models:
            geometry = model.cache.get(("layer", deflection))
            if geometry is not None and geometry[0] is layer.vertices:
                return model
        return None

    for factor in COARSER:
        for model in models:
            _forget_mesh(model)
        lighter = {}
        for name, layers in views.items():
            lighter[name] = []
            for layer in layers:
                model = drawn_from(layer)
                lighter[name].append(layer if model is None else
                                     model_layer(model, deflection * factor, colour=layer.colour, opacity=layer.opacity))
        if triangle_count(*lighter.values()) <= MAX_TRIANGLES:
            return lighter
    return None


def finding_markers(precise: dict | None) -> list[Marker]:
    """Numbered markers for the changes the report lists, with the same numbers, where they have a place."""
    return [Marker(tuple(f["at"]), str(i + 1)) for i, f in enumerate(_listed(precise)) if f.get("at")]


def numbered_findings(precise: dict | None) -> list[dict]:
    return [{"n": i + 1, "what": f.get("plain") or f["what"], "tech": f["what"],
             "at": [round(v, 3) + 0.0 for v in f["at"]] if f.get("at") else None}
            for i, f in enumerate(_listed(precise))]


_VOLUME_LABEL = re.compile(r"^(added|removed) \(([0-9.]+) mm³\)$")


def plain_legend(legend: list[tuple[tuple, str]]) -> list[tuple[tuple, str]]:
    """"added (4908.000 mm³)" becomes "added: 4,908 mm³", and an entry with no volume is dropped."""
    out = []
    for colour, label in legend:
        m = _VOLUME_LABEL.match(label)
        if m:
            volume = float(m.group(2))
            if round(volume, 1) == 0:
                continue
            label = f"{m.group(1)}: {grouped(volume, 0 if volume >= 100 else 1)} mm³"
        out.append((colour, label))
    return out


def render_file_images(old: Model | None, new: Model | None, precise: dict | None, out_dir: str,
                       title: str = "", views_sheet: bool = True, technical: bool = False,
                       viewer: bool = True) -> dict[str, str]:
    """Render whichever images apply into out_dir, plus an interactive viewer page.
    views_sheet=False skips the standard-views sheet (the slowest image); viewer=False skips the
    viewer page.
    Returns {"before"|"after"|"diff"|"views"|"viewer": file name}."""
    os.makedirs(out_dir, exist_ok=True)
    lo, hi = union_bounds(old, new)
    deflection = default_deflection(lo, hi)
    camera = Camera.fit(lo, hi)
    images = {}
    if old is not None and new is not None and not (precise and precise.get("motion")):
        start_booleans(old, new, precise)  # the cuts run in a child while before/after are drawn

    views = {}
    for name, model, label in (("before", old, "Before"), ("after", new, "After")):
        if model is not None:
            views[name] = [model_layer(model, deflection)]
            render_scene(views[name], os.path.join(out_dir, f"{name}.png"), camera, title=label)
            images[name] = f"{name}.png"
    legend = raw_legend = []

    if old is not None and new is not None:
        markers = finding_markers(precise)
        if precise and precise.get("motion"):
            markers = []  # the face-by-face findings of a moved part are just the move itself
            layers = [model_layer(old, deflection, colour=REMOVED, opacity=0.3), model_layer(new, deflection)]
            diff_title = "Mirrored" if precise["motion"].get("mirror") else "Moved"
            legend, scale_bar, detail = [(REMOVED, "before (ghost)"), ((0.78, 0.80, 0.84), "after")], None, None
        else:
            visual = diff_visual(old, new, precise)
            layers, legend, scale_bar, detail = visual.layers, visual.legend, visual.scale_bar, visual.detail
            diff_title = "Difference" if visual.mode != "identical" else "Identical"
        raw_legend, legend = legend, (legend if technical else plain_legend(legend))
        diff_camera = Camera.fit(lo, hi, reserve_right=reserved_right(scale_bar is not None, detail is not None))
        render_scene(layers, os.path.join(out_dir, "diff.png"), diff_camera, markers=markers,
                     scale_bar=scale_bar, title=diff_title, legend=legend, detail=detail)
        images["diff"] = "diff.png"
        views_path = os.path.join(out_dir, "views.png")
        if views_sheet:
            render_views(layers, views_path, lo, hi, markers=markers, legend=legend)
            images["views"] = "views.png"
        elif os.path.exists(views_path):
            os.remove(views_path)  # a reused folder mustn't keep a sheet of some earlier change
        views["diff"] = layers

    views = _within_viewer_budget(views, (old, new), deflection) if viewer else None
    if views is not None:
        findings = [] if precise and precise.get("motion") else numbered_findings(precise)
        write_viewer(os.path.join(out_dir, "viewer.html"), title or "theseus", views, (lo, hi), findings, legend,
                     technical=technical, technical_legend=raw_legend)
        images["viewer"] = "viewer.html"
    return images
