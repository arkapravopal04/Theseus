"""The command-line entry point, the PNG preview, and the .glb export."""

import os

import matplotlib.image as mpimg
import numpy as np
import pytest
import trimesh
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

from theseus.cli import EXIT_ERROR, EXIT_OK, main
from theseus.export import export_mesh
from theseus.load import load_model
from theseus.render import display, render_preview
from theseus.render.scene import Camera

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    return os.path.join(FIXTURES, name)


def test_single_file_report(tmp_path):
    out = tmp_path / "report.md"
    assert main([fixture("cube20.step"), "--out", str(out)]) == EXIT_OK
    report = out.read_text(encoding="utf-8")
    assert "(new file)" in report and "8,000 mm³" in report


def test_single_file_report_technical(tmp_path):
    out = tmp_path / "report.md"
    assert main([fixture("cube20.step"), "--out", str(out), "--technical"]) == EXIT_OK
    report = out.read_text(encoding="utf-8")
    assert "(new file)" in report and "8000.000" in report


def test_two_file_report(tmp_path):
    out = tmp_path / "report.md"
    assert main([fixture("cube20.step"), fixture("bracket_fillets.step"), "--out", str(out)]) == EXIT_OK
    assert "(changed)" in out.read_text(encoding="utf-8")


def test_missing_file_exits_with_error(tmp_path, capsys):
    assert main([fixture("does_not_exist.step"), "--out", str(tmp_path / "r.md")]) == EXIT_ERROR
    assert "no such file" in capsys.readouterr().err


def test_unwritable_output_exits_with_error(tmp_path, capsys):
    out = tmp_path / "no" / "such" / "dir" / "r.md"
    assert main([fixture("cube20.step"), "--out", str(out)]) == EXIT_ERROR
    assert "error:" in capsys.readouterr().err


def test_units_flag(tmp_path):
    out = tmp_path / "r.md"
    assert main([fixture("cube20.stl"), "--units", "in", "--out", str(out)]) == EXIT_OK
    assert "508 × 508 × 508 mm" in out.read_text(encoding="utf-8")


def test_png_and_glb_outputs(tmp_path):
    png, glb = tmp_path / "p.png", tmp_path / "p.glb"
    args = [fixture("cube20.stl"), "--out", str(tmp_path / "r.md"), "--png", str(png), "--glb", str(glb)]
    assert main(args) == EXIT_OK
    assert png.stat().st_size > 0 and glb.stat().st_size > 0


def _silhouette_aspect(png_path) -> float:
    img = mpimg.imread(png_path)[..., :3]
    ys, xs = np.nonzero((img < 0.9).any(axis=2))
    return (np.ptp(xs) + 1) / (np.ptp(ys) + 1)


def _projected_aspect(size) -> float:
    corners = np.array([[x, y, z] for x in (0, size[0]) for y in (0, size[1]) for z in (0, size[2])])
    p = Camera.fit((0, 0, 0), size).project(corners)
    return np.ptp(p[:, 0]) / np.ptp(p[:, 1])


@pytest.mark.parametrize("renderer", ["vtk", "mpl"])
def test_preview_keeps_proportions(tmp_path, monkeypatch, renderer):
    """Regression: render.py called ndarray.ptp(), which NumPy 2 removed, inside a blanket
    `except AttributeError` — so the equal-aspect setting silently never ran and every part
    was drawn squashed into a cube. The bar's silhouette must match what the camera predicts
    for a 100x10x10 bar, not for a cube."""
    if renderer == "vtk" and not display._vtk_works():
        pytest.skip("VTK has no usable OpenGL here (e.g. a Windows machine without a GPU driver)")
    monkeypatch.setenv("THESEUS_RENDERER", renderer)
    monkeypatch.setattr(display, "_backend", None)
    out = tmp_path / "bar.png"
    render_preview(BRepPrimAPI_MakeBox(100, 10, 10).Shape(), str(out))
    assert _silhouette_aspect(out) == pytest.approx(_projected_aspect((100, 10, 10)), rel=0.05)
    assert abs(_silhouette_aspect(out) - _projected_aspect((10, 10, 10))) > 0.5


def test_a_crashing_renderer_falls_back_instead_of_crashing(monkeypatch):
    """VTK can segfault on a display it can't use (e.g. a stale $DISPLAY from SSH); in-process that
    would kill the CLI, so the backend is checked in a throwaway process first."""
    monkeypatch.delenv("THESEUS_RENDERER", raising=False)
    monkeypatch.setattr(display, "_PROBE", "import ctypes; ctypes.string_at(0)")  # VTK crashing
    monkeypatch.setattr(display, "_backend", None)
    assert display.backend() == "mpl"


def test_a_stale_display_does_not_crash(monkeypatch):
    """With $DISPLAY pointing at nothing, VTK either fails (→ matplotlib) or falls back to headless
    EGL on its own (→ VTK, and then it really renders). Either way this process survives."""
    monkeypatch.delenv("THESEUS_RENDERER", raising=False)
    monkeypatch.setenv("DISPLAY", ":987")  # nothing is listening there
    monkeypatch.setattr(display, "_backend", None)
    chosen = display.backend()
    assert chosen in ("vtk", "mpl")
    assert (chosen == "vtk") == display._vtk_works()


def test_preview_of_a_mesh(tmp_path):
    out = tmp_path / "mesh.png"
    render_preview(load_model(fixture("assembly_two_boxes.stl")), str(out))
    assert out.stat().st_size > 0


def test_glb_export_is_in_metres(tmp_path):
    """glTF is defined in metres; writing millimetre numbers makes a 20mm part 20m long in
    any viewer that measures."""
    out = tmp_path / "cube.glb"
    export_mesh(load_model(fixture("cube20.step")), str(out))
    extents = trimesh.load(out, force="mesh").extents
    assert extents == pytest.approx((0.02, 0.02, 0.02), rel=1e-6)


def test_images_flag_writes_and_links_images(tmp_path):
    out = tmp_path / "report.md"
    args = [fixture("cube20.step"), fixture("bracket_fillets.step"), "--out", str(out), "--images", str(tmp_path / "img"),
            "--views"]
    assert main(args) == EXIT_OK
    assert sorted(os.listdir(tmp_path / "img")) == ["after.png", "before.png", "diff.png", "viewer.html", "views.png"]
    report = out.read_text(encoding="utf-8")
    assert "[![What changed](img/diff.png)](img/diff.png)" in report
    assert "[more views](img/views.png)" in report
    assert "[rotate it in 3D](img/viewer.html)" in report


def test_mistyped_subcommand_suggests_the_right_one(capsys):
    assert main(["comapre", "a.step", "b.step"]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "unknown command 'comapre'" in err and "did you mean 'compare'?" in err


def test_a_missing_file_is_not_mistaken_for_a_command(capsys):
    assert main(["bracket.step"]) == EXIT_ERROR
    assert "no such file" in capsys.readouterr().err


def test_bare_theseus_shows_start_here(capsys):
    assert main([]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Start here" in out and "theseus compare" in out and "theseus app" in out and "theseus setup" in out


def test_help_hides_textconv_and_explains_setup(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "textconv" not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["setup", "-h"])
    assert "pull requests" in " ".join(capsys.readouterr().out.split())


def test_compare_help_groups_thresholds_as_advanced(capsys):
    with pytest.raises(SystemExit):
        main(["compare", "-h"])
    assert "advanced options" in capsys.readouterr().out


def test_textconv_still_works_and_exits_zero_on_bad_input(tmp_path, capfd):
    bad = tmp_path / "bad.step"
    bad.write_text("ISO-10303-21;\nHEADER;\n")
    assert main(["textconv", str(bad)]) == EXIT_OK
    out = capfd.readouterr()
    assert "IFSelect" not in out.out + out.err and "StepFile" not in out.err


def test_compare_with_a_folder_says_so(tmp_path, capsys):
    assert main(["compare", str(tmp_path), fixture("cube20.step")]) == EXIT_ERROR
    assert "folder, not a file" in capsys.readouterr().err


def test_legacy_with_a_folder_says_so(tmp_path, capsys):
    assert main([str(tmp_path), "--out", str(tmp_path / "r.md")]) == EXIT_ERROR
    assert "folder, not a file" in capsys.readouterr().err


def test_unwritable_out_folder_gives_a_clean_message(tmp_path, capsys, monkeypatch):
    def denied(*a, **k):
        raise PermissionError(13, "Permission denied", str(tmp_path))

    monkeypatch.setattr("theseus.local.compare_files", denied)
    assert main(["compare", fixture("cube20.step"), fixture("cube20.step"), "--out", str(tmp_path / "x"),
                 "--no-open"]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "Choose another folder with --out" in err and "Traceback" not in err


def test_unwritable_legacy_out_gives_a_clean_message(tmp_path, capsys, monkeypatch):
    real_open = open

    def deny(path, *a, **k):
        if str(path).endswith("r.md"):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", deny)
    assert main([fixture("cube20.step"), "--out", str(tmp_path / "r.md")]) == EXIT_ERROR
    assert "with --out" in capsys.readouterr().err


def test_mcp_missing_dependency_message(monkeypatch, capsys):
    import builtins

    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "theseus.mcp_server":
            raise ImportError("no mcp", name="mcp")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    assert main(["mcp"]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "reinstall" in err and "[mcp]" not in err


def test_textconv_accepts_technical():
    assert main(["textconv", fixture("cube20.stl"), "--technical"]) == EXIT_OK


def test_help_uses_plain_words(capsys):
    for argv in (["compare", "--help"], ["mcp", "--help"], ["setup", "--help"]):
        with pytest.raises(SystemExit):
            main(argv)
    out = capsys.readouterr().out
    assert "micro-change" not in out and "detection limit" not in out and "any host" not in out


def test_process_that_rendered_exits_cleanly(tmp_path):
    """On Linux theseus renders on its own Xvfb. The shared render window must be released before
    that Xvfb stops, or Xlib ends the process with exit code 1 after everything else succeeded."""
    import subprocess
    import sys

    code = ("import sys; from theseus.load import load_model; from theseus.render import render_preview; "
            "render_preview(load_model(sys.argv[1]), sys.argv[2])")
    r = subprocess.run([sys.executable, "-c", code, fixture("cube20.stl"), str(tmp_path / "p.png")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    assert (tmp_path / "p.png").stat().st_size > 0
