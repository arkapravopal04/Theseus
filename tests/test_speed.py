"""Cheap guards for the speed work: light entry points must not pull in the render stack."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

HEAVY = ("matplotlib", "vtkmodules", "theseus.render.compose", "theseus.diff.visual")


def _loaded(code: str) -> set[str]:
    out = subprocess.run([sys.executable, "-c", code + "\nimport sys,json\n"
                          f"print(json.dumps([m for m in {HEAVY!r} if m in sys.modules]))"],
                         capture_output=True, text=True, timeout=120, check=True).stdout
    return set(json.loads(out.strip().splitlines()[-1]))


@pytest.mark.parametrize("code", [
    "import theseus.textconv",
    "import theseus._boolean_worker",
    "import theseus._worker",
    "import theseus.analyze",
    "from theseus.render import display",
])
def test_light_modules_skip_the_render_stack(code):
    assert _loaded(code) == set()


def test_cut_module_is_light_and_still_importable_from_visual():
    assert _loaded("import theseus._cut") == set()
    from theseus._cut import brep_cut
    from theseus.diff.visual import _brep_cut

    assert _brep_cut is brep_cut


def test_render_package_loads_lazily():
    import theseus.render as render

    assert render.Camera.__name__ == "Camera"
    assert callable(render.render_scene)
    with pytest.raises(AttributeError):
        render.nope


def test_display_verdict_is_cached(tmp_path, monkeypatch):
    from theseus.render import display

    monkeypatch.setattr(display, "_cache_file", lambda: str(tmp_path / "p.json"))
    calls = []
    monkeypatch.setattr(display, "_probe_vtk", lambda: calls.append(1) or True)
    assert display._vtk_works() is True
    assert display._vtk_works() is True
    assert len(calls) == 1
