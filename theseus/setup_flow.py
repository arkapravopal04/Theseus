"""`theseus setup` with no target: find git, GitHub and AI tools on this computer and wire each one up
in one keypress. `theseus setup ai` does only the AI tools, and `theseus doctor` (= `setup --check`)
reports on all of them.

Nothing changes without a yes (or --yes). AI tool config files are merged, never replaced: other
servers stay, a file with invalid JSON is left alone, and a backup is kept before the first write.
"""

from __future__ import annotations

import glob
import json
import os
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


def _vscode_user_dir(env, home: str) -> str:
    if sys.platform == "win32":
        return os.path.join(env.get("APPDATA", ""), "Code", "User")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", "Code", "User")
    return os.path.join(env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "Code", "User")


def find_ai_clients(env=None, which: Callable[[str], str | None] = shutil.which) -> list[AiClient]:
    """The AI tools installed on this computer that can run an MCP server."""
    env = os.environ if env is None else env
    home = _home(env)
    found = []
    desktop = _claude_desktop_config(env, home)
    if desktop:
        found.append(AiClient("Claude Desktop", desktop, restart="quit Claude fully (tray icon) and reopen it"))
    claude = which("claude")
    if claude:
        found.append(AiClient("Claude Code", None, command=[claude]))
    if os.path.isdir(os.path.join(home, ".cursor")):
        found.append(AiClient("Cursor", os.path.join(home, ".cursor", "mcp.json"), restart="restart Cursor"))
    vscode = _vscode_user_dir(env, home)
    if os.path.isdir(vscode):
        found.append(AiClient("VS Code", os.path.join(vscode, "mcp.json"), key="servers",
                              extra={"type": "stdio"}, restart="reload VS Code"))
    windsurf = os.path.join(home, ".codeium", "windsurf")
    if os.path.isdir(windsurf):
        found.append(AiClient("Windsurf", os.path.join(windsurf, "mcp_config.json"), restart="restart Windsurf"))
    return found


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
    data: dict = {}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            data = json.loads(text) if text.strip() else {}
        except (OSError, ValueError) as e:
            return "bad", f"left {path} alone: it isn't plain JSON ({e.__class__.__name__}). Add theseus by hand: `theseus mcp --check` prints the lines"
        if not isinstance(data, dict):
            return "bad", f"left {path} alone: it isn't a JSON object"
    servers = data.get(client.key)
    if servers is None:
        servers = data[client.key] = {}
    if not isinstance(servers, dict):
        return "bad", f"left {path} alone: its \"{client.key}\" isn't a JSON object"
    want = client.entry(argv)
    if servers.get(SERVER_NAME) == want:
        return "skip", "already set up"
    replacing = SERVER_NAME in servers
    servers[SERVER_NAME] = want
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        backup = path + ".bak-theseus"
        if os.path.isfile(path) and not os.path.exists(backup):
            shutil.copy2(path, backup)
        tmp = path + ".theseus-tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except OSError as e:
        return "bad", f"couldn't write {path}: {e.strerror or e}"
    verb = "updated theseus in" if replacing else "added theseus to"
    return "ok", f"{verb} {path}" + (f"; {client.restart}" if client.restart else "")


def ai_client_status(client: AiClient, argv: list[str]) -> tuple[str, str]:
    """For --check: is theseus there, and does its command still exist?"""
    if client.command:
        r = subprocess.run([*client.command, "mcp", "get", SERVER_NAME], capture_output=True, text=True)
        return ("ok", "has theseus") if r.returncode == 0 else ("skip", "not set up (`theseus setup ai` adds it)")
    try:
        with open(client.path, encoding="utf-8") as f:
            entry = (json.load(f).get(client.key) or {}).get(SERVER_NAME)
    except (OSError, ValueError, AttributeError):
        entry = None
    if not entry:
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
        found.append(("AI tools", "none found (Claude, Cursor, VS Code, Windsurf). `theseus mcp --check` "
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
