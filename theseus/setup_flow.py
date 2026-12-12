"""`theseus setup` with no target: find git, GitHub and AI tools on this computer and wire each one up
in one keypress. `theseus setup ai` does only the AI tools, and `theseus doctor` (= `setup --check`)
reports on all of them.

Nothing changes without a yes (or --yes). AI tool config files are merged, never replaced: other
servers stay, a file with invalid JSON is left alone, and a backup is kept before the first write.
"""

from __future__ import annotations

import base64
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable

SERVER_NAME = "theseus"


# --- output -----------------------------------------------------------------------------------


def _marks() -> dict[str, str]:
    """✓ – ✗ where the console can show them, else + - x."""
    try:
        "✓–✗".encode(getattr(sys.stdout, "encoding", None) or "ascii")
        return {"ok": "✓", "skip": "–", "bad": "✗"}
    except (UnicodeEncodeError, LookupError):
        return {"ok": "+", "skip": "-", "bad": "x"}


class Printer:
    def __init__(self, out: Callable[[str], None] = print):
        self.out, self.m = out, _marks()

    def line(self, kind: str, label: str, text: str) -> None:
        self.out(f"  {self.m[kind]} {label:<15} {text}")


# --- AI tools ---------------------------------------------------------------------------------


@dataclass
class AiClient:
    name: str
    path: str | None          # the config file to merge into; None for a command-based client
    key: str = "mcpServers"   # top-level object holding the servers
    extra: dict = field(default_factory=dict)
    command: list[str] | None = None  # e.g. the `claude` CLI, when there is no file to write
    restart: str = ""
    fmt: str = "json"         # "toml": Codex's config.toml ([mcp_servers.theseus])

    def entry(self, argv: list[str]) -> dict:
        return {**self.extra, "command": argv[0], "args": [*argv[1:], "mcp"]}


def _home(env) -> str:
    return env.get("USERPROFILE") or env.get("HOME") or os.path.expanduser("~")


def _claude_desktop_config(env, home: str) -> str | None:
    """Claude Desktop's config file. On Windows the Microsoft Store build keeps it under its package
    folder (or Claude-Data), and %APPDATA%\\Claude then holds only a marker, so those come first."""
    if sys.platform == "win32":
        local, roaming = env.get("LOCALAPPDATA", ""), env.get("APPDATA", "")
        candidates = []
        if local:
            candidates += sorted(glob.glob(os.path.join(local, "Claude-Data", "claude_*")))
            candidates += sorted(glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude")))
        if roaming:
            candidates.append(os.path.join(roaming, "Claude"))
    elif sys.platform == "darwin":
        candidates = [os.path.join(home, "Library", "Application Support", "Claude")]
    else:
        candidates = [os.path.join(env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "Claude")]
    folders = [c for c in candidates if os.path.isdir(c)]
    for folder in folders:  # a folder that already has a config wins
        if os.path.isfile(os.path.join(folder, "claude_desktop_config.json")):
            return os.path.join(folder, "claude_desktop_config.json")
    return os.path.join(folders[0], "claude_desktop_config.json") if folders else None


def _app_user_dir(env, home: str, app: str) -> str:
    """The settings folder of VS Code or a VS Code-based editor ("Code", "Code - Insiders", "Cursor",
    "Windsurf"): <config>/<app>/User."""
    if sys.platform == "win32":
        return os.path.join(env.get("APPDATA", ""), app, "User")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", app, "User")
    return os.path.join(env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), app, "User")


def _vscode_user_dir(env, home: str) -> str:
    return _app_user_dir(env, home, "Code")


# VS Code extensions that keep their own MCP list: (name, extension id, settings file in its folder).
_EXTENSIONS = (("Cline", "saoudrizwan.claude-dev", "cline_mcp_settings.json"),
               ("Roo Code", "rooveterinaryinc.roo-cline", "mcp_settings.json"))
_EDITORS = (("VS Code", "Code"), ("VS Code Insiders", "Code - Insiders"), ("Cursor", "Cursor"),
            ("Windsurf", "Windsurf"))


def find_ai_clients(env=None, which: Callable[[str], str | None] = shutil.which) -> list[AiClient]:
    """The AI tools installed on this computer that can run an MCP server."""
    env = os.environ if env is None else env
    home = _home(env)
    found = []

    def dot(*parts: str) -> str:
        return os.path.join(home, *parts)

    desktop = _claude_desktop_config(env, home)
    if desktop:
        found.append(AiClient("Claude Desktop", desktop, restart="quit Claude fully (tray icon) and reopen it"))
    claude = which("claude")
    if claude:
        found.append(AiClient("Claude Code", None, command=[claude]))
    if os.path.isdir(dot(".cursor")):
        found.append(AiClient("Cursor", dot(".cursor", "mcp.json"), restart="restart Cursor"))
    for name, app in (("VS Code", "Code"), ("VS Code Insiders", "Code - Insiders")):
        user = _app_user_dir(env, home, app)
        if os.path.isdir(user):
            found.append(AiClient(name, os.path.join(user, "mcp.json"), key="servers",
                                  extra={"type": "stdio"}, restart=f"reload {name}"))
    if os.path.isdir(dot(".codeium", "windsurf")):
        found.append(AiClient("Windsurf", dot(".codeium", "windsurf", "mcp_config.json"), restart="restart Windsurf"))
    for ext_name, ext_id, file in _EXTENSIONS:  # in whichever VS Code-based editors have them
        for editor, app in _EDITORS:
            folder = os.path.join(_app_user_dir(env, home, app), "globalStorage", ext_id)
            if os.path.isdir(folder):
                label = ext_name if editor == "VS Code" else f"{ext_name} ({editor})"
                found.append(AiClient(label, os.path.join(folder, "settings", file),
                                      restart=f"reload {editor}"))
    if os.path.isdir(dot(".gemini")) and (os.path.isfile(dot(".gemini", "settings.json")) or which("gemini")):
        found.append(AiClient("Gemini CLI", dot(".gemini", "settings.json"), restart="restart gemini"))
    for folder in (dot(".gemini", "antigravity"), dot(".gemini", "config")):
        if os.path.isfile(os.path.join(folder, "mcp_config.json")):
            found.append(AiClient("Antigravity", os.path.join(folder, "mcp_config.json"),
                                  restart="restart Antigravity"))
            break
    if os.path.isdir(dot(".codex")):
        found.append(AiClient("Codex", dot(".codex", "config.toml"), key="mcp_servers", fmt="toml",
                              restart="restart codex"))
    if os.path.isdir(dot(".kiro")):
        found.append(AiClient("Kiro", dot(".kiro", "settings", "mcp.json"), restart="restart Kiro"))
    if os.path.isdir(dot(".lmstudio")):
        found.append(AiClient("LM Studio", dot(".lmstudio", "mcp.json"), restart="restart LM Studio"))
    if os.path.isdir(dot(".aws", "amazonq")):
        found.append(AiClient("Amazon Q", dot(".aws", "amazonq", "mcp.json"), restart="restart Amazon Q"))
    if os.path.isdir(dot(".copilot")):
        found.append(AiClient("Copilot CLI", dot(".copilot", "mcp-config.json"), extra={"type": "stdio"},
                              restart="restart copilot"))
    return found


def _replaced_file() -> str:
    """Where setup ai remembers the entries it replaced (another install's theseus), so that
    `setup ai --remove` can put them back."""
    from theseus.launch import data_dir

    return os.path.join(data_dir(), "replaced-ai-entries.json")


def _load_replaced() -> dict:
    try:
        with open(_replaced_file(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_replaced(data: dict) -> None:
    path = _replaced_file()
    try:
        if not data:
            if os.path.exists(path):
                os.remove(path)
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass  # only a convenience for --remove; never a reason to fail setup


class _Unreadable(Exception):
    """A config file theseus won't edit (not plain JSON/TOML, or an odd shape): left alone."""


_TOML_HEADER = re.compile(r'^\s*\[\s*mcp_servers\s*\.\s*(?:"theseus"|theseus)\s*(?:\.[^\]]*)?\]\s*(?:#.*)?$')


def _read_config(client: AiClient) -> tuple[object, dict]:
    """(document, servers): servers is the dict of MCP servers inside it (empty if none yet).
    JSON: the document is the parsed object and servers is a live part of it. TOML (Codex): the
    document is the text, and servers is read-only (written back by _write_config)."""
    path = client.path
    text = ""
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError as e:
            raise _Unreadable(f"couldn't read {path}: {e.strerror or e}")
    if client.fmt == "toml":
        import tomllib

        try:
            servers = tomllib.loads(text).get(client.key) or {}
        except tomllib.TOMLDecodeError:
            raise _Unreadable(f"left {path} alone: it isn't valid TOML")
        if not isinstance(servers, dict):
            raise _Unreadable(f"left {path} alone: its \"{client.key}\" isn't a table")
        if SERVER_NAME in servers and not any(_TOML_HEADER.match(line) for line in text.splitlines()):
            raise _Unreadable(f"left {path} alone: theseus is set up there in a form theseus doesn't edit")
        return text, servers
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as e:
        raise _Unreadable(f"left {path} alone: it isn't plain JSON ({e.__class__.__name__}). "
                          "Add theseus by hand: `theseus mcp --check` prints the lines")
    if not isinstance(data, dict):
        raise _Unreadable(f"left {path} alone: it isn't a JSON object")
    servers = data.get(client.key)
    if servers is None:
        servers = data[client.key] = {}
    if not isinstance(servers, dict):
        raise _Unreadable(f"left {path} alone: its \"{client.key}\" isn't a JSON object")
    return data, servers


def _toml_with(text: str, entry: dict | None) -> str:
    """text with its [mcp_servers.theseus] section (and any sub-tables) replaced by entry, or
    removed when entry is None. Everything else stays byte for byte."""
    lines = text.splitlines(keepends=True)
    out, at, ours = [], None, False
    for line in lines:
        if line.lstrip().startswith("["):
            ours = bool(_TOML_HEADER.match(line))
            if ours and at is None:
                at = len(out)
        if not ours:
            out.append(line)
    if entry is None and at is not None and at == len(out):
        while out and not out[-1].strip():  # the blank line setup put before the section at the end
            out.pop()
    if entry is not None:
        block = [f"[mcp_servers.{SERVER_NAME}]\n"]
        block += [f"{k} = {json.dumps(v)}\n" for k, v in entry.items()]  # JSON strings/lists are valid TOML
        if at is None:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            if out and out[-1].strip():
                block.insert(0, "\n")
            out += block
        else:
            out[at:at] = block + ["\n"]
    return "".join(out)


def _write_config(client: AiClient, doc: object, servers: dict) -> None:
    """Write servers back (raises OSError). A backup of the original is kept before the first write."""
    path = client.path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    backup = path + ".bak-theseus"
    if os.path.isfile(path) and not os.path.exists(backup):
        shutil.copy2(path, backup)
    if client.fmt == "toml":
        content = _toml_with(str(doc), servers.get(SERVER_NAME))
    else:
        content = json.dumps(doc, indent=2) + "\n"
    tmp = path + ".theseus-tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    os.replace(tmp, path)


def _same_command(entry, argv: list[str]) -> bool:
    return isinstance(entry, dict) and os.path.normcase(str(entry.get("command", ""))) == os.path.normcase(argv[0])


def wire_ai_client(client: AiClient, argv: list[str]) -> tuple[str, str]:
    """Add theseus to one AI tool. Returns (kind, text): kind is ok, skip (already there) or bad."""
    if client.command:
        r = subprocess.run([*client.command, "mcp", "add", "--scope", "user", SERVER_NAME, "--", *argv, "mcp"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return "ok", "added (claude mcp add)"
        if "already exists" in (r.stdout + r.stderr):
            return "skip", "already has theseus"
        return "bad", f"`claude mcp add` failed: {(r.stderr or r.stdout).strip()[:200]}"

    path = client.path
    try:
        doc, servers = _read_config(client)
    except _Unreadable as e:
        return "bad", str(e)
    want = client.entry(argv)
    if servers.get(SERVER_NAME) == want:
        return "skip", "already set up"
    previous = servers.get(SERVER_NAME)
    servers = dict(servers) if client.fmt == "toml" else servers
    servers[SERVER_NAME] = want
    try:
        _write_config(client, doc, servers)
    except OSError as e:
        return "bad", f"couldn't write {path}: {e.strerror or e}"
    if isinstance(previous, dict) and not _same_command(previous, argv):
        # another install's entry: remembered, so --remove can put it back
        replaced = _load_replaced()
        replaced.setdefault(os.path.normcase(path), previous)
        _save_replaced(replaced)
    verb = "updated theseus in" if previous is not None else "added theseus to"
    return "ok", f"{verb} {path}" + (f"; {client.restart}" if client.restart else "")


def unwire_ai_client(client: AiClient, argv: list[str]) -> tuple[str, str]:
    """Take theseus back out of one AI tool, but only the entry that runs this install: an entry
    pointing at another theseus (say a pipx install) is someone else's and stays. If this install
    replaced another one's entry, that entry is put back (when that install still exists).
    Returns (kind, text): ok (removed), skip (nothing of ours there) or bad."""
    if client.command:
        r = subprocess.run([*client.command, "mcp", "get", SERVER_NAME], capture_output=True, text=True)
        if r.returncode != 0 or os.path.normcase(argv[0]) not in os.path.normcase(r.stdout):
            return "skip", "nothing to remove"
        r = subprocess.run([*client.command, "mcp", "remove", "--scope", "user", SERVER_NAME],
                           capture_output=True, text=True)
        return ("ok", "removed (claude mcp remove)") if r.returncode == 0 else \
            ("bad", f"`claude mcp remove` failed: {(r.stderr or r.stdout).strip()[:200]}")
    path = client.path
    if not os.path.isfile(path):
        return "skip", "nothing to remove"
    try:
        doc, servers = _read_config(client)
    except _Unreadable:
        return "skip", "nothing to remove"
    entry = servers.get(SERVER_NAME)
    if entry is None:
        return "skip", "nothing to remove"
    if not _same_command(entry, argv):
        return "skip", "has theseus from another install; left as is"
    servers = dict(servers) if client.fmt == "toml" else servers
    replaced = _load_replaced()
    before = replaced.pop(os.path.normcase(path), None)
    command = str(before.get("command", "")) if isinstance(before, dict) else ""
    if command and (not os.path.isabs(command) or os.path.exists(command)):
        servers[SERVER_NAME] = before  # the install that was there before this one, still installed
    else:
        del servers[SERVER_NAME]
        before = None
    try:
        _write_config(client, doc, servers)
    except OSError as e:
        return "bad", f"couldn't write {path}: {e.strerror or e}"
    _save_replaced(replaced)
    what = f"switched theseus back to {command} in" if before else "removed theseus from"
    return "ok", f"{what} {path}" + (f"; {client.restart}" if client.restart else "")


def run_remove(*, out: Callable[[str], None] = print, env=None) -> int:
    """`theseus setup ai --remove`: undo `setup ai` for this install (the uninstaller runs it)."""
    from theseus.integrate import theseus_argv

    p = Printer(out)
    argv = theseus_argv()
    failed = False
    for c in find_ai_clients(env):
        kind, text = unwire_ai_client(c, argv)
        p.line(kind, c.name, text)
        failed |= kind == "bad"
    return 1 if failed else 0


def ai_client_status(client: AiClient, argv: list[str]) -> tuple[str, str]:
    """For --check: is theseus there, and does its command still exist?"""
    if client.command:
        r = subprocess.run([*client.command, "mcp", "get", SERVER_NAME], capture_output=True, text=True)
        return ("ok", "has theseus") if r.returncode == 0 else ("skip", "not set up (`theseus setup ai` adds it)")
    try:
        entry = _read_config(client)[1].get(SERVER_NAME)
    except _Unreadable:
        entry = None
    if not isinstance(entry, dict) or not entry:
        return "skip", "not set up (`theseus setup ai` adds it)"
    command = entry.get("command", "")
    if command and os.path.isabs(command) and not os.path.exists(command):
        return "bad", f"points at a theseus that's gone ({command}). Fix: `theseus setup ai`"
    if entry != client.entry(argv):
        return "skip", "has theseus, from another install. `theseus setup ai` switches it to this one"
    return "ok", "has theseus"


def vscode_install_link(argv: list[str] | None = None) -> str:
    """VS Code's documented one-click install link (opens a review screen in VS Code first)."""
    argv = argv or [SERVER_NAME]
    config = {"name": SERVER_NAME, "type": "stdio", "command": argv[0], "args": [*argv[1:], "mcp"]}
    inner = "vscode:mcp/install?" + urllib.parse.quote(json.dumps(config, separators=(",", ":")))
    return "https://vscode.dev/redirect?url=" + urllib.parse.quote(inner, safe="")


def cursor_install_link(argv: list[str] | None = None) -> str:
    """Cursor's documented one-click install link, through its web page (GitHub drops cursor://
    links from READMEs); Cursor then shows the entry and asks before adding it."""
    argv = argv or [SERVER_NAME]
    config = {"command": argv[0], "args": [*argv[1:], "mcp"]}
    encoded = base64.b64encode(json.dumps(config, separators=(",", ":")).encode()).decode()
    return f"https://cursor.com/en/install-mcp?name={SERVER_NAME}&config={urllib.parse.quote(encoded, safe='')}"


# --- the guided flow --------------------------------------------------------------------------


def _ask(question: str, default: bool, ask: Callable[[str], str]) -> bool:
    try:
        answer = ask(f"    {question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    except EOFError:
        return default
    return default if not answer else answer.startswith("y")


def _repo_root() -> str | None:
    try:
        from theseus.gitops import repo_root

        return repo_root()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return None


def _on_github(root: str) -> bool:
    r = subprocess.run(["git", "-C", root, "remote", "-v"], capture_output=True, text=True)
    return "github.com" in r.stdout


def run_setup(*, only: str | None = None, yes: bool = False, interactive: bool | None = None,
              out: Callable[[str], None] = print, ask: Callable[[str], str] = input, env=None) -> int:
    """`theseus setup` (everything found) or `theseus setup ai` (only="ai")."""
    import theseus
    from theseus.integrate import (WORKFLOW_PATH, SetupError, _has_identity, is_wired, setup_git, setup_github,
                                   theseus_argv)

    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    p = Printer(out)
    argv = theseus_argv()
    root = None if only == "ai" else _repo_root()
    clients = find_ai_clients(env)

    # 1. What's here, and what each step would do.
    plan: list[tuple[str, str, bool, Callable[[], list[tuple[str, str]]]]] = []  # (label, offer, default, do)
    found: list[tuple[str, str]] = []

    if root:
        name = os.path.basename(root)
        if is_wired(root):
            found.append(("git", f"{name}: `git diff` already shows CAD changes"))
        else:
            def do_git(root=root):
                setup_git(root)
                done = [("ok", "`git diff` now shows CAD changes as text. Commit .gitattributes so teammates get it")]
                if not _has_identity(root):
                    done.append(("skip", "git has no name/email here, so results aren't remembered between runs (slower)"))
                return done
            plan.append(("git", f"{name}: make `git diff` show CAD changes as text", True, do_git))
        if _on_github(root):
            if os.path.exists(os.path.join(root, WORKFLOW_PATH)):
                found.append(("GitHub", "pull-request reports already set up"))
            else:
                def do_github(root=root):
                    try:
                        setup_github(root)
                    except SetupError as e:
                        return [("bad", str(e))]
                    return [("ok", f"wrote {WORKFLOW_PATH}. Commit and push it: every pull request that changes "
                                   "a CAD file then gets a report")]
                plan.append(("GitHub", "add a report to every pull request that changes a CAD file "
                                       "(adds a workflow file you push)", False, do_github))
    elif only != "ai":
        found.append(("git", "not in a git repository (run `theseus setup` inside one to set it up)"))

    if clients:
        todo = [c for c in clients if ai_client_status(c, argv)[0] != "ok"]
        names = ", ".join(c.name for c in clients)
        if not todo:
            found.append(("AI tools", f"{names}: theseus already set up"))
        else:
            def do_ai(todo=todo):
                return [(kind, text, c.name) for c in todo for kind, text in [wire_ai_client(c, argv)]]
            plan.append(("AI tools", f"let {', '.join(c.name for c in todo)} read and compare CAD files", True, do_ai))
    else:
        found.append(("AI tools", "none found (Claude, Cursor, VS Code, Codex, Gemini CLI, ...). `theseus mcp --check` "
                                  "prints the lines to add by hand"))

    out(f"theseus {theseus.__version__}: setting up")
    if found:
        out("")
    for label, text in found:
        p.line("skip", label, text)

    if not plan:
        out("\nEverything here is already set up.")
        _try_it(out, root)
        return 0
    if not interactive and not yes:
        out("\nWould do:")
        for label, offer, default, _ in plan:
            out(f"    {label}: {offer}{'' if default else ' (only if asked: run `theseus setup github`)'}")
        out("\nRun `theseus setup --yes` to do it (or run it in a terminal to choose step by step).")
        return 0

    # 2. Ask (or take the defaults), then do.
    chosen = []
    for label, offer, default, do in plan:
        if interactive and not yes:
            out(f"\n  {label}: {offer}")
            take = _ask("Do it?", default, ask)
        else:
            take = default
        chosen.append((label, take, do))
    out("")
    failed = False
    wrote_ai = False
    for label, take, do in chosen:
        if not take:
            hint = "theseus setup github" if label == "GitHub" else "theseus setup" + (" ai" if label == "AI tools" else "")
            p.line("skip", label, f"skipped (run `{hint}` any time)")
            continue
        for kind, text, *name in do():
            p.line(kind, name[0] if name else label, text)
            failed |= kind == "bad"
            wrote_ai |= label == "AI tools" and kind == "ok"
    if wrote_ai:
        from theseus.mcp_server import self_test

        ok, took, _ = self_test()
        p.line("ok" if ok else "bad", "AI tools",
               f"self-test passed: the server compared two parts in {took:.1f} s" if ok else
               "self-test FAILED: the server couldn't compare two parts. Reinstall theseus, then run `theseus doctor`")
        failed |= not ok
    _try_it(out, root)
    return 1 if failed else 0


def _try_it(out, root: str | None) -> None:
    tries = ["theseus compare old.step new.step"]
    if root:
        tries.insert(0, "git diff")
    out("\nTry it:  " + "   |   ".join(tries))


def run_check(*, out: Callable[[str], None] = print, env=None) -> int:
    """`theseus doctor` / `theseus setup --check`: one report on git, GitHub and the AI tools."""
    import theseus
    from theseus.integrate import WORKFLOW_PATH, setup_git_check, theseus_argv

    p = Printer(out)
    argv = theseus_argv()
    out(f"theseus {theseus.__version__} ({argv[0]})\n")
    ok = True
    root = _repo_root()
    if root:
        git_ok, lines = setup_git_check(root)
        for line in lines:
            status, _, text = line.partition(" ")
            kind = {"ok": "ok", "note": "skip"}.get(status, "bad")
            p.line(kind, "git", text.strip())
        ok &= git_ok
        if _on_github(root):
            there = os.path.exists(os.path.join(root, WORKFLOW_PATH))
            p.line("ok" if there else "skip", "GitHub",
                   "pull-request reports set up" if there else "no pull-request reports (`theseus setup github` adds them)")
    else:
        p.line("skip", "git", "not in a git repository")
    clients = find_ai_clients(env)
    if not clients:
        p.line("skip", "AI tools", "none found")
    for c in clients:
        kind, text = ai_client_status(c, argv)
        p.line(kind, c.name, text)
        ok &= kind != "bad"
    out("\nAll good." if ok else "\nFix the ✗ lines above with the command each one names.".replace("✗", p.m["bad"]))
    return 0 if ok else 1
