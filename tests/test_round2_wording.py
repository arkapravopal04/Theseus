"""Round-2 wording, CLI and git-integration regressions: multi-change headlines, unit mix-ups,
numbers that must never read "0 mm", the PR table cell, load-error text, textconv, setup git output,
argparse errors, the Windows console fallback, and `theseus diff` with a bad revision."""

from __future__ import annotations

import io
import os
import re
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_local import git, repo  # noqa: E402,F401
from test_plain import run, section  # noqa: E402

from theseus import cli, integrate  # noqa: E402
from theseus.cli import EXIT_ERROR, main  # noqa: E402
from theseus.compare import PLAIN_STATUS_LABEL, Section, build_report, explain_load_error, table_headline  # noqa: E402
from theseus.fmt import VOLUME_PERCENT_CAP, VOLUME_PERCENT_CAP_TEXT, num, percent  # noqa: E402


# --- headlines --------------------------------------------------------------------------------

def test_multi_change_headline_names_every_change_feature_first():
    h = section("hole_wider_and_longer").headline
    assert h.startswith("2 changes — through hole at (50, 25) got wider: Ø8 → Ø10 mm; part got 30 mm longer in X")
    assert h.endswith("— volume +30%")


def test_headline_counts_what_it_does_not_name():
    from theseus.compare import _changes_headline

    changes = [{"plain": f"change {i}; detail", "what": "x"} for i in range(5)]
    assert _changes_headline(changes) == "change 0; change 1 (+3 more)"
    assert _changes_headline(changes[:1]) == "change 0; detail"


def test_units_mismatch_leads_and_lists_no_nonsense():
    s = section("units_mislabeled")
    assert s.headline.startswith("these look like different units (mm vs in)")
    assert "but the shape is the same" in s.headline
    assert "%" not in s.headline and "×" not in s.headline
    body = s.markdown()
    assert "over 1000%" not in body and "Volume:" not in body and "Size as saved:" in body
    assert s.status != "identical"


def test_rotation_about_the_origin_says_no_centre():
    assert section("part_rotated").headline == "part rotated 90° about Z; shape unchanged"
    from theseus.compare import _motion_plain

    text = _motion_plain({"rotation_deg": 30.0, "axis": [0, 0, 1], "center": [50, 25, 0], "translation": [0, 0, 0]})
    assert text == "part rotated 30° about Z around the point (50, 25)"


def test_side_effects_line_is_plain():
    lines = section("hole_wider").markdown().splitlines()
    note = next(line for line in lines if "Side effects" in line)
    assert note.startswith("  - Side effects (not counted as changes): ") and "- +" not in note


# --- numbers ----------------------------------------------------------------------------------

def test_a_nonzero_change_never_prints_as_zero():
    from theseus.diff.plain import moved

    assert num(1e-7, 1e-7) == "0.0000001" and num(5e-7, 5e-7) == "0.0000005"
    assert num(200.0000001, 1e-7) != num(200, 1e-7)
    assert moved([5e-7, 0, 0]) == "0.0000005 mm in +X"
    assert num(4e-16) == "0" and num(1e-12, 0.01) == "0"  # noise next to a real step stays 0


def test_one_volume_cap():
    assert VOLUME_PERCENT_CAP == 1000.0 and VOLUME_PERCENT_CAP_TEXT == "over 1000%"
    assert percent(131088512, 8000) == "over 1000%"
    assert percent(1 - 8000, 8000) == "-99.99%" and percent(-8000, 8000) == "-100%"


# --- PR table ---------------------------------------------------------------------------------

@pytest.mark.parametrize("status,headline,cell", [
    ("micro", "tiny change only: part got 0.001 mm longer (under 0.01 mm)", "part got 0.001 mm longer (under 0.01 mm)"),
    ("new", "new file — 20 × 20 × 20 mm", "20 × 20 × 20 mm"),
    ("identical", "identical (re-export)", "identical (re-export)"),
    ("changed", "1 change — hole moved", "1 change — hole moved"),
])
def test_table_cell_drops_only_a_whole_label(status, headline, cell):
    assert table_headline(Section("p", None, status, "", [], headline)) == cell
    assert not table_headline(Section("p", None, status, "", [], headline)).startswith("only")


def test_readme_table_rows_match_real_output():
    readme = open(os.path.join(os.path.dirname(__file__), "..", "docs", "details.md"), encoding="utf-8").read()
    assert "| `plate.step` | tiny change | part got 0.001 mm longer" in readme
    assert "| `housing.step` | identical | identical (re-export) |" in readme
    r = run("hole_wider")
    table = build_report({"part.step": (r["old"], r["new"], r["precise"], r.get("warnings"))})
    assert f"| `part.step` | {PLAIN_STATUS_LABEL['changed']} | 1 change — through hole at (50, 25)" in table


# --- load errors ------------------------------------------------------------------------------

def test_load_error_names_the_file_once():
    t = "C:/tmp/x1.step"
    damaged = explain_load_error(f"failed to parse {t}: this STEP file looks incomplete or damaged — re-export it "
                                 "from your CAD app.", t, "bad.step", "new")
    assert damaged == "bad.step (new version) looks incomplete or damaged — re-export it from your CAD app."
    native = explain_load_error(f"{t} is a SolidWorks part: export it as STEP.", t, "p.sldprt", "old")
    assert native == "p.sldprt (old version) is a SolidWorks part: export it as STEP."
    assert explain_load_error("boom", None, "a.step", "old") == "a.step (old version): boom"


def test_not_cad_gets_the_per_format_reason(tmp_path):
    f = tmp_path / "notes.step"
    f.write_text("hello there")
    text = explain_load_error(f"{f} is not a recognised CAD file", str(f), "notes.step", "new")
    assert text.startswith("notes.step (new version)") and text.count("notes.step") == 1 and str(tmp_path) not in text


# --- textconv / setup git ---------------------------------------------------------------------

def test_textconv_missing_file_is_plain(capsysbinary):
    assert main(["textconv", "no_such_part.step"]) == 0
    out = capsysbinary.readouterr().out.decode("utf-8")
    assert out == "theseus: can't find no_such_part.step. Check the spelling and the folder.\n"
    assert "Errno" not in out


def test_textconv_command_carries_the_version_and_no_stderr_redirect():
    from theseus import __version__

    command = integrate.textconv_command()
    assert f"textconv --cache-key {__version__} " in command and "2>/dev/null" not in command
    assert integrate.configured_exe(command) == integrate._exe_argv()[0]


def test_setup_git_prints_a_short_plain_summary(repo, capsys):  # noqa: F811
    assert main(["setup", "git"]) == 0
    out = capsys.readouterr().out
    assert "f() {" not in out and "git config" not in out and "textconv" not in out
    assert "Using Git LFS?" not in out and "summary cache" not in out
    assert "git diff now runs " in out and "Done:" in out


def test_setup_git_mentions_lfs_only_when_the_repo_uses_it(repo):  # noqa: F811
    (repo / ".gitattributes").write_text("*.psd filter=lfs diff=lfs merge=lfs -text\n")
    assert any("Git LFS" in line for line in integrate.setup_git(str(repo)))


def test_textconv_progress_line_goes_to_a_terminal_only(monkeypatch, tmp_path):
    # Without a terminal on stderr there's nobody to tell: no progress stream.
    r = subprocess.run([sys.executable, "-c", "import theseus.cli as c, sys; print(c._quiet_stderr() is None)"],
                       capture_output=True, text=True)
    assert r.stdout.strip() == "True"


def test_git_shows_the_textconv_summary(repo):  # noqa: F811
    from test_precision import plate, write_step

    integrate.setup_git(str(repo))
    write_step(plate(hole_r=4.002), str(repo / "PART.STEP"))
    r = subprocess.run(["git", "diff", "PART.STEP"], cwd=repo, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and "+  through hole Ø8.004 at (50, 25)" in r.stdout
    assert "Traceback" not in r.stderr


def test_diff_with_an_unknown_revision_is_plain(repo, capsys):  # noqa: F811
    assert main(["diff", "nosuchrev", "--no-open", "--no-images"]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "'nosuchrev' isn't a branch, tag or commit" in err and "fatal" not in err


def test_diff_passes_views_through(monkeypatch, repo, tmp_path):  # noqa: F811
    seen = {}

    def fake(base, head, out, **kw):
        seen.update(kw)
        return str(tmp_path / "r.html"), {}, {}, []

    monkeypatch.setattr("theseus.local.diff_repo", fake)
    main(["diff", "--views", "--no-open", "--out", str(tmp_path / "o")])
    assert seen.get("views") is True


# --- argparse ---------------------------------------------------------------------------------

@pytest.mark.parametrize("argv,want", [
    (["compare", "a.step", "b.step", "--units", "furlong"], "unknown unit 'furlong'. Use one of: mm, cm, m, in, ft, um."),
    (["setup", "foo"], "can't set up 'foo'. Use `theseus setup git` or `theseus setup github`."),
    (["compare", "a.step"], "needs two files: the old version and the new one."),
    (["compare", "a", "b", "--abs-threshold-mm", "-1"], "--abs-threshold-mm must be 0 or more"),
])
def test_argparse_errors_are_plain(argv, want, capsys):
    with pytest.raises(SystemExit) as e:
        main(argv)
    err = capsys.readouterr().err
    assert e.value.code == EXIT_ERROR and want in err
    assert "usage:" not in err and "invalid choice" not in err and "the following arguments" not in err


def test_units_help_matches_what_the_code_does(capsys):
    with pytest.raises(SystemExit):
        main(["compare", "--help"])
    out = re.sub(r"\s+", " ", capsys.readouterr().out)
    assert "a 3MF without a unit" in out and "doesn't apply" not in out


# --- Windows console --------------------------------------------------------------------------

class _Stream(io.TextIOWrapper):
    def __init__(self, encoding: str, tty: bool):
        super().__init__(io.BytesIO(), encoding=encoding, errors="strict")
        self._tty = tty

    def isatty(self):
        return self._tty


@pytest.mark.parametrize("encoding", ["cp437", "cp1252"])
def test_legacy_console_gets_ascii_not_mojibake(monkeypatch, encoding):
    out, err = _Stream(encoding, True), _Stream(encoding, True)
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    cli._utf8_output()
    out.write("hole at (50, 25) got wider: Ø8 → Ø10 mm — 20 × 20 mm")
    out.flush()
    text = out.buffer.getvalue().decode(encoding)
    # Each symbol the code page has stays (cp1252 has Ø, — and ×); the rest are spelled in ASCII.
    want = {"cp437": "hole at (50, 25) got wider: dia 8 -> dia 10 mm - 20 x 20 mm",
            "cp1252": "hole at (50, 25) got wider: Ø8 -> Ø10 mm — 20 × 20 mm"}
    assert text == want[encoding]


def test_pipe_gets_utf8(monkeypatch):
    out, err = _Stream("cp1252", False), _Stream("cp1252", False)
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    cli._utf8_output()
    out.write("Ø8 → Ø10")
    out.flush()
    assert out.buffer.getvalue().decode("utf-8") == "Ø8 → Ø10"


def test_unicode_console_is_left_alone(monkeypatch):
    out, err = _Stream("utf-8", True), _Stream("utf-8", True)
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    cli._utf8_output()
    assert out.errors == "strict"
