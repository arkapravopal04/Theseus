"""Load CAD files in a child process with a timeout.

OpenCascade is C++: a malformed STEP file can segfault the interpreter or send a reader into
an endless loop. In-process, one such file takes the whole report down with it; in a child
process it costs a single "skipped" line.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile

import theseus

# The child must import this same theseus package, even when it isn't pip-installed (the
# GitHub Action runs from a checkout of this repo, with the workspace as its cwd).
_PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(theseus.__file__)))

DEFAULT_TIMEOUT_S = 600  # for all of one file: loading, comparing, and drawing


def _failure(message: str, old_path: str | None, new_path: str | None) -> dict:
    """A result in which every version present failed with `message`."""
    return {"old": None, "new": None, "precise": None, "precise_error": None, "not_cad": False,
            "images": {}, "images_error": None,
            "old_error": message if old_path else None, "new_error": message if new_path else None}


_STAGE_WORDS = {"loading": "while loading the files", "comparing": "while comparing the shapes",
                "drawing": "while drawing the pictures"}


def _stage_text(out: str) -> str:
    """Which step a timed-out worker was on, from the stage file it keeps up to date."""
    try:
        with open(out + ".stage", encoding="utf-8") as f:
            return _STAGE_WORDS.get(f.read().strip(), "while loading")
    except OSError:
        return "while loading"


def _saved_analysis(path: str, images_error: str) -> dict | None:
    """The analysis the worker saved before drawing images, if it got that far. The worker
    saves it before rendering starts, so its presence means the failure came while drawing."""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        result = json.load(f)
    if not result.get("images"):
        result["images_error"] = images_error
    return result


# How Windows reports a native crash: the NTSTATUS code as the exit code.
_WINDOWS_CRASHES = {0xC0000005: "access violation", 0xC00000FD: "stack overflow", 0xC0000409: "stack buffer overrun",
                    0xC000001D: "illegal instruction", 0xC0000094: "integer division by zero"}


def _crash_name(returncode: int) -> str | None:
    """What killed the child, if it crashed rather than exiting: a POSIX signal (negative return
    code) or a Windows exception code. None for an ordinary exit."""
    if returncode < 0:
        try:
            return signal.Signals(-returncode).name
        except ValueError:
            return f"signal {-returncode}"
    code = returncode & 0xFFFFFFFF
    if code >= 0xC0000000:
        return _WINDOWS_CRASHES.get(code, f"exception 0x{code:08X}")
    return None


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill a child started with start_new_session=(os.name == "posix") and its own children too.
    Killing only the child leaves them holding its output pipes (the worker runs booleans in a
    process of their own), and waiting on those pipes would then hang for as long as they live."""
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    else:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
    proc.kill()


def run_with_timeout(cmd: list[str], timeout: float, env: dict | None = None) -> subprocess.CompletedProcess:
    """subprocess.run(capture_output=True, timeout=...), except that a timeout kills the child's own
    children too (see kill_tree). Raises subprocess.TimeoutExpired, like run()."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                            start_new_session=os.name == "posix")
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


class _watch:
    """Calls on_text(result) as soon as the worker has saved the analysis, while it goes on to draw
    the images: the text answer shouldn't wait for the pictures."""

    def __init__(self, path: str, on_text):
        import threading

        self.path, self.on_text, self.called = path, on_text, False
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _fire(self, result: dict) -> None:
        with self._lock:
            if self.called:
                return
            self.called = True
        self.on_text(result)

    def _run(self) -> None:
        while not self._stop.wait(0.1):
            if not os.path.isdir(os.path.dirname(self.path)):
                return  # the run is over (it failed before saving anything)
            if os.path.exists(self.path):
                try:
                    with open(self.path, encoding="utf-8") as f:
                        self._fire(json.load(f))
                except (OSError, ValueError):
                    continue
                return

    def finish(self, result: dict) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._fire(result)


class _stages:
    """Calls on_stage(stage) each time the worker moves on ("loading", "comparing", "drawing"),
    read from the stage file it keeps up to date: for a progress display."""

    def __init__(self, out: str, on_stage):
        import threading

        self.path, self.on_stage, self.last = out + ".stage", on_stage, None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(0.25):
            try:
                with open(self.path, encoding="utf-8") as f:
                    stage = f.read().strip()
            except OSError:
                continue
            if stage and stage != self.last:
                self.last = stage
                try:
                    self.on_stage(stage)
                except Exception:  # a display problem mustn't stop the comparison
                    pass

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def analyze_isolated(
    old_path: str | None, new_path: str | None, timeout: float = DEFAULT_TIMEOUT_S, assume_units: str | None = None,
    image_dir: str | None = None, title: str | None = None, views: bool = False, on_text=None, on_stage=None,
) -> dict:
    """theseus.analyze.analyze_pair (plus render_images), run in a child process with a timeout.
    A crash or hang while loading comes back as an error on each version rather than taking this
    process down; one while drawing images keeps the analysis and loses only the pictures.
    views: also draw the (slow) standard-views sheet. on_text(result): called once with the
    analysis as soon as it exists, before the images are drawn. on_stage(stage): called as the
    worker moves on to "loading", "comparing" and "drawing"."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (_PACKAGE_PARENT, env.get("PYTHONPATH")) if p)

    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "result.json")
        cmd = [sys.executable, "-m", "theseus._worker", out]
        for flag, value in (("--old", old_path), ("--new", new_path), ("--units", assume_units), ("--images", image_dir),
                            ("--title", title)):
            if value:
                cmd += [flag, value]
        if views and image_dir:
            cmd.append("--views")
        watcher = _watch(out, on_text) if on_text and image_dir else None
        stages = _stages(out, on_stage) if on_stage else None
        try:
            proc = run_with_timeout(cmd, timeout, env)
        except subprocess.TimeoutExpired:
            saved = _saved_analysis(out, f"rendering timed out after {timeout:g}s — text report only")
            return saved or _failure(f"timed out after {timeout:g}s {_stage_text(out)}", old_path, new_path)
        finally:
            if stages is not None:
                stages.stop()

        crash = _crash_name(proc.returncode)
        if crash:
            saved = _saved_analysis(out, f"the renderer crashed ({crash}) — text report only")
            return saved or _failure(f"the geometry kernel crashed while loading ({crash}) — the file may be malformed",
                                     old_path, new_path)
        tail = proc.stderr.decode(errors="replace").strip().splitlines()
        reason = tail[-1] if tail else f"exit code {proc.returncode}"
        if proc.returncode != 0:
            saved = _saved_analysis(out, f"rendering failed: {reason} — text report only")
            return saved or _failure(f"loader failed: {reason}", old_path, new_path)
        if not os.path.exists(out):
            return _failure(f"loader failed: {reason}", old_path, new_path)

        with open(out, encoding="utf-8") as f:
            result = json.load(f)
        if on_text and watcher is None:
            on_text(result)
        elif watcher is not None:
            watcher.finish(result)
        return result
