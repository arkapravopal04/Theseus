"""What the Theseus shortcut runs (`theseus-launch`, a windowless program): open the drop page in the
browser without a terminal window.

- If a shortcut-started theseus is already running, it just opens that page again.
- It stops by itself once the drop page has been closed for IDLE_S and nothing is being compared,
  since there is no terminal to press Ctrl+C in.
- With no console, output goes to a log file next to the state file.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

IDLE_S = 30 * 60
STATE_NAME = "app.json"
LOG_NAME = "app.log"


def data_dir(env=None) -> str:
    """Where theseus keeps its own small files for this user."""
    env = os.environ if env is None else env
    home = env.get("USERPROFILE") or env.get("HOME") or os.path.expanduser("~")
    if sys.platform == "win32":
        base = env.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    elif sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = env.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    return os.path.join(base, "theseus")


def running_url(state_path: str, timeout: float = 2.0) -> str | None:
    """The address of the theseus app a shortcut started earlier, if it still answers."""
    try:
        with open(state_path, encoding="utf-8") as f:
            url = json.load(f)["url"]
        with urllib.request.urlopen(url + "ping", timeout=timeout) as r:
            return url if r.status in (200, 204) else None
    except Exception:
        return None


def _without_console(folder: str) -> None:
    """pythonw has no stdout/stderr; send both to a log file so a crash leaves a trace."""
    if sys.stdout is None or sys.stderr is None:
        log = open(os.path.join(folder, LOG_NAME), "w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log


def main(argv: list[str] | None = None, open_browser=None) -> int:
    import webbrowser

    open_browser = open_browser or webbrowser.open
    folder = data_dir()
    os.makedirs(folder, exist_ok=True)
    _without_console(folder)
    state = os.path.join(folder, STATE_NAME)

    url = running_url(state)
    if url:
        open_browser(url)
        return 0

    from theseus.app import App

    app = App()
    tmp = state + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"url": app.url, "pid": os.getpid()}, f)
    os.replace(tmp, state)
    print(f"theseus app running at {app.url}", flush=True)
    open_browser(app.url)
    try:
        app.serve_until_idle(IDLE_S)
    finally:
        try:
            with open(state, encoding="utf-8") as f:
                mine = json.load(f).get("pid") == os.getpid()
            if mine:
                os.remove(state)
        except (OSError, ValueError):
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
