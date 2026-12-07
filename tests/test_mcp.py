"""Automated tests for Theseus MCP tools, warm engine lifecycle, error handling, and stdio protocol."""

from __future__ import annotations

import asyncio
import base64
import builtins
import json
import os
import subprocess
import sys

import pytest
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.gp import gp_Trsf, gp_Vec

import theseus
from theseus.cli import EXIT_ERROR, EXIT_OK, main
from theseus.engine import WarmEngine

sys.path.insert(0, os.path.dirname(__file__))
from test_precision import plate, write_step  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(theseus.__file__)))


def fixture(name: str) -> str:
    return os.path.join(FIXTURES, name)


@pytest.fixture(scope="module")
def warm_engine():
    eng = WarmEngine(default_timeout=120.0)
    yield eng
    eng.close()


# --- inspect_cad ------------------------------------------------------------------------------


def test_inspect_cube20_step(warm_engine):
    payload, md = warm_engine.inspect(fixture("cube20.step"))
    assert payload["ok"] is True
    assert payload["format"] == "step"
    assert payload["kind"] == "brep"
    assert payload["units"] == "mm"
    assert payload["size_mm"] == pytest.approx([20.0, 20.0, 20.0], abs=1e-6)
    assert payload["volume_mm3"] == pytest.approx(8000.0, rel=1e-6)
    assert payload["surface_area_mm2"] == pytest.approx(2400.0, rel=1e-6)
    assert payload["solids"] == 1
    assert payload["open_bodies"] == 0
    assert payload["valid"] is True
    assert payload["faces"]["total"] == 6
    assert payload["faces"]["by_type"] == {"plane": 6}
    assert payload["holes"] == []
    assert payload["fillets"] == []
    assert payload["mesh"] is None
    assert "cube20.step" in md
    assert "8000.000 mm³" in md


def test_inspect_bracket_fillets_detects_holes_and_fillets(warm_engine):
    payload, md = warm_engine.inspect(fixture("bracket_fillets.step"))
    assert payload["ok"] is True
    assert len(payload["holes"]) == 1
    hole = payload["holes"][0]
    assert hole["kind"] == "through hole"
    assert hole["diameter_mm"] == pytest.approx(8.0, abs=1e-4)
    assert hole["at_mm"][:2] == pytest.approx([20.0, 10.0], abs=1e-4)
    assert len(payload["fillets"]) >= 1
    assert all(fl["radius_mm"] == pytest.approx(1.5, abs=1e-4) for fl in payload["fillets"])
    assert "through hole along Z" in md
    assert "fillet R1.500" in md


def test_inspect_assembly_and_units(warm_engine):
    asm, _ = warm_engine.inspect(fixture("assembly_two_boxes.step"))
    assert asm["ok"] is True
    assert asm["solids"] == 2

    inch_step, _ = warm_engine.inspect(fixture("cube20inch.step"))
    assert inch_step["ok"] is True
    assert inch_step["units"] == "mm"
    assert inch_step["size_mm"] == pytest.approx([508.0, 508.0, 508.0], abs=1e-3)

    stl_mm, _ = warm_engine.inspect(fixture("cube20.stl"))
    assert stl_mm["ok"] is True
    assert stl_mm["kind"] == "mesh"
    assert stl_mm["faces"] is None
    assert stl_mm["mesh"]["triangles"] == 12
    assert stl_mm["mesh"]["watertight"] is True
    assert len(stl_mm["mesh"]["fingerprint"]) == 16

    stl_in, _ = warm_engine.inspect(fixture("cube20.stl"), units="in")
    assert stl_in["ok"] is True
    assert stl_in["size_mm"] == pytest.approx([508.0, 508.0, 508.0], rel=1e-6)


# --- diff_cad ---------------------------------------------------------------------------------


def test_diff_identical_and_changed(warm_engine):
    same, same_md = warm_engine.diff(fixture("cube20.step"), fixture("cube20.step"))
    assert same["ok"] is True
    assert same["verdict"] == "identical"
    assert same["largest_deviation_mm"] == 0.0
    assert same["findings"] == []
    assert "identical" in same_md

    changed, changed_md = warm_engine.diff(fixture("cube20.step"), fixture("bracket_fillets.step"))
    assert changed["ok"] is True
    assert changed["verdict"] == "changed"
    assert changed["units"] == "mm"
    assert changed["largest_deviation_mm"] > 0.0
    assert changed["findings_count"] >= 1
    first = changed["findings"][0]
    assert set(first.keys()) >= {"what", "where", "how_much_mm", "how_much", "kind", "severity"}
    assert "changed" in changed_md


def test_diff_sensitivity_and_motion(warm_engine, tmp_path):
    a = write_step(plate(hole_r=4.0), tmp_path / "a.step")
    b = write_step(plate(hole_r=4.001), tmp_path / "b.step")

    micro, _ = warm_engine.diff(a, b, sensitivity="engineering")
    assert micro["ok"] is True
    assert micro["verdict"] == "micro"
    assert micro["largest_deviation_mm"] == pytest.approx(0.002, abs=1e-4)

    fine, fine_md = warm_engine.diff(a, b, sensitivity="fine")
    assert fine["ok"] is True
    assert fine["verdict"] == "changed"
    assert any("Ø8.0000 → 8.0020" in f["what"] for f in fine["findings"])
    assert "+2.0 µm" in fine_md

    trsf = gp_Trsf()
    trsf.SetTranslation(gp_Vec(5.0, 0.0, 0.0))
    moved_shape = BRepBuilderAPI_Transform(plate(), trsf, True).Shape()
    c = write_step(moved_shape, tmp_path / "moved.step")
    moved, moved_md = warm_engine.diff(a, c)
    assert moved["ok"] is True
    assert moved["verdict"] == "moved"
    assert moved["motion"] is not None
    assert "moved" in moved_md


def test_diff_meshes(warm_engine):
    payload, _ = warm_engine.diff(fixture("cube20.stl"), fixture("assembly_two_boxes.stl"))
    assert payload["ok"] is True
    assert payload["verdict"] == "changed"
    assert payload["metrics"]["old"]["solids"] == 1
    assert payload["metrics"]["new"]["solids"] == 2


# --- render_cad_diff --------------------------------------------------------------------------


def test_render_cad_diff_creates_images_and_json(warm_engine, tmp_path):
    out_dir = str(tmp_path / "render_out")
    payload, md = warm_engine.render(
        fixture("cube20.step"),
        fixture("bracket_fillets.step"),
        out_dir=out_dir,
        include_views=True,
    )
    assert payload["ok"] is True
    assert payload["verdict"] == "changed"
    assert payload["out_dir"] == os.path.abspath(out_dir)
    assert payload["inline_images"] == ["before", "after", "diff", "views"]
    for key in ("before", "after", "diff", "views"):
        path = payload["images"][key]
        assert os.path.isfile(path)
        with open(path, "rb") as f:
            assert f.read(8).startswith(b"\x89PNG")
    assert "Before, After, Difference, Standard views" in md


def test_render_cad_diff_skips_views_sheet_unless_asked(warm_engine, tmp_path):
    out_dir = tmp_path / "render_out"
    out_dir.mkdir()
    (out_dir / "views.png").write_bytes(b"stale sheet from an earlier render")
    payload, md = warm_engine.render(fixture("cube20.step"), fixture("bracket_fillets.step"), out_dir=str(out_dir))
    assert payload["ok"] is True
    assert payload["inline_images"] == ["before", "after", "diff"]
    assert "views" not in payload["images"]
    assert not (out_dir / "views.png").exists()  # not drawn, and a stale one isn't left to mislead
    assert "Standard views" not in md


# --- warm engine speed & resilience -----------------------------------------------------------


def test_warm_engine_skips_cold_startup_on_repeat_calls():
    engine = WarmEngine(default_timeout=60.0)
    try:
        p1, _ = engine.diff(fixture("cube20.step"), fixture("bracket_fillets.step"))
        p2, _ = engine.diff(fixture("cube20.step"), fixture("bracket_fillets.step"))
        assert p1["ok"] and p2["ok"]
        assert p1["cold_start"] is True
        assert p2["cold_start"] is False
        assert p1["worker_pid"] == p2["worker_pid"]
        assert p2["timing_ms"] < 2000.0
        assert p2["timing_ms"] < p1["timing_ms"]
    finally:
        engine.close()


def test_error_handling_never_crashes_or_hangs(warm_engine, tmp_path):
    missing, missing_md = warm_engine.inspect(str(tmp_path / "does_not_exist.step"))
    assert missing["ok"] is False
    assert missing["error"]["code"] == "file_not_found"
    assert "Hint:" in missing_md

    as_dir, _ = warm_engine.inspect(str(tmp_path))
    assert as_dir["ok"] is False
    assert as_dir["error"]["code"] == "invalid_argument"

    txt = tmp_path / "notes.txt"
    txt.write_text("hello world", encoding="utf-8")
    unsupported, _ = warm_engine.inspect(str(txt))
    assert unsupported["ok"] is False
    assert unsupported["error"]["code"] == "unsupported_format"

    bad_step = tmp_path / "broken.step"
    bad_step.write_text("ISO-10303-21;\nCORRUPTED GARBAGE;", encoding="utf-8")
    broken_inspect, _ = warm_engine.inspect(str(bad_step))
    assert broken_inspect["ok"] is False
    assert broken_inspect["error"]["code"] == "parse_error"

    broken_diff, _ = warm_engine.diff(fixture("cube20.step"), str(bad_step))
    assert broken_diff["ok"] is False
    assert broken_diff["error"]["code"] == "parse_error"

    not_step = tmp_path / "not_cad.step"
    not_step.write_text("this is not a STEP file", encoding="utf-8")
    wrong_inspect, wrong_md = warm_engine.inspect(str(not_step))
    assert wrong_inspect["ok"] is False
    assert wrong_inspect["error"]["code"] == "parse_error"
    assert "is not a STEP file" in wrong_inspect["error"]["message"]
    assert "ISO-10303-21" in wrong_md

    bad_sens, _ = warm_engine.diff(fixture("cube20.step"), fixture("cube20.step"), sensitivity="ultra")
    assert bad_sens["ok"] is False
    assert bad_sens["error"]["code"] == "invalid_argument"

    bad_unit, _ = warm_engine.inspect(fixture("cube20.step"), units="furlong")
    assert bad_unit["ok"] is False
    assert bad_unit["error"]["code"] == "invalid_argument"


def test_worker_crash_and_timeout_recovery(monkeypatch):
    monkeypatch.setenv("THESEUS_ENGINE_TEST_HOOKS", "1")
    engine = WarmEngine(default_timeout=60.0)
    try:
        p1, _ = engine.inspect(fixture("cube20.step"))
        assert p1["ok"] is True
        pid1 = p1["worker_pid"]

        crashed, crashed_md = engine.call("_test_crash", {})
        assert crashed["ok"] is False
        assert crashed["error"]["code"] == "kernel_crash"
        assert "crashed" in crashed_md.lower()

        p2, _ = engine.inspect(fixture("cube20.step"))
        assert p2["ok"] is True
        pid2 = p2["worker_pid"]
        assert pid2 != pid1

        timed_out, timeout_md = engine.call("_test_hang", {"seconds": 10.0}, timeout=0.5)
        assert timed_out["ok"] is False
        assert timed_out["error"]["code"] == "timeout"
        assert "timed out" in timeout_md.lower()

        p3, _ = engine.inspect(fixture("cube20.step"))
        assert p3["ok"] is True
        assert p3["worker_pid"] != pid2
    finally:
        engine.close()


# --- CLI & real MCP stdio protocol end-to-end -----------------------------------------------


def test_cli_help_lists_mcp_and_missing_dep_hint(monkeypatch, capsys):
    assert main([]) == EXIT_OK
    assert "    mcp" in capsys.readouterr().out

    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "mcp" or name.startswith("mcp."):
            raise ImportError("No module named 'mcp'", name="mcp")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    sys.modules.pop("theseus.mcp_server", None)
    assert main(["mcp"]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "theseus-cad[mcp]" in err


def test_mcp_stdio_end_to_end_agent_workflow(tmp_path):
    pytest.importorskip("mcp")
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    v1 = write_step(plate(hole_x=50.0, hole_r=4.0), tmp_path / "bracket_v1.step")
    # Agent intends to resize hole from Ø8 -> Ø10, but accidentally shifts hole_x +0.5mm too
    v2_mistake = write_step(plate(hole_x=50.5, hole_r=5.0), tmp_path / "bracket_v2_mistake.step")
    # Agent fixes accidental shift, keeping Ø8 -> Ø10
    v3_fixed = write_step(plate(hole_x=50.0, hole_r=5.0), tmp_path / "bracket_v3_fixed.step")

    async def _run():
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(p for p in (PACKAGE_PARENT, env.get("PYTHONPATH")) if p)
        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "theseus", "mcp", "--no-prewarm"],
            env=env,
        )
        async with stdio_client(server_params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                tools_res = await session.list_tools()
                tool_names = {t.name for t in tools_res.tools}
                assert tool_names == {"inspect_cad", "diff_cad", "render_cad_diff"}

                # 1. Inspect baseline part
                insp = await session.call_tool("inspect_cad", {"path": v1})
                assert insp.is_error is False
                insp_json = insp.structured_content
                assert insp_json["ok"] is True
                assert insp_json["holes"][0]["diameter_mm"] == pytest.approx(8.0, abs=1e-4)
                assert json.loads(insp.content[1].text)["ok"] is True

                # 2. Diff mistake: catches BOTH diameter +2mm and axis shift 0.5mm
                diff1 = await session.call_tool("diff_cad", {"old": v1, "new": v2_mistake})
                assert diff1.is_error is False
                d1 = diff1.structured_content
                assert d1["verdict"] == "changed"
                assert d1["largest_deviation_mm"] == pytest.approx(2.0, abs=1e-2)
                hole_finding = d1["findings"][0]["what"]
                assert "Ø8.000 → 10.000" in hole_finding
                assert "axis moved 0.500 mm" in hole_finding

                # 3. Diff fixed part on warm worker: only diameter +2mm remains
                diff2 = await session.call_tool("diff_cad", {"old": v1, "new": v3_fixed})
                assert diff2.is_error is False
                d2 = diff2.structured_content
                assert d2["cold_start"] is False
                assert d2["worker_pid"] == d1["worker_pid"]
                assert d2["verdict"] == "changed"
                assert "axis moved" not in d2["findings"][0]["what"]
                assert "Ø8.000 → 10.000" in d2["findings"][0]["what"]

                # 4. Render images on demand and verify inline PNG ImageContent blocks
                render_dir = str(tmp_path / "mcp_imgs")
                rnd = await session.call_tool(
                    "render_cad_diff",
                    {"old": v1, "new": v3_fixed, "out_dir": render_dir},
                )
                assert rnd.is_error is False
                assert rnd.structured_content["ok"] is True
                img_blocks = [b for b in rnd.content if getattr(b, "type", None) == "image"]
                assert len(img_blocks) == 3
                for block in img_blocks:
                    assert block.mime_type == "image/png"
                    raw = base64.b64decode(block.data)
                    assert raw.startswith(b"\x89PNG")

                # 5. Missing file returns structured MCP tool error
                err_res = await session.call_tool("inspect_cad", {"path": str(tmp_path / "missing.step")})
                assert err_res.is_error is True
                assert err_res.structured_content["ok"] is False
                assert err_res.structured_content["error"]["code"] == "file_not_found"

    asyncio.run(_run())


def test_server_process_does_not_load_the_geometry_kernel():
    # The kernel belongs in the worker: loading it in the server too costs seconds at every start.
    pytest.importorskip("mcp")
    code = "import sys, theseus.mcp_server; print('OCP' in sys.modules, 'trimesh' in sys.modules)"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (PACKAGE_PARENT, env.get("PYTHONPATH")) if p)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True).stdout
    assert out.split() == ["False", "False"]
