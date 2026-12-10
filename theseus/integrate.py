"""`theseus setup git` and `theseus setup github`: wire theseus into a repository in one command.

`setup git` makes plain `git diff`, `git log -p` and any git GUI show CAD files as readable text
(through `theseus textconv`), on any host — GitLab, Bitbucket, a server in the office, offline.
`setup github` writes the workflow that puts a report comment on every pull request.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from theseus.formats import extensions, paths_filter

ATTRIBUTES_BEGIN = "# >>> theseus: show CAD file changes as text in git diff"
ATTRIBUTES_END = "# <<< theseus"
WORKFLOW_PATH = os.path.join(".github", "workflows", "theseus.yml")
ACTION = "arkapravopal04/theseus@v1"


def _case_glob(ext: str) -> str:
    # .gitattributes patterns are case-sensitive; PART.STEP needs to match as well as part.step.
    return "*." + "".join(f"[{c}{c.upper()}]" if c.isalpha() else c for c in ext[1:])


def attributes_block() -> str:
    # -text: never convert line endings of CAD files (core.autocrlf=true would otherwise warn on
    # every .step and could alter the file); it doesn't affect the diff driver.
    lines = [ATTRIBUTES_BEGIN] + [f"{_case_glob(ext)} diff=theseus -text" for ext in extensions()] + [ATTRIBUTES_END]
    return "\n".join(lines) + "\n"


def theseus_argv() -> list[str]:
    """How to run theseus from outside (git, an MCP client): the install that is running now (its
    console script next to this interpreter: Scripts/theseus.exe on Windows, bin/theseus
    elsewhere), else this interpreter with -m theseus, else the first theseus on PATH. Never the
    first theseus on PATH while this install has its own, since that can be an older copy (for
    example a pipx install next to a venv). Absolute native paths."""
    if sys.executable:
        scripts = os.path.dirname(os.path.abspath(sys.executable))
        for name in ("theseus.exe", "theseus"):
            mine = os.path.join(scripts, name)
            if os.path.isfile(mine):
                return [mine]
        return [os.path.abspath(sys.executable), "-m", "theseus"]
    found = shutil.which("theseus")
    return [os.path.abspath(found)] if found else ["theseus"]


def _exe_argv() -> list[str]:
    """theseus_argv() with forward slashes, for the git shell command line."""
    return [a.replace("\\", "/") for a in theseus_argv()]


def _dq(text: str) -> str:
    return "".join("\\" + c if c in '\\"$`' else c for c in text)


CACHE_REF = "refs/notes/textconv/theseus"


def textconv_command() -> str:
    """The command git runs (through its shell, which appends the file name as "$@"): absolute
    path, and if theseus fails for any reason git shows the raw file instead of dying (a broken
    textconv makes `git log -p` fail with exit 128 for the whole repo).

    It carries the theseus version (`--cache-key`): git keeps textconv results (cachetextconv) only
    while the command stays the same, so a new version's `setup git` drops the old summaries by
    itself. Theseus silences its own stderr apart from one "reading..." line on a slow file, so
    no `2>/dev/null` here: git shows that line while it waits."""
    from theseus import __version__

    argv = _exe_argv()
    exe = " ".join(f'"{_dq(a)}"' for a in argv)
    run = f'{exe} textconv --cache-key {__version__} "$1" || cat "$1"'
    # A theseus that has gone (uninstalled, moved venv): the raw file, without a shell error each time.
    return f'f() {{ if [ -e "{_dq(argv[0])}" ]; then {run}; else cat "$1"; fi; }}; f'


def configured_exe(command: str) -> str:
    """The theseus path inside a configured textconv command."""
    import re

    m = re.search(r'"((?:[^"\\]|\\.)+)"', command)
    return re.sub(r"\\(.)", r"\1", m.group(1)) if m else (command.split() or [""])[0]


def _strip_block(text: str) -> str:
    if ATTRIBUTES_BEGIN in text and ATTRIBUTES_END in text:
        start = text.index(ATTRIBUTES_BEGIN)
        end = text.index(ATTRIBUTES_END, start) + len(ATTRIBUTES_END)
        if text[end:end + 1] == "\n":
            end += 1
        text = (text[:start].rstrip("\n") + "\n" if text[:start].strip() else "") + text[end:].lstrip("\n")
    return text


def _replace_block(text: str, block: str) -> str:
    """Put our block at the END: attributes later in the file win, and `git lfs track "*.step"`
    appends `diff=lfs`, which would otherwise override ours."""
    text = _strip_block(text)
    if text and not text.endswith("\n"):
        text += "\n"
    return text + ("\n" if text else "") + block


def _git(root: str, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode:
        raise subprocess.CalledProcessError(r.returncode, args, r.stdout, r.stderr)
    return r.stdout.strip()


def _lfs_cad_lines(text: str) -> list[str]:
    """Lines outside our block that put CAD files in LFS (so would set diff=lfs/filter=lfs)."""
    rest = _strip_block(text)
    cad = {e.lstrip(".").lower() for e in extensions()}
    out = []
    for line in rest.splitlines():
        if "=lfs" in line and not line.lstrip().startswith("#"):
            pattern = line.split()[0].lower()
            if any(pattern.endswith("." + e) or "[" in pattern and e in pattern.replace("[", "").replace("]", "")
                   for e in cad):
                out.append(line.strip())
    return out


def setup_git(root: str) -> list[str]:
    """Add the diff driver to .gitattributes and git config. Safe to run again (it rewrites its
    own block, always last, instead of duplicating it). Returns what was done, one line each."""
    path = os.path.join(root, ".gitattributes")
    old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    new = _replace_block(old, attributes_block())
    done = []
    lfs_lines = _lfs_cad_lines(old)
    if new != old:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(new)
        moved = ATTRIBUTES_BEGIN in old
        done.append(f"{'updated' if moved else 'created' if not old else 'added to'} .gitattributes "
                    f"({len(extensions())} CAD file types)")
    else:
        done.append(".gitattributes already up to date")
    if lfs_lines:
        done.append("Git LFS stores the CAD files here: that stays as it is, and git diff still shows them "
                    "as text. If you `git lfs track` more CAD types later, run `theseus setup git` again.")
    elif _uses_lfs(root):
        done.append("This repo uses Git LFS: if you later `git lfs track` CAD files, run `theseus setup git` again.")

    command = textconv_command()
    before = _git(root, "config", "--get", "diff.theseus.textconv", check=False)
    # cachetextconv stores results as git notes, and git refuses to write a note (so `git diff`
    # exits 128 "Author identity unknown") when no user.name/email exists. Cache only if one does.
    cache = "true" if _has_identity(root) else "false"
    for key, value in (("diff.theseus.textconv", command), ("diff.theseus.cachetextconv", cache)):
        subprocess.run(["git", "-C", root, "config", key, value], check=True)
    if before != command:
        # Git drops cached results itself when the command changes; clearing them here as well
        # makes sure no summary from another version or install survives.
        _git(root, "update-ref", "-d", CACHE_REF, check=False)
    _git(root, "config", "--unset", "diff.theseus.version", check=False)  # used by theseus 1.4.0 and older
    shown = " ".join(theseus_argv())  # `.../python -m theseus` when there's no theseus script
    done.append(f"git diff now runs {shown} for CAD files. This is set for this computer "
                "only (in .git/config): each teammate runs `theseus setup git` once after cloning.")
    if cache == "false":
        done.append("Git has no name/email set here, so it can't remember theseus results between runs and "
                    "git diff will be slower. Set them (`git config user.name ...`, `git config user.email ...`), "
                    "then run `theseus setup git` again.")
    return done


def _has_identity(root: str) -> bool:
    r = subprocess.run(["git", "-C", root, "var", "GIT_COMMITTER_IDENT"], capture_output=True, text=True)
    return r.returncode == 0 and "(none)" not in r.stdout


def is_wired(root: str) -> bool:
    """True when git in this repo uses the theseus driver for CAD files (cheap check)."""
    if not _git(root, "config", "--get", "diff.theseus.textconv", check=False):
        return False
    return _git(root, "check-attr", "diff", "--", "x.step", check=False).endswith("theseus")


_TINY_STL = ("solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\n"
             "endloop\nendfacet\nendsolid t\n")


def setup_git_check(root: str) -> tuple[bool, list[str]]:
    """Is this repo wired up, does the textconv command actually run, does LFS override it?
    Returns (ok, lines); each problem line ends with its fix."""
    import tempfile

    lines, ok = [], True

    def bad(msg: str) -> None:
        nonlocal ok
        ok = False
        lines.append("PROBLEM  " + msg)

    configured = _git(root, "config", "--get", "diff.theseus.textconv", check=False)
    if not configured:
        bad("git isn't set up to show CAD files as text here. Fix: run `theseus setup git`")
    else:
        exe = configured_exe(configured)
        if not os.path.exists(exe):
            bad(f"the theseus that git was set up with is gone ({exe}). Fix: run `theseus setup git` again")
        elif configured != textconv_command():
            lines.append("note     git is set up with another theseus (another install or version). "
                         "Fix: run `theseus setup git` to use this one")
        else:
            lines.append("ok       git diff runs theseus for CAD files")
    if (_git(root, "config", "--get", "diff.theseus.cachetextconv", check=False) == "true"
            and not _has_identity(root)):
        bad("git is set to remember theseus results, but has no user.name/user.email to do it with, so "
            "`git diff` would fail. Fix: run `theseus setup git`")

    overridden = []
    for ext in extensions():
        value = _git(root, "check-attr", "diff", "--", "x" + ext, check=False).rsplit(": ", 1)[-1]
        if value != "theseus":
            overridden.append((ext, value))
    if not overridden:
        lines.append("ok       .gitattributes sends CAD files to theseus")
    else:
        names = sorted({v for _, v in overridden})
        if "lfs" in names:
            bad("Git LFS overrides the theseus diff driver "
                f"({', '.join(e for e, v in overridden if v == 'lfs')}). Fix: run `theseus setup git` "
                "(keeps LFS storage, moves the theseus lines after the LFS ones)")
        else:
            bad(f"CAD files use diff={'/'.join(names)} instead of theseus. Fix: run `theseus setup git`, "
                "or check subfolder .gitattributes files")

    with tempfile.TemporaryDirectory() as tmp:
        sample = os.path.join(tmp, "check.stl")
        with open(sample, "w") as f:
            f.write(_TINY_STL)
        try:
            r = subprocess.run([*_exe_argv(), "textconv", sample], capture_output=True, timeout=120)
            works = r.returncode == 0 and b"triangles" in r.stdout
        except (OSError, subprocess.SubprocessError):
            works = False
    if works:
        lines.append("ok       the theseus command runs")
    else:
        bad("running `theseus textconv` failed. Fix: reinstall theseus, then run `theseus setup git`")
    return ok, lines


def _uses_lfs(root: str) -> bool:
    path = os.path.join(root, ".gitattributes")
    return os.path.exists(path) and "filter=lfs" in open(path, encoding="utf-8").read()


def workflow_yaml(lfs: bool = False) -> str:
    paths = "\n".join(f"      - '{glob}'" for glob in paths_filter())
    checkout_with = "{ fetch-depth: 0, lfs: true }" if lfs else "{ fetch-depth: 0 }"
    return f"""\
# Posts a theseus report on every pull request that changes a CAD file: what changed, where,
# and by how much, with before/after/difference images. Written by `theseus setup github`.
name: theseus
on:
  pull_request:
    # Path filters are case-sensitive; [sS]-style classes match PART.STEP and part.step alike.
    paths:
{paths}
permissions:
  contents: write        # images are stored on a separate `theseus-assets` branch
  pull-requests: write   # to post the report comment
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: {checkout_with}   # full history: the diff needs the base commit
      - uses: {ACTION}
"""


class SetupError(Exception):
    pass


def setup_github(root: str, force: bool = False) -> list[str]:
    path = os.path.join(root, WORKFLOW_PATH)
    lfs = _uses_lfs(root)
    content = workflow_yaml(lfs)
    if os.path.exists(path):
        if open(path, encoding="utf-8").read() == content:
            return [f"{WORKFLOW_PATH} already up to date"]
        if not force:
            raise SetupError(f"{WORKFLOW_PATH} already exists and differs; re-run with --force to replace it")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return [f"wrote {WORKFLOW_PATH}" + (" (with Git LFS enabled, since this repo uses it)" if lfs else "")]
