"""`theseus setup git` robustness: absolute path + fallback, LFS ordering, --check, cache version."""

import os
import re
import subprocess
import sys

import pytest

from theseus import integrate

sys.path.insert(0, os.path.dirname(__file__))
from test_local import PACKAGE_PARENT, git, repo  # noqa: E402,F401
from test_precision import plate, write_step  # noqa: E402


def attr(repo, name="PART.STEP"):
    return git("check-attr", "diff", "--", name, cwd=repo).strip().rsplit(": ", 1)[-1]


def change(repo):
    write_step(plate(hole_r=4.002), str(repo / "PART.STEP"))
    return subprocess.run(["git", "diff", "PART.STEP"], cwd=repo, capture_output=True, text=True, encoding="utf-8")


def test_broken_textconv_falls_back_to_raw_file_instead_of_failing_git(repo):
    integrate.setup_git(str(repo))
    git("config", "diff.theseus.textconv", integrate.textconv_command().replace(integrate._exe_argv()[0], "/nonexistent/py"), cwd=repo)
    r = change(repo)
    # The raw STEP text is diffed. Its header (ISO-10303-21) shows only when the export timestamp
    # differs, i.e. the two writes fall in different seconds, so look for STEP entity lines instead.
    assert r.returncode == 0 and re.search(r"^[-+ ]#\d+ = [A-Z_]+\(", r.stdout, re.M)
    assert "theseus summary" not in r.stdout


def test_textconv_works_with_spaces_in_the_executable_path(repo, tmp_path, monkeypatch):
    d = tmp_path / "my tools"
    d.mkdir()
    script = d / "theseus"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable.replace(chr(92), "/")}" -m theseus "$@"\n', newline="\n")
    script.chmod(0o755)  # Linux/macOS run it only if it's executable
    monkeypatch.setattr(integrate, "_exe_argv", lambda: [str(script).replace(chr(92), "/")])
    integrate.setup_git(str(repo))
    assert "my tools" in git("config", "diff.theseus.textconv", cwd=repo)
    out = change(repo).stdout
    assert "+  cylinder along Z Ø8.004 at (50, 25)" in out  # textconv ran: 3-decimal summary


def test_lfs_tracking_after_setup_is_repaired_and_diff_theseus_wins(repo):
    integrate.setup_git(str(repo))
    with open(repo / ".gitattributes", "a", newline="\n") as f:
        f.write("*.step filter=lfs diff=lfs merge=lfs -text\n*.STEP filter=lfs diff=lfs merge=lfs -text\n")
    assert attr(repo) == "lfs"
    ok, lines = integrate.setup_git_check(str(repo))
    assert not ok and any("LFS overrides" in l and "theseus setup git" in l for l in lines)
    done = integrate.setup_git(str(repo))
    assert not any("already up to date" in d for d in done)
    assert attr(repo) == "theseus"
    assert git("check-attr", "filter", "--", "PART.STEP", cwd=repo).strip().endswith("lfs")
    assert integrate.setup_git(str(repo))[0] == ".gitattributes already up to date"


def test_check_passes_after_setup_and_fails_before(repo):
    assert not integrate.setup_git_check(str(repo))[0]
    integrate.setup_git(str(repo))
    ok, lines = integrate.setup_git_check(str(repo))
    assert ok, lines


def test_setup_clears_summary_cache_when_the_command_changes(repo):
    from theseus import __version__

    integrate.setup_git(str(repo))
    assert f"--cache-key {__version__}" in git("config", "diff.theseus.textconv", cwd=repo)
    git("notes", "--ref=refs/notes/textconv/theseus", "add", "-m", "old", "HEAD", cwd=repo)
    integrate.setup_git(str(repo))  # same command: kept
    assert git("notes", "--ref=refs/notes/textconv/theseus", "list", cwd=repo).strip()
    old = integrate.textconv_command().replace(f"--cache-key {__version__}", "--cache-key 0.0")
    git("config", "diff.theseus.textconv", old, cwd=repo)  # as an older theseus wrote it
    integrate.setup_git(str(repo))
    assert not git("for-each-ref", "refs/notes/textconv/theseus", cwd=repo).strip()


def test_attributes_mark_cad_files_as_not_text_and_not_in_diff_noise(repo):
    integrate.setup_git(str(repo))
    assert git("check-attr", "text", "--", "PART.STEP", cwd=repo).strip().endswith("unset")


def test_diff_tip_only_when_repo_is_not_set_up(repo, capsys, tmp_path):
    from theseus.local import diff_repo
    diff_repo(None, None, str(tmp_path / "o"), images=False)
    assert "tip: run `theseus setup git`" in capsys.readouterr().err
    integrate.setup_git(str(repo))
    diff_repo(None, None, str(tmp_path / "o"), images=False)
    assert "tip:" not in capsys.readouterr().err


def test_default_base_says_what_it_chose(repo, capsys):
    from theseus.local import default_base
    assert default_base() 
    assert "theseus diff <branch-or-commit>" in capsys.readouterr().err
    git("branch", "-m", "trunk", cwd=repo)
    assert default_base() == "HEAD"
    assert "no main, master" in capsys.readouterr().err


def test_report_folder_differs_for_same_named_repos(tmp_path, monkeypatch):
    from theseus.local import default_out_dir
    outs = []
    for parent in ("a", "b"):
        r = tmp_path / parent / "repo"
        r.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=r, check=True)
        monkeypatch.chdir(r)
        outs.append(default_out_dir("diff-repo"))
    assert outs[0] != outs[1]


def test_diff_works_with_no_git_identity(repo, tmp_path, monkeypatch):
    # cachetextconv writes git notes, which fail with exit 128 when no identity exists.
    home = tmp_path / "emptyhome"
    home.mkdir()
    for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(k, raising=False)
    for k in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(k, str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "none"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    # Drop the fixture's name/email, and stop git from guessing one from the computer (macOS does).
    for key in ("user.name", "user.email"):
        subprocess.run(["git", "config", "--unset", key], cwd=repo)
    subprocess.run(["git", "config", "user.useConfigOnly", "true"], cwd=repo, check=True)
    assert not integrate._has_identity(str(repo))
    lines = integrate.setup_git(str(repo))
    assert git("config", "diff.theseus.cachetextconv", cwd=repo).strip() == "false"
    assert any("this computer only" in x for x in lines)
    assert change(repo).returncode == 0


def test_exe_prefers_running_install(monkeypatch):
    argv = integrate._exe_argv()
    here = os.path.dirname(os.path.abspath(sys.executable)).replace("\\", "/")
    assert argv[0].startswith(here) or argv[1:] == ["-m", "theseus"]
