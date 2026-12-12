"""The interactive 3D viewer page: its embedded geometry, and (when a browser is available) that it works."""

import base64
import json
import os
import re
import shutil
import subprocess
import urllib.request

import numpy as np
import pytest

from theseus.images import render_file_images
from theseus.load import load_model
from theseus.render.scene import model_layer
from theseus.viewer import write_viewer

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
CHECK_SCRIPT = os.path.join(os.path.dirname(__file__), "viewer_check.js")


def _data(page: str) -> dict:
    return json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1))


def test_embedded_geometry_round_trips(tmp_path):
    layer = model_layer(load_model(os.path.join(FIXTURES, "bracket_fillets.step")))
    out = tmp_path / "viewer.html"
    write_viewer(str(out), "bracket.step", {"after": [layer]}, (layer.vertices.min(0), layer.vertices.max(0)), [], [])
    page = out.read_text(encoding="utf-8")
    data = _data(page)
    decoded = np.frombuffer(base64.b64decode(data["views"]["after"][0]["positions"]), dtype=np.float32).reshape(-1, 3)
    assert np.allclose(decoded, layer.vertices, atol=1e-4)
    faces = np.frombuffer(base64.b64decode(data["views"]["after"][0]["indices"]), dtype=np.uint32).reshape(-1, 3)
    assert (faces == layer.faces).all()
    assert "data:text/javascript;base64," in page and "cdn.jsdelivr" not in page  # three.js built in: works offline


def test_markup_in_names_cannot_break_out_of_the_page(tmp_path):
    layer = model_layer(load_model(os.path.join(FIXTURES, "cube20.step")))
    out = tmp_path / "viewer.html"
    nasty = "</script><script>alert(1)</script>.step"
    write_viewer(str(out), nasty, {"after": [layer]}, ((0, 0, 0), (20, 20, 20)),
                 [{"n": 1, "what": nasty, "at": None}], [])
    page = out.read_text(encoding="utf-8")
    assert "<script>alert(1)" not in page
    assert _data(page)["title"] == nasty


def test_images_include_a_viewer_with_numbered_findings(tmp_path):
    from theseus.analyze import analyze_models

    old = load_model(os.path.join(FIXTURES, "cube20.step"))
    new = load_model(os.path.join(FIXTURES, "bracket_fillets.step"))
    files = render_file_images(old, new, analyze_models(old, new)["precise"], str(tmp_path), title="part.step")
    assert files["viewer"] == "viewer.html"
    data = _data((tmp_path / "viewer.html").read_text(encoding="utf-8"))
    assert set(data["views"]) == {"before", "after", "diff"}
    assert [f["n"] for f in data["findings"]] == list(range(1, len(data["findings"]) + 1))


def test_viewer_works_in_a_browser(tmp_path):
    """Load the page from a file in Chromium with the network blocked, switch views, cut a section,
    jump to a finding and measure."""
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    if subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode:
        pytest.skip("playwright isn't installed")

    from theseus.analyze import analyze_models

    old = load_model(os.path.join(FIXTURES, "cube20.step"))
    new = load_model(os.path.join(FIXTURES, "bracket_fillets.step"))
    render_file_images(old, new, analyze_models(old, new)["precise"], str(tmp_path), title="part.step")
    proc = subprocess.run(["node", CHECK_SCRIPT, str(tmp_path / "viewer.html"), str(tmp_path / "shot")],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["errors"] == [] and result["fetched"] == []
    assert result["views"] == ["Before", "After", "Overlay", "Difference"]
    assert result["findings"] >= 1
    assert result["measured"].endswith(")") and "mm" in result["measured"]


def test_markers_match_the_numbered_change_list_and_skip_side_effects():
    from theseus.images import finding_markers, numbered_findings

    precise = {"findings": [
        {"what": "plane moved", "plain": "wall moved", "magnitude_mm": 2.0, "at": [1.0, 2.0, 3.0]},
        {"what": "vertices moved", "plain": "corners moved", "magnitude_mm": 3.0, "at": [4.0, 4.0, 4.0],
         "side_effect": True},
        {"what": "4 faces re-trimmed", "kind": "retrim", "magnitude_mm": 0.5, "at": [0.0, 0.0, 0.0]},
    ]}
    assert [m.label for m in finding_markers(precise)] == ["1"]
    assert [f["n"] for f in numbered_findings(precise)] == [1]
    assert numbered_findings(precise)[0]["what"] == "wall moved"


def test_legend_is_rounded_and_drops_an_empty_volume():
    from theseus.images import plain_legend

    legend = [((1, 0, 0), "added (4908.000 mm³)"), ((0, 1, 0), "removed (0.000 mm³)"), ((0, 0, 1), "other")]
    assert [label for _, label in plain_legend(legend)] == ["added: 4,908 mm³", "other"]


def test_viewer_can_switch_to_technical_wording(tmp_path):
    from theseus.viewer import use_technical_wording

    path = str(tmp_path / "v.html")
    write_viewer(path, "x", {}, ((0, 0, 0), (1e-16, 1, 1.97740637573)), [], [])
    page = open(path, encoding="utf-8").read()
    assert '"technical": false' in page and "e-16" not in page and "<title>x — 3D view</title>" in page
    use_technical_wording(path)
    assert '"technical": true' in open(path, encoding="utf-8").read()


def test_a_comparison_too_heavy_for_the_page_is_shown_coarser(tmp_path, monkeypatch):
    """A big assembly's full-detail meshes outweigh what a browser opens comfortably: the 3D page
    gets coarser meshes rather than going missing."""
    import theseus.images as images
    from theseus.analyze import analyze_models

    old = load_model(os.path.join(FIXTURES, "bracket_fillets.step"))
    new = load_model(os.path.join(FIXTURES, "bracket_fillets.step"))
    full = len(model_layer(new).faces)
    monkeypatch.setattr(images, "MAX_TRIANGLES", int(full * 2.5))  # three views of the full mesh don't fit
    files = render_file_images(old, new, analyze_models(old, new)["precise"], str(tmp_path), title="part.step")
    assert files["viewer"] == "viewer.html"
    data = _data((tmp_path / "viewer.html").read_text(encoding="utf-8"))
    count = sum(len(base64.b64decode(layer["indices"])) // 12 for layers in data["views"].values() for layer in layers)
    assert 0 < count <= full * 2.5
