"""Round-2 regressions for the MCP side: stale caches, expect honesty, wording."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from types import SimpleNamespace

import pytest

from theseus import agent
from theseus.engine import WarmEngine, file_stamp
from theseus.mcp_server import _box_stl

HERE = os.path.dirname(__file__)
TRUTH = os.path.join(HERE, "truth")
FIXTURES = os.path.join(HERE, "fixtures")


def truth(name: str) -> str:
    return os.path.join(TRUTH, name)


@pytest.fixture(scope="module")
def engine():
    eng = WarmEngine(default_timeout=120.0)
    yield eng
    eng.close()


# --- stale results ---------------------------------------------------------------------------


def _write_cube(path, size: int) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(_box_stl("cube", size))


def test_file_stamp_sees_content_with_same_size_and_mtime(tmp_path):
    p = tmp_path / "a.stl"
    _write_cube(p, 20)
    st = os.stat(p)
    before = file_stamp(str(p))
    _write_cube(p, 22)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert os.path.getsize(p) == st.st_size and os.stat(p).st_mtime_ns == st.st_mtime_ns
    assert file_stamp(str(p)) != before


def test_diff_never_served_stale_when_mtime_and_size_are_kept(engine, tmp_path):
    live, ref = tmp_path / "live.stl", tmp_path / "ref22.stl"
    _write_cube(live, 20)
    _write_cube(ref, 22)
    first, _ = engine.diff(str(live), str(ref))
    assert first["ok"] and first["verdict"] == "changed"
    st = os.stat(live)
    shutil.copyfile(ref, live)
    os.utime(live, ns=(st.st_atime_ns, st.st_mtime_ns))
    again, _ = engine.diff(str(live), str(ref))
    assert again["verdict"] == "identical", again["summary"]
    assert again["debug"]["analysis_cached"] is False


def test_render_cache_never_returns_another_pairs_pictures(tmp_path):
    eng = WarmEngine(default_timeout=300.0)
    try:
        out = str(tmp_path / "img")
        ab, _ = eng.render(truth("hole_d8.step"), truth("hole_d10.step"), out_dir=out)
        assert ab["ok"], ab
        cd, _ = eng.render(truth("plate.step"), truth("chamfer_corner_2.step"), out_dir=out)
        assert cd["ok"], cd
        again, _ = eng.render(truth("hole_d8.step"), truth("hole_d10.step"), out_dir=out)
        assert again["ok"] and not again["debug"].get("render_cached")  # the folder now holds C->D
        cached, _ = eng.render(truth("hole_d8.step"), truth("hole_d10.step"), out_dir=out)
        assert cached["debug"]["render_cached"] is True
    finally:
        eng.close()


# --- expect is never "no unexpected changes" when theseus can't tell ---------------------------


def test_whole_part_move_is_an_unexpected_change(engine):
    p, md = engine.diff(truth("hole_d8.step"), truth("hole_d8_moved.step"), expect=["hole at (50, 25) wider"])
    assert p["verdict"] == "moved"
    assert [c["feature"] for c in p["unexpected_changes"]] == ["position"]
    assert p["unexpected_changes"][0]["whole_part"] is True
    assert "No unexpected changes" not in md and "UNEXPECTED (1" in md
    ok, md = engine.diff(truth("hole_d8.step"), truth("hole_d8_moved.step"),
                         expect="part moved 10 mm in +X and 5 mm in +Y")
    assert ok["unexpected_changes"] == [] and "unmet_expectations" not in ok


def test_mirror_and_moved_plus_edited_are_checked(engine):
    p, _ = engine.diff(truth("chiral.step"), truth("chiral_mirrored.step"), expect=["fillet 3 to 5"])
    assert [c["feature"] for c in p["unexpected_changes"]] == ["mirror"]
    p, _ = engine.diff(truth("chiral.step"), truth("chiral_mirrored.step"), expect=["part mirrored"])
    assert p["unexpected_changes"] == []
    # turned as well as edited: the turn is a change of its own
    p, _ = engine.diff(truth("hole_d8.step"), truth("hole_d8_rot90z.step"), expect=["hole moved 20 mm in -Y"])
    assert [c.get("feature") for c in p["unexpected_changes"]] == ["position"]
    assert "rotated 90" in p["unexpected_changes"][0]["what"] and p["unexpected_changes"][0]["mm"] > 1
    p, _ = engine.diff(truth("hole_d8.step"), truth("hole_d8_rot90z.step"),
                       expect=["part rotated 90 degrees about Z", "hole moved 20 mm in -Y"])
    assert p["unexpected_changes"] == []


def test_failed_comparison_gives_null_not_empty():
    from theseus.analyze import analyze_pair

    old, new = truth("hole_d8.step"), truth("hole_d10.step")
    result, _ = analyze_pair(old, new)
    result["precise"], result["precise_error"] = None, "the exact comparison crashed"
    p, md = agent.diff_payload(old, new, result, expect=["hole wider"])
    assert p["unexpected_changes"] is None and "unmet_expectations" not in p
    assert any("couldn't check" in i for i in p["info"])
    assert "No unexpected changes" not in md and "COULDN'T CHECK" in md


def test_size_change_without_findings_counts_as_a_change():
    analysis = {"old": {"bbox": [0, 0, 0, 100, 50, 10], "volume_mm3": 50000.0},
                "new": {"bbox": [0, 0, 0, 102, 50, 10], "volume_mm3": 51000.0}}
    precise = {"findings": [], "floor_mm": 1e-7}
    extra = agent._whole_part_changes(analysis, precise, [], SimpleNamespace(status="changed", headline=""), 0.01)
    assert [c["feature"] for c in extra] == ["size"] and extra[0]["mm"] == 2
    unexpected, _ = agent.match_expectations(extra, "hole wider")
    assert unexpected == extra
    unexpected, unmet = agent.match_expectations(extra, "part 2 mm longer in X")
    assert unexpected == [] and unmet == []


@pytest.mark.parametrize("old,new,expect", [
    ("plate.step", "chamfer_corner_2.step", "chamfer 2 mm added at corner"),
    ("hole_d8.step", "blind_depth12.step", "hole now blind, 12 mm deep"),
])
def test_stated_size_is_matched_not_surface_shift(engine, old, new, expect):
    p, _ = engine.diff(truth(old), truth(new), expect=expect)
    assert p["unexpected_changes"] == [] and "unmet_expectations" not in p, p
    wrong, _ = engine.diff(truth(old), truth(new), expect=expect.replace("2 mm", "5 mm").replace("12 mm", "20 mm"))
    assert wrong["unexpected_changes"], wrong


def test_side_effect_rule_matches_the_cli():
    # A vertex summary that brep marks as NOT a side effect (the only evidence of a change) is a
    # change in the CLI's list, so it must be one in diff_cad's too.
    precise = {"floor_mm": 1e-7, "findings": [
        {"kind": "vertices", "what": "2 of 8 vertices moved", "plain": "2 corners moved", "magnitude_mm": 0.5,
         "side_effect": False},
        {"kind": "retrim", "what": "retrim", "magnitude_mm": 0.1, "side_effect": True}]}
    from theseus.compare import thresholds_for

    changes, side = agent._changes(precise, thresholds_for("engineering"), False)
    assert [c["what"] for c in changes] == ["2 corners moved"] and side == 1


# --- wording ---------------------------------------------------------------------------------


def test_change_lines_have_no_repeated_amount_suffix_and_percent_matches_cli(engine):
    p, md = engine.diff(truth("hole_d8.step"), truth("hole_d10_plate_130.step"))
    assert "major)" not in md and "minor)" not in md and "tiny)" not in md
    assert p["volume_delta_pct"] == 30 and "Volume +30%" in md and "29.73" not in md
    assert "+0" not in md and "overall size: 30 mm longer in X" in md
    assert p["changes"][0]["sev"] in ("major", "minor", "tiny")  # still in the JSON


def test_plain_notes_have_no_kernel_jargon(engine):
    p, md = engine.diff(truth("plate.step"), truth("chamfer_corner_2.step"))
    assert "topology" not in md and "vertices" not in md
    tech, _ = engine.diff(truth("plate.step"), truth("chamfer_corner_2.step"), technical=True)
    assert any("topology" in i for i in tech.get("info", []))


def test_absolute_missing_path_gets_no_relative_path_hint(engine, tmp_path):
    for given in (str(tmp_path / "nonexist.step"), str(tmp_path / "nonexist.step").replace("\\", "/")):
        p, _ = engine.inspect(given)
        assert p["error"]["code"] == "file_not_found"
        assert "relative" not in p["error"]["hint"] and "No file at that path" in p["error"]["hint"]


def test_missing_argument_is_plain_not_pydantic():
    from theseus.mcp_server import create_server

    server = create_server(WarmEngine())
    result = asyncio.run(server.call_tool("diff_cad", {"old": truth("plate.step")}))
    text = result.content[0].text
    assert result.is_error and "pydantic" not in text and "Field required" not in text
    assert "'new' is missing" in text and "diff_cad needs both 'old' and 'new'" in text
    assert result.structured_content["error"]["code"] == "invalid_argument"


def test_server_config_uses_theseus_argv(monkeypatch):
    from theseus import integrate, mcp_server

    monkeypatch.setattr(integrate, "theseus_argv", lambda: ["/py", "-m", "theseus"])
    monkeypatch.setattr(mcp_server, "theseus_argv", integrate.theseus_argv)
    entry = json.loads(dict((c, t) for c, _, t in mcp_server.config_blocks())["Cursor"])["mcpServers"]["theseus"]
    assert entry == {"command": "/py", "args": ["-m", "theseus", "mcp"]}
    assert not hasattr(mcp_server, "server_command")
    from theseus import engine as eng

    assert not hasattr(eng, "running_theseus_command")


# --- display probe cache ---------------------------------------------------------------------


def test_failed_vtk_probe_is_cached_one_day_and_timeouts_not_at_all(monkeypatch, tmp_path):
    from theseus.render import display

    monkeypatch.setattr(display, "_cache_file", lambda: str(tmp_path / "probe.json"))
    calls = []
    monkeypatch.setattr(display, "_probe_vtk", lambda: calls.append(1) or None)  # a timeout
    assert display._vtk_works() is False and display._vtk_works() is False
    assert len(calls) == 2 and not os.path.exists(tmp_path / "probe.json")

    monkeypatch.setattr(display, "_probe_vtk", lambda: calls.append(1) or False)
    assert display._vtk_works() is False and display._vtk_works() is False
    assert len(calls) == 3  # the failure was cached ...
    data = json.loads((tmp_path / "probe.json").read_text())
    for v in data.values():
        v["at"] = time.time() - 2 * 24 * 3600
    (tmp_path / "probe.json").write_text(json.dumps(data))
    assert display._vtk_works() is False and len(calls) == 4  # ... but only for a day

    monkeypatch.setattr(display, "_probe_vtk", lambda: calls.append(1) or True)
    data = json.loads((tmp_path / "probe.json").read_text())
    for v in data.values():
        v["at"] = time.time() - 2 * 24 * 3600
    (tmp_path / "probe.json").write_text(json.dumps(data))
    assert display._vtk_works() is True and len(calls) == 5
    data = json.loads((tmp_path / "probe.json").read_text())
    for v in data.values():
        v["at"] = time.time() - 5 * 24 * 3600
    (tmp_path / "probe.json").write_text(json.dumps(data))
    assert display._vtk_works() is True and len(calls) == 5  # a pass lasts 14 days


def test_render_images_without_viewer_writes_no_page(tmp_path):
    from theseus.analyze import analyze_pair
    from theseus.images import render_file_images

    result, models = analyze_pair(truth("hole_d8.step"), truth("hole_d10.step"))
    images = render_file_images(models["old"], models["new"], result["precise"], str(tmp_path), views_sheet=False,
                                viewer=False)
    assert "viewer" not in images and not (tmp_path / "viewer.html").exists() and "diff" in images
