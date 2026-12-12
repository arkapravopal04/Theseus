"""Reports on your own machine: `theseus compare`, `theseus diff` and `theseus app` all end here,
in a folder holding report.html plus each file's images and 3D viewer."""

from __future__ import annotations

import hashlib
import os
import pathlib
import sys
import subprocess
import tempfile
import webbrowser

from theseus.ci import DEFAULT_MAX_FILE_MB, Images, Results, analyze
from theseus.compare import (DEFAULT_THRESHOLDS, Thresholds, explain_load_error, file_section, images_error_text,
                             precise_error_text)
from theseus.fmt import fmt_len
from theseus.gitops import _git, changed_files, merge_base, repo_root
from theseus.isolate import DEFAULT_TIMEOUT_S, analyze_isolated
from theseus.publish import slug
from theseus.report_html import PLAIN_STATUS_LABEL, STATUS_LABEL, render_html

REPORT_NAME = "report.html"


def default_out_dir(name: str) -> str:
    """Somewhere out of the way that's the same each time, so reports don't pile up."""
    if name.startswith("diff-"):
        # Two repos with the same folder name must not share (and overwrite) one report folder.
        try:
            root = os.path.realpath(repo_root())
            name += "-" + hashlib.sha1(root.lower().encode("utf-8")).hexdigest()[:6]
        except (subprocess.CalledProcessError, OSError):
            pass
    return os.path.join(tempfile.gettempdir(), "theseus", slug(name))


def _start_display() -> None:
    from theseus.render import display

    display.backend()  # start a virtual display once (if needed), for every worker to share


def _relative(images: Images, out_dir: str) -> Images:
    return {path: {kind: os.path.relpath(f, out_dir).replace(os.sep, "/") for kind, f in kinds.items()}
            for path, kinds in images.items()}


def write_report(out_dir: str, results: Results, renamed_from: dict[str, str], errors: list[str], images: Images,
                 thresholds: Thresholds, title: str, subtitle: str, technical: bool = False) -> str:
    page = render_html(results, thresholds, renamed_from, _relative(images, out_dir), errors, title, subtitle, technical)
    path = os.path.normpath(os.path.join(out_dir, REPORT_NAME))
    with open(path, "w", encoding="utf-8") as f:
        f.write(page)
    return path


def summary_lines(results: Results, renamed_from: dict[str, str], thresholds: Thresholds,
                  technical: bool = False) -> list[str]:
    """One line per file for the terminal. Plain: "name: 1 change — slot got 3 mm narrower (46 → 43 mm) —
    volume +4.0%". Technical: name, verdict, largest difference, headline (the original line)."""
    lines = []
    for path, value in results.items():
        old, new, precise = value[:3]
        s = file_section(path, old, new, thresholds, renamed_from.get(path), precise, technical,
                         value[3] if len(value) > 3 else None)
        if s is None:
            continue
        if technical:
            largest = f", largest {fmt_len(s.largest_mm)}" if s.largest_mm else ""
            lines.append(f"{path}: {STATUS_LABEL[s.status]}{largest}" + (f" — {s.headline}" if s.headline else ""))
        else:
            lines.append(f"{path}: {s.headline or PLAIN_STATUS_LABEL[s.status]}")
    return lines


def compare_files(old: str | None, new: str | None, out_dir: str, *, units: str | None = None,
                  thresholds: Thresholds = DEFAULT_THRESHOLDS, timeout: float = DEFAULT_TIMEOUT_S,
                  names: tuple[str | None, str | None] | None = None, images: bool = True,
                  technical: bool = False, views: bool = False, on_text=None,
                  on_stage=None) -> tuple[str, Results, list[str]]:
    """Compare two files into out_dir. `names` are what to call them in the report (the app's
    uploads live in a temp folder under names nobody chose). Returns (report path, results, errors).
    on_text(lines): called with the summary lines as soon as the comparison is done, before images
    are drawn. views: also draw the slow standard-views sheet. on_stage(stage): called as the work
    moves on to "loading", "comparing" and "drawing"."""
    old_name, new_name = names or (old and os.path.basename(old), new and os.path.basename(new))
    name = new_name or old_name
    os.makedirs(out_dir, exist_ok=True)
    image_dir = os.path.join(out_dir, slug(name)) if images else None
    if images:
        _start_display()

    def early(result: dict) -> None:
        if on_text and not (result.get("old_error") or result.get("new_error") or result.get("not_cad")):
            on_text(summary_lines({name: (result["old"], result["new"], result["precise"], result.get("warnings"))},
                                  {}, thresholds, technical))

    result = analyze_isolated(old, new, timeout, units, image_dir, name, views=views,
                              on_text=early if on_text else None, on_stage=on_stage)

    errors: list[str] = []
    for label, err, path, shown in (("old", result["old_error"], old, old_name),
                                    ("new", result["new_error"], new, new_name)):
        if err:
            errors.append(explain_load_error(err, path, shown, label, technical))
    results: Results = {}
    if not errors:
        results[name] = (result["old"], result["new"], result["precise"], result.get("warnings") or [])
        if result["precise_error"]:
            errors.append(precise_error_text(name, result["precise_error"], technical))
        if result["images_error"]:
            errors.append(images_error_text(name, result["images_error"], technical))
    if technical and result["images"].get("viewer"):
        from theseus.viewer import use_technical_wording

        use_technical_wording(os.path.join(image_dir, result["images"]["viewer"]))
    found = {name: {k: os.path.join(image_dir, v) for k, v in result["images"].items()}} if result["images"] else {}

    title = f"{old_name} → {new_name}" if old_name and new_name else (new_name or old_name)
    report = write_report(out_dir, results, {}, errors, found, thresholds, "theseus: " + title,
                          "Compared on this computer" if technical else "", technical)
    return report, results, errors


def default_base() -> str:
    """Where the current branch forked from the default branch (origin/HEAD, main or master).
    On the default branch itself that's HEAD, so `theseus diff` shows uncommitted changes.
    Says on stderr which base it chose and how to pick another."""
    candidates = []
    try:
        candidates.append(_git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD").decode().strip())
    except subprocess.CalledProcessError:
        pass
    candidates += ["origin/main", "origin/master", "main", "master"]
    hint = "to compare against something else: theseus diff <branch-or-commit>"
    for ref in candidates:
        try:
            _git("rev-parse", "--verify", "--quiet", ref + "^{commit}")
        except subprocess.CalledProcessError:
            continue
        base = merge_base(ref, "HEAD")
        try:
            head = _git("rev-parse", "HEAD").decode().strip()
        except subprocess.CalledProcessError:
            head = ""
        if base == head:
            print(f"comparing your uncommitted changes against HEAD (you're on {ref}); {hint}", file=sys.stderr)
        else:
            print(f"comparing against where this branch left {ref} ({base[:8]}); {hint}", file=sys.stderr)
        return base
    print(f"no main, master or origin/HEAD branch found: comparing your uncommitted changes against HEAD; {hint}",
          file=sys.stderr)
    return "HEAD"


def diff_repo(base: str | None, head: str | None, out_dir: str, *, units: str | None = None,
              thresholds: Thresholds = DEFAULT_THRESHOLDS, timeout: float = DEFAULT_TIMEOUT_S,
              images: bool = True, technical: bool = False,
              views: bool = False) -> tuple[str, Results, dict[str, str], list[str]]:
    """Every CAD file changed between base and head (None: the working tree, including files
    not yet added). Must be called from inside the repository. views: also draw the slow
    standard-views sheet for each file."""
    out_dir = os.path.abspath(out_dir)
    os.chdir(repo_root())
    base = base or default_base()
    from theseus.integrate import is_wired
    if not is_wired(os.getcwd()):
        print("tip: run `theseus setup git` so git log/diff show CAD changes", file=sys.stderr)
    changes = changed_files(base, head)
    os.makedirs(out_dir, exist_ok=True)
    if images and changes:
        _start_display()
    results, renamed_from, errors, found = analyze(
        changes, base, head, timeout=timeout, max_bytes=DEFAULT_MAX_FILE_MB * 1024 * 1024, units=units,
        image_root=os.path.join(out_dir, "images") if images else None, technical=technical, views=views)

    def describe(rev: str) -> str:
        try:
            return _git("rev-parse", "--short", rev).decode().strip()
        except subprocess.CalledProcessError:
            return rev

    repo = os.path.basename(os.getcwd())
    subtitle = f"{repo}: {describe(base)} → {describe(head) if head else 'working tree'}"
    report = write_report(out_dir, results, renamed_from, errors, found, thresholds, f"theseus: {repo}", subtitle,
                          technical)
    return report, results, renamed_from, errors


def open_in_browser(path: str) -> bool:
    try:
        return webbrowser.open(pathlib.Path(path).resolve().as_uri())
    except webbrowser.Error:
        return False
