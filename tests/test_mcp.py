"""Automated tests for Theseus MCP tools, warm engine lifecycle, error handling, and stdio protocol."""

from __future__ import annotations

import asyncio
import base64
import builtins
import json
import os
import subprocess
import sys
import time

import pytest
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.gp import gp_Trsf, gp_Vec

import theseus
from theseus.cli import EXIT_ERROR, main
from theseus.engine import WarmEngine

sys.path.insert(0, os.path.dirname(__file__))
from test_precision import plate, write_step  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
LEAD_A = r"C:\workspace\step-tests\versions\lead_screw_motor_cage_back@b964d2b.step"
LEAD_B = r"C:\workspace\step-tests\versions\lead_screw_motor_cage_back@ef32ab1.step"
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
    assert payload["size_mm"] == [20, 20, 20]  # rounded, no 20.0000002
    assert payload["volume_mm3"] == pytest.approx(8000.0, rel=1e-6)
    assert payload["area_mm2"] == pytest.approx(2400.0, rel=1e-6)
    assert payload["solids"] == 1
    assert "open_bodies" not in payload
    assert payload["valid"] is True
    assert payload["faces"] == {"total": 6, "by_type": {"plane": 6}}  # counts only, no face listing
    assert payload["holes"] == []
    assert payload["fillets"] == []
    assert "mesh" not in payload
    assert "schema_version" not in payload and "worker_pid" not in payload
    assert "cube20.step" in md
    assert "8,000 mm3" in md
    assert "Size 20 x 20 x 20 mm" in md

    technical, tmd = warm_engine.inspect(fixture("cube20.step"), technical=True)
    assert len(technical["faces"]["listing"]) >= 1
    assert "plane" in tmd


def test_inspect_bracket_fillets_detects_holes_and_fillets(warm_engine):
    payload, md = warm_engine.inspect(fixture("bracket_fillets.step"))
    assert payload["ok"] is True
    assert len(payload["holes"]) == 1
    hole = payload["holes"][0]
    assert hole["type"] == "through hole"
    assert hole["dia_mm"] == pytest.approx(8.0, abs=1e-4)
    assert hole["at"][:2] == pytest.approx([20.0, 10.0], abs=1e-4)
    assert hole["axis"] == "Z"
    assert payload["fillets"] and all(fl["radius_mm"] == 1.5 for fl in payload["fillets"])  # grouped by radius
    assert sum(fl["count"] for fl in payload["fillets"]) >= 1
    assert "through hole dia 8 at (20, 10" in md
    assert "Fillets: R1.5 x" in md


def test_inspect_assembly_and_units(warm_engine):
    asm, _ = warm_engine.inspect(fixture("assembly_two_boxes.step"))
    assert asm["ok"] is True
    assert asm["solids"] == 2
    assert any(w["code"] == "assembly" for w in asm["warnings"])

    inch_step, _ = warm_engine.inspect(fixture("cube20inch.step"))
    assert inch_step["ok"] is True
    assert inch_step["units"] == "mm"
    assert inch_step["size_mm"] == pytest.approx([508.0, 508.0, 508.0], abs=1e-3)

    stl_mm, _ = warm_engine.inspect(fixture("cube20.stl"))
    assert stl_mm["ok"] is True
    assert stl_mm["kind"] == "mesh"
    assert "faces" not in stl_mm
    assert stl_mm["mesh"] == {"triangles": 12, "watertight": True}

    stl_in, _ = warm_engine.inspect(fixture("cube20.stl"), units="in")
    assert stl_in["ok"] is True
    assert stl_in["size_mm"] == pytest.approx([508.0, 508.0, 508.0], rel=1e-6)


# --- diff_cad ---------------------------------------------------------------------------------


def test_diff_identical_and_changed(warm_engine):
    same, same_md = warm_engine.diff(fixture("cube20.step"), fixture("cube20.step"))
    assert same["ok"] is True
    assert same["verdict"] == "identical"
    assert same["largest_mm"] == 0
    assert same["changes"] == []
    assert same["side_effects"] == 0
    assert "identical" in same_md

    changed, changed_md = warm_engine.diff(fixture("cube20.step"), fixture("bracket_fillets.step"))
    assert changed["ok"] is True
    assert changed["verdict"] == "changed"
    assert changed["largest_mm"] > 0.0
    assert changed["limit_mm"] == 0.01
    assert changed["summary"]
    first = changed["changes"][0]
    assert set(first) >= {"id", "what", "mm", "sev"}
    assert first["id"] == 1 and first["sev"] in {"major", "minor", "tiny"}
    # The compact default: none of the plumbing, no long float tails.
    for key in ("schema_version", "worker_pid", "cold_start", "timing_ms", "metrics", "thresholds", "method"):
        assert key not in changed
    assert "changed" in changed_md
    assert len(json.dumps(changed)) < 2500


def test_diff_numbers_are_rounded(warm_engine):
    payload, _ = warm_engine.diff(LEAD_A, LEAD_B) if os.path.exists(LEAD_A) else \
        warm_engine.diff(fixture("cube20.step"), fixture("bracket_fillets.step"))
    text = json.dumps({k: v for k, v in payload.items() if k != "debug"})
    import re

    assert not re.search(r"\d\.\d{5,}", text)
    assert "e-" not in text


def test_diff_expect_lists_unexpected_changes(warm_engine, tmp_path):
    v1 = write_step(plate(hole_x=50.0, hole_r=4.0), tmp_path / "v1.step")
    v2 = write_step(plate(hole_x=50.5, hole_r=5.0), tmp_path / "v2.step")

    bare, _ = warm_engine.diff(v1, v2)
    assert "unexpected_changes" not in bare  # only when the agent says what it expected

    ok, ok_md = warm_engine.diff(v1, v2, expect=["hole at (50.5, 25) wider by 2 mm"])
    assert ok["ok"] and "unexpected_changes" in ok
    # Whatever the wording, an expectation that matches nothing reports as unmet, never silently passes.
    wrong, wrong_md = warm_engine.diff(v1, v2, expect="boss at (500, 500) taller by 30 mm")
    assert wrong["unexpected_changes"] == wrong["changes"] and wrong["changes"]
    assert wrong["unmet_expectations"] == ["boss at (500, 500) taller by 30 mm"]
    assert "UNEXPECTED" in wrong_md and "NOT SEEN" in wrong_md

    same, _ = warm_engine.diff(v1, v1, expect="hole wider by 2 mm")
    assert same["unexpected_changes"] == [] and same["unmet_expectations"] == ["hole wider by 2 mm"]


def test_match_expectations_is_conservative():
    from theseus.agent import match_expectations

    changes = [
        {"id": 1, "what": "through hole at (50, 25) got wider: 8 -> 10 mm", "at": [50, 25, 5], "mm": 2, "feature": "hole"},
        {"id": 2, "what": "slot got 3 mm narrower (46 -> 43 mm)", "at": [10, 0, 0], "mm": 3, "feature": "slot"},
        {"id": 3, "what": "a flat face moved 1.5 mm in Y", "at": None, "mm": 1.5},
    ]
    unexpected, unmet = match_expectations(changes, ["hole at (50,25) wider by 2 mm"])
    assert [c["id"] for c in unexpected] == [2, 3] and unmet == []
    # wrong amount, wrong place, opposite direction: not a match
    for text in ("hole at (50,25) wider by 5 mm", "hole at (80,25) wider by 2 mm", "hole narrower by 2 mm"):
        unexpected, unmet = match_expectations(changes[:1], text)
        assert unexpected and unmet == [text]
    # a change with no position can't confirm a position
    assert match_expectations(changes[2:], "face at (0,0) 1.5 mm")[0]
    unexpected, _ = match_expectations(changes, "hole at (50,25) wider by 2 mm; slot 3 mm narrower\nface moved 1.5 mm")
    assert [c["id"] for c in unexpected] == []


def test_diff_sensitivity_and_motion(warm_engine, tmp_path):
    a = write_step(plate(hole_r=4.0), tmp_path / "a.step")
    b = write_step(plate(hole_r=4.001), tmp_path / "b.step")

    micro, _ = warm_engine.diff(a, b, sensitivity="engineering")
    assert micro["ok"] is True
    assert micro["verdict"] == "micro"
    assert micro["largest_mm"] == pytest.approx(0.002, abs=1e-4)

    fine, fine_md = warm_engine.diff(a, b, sensitivity="fine")
    assert fine["ok"] is True
    assert fine["verdict"] == "changed"
    assert any("8.002" in c["what"] for c in fine["changes"])
    assert fine["limit_mm"] == 0.001
    assert "8.002" in fine_md and "tiny)" not in fine_md  # no "(0.002 mm, tiny)" suffix: it repeated the text

    trsf = gp_Trsf()
    trsf.SetTranslation(gp_Vec(5.0, 0.0, 0.0))
    moved_shape = BRepBuilderAPI_Transform(plate(), trsf, True).Shape()
    c = write_step(moved_shape, tmp_path / "moved.step")
    moved, moved_md = warm_engine.diff(a, c)
    assert moved["ok"] is True
    assert moved["verdict"] == "moved"
    assert moved["motion"]
    assert "moved" in moved_md


def test_diff_meshes(warm_engine):
    payload, md = warm_engine.diff(fixture("cube20.stl"), fixture("assembly_two_boxes.stl"))
    assert payload["ok"] is True
    assert payload["verdict"] == "changed"
    assert payload["bbox_delta_mm"] != [0, 0, 0]
    assert payload["volume_delta_pct"] != 0
    assert any(w["code"] == "assembly" for w in payload.get("warnings", []))
    assert md.startswith("Warning:")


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
    assert "Before, After, What changed, Standard views" in md
    assert "viewer" not in payload["images"]  # the 700 KB page only when asked for
    assert not os.path.exists(os.path.join(out_dir, "viewer.html"))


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
        assert p1["debug"]["cold_start"] is True
        assert p2["debug"]["cold_start"] is False
        assert p1["debug"]["worker_pid"] == p2["debug"]["worker_pid"]
        assert p1["debug"]["analysis_cached"] is False
        assert p2["debug"]["analysis_cached"] is True  # same pair, same files: from the cache
        assert p2["debug"]["timing_ms"] < 500.0
        assert p2["debug"]["timing_ms"] < p1["debug"]["timing_ms"]
        assert {k: v for k, v in p1.items() if k != "debug"} == {k: v for k, v in p2.items() if k != "debug"}
    finally:
        engine.close()


def test_cache_follows_the_files_and_units(tmp_path):
    engine = WarmEngine(default_timeout=60.0)
    try:
        a = write_step(plate(hole_r=4.0), tmp_path / "a.step")
        b = write_step(plate(hole_r=5.0), tmp_path / "b.step")
        first, _ = engine.diff(a, b)
        # a different sensitivity re-reads the same analysis
        assert engine.diff(a, b, sensitivity="fine")[0]["debug"]["analysis_cached"] is True
        # a rewritten file is not served from the cache
        time.sleep(0.05)
        write_step(plate(hole_r=6.0), tmp_path / "b.step")
        os.utime(b, (time.time() + 5, time.time() + 5))
        changed, _ = engine.diff(a, b)
        assert changed["debug"]["analysis_cached"] is False
        assert changed["largest_mm"] > first["largest_mm"]
    finally:
        engine.close()


def test_render_reuses_diff_analysis_and_keys_folder_by_both_files(tmp_path):
    engine = WarmEngine(default_timeout=120.0)
    try:
        a = write_step(plate(hole_r=4.0), tmp_path / "a.step")
        b = write_step(plate(hole_r=5.0), tmp_path / "b.step")
        c = write_step(plate(hole_r=6.0), tmp_path / "c.step")
        engine.diff(a, b)
        r_ab, md = engine.render(a, b)
        assert r_ab["ok"] and r_ab["debug"]["analysis_cached"] is True
        r_cb, _ = engine.render(c, b)  # same new file, different old file
        assert r_cb["ok"]
        assert r_ab["out_dir"] != r_cb["out_dir"]
        assert os.path.isfile(r_ab["images"]["diff"]) and os.path.isfile(r_cb["images"]["diff"])
        assert os.path.basename(r_ab["out_dir"]).startswith("b.step-") or "b" in os.path.basename(r_ab["out_dir"])
        again, _ = engine.render(a, b)
        assert again["out_dir"] == r_ab["out_dir"]  # same pair, same files: the same folder
        assert not os.path.exists(os.path.join(r_ab["out_dir"], "viewer.html"))
        with_viewer, vmd = engine.render(a, b, include_viewer=True)
        assert os.path.isfile(with_viewer["images"]["viewer"])
        assert "viewer" not in with_viewer["inline_images"]
        again, _ = engine.render(a, b)
        assert "viewer" not in again["images"] and not os.path.exists(with_viewer["images"]["viewer"])
    finally:
        engine.close()


def test_error_handling_never_crashes_or_hangs(warm_engine, tmp_path):
    missing, missing_md = warm_engine.inspect(str(tmp_path / "does_not_exist.step"))
    assert missing["ok"] is False
    assert missing["error"]["code"] == "file_not_found"
    assert "Hint:" in missing_md
    assert "schema_version" not in missing

    # A near miss is suggested; a relative path says what it was resolved to.
    (tmp_path / "bracket_v1.step").write_bytes(open(fixture("cube20.step"), "rb").read())
    near, near_md = warm_engine.inspect(str(tmp_path / "bracket_v2.step"))
    assert "Did you mean" in near["error"]["hint"] and "bracket_v1.step" in near["error"]["hint"]
    rel, _ = warm_engine.inspect(os.path.join("no_such_folder", "x.step"))
    assert os.getcwd() in rel["error"]["hint"] and "absolute" in rel["error"]["hint"]
    assert os.path.isabs(rel["error"]["path"])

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
        pid1 = p1["debug"]["worker_pid"]

        crashed, crashed_md = engine.call("_test_crash", {})
        assert crashed["ok"] is False
        assert crashed["error"]["code"] == "kernel_crash"
        assert "crashed" in crashed_md.lower()

        p2, _ = engine.inspect(fixture("cube20.step"))
        assert p2["ok"] is True
        pid2 = p2["debug"]["worker_pid"]
        assert pid2 != pid1

        timed_out, timeout_md = engine.call("_test_hang", {"seconds": 10.0}, timeout=0.5)
        assert timed_out["ok"] is False
        assert timed_out["error"]["code"] == "timeout"
        assert "timed out" in timeout_md.lower()
        assert "timeout_s" in timed_out["error"]["hint"]  # something the agent can do
        assert "restart" not in timed_out["error"]["hint"].lower()

        p3, _ = engine.inspect(fixture("cube20.step"))
        assert p3["ok"] is True
        assert p3["debug"]["worker_pid"] != pid2
    finally:
        engine.close()


# --- CLI & real MCP stdio protocol end-to-end -----------------------------------------------


def test_cli_help_lists_mcp_and_missing_dep_hint(monkeypatch, capsys):
    with pytest.raises(SystemExit):
        main(["-h"])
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
    assert "pipx install --force theseus-cad" in err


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
                assert insp_json["holes"][0]["dia_mm"] == pytest.approx(8.0, abs=1e-4)
                assert len(insp.content) == 1  # markdown only: the JSON is not sent a second time
                assert "{" not in insp.content[0].text

                # 2. Diff mistake: catches BOTH diameter +2mm and axis shift 0.5mm
                diff1 = await session.call_tool("diff_cad", {"old": v1, "new": v2_mistake})
                assert diff1.is_error is False
                assert len(diff1.content) == 1 and not diff1.content[0].text.lstrip().startswith("{")
                d1 = diff1.structured_content
                assert d1["verdict"] == "changed"
                assert d1["largest_mm"] == pytest.approx(2.0, abs=1e-2)
                hole_finding = d1["changes"][0]["what"]
                assert "8" in hole_finding and "10" in hole_finding
                assert "debug" not in d1 and "worker_pid" not in d1

                # Say what was meant: the 0.5 mm slide is what comes back unexpected.
                intended = await session.call_tool(
                    "diff_cad", {"old": v1, "new": v2_mistake, "expect": ["hole wider by 2 mm"],
                                 "timeout_s": 60})
                assert intended.is_error is False
                assert "unexpected_changes" in intended.structured_content

                # 3. Diff fixed part: the same warm worker; only the diameter change remains
                diff2 = await session.call_tool("diff_cad", {"old": v1, "new": v3_fixed, "debug": True})
                assert diff2.is_error is False
                d2 = diff2.structured_content
                assert d2["debug"]["cold_start"] is False
                assert d2["verdict"] == "changed"
                assert "axis moved" not in d2["changes"][0]["what"]
                assert "8" in d2["changes"][0]["what"] and "10" in d2["changes"][0]["what"]
                tech = await session.call_tool("diff_cad", {"old": v1, "new": v3_fixed, "technical": True})
                assert "Ø8.000 → 10.000" in tech.structured_content["changes"][0]["what"]
                too_short = await session.call_tool("diff_cad", {"old": v1, "new": v3_fixed, "timeout_s": 1})
                assert too_short.is_error is True  # out of the allowed range, refused up front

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
                assert not os.path.exists(os.path.join(render_dir, "viewer.html"))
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


def test_mcp_check_prints_configs_and_runs_a_self_test(capsys):
    pytest.importorskip("mcp")
    from theseus.mcp_server import config_blocks, mcp_check

    blocks = dict((client, text) for client, _, text in config_blocks())
    assert set(blocks) == {"Claude Desktop", "Claude Code", "Cursor", "VS Code", "Windsurf"}
    assert os.path.isabs(json.loads(blocks["Claude Desktop"])["mcpServers"]["theseus"]["command"])
    assert json.loads(blocks["VS Code"])["servers"]["theseus"]["type"] == "stdio"
    assert blocks["Claude Code"].startswith("claude mcp add theseus -- ")

    lines = []
    assert mcp_check(out=lines.append) == 0
    text = "\n".join(lines)
    assert "Self-test passed" in text and "Cursor" in text


def test_tool_descriptions_tell_the_agent_how_to_use_them():
    pytest.importorskip("mcp")
    from theseus.engine import WarmEngine
    from theseus.mcp_server import create_server

    server = create_server(WarmEngine())
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    diff = tools["diff_cad"]
    schema = json.dumps(diff.input_schema)
    assert "absolute path" in schema and "unexpected_changes" in schema
    assert {"expect", "technical", "timeout_s", "debug"} <= set(diff.input_schema["properties"])
    assert "include_viewer" in tools["render_cad_diff"].input_schema["properties"]
    props = diff.input_schema["properties"]
    # the stated defaults are the real ones, and the range is explained
    assert "Default 120" in props["timeout_s"]["description"] and props["timeout_s"]["default"] == 120
    render = tools["render_cad_diff"].input_schema["properties"]["timeout_s"]
    assert "Default 300" in render["description"] and render["default"] == 300
    assert "10-600" in render["description"]
    # amounts are mm, empty expect is explained, and the cold start is announced
    assert "IN MM" in props["expect"]["description"] and "empty" in props["expect"]["description"]
    assert "first call" in diff.description and "geometry engine" in props["timeout_s"]["description"]
    assert "10-30 s" not in diff.description  # the engine loads in about 5 s now
    # units and sensitivity are plain strings checked in code, listing the allowed values
    assert "mm, cm, m, in, ft, um" in props["units"]["description"]
    assert "engineering" in props["sensitivity"]["description"]


# --- expect ----------------------------------------------------------------------------------

TRUTH_CHANGES = {
    "hole_wider": [{"id": 1, "what": "through hole at (50, 25) got wider: \u00d88 \u2192 \u00d810 mm",
                    "at": [50, 25, 10], "mm": 2, "feature": "hole"}],
    "hole_moved": [{"id": 1, "what": "hole moved 20 mm in +X: (40, 25) \u2192 (60, 25)", "at": [60, 25, 10],
                    "mm": 20, "feature": "hole"}],
    "fillet_bigger": [{"id": 1, "what": "fillet radius 3 \u2192 5 mm on the edge at (100, 50)",
                       "at": [98.18, 48.18, 10], "mm": 2, "feature": "fillet"}],
    "chamfer_bigger": [{"id": 1, "what": "chamfer 1 \u2192 2 mm on the edge at (100, 50)", "at": [100, 50, 10],
                        "mm": 0.707, "feature": "chamfer"}],
    "hole_added": [{"id": 1, "what": "added \u00d88 through hole at (50, 25)", "at": [50, 25, 10], "mm": 6.667,
                    "feature": "hole"}],
    "slot_narrower": [{"id": 1, "what": "slot got 3 mm narrower (10 \u2192 7 mm)", "at": [50, 25, 16], "mm": 3,
                       "feature": "slot"}],
}

EXPECT_RIGHT = [  # (case, what the agent says): nothing unexpected, nothing unmet
    ("hole_wider", "hole at (50, 25) wider by 2 mm"), ("hole_wider", "hole wider by 2"),
    ("hole_wider", "hole diameter 8 -> 10 mm"), ("hole_wider", "\u00d88 \u2192 \u00d810 hole"),
    ("hole_wider", "hole from 8 to 10"), ("hole_wider", ["hole at (50,25) 2mm wider"]),
    ("hole_moved", "hole moved from (40,25) to (60,25)"), ("hole_moved", "hole (40,25) to (60,25)"),
    ("hole_moved", "hole moved 20 mm in +X"), ("hole_moved", "hole moved by 2 cm"),
    ("fillet_bigger", "fillet radius 3 to 5"), ("fillet_bigger", "fillet radius 3 to 5 mm"),
    ("fillet_bigger", "fillet bigger by 2"), ("chamfer_bigger", "chamfer 1 mm larger"),
    ("chamfer_bigger", "chamfer 1 -> 2"), ("hole_added", "add \u00d88 hole at (50,25)"),
    ("slot_narrower", "slot narrower by 3"), ("slot_narrower", "slot width 10 to 7 mm"),
]
EXPECT_WRONG = [  # flagged: something unexpected or unmet
    ("hole_wider", "hole at (25,25) wider by 20"), ("hole_wider", "hole wider by 20"),
    ("hole_wider", "hole narrower by 2 mm"), ("hole_wider", "hole at (80,25) wider by 2 mm"),
    ("hole_wider", "hole diameter 8 to 12"), ("hole_wider", "hole 10 -> 8"), ("hole_wider", "slot wider by 2 mm"),
    ("hole_moved", "hole moved from (40,25) to (70,25)"), ("hole_moved", "hole moved 5"),
    ("fillet_bigger", "fillet radius 3 to 8"), ("fillet_bigger", "fillet radius 3 to 8 mm"),
    ("fillet_bigger", "fillet smaller by 2"), ("chamfer_bigger", "chamfer 1 to 5 mm"),
    ("hole_added", "hole removed at (50,25)"), ("hole_added", "hole moved 20 mm"),
    ("slot_narrower", "slot narrower by 30"), ("slot_narrower", "slot wider by 3 mm"),
]


def test_expect_amounts_without_a_unit_are_mm_and_from_to_parses():
    from theseus.agent import match_expectations

    for case, text in EXPECT_RIGHT:
        unexpected, unmet = match_expectations(TRUTH_CHANGES[case], text)
        assert not unexpected and not unmet, (case, text)
    for case, text in EXPECT_WRONG:
        unexpected, unmet = match_expectations(TRUTH_CHANGES[case], text)
        assert unexpected or unmet, (case, text)


def test_expect_mixed_intended_and_unintended():
    from theseus.agent import match_expectations

    changes = [*TRUTH_CHANGES["hole_wider"], {**TRUTH_CHANGES["slot_narrower"][0], "id": 2}]
    unexpected, unmet = match_expectations(changes, "hole at (50, 25) wider by 2 mm")
    assert [c["id"] for c in unexpected] == [2] and not unmet


def test_empty_expect_is_the_same_as_none_and_says_so(warm_engine):
    cube = fixture("cube20.step")
    grown = fixture("cube20.stl")
    for empty in ("", [], [" "], "  \n"):
        payload, md = warm_engine.diff(cube, grown, expect=empty)
        assert payload["ok"]
        assert "unexpected_changes" not in payload and "unmet_expectations" not in payload
        assert any("expect was empty" in i for i in payload["info"]) and "expect was empty" in md
    payload, _ = warm_engine.diff(cube, grown)
    assert not any("expect was empty" in i for i in payload.get("info", []))


def test_volume_percentage_is_capped():
    from theseus.agent import _delta, diff_markdown

    sizes = {"bbox": [0, 0, 0, 1, 1, 1]}
    assert _delta({**sizes, "volume_mm3": 100.0}, {**sizes, "volume_mm3": 150.0})[1] == 50
    assert _delta({**sizes, "volume_mm3": 100.0}, {**sizes, "volume_mm3": 900.0})[1] == 800  # whole numbers
    assert _delta({**sizes, "volume_mm3": 100.0}, {**sizes, "volume_mm3": 1600.0})[1] is None  # over the cap
    assert _delta({**sizes, "volume_mm3": 1.0}, {**sizes, "volume_mm3": 1.6e7})[1] is None
    md = diff_markdown({"verdict": "changed", "summary": "x", "changes": [], "bbox_delta_mm": [0, 0, 0],
                        "volume_delta_pct": None, "volume_delta_note": "check the units", "limit_mm": 0.01})
    assert "over 1000%" in md and "e+" not in md


# --- errors and arguments -------------------------------------------------------------------


def test_near_misses_never_raise_and_never_open_files(monkeypatch, tmp_path):
    from theseus import engine

    (tmp_path / "bracket_v1.step").write_text("x")
    (tmp_path / "NTUSER.DAT").write_text("locked")

    def no_detect(path):  # the old code opened every file in the folder
        raise PermissionError(path)

    monkeypatch.setattr(engine, "detect", no_detect, raising=True)
    assert engine._near_misses(str(tmp_path / "bracket_v2.step")) == [str(tmp_path / "bracket_v1.step")]

    def boom(*a, **k):
        raise PermissionError("denied")

    monkeypatch.setattr(os, "scandir", boom)
    assert engine._near_misses(str(tmp_path / "bracket_v2.step")) == []
    # and a missing file in such a folder is still a structured not-found, not an exception
    payload, _ = WarmEngine().inspect(str(tmp_path / "bracket_v2.step"))
    assert payload["error"]["code"] == "file_not_found"


def test_near_misses_scan_is_capped(tmp_path, monkeypatch):
    from theseus import engine

    for i in range(30):
        (tmp_path / f"part{i}.step").write_text("x")
    monkeypatch.setattr(engine, "NEAR_MISS_SCAN_LIMIT", 5)
    assert len(engine._near_misses(str(tmp_path / "part99.step"), limit=50)) <= 5


def test_unexpected_exceptions_become_structured_errors():
    engine = WarmEngine()

    def explode(*a, **k):
        raise RuntimeError("kaput")

    payload, md = engine.guarded("diff_cad", explode)
    assert payload["ok"] is False and payload["error"]["code"] == "internal_error"
    assert "kaput" in payload["error"]["message"] and "Error (`internal_error`)" in md


def test_argument_errors_are_structured_with_the_allowed_values(tmp_path):
    engine = WarmEngine()
    cube = fixture("cube20.step")
    bad, md = engine.inspect(cube, units="furlong")
    assert bad["error"]["code"] == "invalid_argument" and "mm, cm, m, in, ft, um" in bad["error"]["hint"]
    bad, _ = engine.diff(cube, cube, sensitivity="ultra")
    assert bad["error"]["code"] == "invalid_argument" and "engineering, fine, exact" in bad["error"]["hint"]
    bad, _ = engine.inspect(cube, timeout=1)
    assert bad["error"]["code"] == "invalid_argument" and "10 to 600" in bad["error"]["hint"]
    for empty in ("", "   "):
        bad, _ = engine.inspect(empty)
        assert bad["error"]["code"] == "invalid_argument" and "No file given" in bad["error"]["message"]
        assert "folder" not in bad["error"]["message"]
    # ~ is expanded, not treated as a relative folder name
    missing, _ = engine.inspect("~/definitely_not_here_theseus.step")
    assert missing["error"]["code"] == "file_not_found"
    assert not missing["error"]["path"].startswith(os.getcwd() + os.sep + "~")
    assert os.path.expanduser("~") in missing["error"]["path"]
    # an out_dir on a drive that doesn't exist, or inside a file
    if os.name == "nt":
        gone = next((c for c in "ZYXWVU" if not os.path.exists(c + ":\\")), None)
        if gone:
            bad, md = engine.render(cube, cube, out_dir=f"{gone}:/nope")
            assert bad["error"]["code"] == "invalid_argument" and "out_dir" in bad["error"]["message"]
            assert bad["error"].get("hint") and "Hint:" in md
    blocker = tmp_path / "file.txt"
    blocker.write_text("x")
    bad, _ = engine.render(cube, cube, out_dir=str(blocker / "sub"))
    assert bad["error"]["code"] == "invalid_argument" and bad["error"].get("hint")


def test_units_and_sensitivity_are_case_insensitive(warm_engine):
    payload, _ = warm_engine.diff(fixture("cube20.step"), fixture("cube20.step"), sensitivity="Fine", units="MM")
    assert payload["ok"]


def test_theseus_argv_prefers_this_install(monkeypatch, tmp_path):
    from theseus import integrate, mcp_server

    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    exe = "theseus.exe" if os.name == "nt" else "theseus"
    monkeypatch.setattr(sys, "executable", str(scripts / ("python.exe" if os.name == "nt" else "python")))
    # a different theseus earlier on PATH must be ignored
    other = tmp_path / "other"
    other.mkdir()
    (other / exe).write_text("")
    monkeypatch.setenv("PATH", str(other) + os.pathsep + os.environ.get("PATH", ""))
    assert integrate.theseus_argv() == [os.path.abspath(sys.executable), "-m", "theseus"]
    (scripts / exe).write_text("")
    assert integrate.theseus_argv() == [str(scripts / exe)]
    entry = json.loads(dict((c, t) for c, _, t in mcp_server.config_blocks())["Cursor"])["mcpServers"]["theseus"]
    assert entry == {"command": str(scripts / exe), "args": ["mcp"]}


def test_render_is_cached_per_pair_and_options(tmp_path):
    engine = WarmEngine(default_timeout=300.0)
    try:
        old, new = fixture("cube20.step"), fixture("cube20inch.step")
        out = str(tmp_path / "img")
        first, _ = engine.render(old, new, out_dir=out)
        assert first["ok"], first
        started = time.perf_counter()
        again, md = engine.render(old, new, out_dir=out)
        assert time.perf_counter() - started < 1.0
        assert again["debug"]["render_cached"] is True and again["images"] == first["images"]
        # other options render afresh; deleting the images invalidates the entry
        other, _ = engine.render(old, new, out_dir=out, technical=True)
        assert other["ok"] and not other["debug"].get("render_cached")
        os.remove(first["images"]["diff"])
        redo, _ = engine.render(old, new, out_dir=out)
        assert not redo["debug"].get("render_cached") and os.path.exists(redo["images"]["diff"])
    finally:
        engine.close()
