"""The `theseus` command.

    theseus app                     drag-and-drop comparison in the browser
    theseus compare OLD NEW         compare two files, open the report
    theseus diff [BASE] [HEAD]      every CAD file changed in this git repo, in one report
    theseus setup git               make `git diff` show CAD changes as text
    theseus setup github            add the pull-request workflow to this repo
    theseus mcp                     run an MCP server over stdio for AI agents
    theseus textconv FILE           a CAD file as text (what `setup git` uses)
    theseus [OLD] NEW --out r.md    the original interface: a markdown report

Exit codes: 0 success, 2 a file couldn't be read/written (argparse also uses 2 for bad usage).
"""

from __future__ import annotations

import argparse
import difflib
import os
import sys

import theseus
from theseus.compare import SENSITIVITY, build_report, thresholds_for
from theseus.formats import extensions, is_candidate
from theseus.formats.units import MM_PER_UNIT

EXIT_OK = 0
EXIT_ERROR = 2

COMMANDS = ("app", "compare", "diff", "doctor", "mcp", "setup", "textconv")


def _non_negative(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} isn't a number") from None
    if not value >= 0:  # also rejects nan
        raise argparse.ArgumentTypeError(f"must be 0 or more (got {text})")
    return value


# argparse's own wording for a bad command line, said plainly: (pattern, replacement) on its message.
_PLAIN_ERRORS = [
    (r"argument --units: invalid choice: '([^']*)' \(choose from (.*)\)",
     lambda m: f"unknown unit '{m.group(1)}'. Use one of: {m.group(2).replace(chr(39), '')}."),
    (r"argument --sensitivity: invalid choice: '([^']*)' \(choose from (.*)\)",
     lambda m: f"unknown sensitivity '{m.group(1)}'. Use one of: {m.group(2).replace(chr(39), '')}."),
    (r"argument target: invalid choice: '([^']*)'.*",
     lambda m: f"can't set up '{m.group(1)}'. Use `theseus setup git` or `theseus setup github`."),
    (r"the following arguments are required: target",
     lambda m: "set up what? Use `theseus setup git` or `theseus setup github`."),
    (r"the following arguments are required: old, new|the following arguments are required: new",
     lambda m: "needs two files: the old version and the new one."),
    (r"the following arguments are required: file", lambda m: "needs a file."),
    (r"argument (--[\w-]+): expected one argument", lambda m: f"{m.group(1)} needs a value."),
    (r"argument (--[\w-]+): (.*)", lambda m: f"{m.group(1)} {m.group(2)}"),
    (r"unrecognized arguments: (.*)", lambda m: f"don't know what to do with: {m.group(1)}"),
]


class _Parser(argparse.ArgumentParser):
    """argparse with plain error messages and no usage dump: one line, then where to get help."""

    def error(self, message: str):
        import re

        for pattern, plain in _PLAIN_ERRORS:
            m = re.fullmatch(pattern, message)
            if m:
                message = plain(m)
                break
        self.exit(EXIT_ERROR, f"{self.prog}: {message}\n(`{self.prog} --help` shows how to use it)\n")


def _add_comparison_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--technical", action="store_true",
        help="use the technical wording (faces, planes, offsets) instead of plain sentences",
    )
    parser.add_argument(
        "--units", choices=list(MM_PER_UNIT), default=None,
        help="length unit of files that don't store one (STL, OBJ, PLY, OFF, BREP, a 3MF without a unit); use it "
        "if sizes look 25.4x or 1000x off, e.g. --units in. STEP and IGES files always keep their own unit; a "
        "3MF or GLB keeps its stated unit unless the other file shows it's wrong by exactly that factor "
        "(default: mm)",
    )
    advanced = parser.add_argument_group("advanced options", "how big a difference has to be to count as a change; the defaults suit most parts")
    advanced.add_argument(
        "--sensitivity", choices=list(SENSITIVITY), default="engineering",
        help="how big a difference has to be before it counts as a change; smaller ones are listed as tiny: "
        "engineering = 0.01 mm or 0.1%%, fine = 0.001 mm or 0.01%%, exact = anything measurable "
        "(default: engineering)",
    )
    advanced.add_argument(
        "--abs-threshold-mm", type=_non_negative, default=None,
        help="smallest length difference to count as a change, in mm (overrides --sensitivity)",
    )
    advanced.add_argument(
        "--rel-threshold", type=_non_negative, default=None,
        help="smallest relative difference to count as a change, as a fraction: 0.001 = 0.1%% (overrides --sensitivity)",
    )


def _add_report_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", metavar="DIR", default=None,
                        help="folder to put the report and its pictures in (default: a theseus folder in "
                        "your temp folder, reused each time)")
    parser.add_argument("--no-open", action="store_true", help="don't open the report in the browser")
    parser.add_argument("--no-images", action="store_true", help="skip the pictures: text report only (faster)")
    parser.add_argument("--views", action="store_true",
                        help="also draw the standard views sheet (front, top, side...; slower)")
    _add_comparison_options(parser)


def _thresholds(args):
    return thresholds_for(args.sensitivity, args.abs_threshold_mm, args.rel_threshold)


def _finish(report: str, lines: list[str], errors: list[str], no_open: bool, technical: bool = False,
            printed: bool = False) -> int:
    from theseus.local import open_in_browser

    if not printed:
        for line in lines or ["no CAD file changes found" if technical else "no CAD files changed"]:
            print(line)
    for error in errors:
        print(f"skipped: {error}" if technical else f"couldn't compare {error}", file=sys.stderr)
    print(f"report: {os.path.normpath(report)}")
    if not no_open:
        open_in_browser(report)
    return EXIT_OK


def _out_error(out: str, e: OSError) -> int:
    why = "is read-only or you don't have permission to write there" if isinstance(e, PermissionError) \
        else f"can't be written to ({e.strerror or e})"
    print(f"error: the report folder {out} {why}. Choose another folder with --out.", file=sys.stderr)
    return EXIT_ERROR


def _compare(args) -> int:
    from theseus.local import compare_files, default_out_dir, summary_lines

    for path in (args.old, args.new):
        if path and os.path.isdir(path):
            print(f"error: {path} is a folder, not a file. Pass the CAD file itself.", file=sys.stderr)
            return EXIT_ERROR
        if path and not os.path.isfile(path):
            print(f"error: no such file: {path}. Check the spelling and the folder.", file=sys.stderr)
            return EXIT_ERROR
    thresholds = _thresholds(args)
    out = args.out or default_out_dir("compare-" + os.path.basename(args.new))
    try:
        printed = []

        def show(lines: list[str]) -> None:  # the answer first; the pictures can follow
            for line in lines:
                print(line, flush=True)
            printed.append(True)

        report, results, errors = compare_files(args.old, args.new, out, units=args.units, thresholds=thresholds,
                                                images=not args.no_images, technical=args.technical,
                                                views=args.views, on_text=show)
    except OSError as e:
        return _out_error(out, e)
    if not results:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return EXIT_ERROR
    return _finish(report, summary_lines(results, {}, thresholds, args.technical), errors, args.no_open,
                   args.technical, printed=bool(printed))


def _diff(args) -> int:
    import subprocess

    from theseus.gitops import is_revision, repo_root
    from theseus.local import default_out_dir, diff_repo, summary_lines

    try:
        root = repo_root()
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("error: not inside a git repository (use `theseus compare OLD NEW` for two files)", file=sys.stderr)
        return EXIT_ERROR
    for rev in (args.base, args.head):
        if rev and not is_revision(rev, root):
            print(f"error: {rev!r} isn't a branch, tag or commit in this repository. "
                  "`git branch` lists the branches, `git log --oneline` the commits.", file=sys.stderr)
            return EXIT_ERROR
    thresholds = _thresholds(args)
    out = args.out or default_out_dir("diff-" + os.path.basename(root))
    try:
        report, results, renamed, errors = diff_repo(args.base, args.head, out, units=args.units,
                                                     thresholds=thresholds, images=not args.no_images,
                                                     technical=args.technical, views=args.views)
    except OSError as e:
        return _out_error(out, e)
    except subprocess.CalledProcessError as e:
        reason = (e.stderr or b"").decode(errors="replace").strip().splitlines()
        reason = reason[0].removeprefix("fatal: ").removeprefix("error: ") if reason else str(e)
        print(f"error: git couldn't list the changed files ({reason}).", file=sys.stderr)
        return EXIT_ERROR
    return _finish(report, summary_lines(results, renamed, thresholds, args.technical), errors, args.no_open,
                   args.technical)


def _app(args) -> int:
    import webbrowser

    from theseus.app import App

    app = App(_thresholds(args), args.units, port=args.port, technical=args.technical)
    # Flushed: a wrapper or IDE reading this through a pipe needs the address now, not at exit.
    print(f"theseus app running at {app.url}", flush=True)
    print("Drop two versions of a part on that page. Press Ctrl+C here to stop.", flush=True)
    if not args.no_open:
        webbrowser.open(app.url)
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        print()
    return EXIT_OK


def _setup(args) -> int:
    import subprocess

    if args.target in (None, "ai"):
        from theseus.setup_flow import run_check, run_remove, run_setup

        if args.remove:
            if args.target != "ai":
                print("error: --remove works with `theseus setup ai --remove` only.", file=sys.stderr)
                return EXIT_ERROR
            return run_remove()
        if args.check:
            return run_check()
        return run_setup(only=args.target, yes=args.yes)

    from theseus.gitops import repo_root
    from theseus.integrate import SetupError, setup_git, setup_github

    try:
        root = repo_root()
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("error: run this inside the git repository you want to set up", file=sys.stderr)
        return EXIT_ERROR
    if args.target == "git" and getattr(args, "check", False):
        from theseus.integrate import setup_git_check

        ok, lines = setup_git_check(root)
        print("\n".join(lines))
        return EXIT_OK if ok else EXIT_ERROR
    try:
        done = setup_git(root) if args.target == "git" else setup_github(root, force=args.force)
    except SetupError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    for line in done:
        print(line)
    if args.target == "git":
        print("Done: `git diff`, `git log -p` and git apps now show what changed in CAD files. "
              "Commit .gitattributes so your team gets it too.")
    else:
        print("Next: commit and push it, e.g.\n"
              "  git add .github/workflows/theseus.yml\n"
              "  git commit -m \"Review CAD changes with theseus\" && git push\n"
              "Every pull request that changes a CAD file then gets a report comment.")
    return EXIT_OK


def _doctor(args) -> int:
    from theseus.setup_flow import run_check

    return run_check()


TEXTCONV_PROGRESS_AFTER_S = 2.0


def _quiet_stderr():
    """git shows a textconv's stderr in the terminal. Keep the CAD kernel's own chatter out of it:
    point fd 2 at nothing, and return a stream on the real stderr for our one progress line
    (None when that isn't a terminal: nobody is waiting to read it)."""
    try:
        tty = os.isatty(2)
        keep = os.fdopen(os.dup(2), "w", encoding=sys.stderr.encoding or "utf-8", errors="replace") if tty else None
        sys.stderr.flush()
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, 2)
        os.close(devnull)
        return keep
    except (OSError, ValueError, AttributeError):
        return None


def _textconv(args) -> int:
    import threading

    from theseus.textconv import summary

    progress = _quiet_stderr() if args.cache_key else None  # only when git runs it (see textconv_command)
    timer = None
    if progress is not None:
        def say() -> None:
            try:
                progress.write(f"theseus: reading {os.path.basename(args.file)} (a big file can take a while)...\n")
                progress.flush()
            except (OSError, ValueError):
                pass

        timer = threading.Timer(TEXTCONV_PROGRESS_AFTER_S, say)
        timer.daemon = True
        timer.start()
    try:
        text = summary(args.file)
    finally:
        if timer is not None:
            timer.cancel()
    if sys.stdout.isatty():  # a person reading it: the terminal's own encoding (see _utf8_output)
        sys.stdout.write(text)
    else:  # git reads bytes; keep µ and Ø intact on Windows too
        sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.flush()
    return EXIT_OK


def _mcp(args) -> int:
    try:
        from theseus.mcp_server import mcp_check, run_stdio
    except ImportError as e:
        if e.name == "mcp" or (e.name or "").startswith("mcp."):
            print(
                "error: the MCP library theseus needs for `theseus mcp` is missing. It ships with theseus, "
                "so the install looks broken: reinstall with `pipx install --force theseus-cad` "
                "(or `pip install --upgrade --force-reinstall theseus-cad`).",
                file=sys.stderr,
            )
            return EXIT_ERROR
        raise
    if args.check:
        return mcp_check()
    return run_stdio(timeout=args.timeout, prewarm=not args.no_prewarm)


START_HERE = """theseus shows what changed between two versions of a CAD file.

Start here:
  theseus compare old.step new.step   compare two files and open a report
  theseus app                         drag and drop two files in your browser
  theseus setup                       set up git, GitHub and your AI tools in one go

More: `theseus --help`"""


def _mistyped_command(word: str) -> str | None:
    """The subcommand `word` was probably meant to be, or None if it looks like a file."""
    if word.startswith("-") or os.path.exists(word) or is_candidate(word):
        return None
    close = difflib.get_close_matches(word.lower(), [c for c in COMMANDS if c != "textconv"], n=1, cutoff=0.6)
    return close[0] if close else None


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="theseus",
        description="See what changed between two versions of a CAD file: which hole got wider, which wall "
        f"moved, by how much. No CAD software needed. Reads {', '.join(e.lstrip('.').upper() for e in extensions())}.",
        epilog="The original interface still works: `theseus [OLD] NEW --out report.md` writes a markdown report.",
    )
    parser.add_argument("--version", action="version", version=f"theseus {theseus.__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND", title="commands")

    p = sub.add_parser("app", help="compare files by dragging them into a browser window (no command line needed)",
                       description="Opens a page in your browser where you drop two versions of a part. "
                       "Everything runs on this computer.")
    p.add_argument("--port", type=int, default=0, help="port to listen on (default: any free port)")
    p.add_argument("--no-open", action="store_true", help="just print the address")
    _add_comparison_options(p)
    p.set_defaults(run=_app)

    p = sub.add_parser("compare", help="compare two files and open the report in your browser",
                       description="Compare two versions of a CAD file and open a report with before/after/"
                       "difference images and an interactive 3D view.")
    p.add_argument("old", help="the old version")
    p.add_argument("new", help="the new version")
    _add_report_options(p)
    p.set_defaults(run=_compare)

    p = sub.add_parser("diff", help="report every CAD file that changed in this git repository",
                       description="Compare every CAD file that changed in this git repository. With no "
                       "arguments: everything on this branch plus uncommitted changes, compared with where the "
                       "branch started from the main branch.")
    p.add_argument("base", nargs="?", default=None,
                   help="revision to compare from (default: where this branch forked from main/master)")
    p.add_argument("head", nargs="?", default=None, help="revision to compare to (default: the files on disk now)")
    _add_report_options(p)
    p.set_defaults(run=_diff)

    p = sub.add_parser("setup", help="set up git, GitHub and your AI tools in one go (or just one of them)",
                       description="With no target: finds git, GitHub and AI tools (Claude, Cursor, VS Code, "
                       "Windsurf, Cline, Codex, Gemini CLI and more) and sets each one up after asking. git: make `git diff` and `git log -p` show CAD "
                       "changes as readable text. github: add the workflow that comments on pull requests. "
                       "ai: let your AI tools read and compare CAD files.")
    p.add_argument("target", nargs="?", choices=["git", "github", "ai"], default=None,
                   help="git = `git diff` shows CAD changes as text; github = a report on every pull request; "
                   "ai = add theseus to your AI tools (default: everything found)")
    p.add_argument("--yes", "-y", action="store_true", help="do every suggested step without asking")
    p.add_argument("--force", action="store_true", help="github: replace an existing workflow file")
    p.add_argument("--check", action="store_true", help="check what's set up and working, change nothing")
    p.add_argument("--remove", action="store_true",
                   help="ai: take this theseus back out of your AI tools (entries from other installs stay)")
    p.set_defaults(run=_setup)

    p = sub.add_parser("doctor", help="check that git, GitHub and your AI tools are set up and working",
                       description="Same as `theseus setup --check`: one line per thing, and the command that "
                       "fixes each problem. Changes nothing.")
    p.set_defaults(run=_doctor)

    p = sub.add_parser("textconv", help="print a CAD file as text",
                       description="Print one CAD file as text: its size, volume, holes, fillets and faces. "
                       "This is what `git diff` shows after `theseus setup git`.")
    # git calls this, people don't: keep it working but out of the help (SUPPRESS leaks "==SUPPRESS==")
    sub._choices_actions = [a for a in sub._choices_actions if a.dest != "textconv"]
    p.add_argument("file", help="the CAD file to describe")
    # Set by `setup git` to the theseus version, so git's cache of results changes with the version.
    p.add_argument("--cache-key", default=None, help=argparse.SUPPRESS)
    # Accepted so a git config can pass it: the text is already one fixed technical listing (git needs
    # stable lines to diff), so the flag changes nothing.
    p.add_argument("--technical", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(run=_textconv)

    p = sub.add_parser(
        "mcp",
        help="let an AI assistant (Claude, Cursor, VS Code...) read and compare CAD files",
        description="Starts a local server that lets an AI assistant read and compare CAD files "
        "(the Model Context Protocol). Your AI program starts it for you; run this with --check to get the "
        "settings to paste into it.",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="give up on a single request after this many seconds (default: 120)",
    )
    p.add_argument(
        "--no-prewarm",
        action="store_true",
        help="don't load the CAD engine until the first request (starts faster, first answer slower)",
    )
    p.add_argument("--check", action="store_true",
                   help="print the config to paste into Claude Desktop, Claude Code, Cursor, VS Code or Windsurf, "
                   "and run a quick self-test")
    p.set_defaults(run=_mcp)
    return parser


# What the plain text's symbols become on a terminal that can't show them (an old Windows console
# on code page 437 or 1252): readable ASCII instead of "?" or mojibake.
ASCII_FALLBACK = {"→": "->", "←": "<-", "—": "-", "–": "-", "Ø": "dia ", "×": "x", "°": " deg", "µ": "u",
                  "³": "3", "²": "2", "±": "+/-", "≈": "~", "⚠": "!", "…": "...", "‘": "'", "’": "'",
                  "“": '"', "”": '"', "⟂": "perpendicular to", "Δ": "change in "}


def _ascii_fallback(err: UnicodeError):
    text = err.object[err.start:err.end]
    return "".join(ASCII_FALLBACK.get(c, "?") for c in text), err.end


def _register_fallback() -> str:
    import codecs

    try:
        codecs.lookup_error("theseus-ascii")
    except LookupError:
        codecs.register_error("theseus-ascii", _ascii_fallback)
    return "theseus-ascii"


def _utf8_output() -> None:
    """Reports are full of →, µ and Ø.
    - A pipe or file (git, CI, `> out.txt`): UTF-8, whatever the Windows code page says, so
      printing a result never crashes and the bytes are valid UTF-8.
    - A terminal: left in the encoding it really displays. A Windows console window writes
      Unicode itself (Python's console writer); a terminal whose encoding lacks a symbol (cp437,
      cp1252) gets the ASCII spelling ("->", "dia ") instead of UTF-8 bytes it would show as
      "ΓåÆ" or "├ÿ"."""
    for stream in (sys.stdout, sys.stderr):
        try:
            tty = stream.isatty()
        except (AttributeError, ValueError):
            tty = False
        try:
            if not tty:
                stream.reconfigure(encoding="utf-8", errors="replace")
                continue
            try:
                "→Ø—×³µ°".encode(stream.encoding or "ascii")
            except (UnicodeError, LookupError):
                stream.reconfigure(errors=_register_fallback())
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _utf8_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(START_HERE)
        return EXIT_OK
    if argv[0] not in COMMANDS and argv[0] not in ("-h", "--help", "--version"):
        guess = _mistyped_command(argv[0])
        if guess:
            print(f"error: unknown command {argv[0]!r} — did you mean {guess!r}? "
                  "(`theseus --help` lists the commands)", file=sys.stderr)
            return EXIT_ERROR
        return _legacy(argv)
    parser = _parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return EXIT_OK
    return args.run(args)


def _legacy(argv: list[str]) -> int:
    """`theseus [OLD] NEW --out report.md`: the original interface, a markdown report."""
    from theseus.analyze import analyze_models
    from theseus.export import export_mesh
    from theseus.load import LoadError, load_model
    from theseus.render import render_preview

    parser = _Parser(
        prog="theseus",
        description="Markdown report of a CAD file change (the original theseus interface; see `theseus --help` "
        "for the others).",
    )
    parser.add_argument("old", nargs="?", help="path to the old/base version (omit for a new file)")
    parser.add_argument("new", help="path to the new version")
    parser.add_argument("--out", default="report.md", help="markdown report output path")
    parser.add_argument("--png", default=None, help="PNG preview output path (renders the new file)")
    parser.add_argument(
        "--images", default=None, metavar="DIR",
        help="write before/after/difference/standard-view PNGs to DIR and show them in the report",
    )
    parser.add_argument("--views", action="store_true", help="with --images: also draw the standard views sheet")
    parser.add_argument(
        "--glb", default=None,
        help="glTF binary output path (renders the new file) — commit this to GitHub for an "
        "interactive rotate/zoom viewer, no CAD software needed",
    )
    _add_comparison_options(parser)
    args = parser.parse_args(argv)
    thresholds = thresholds_for(args.sensitivity, args.abs_threshold_mm, args.rel_threshold)

    try:
        old_model = load_model(args.old, args.units) if args.old else None
        new_model = load_model(args.new, args.units)
    except LoadError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR

    # The report names the file, not the path it was typed as (a temp folder means nothing to a reader).
    name = os.path.basename(args.new)
    models = {"old": old_model, "new": new_model}  # the old version may get lined up with the new one
    result = analyze_models(old_model, new_model, models)
    old_model = models["old"]
    if result["precise_error"]:
        from theseus.compare import precise_error_text

        text = precise_error_text(name, result["precise_error"], args.technical)
        print(f"warning: {text}" if args.technical else f"warning: {text.split(': ', 1)[1]}", file=sys.stderr)
    try:
        images = {}
        if args.images:
            from theseus.images import render_file_images

            files = render_file_images(old_model, new_model, result["precise"], args.images,
                                       title=os.path.basename(args.new), views_sheet=args.views,
                                       technical=args.technical)
            report_dir = os.path.dirname(os.path.abspath(args.out))
            images = {args.new: {kind: os.path.relpath(os.path.join(args.images, f), report_dir).replace(os.sep, "/")
                                 for kind, f in files.items()}}
            print(f"wrote {len(files)} images to {args.images}")
        report = build_report({name: (result["old"], result["new"], result["precise"], result.get("warnings"))},
                              thresholds, images={name: images[args.new]} if images else {}, technical=args.technical)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"wrote {args.out}")

        if args.png:
            render_preview(new_model, args.png)
            print(f"wrote {args.png}")
        if args.glb:
            export_mesh(new_model, args.glb)
            print(f"wrote {args.glb}")
    except PermissionError as e:
        print(f"error: can't write {e.filename or args.out}: it is read-only or you don't have permission. "
              "Choose another location with --out.", file=sys.stderr)
        return EXIT_ERROR
    except OSError as e:
        print(f"error: can't write {e.filename or args.out}: {e.strerror or e}. Choose another location "
              "with --out.", file=sys.stderr)
        return EXIT_ERROR
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR

    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
