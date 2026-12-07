"""One warm geometry worker (theseus._engine_worker) kept alive across MCP tool calls.

Loading OpenCascade takes seconds, so the worker loads it once and serves every call after that.
It is still a separate process, as in theseus.isolate: a file that crashes or hangs the kernel
costs one error result, and the next call starts a fresh worker.
"""

from __future__ import annotations

import atexit
import collections
import json
import os
import queue
import subprocess
import sys
import threading
import time

from theseus.compare import SENSITIVITY
from theseus.formats import detect, extensions
from theseus.formats.units import MM_PER_UNIT
from theseus.isolate import _PACKAGE_PARENT, _crash_name, kill_tree

DEFAULT_CALL_TIMEOUT_S = 120.0
STARTUP_TIMEOUT_S = 60.0
SCHEMA_VERSION = 1


def make_error(code: str, message: str, hint: str | None = None, path: str | None = None) -> dict:
    """code: file_not_found, unsupported_format, parse_error, invalid_argument, render_error,
    kernel_crash, timeout or internal_error."""
    err = {"code": code, "message": message}
    if hint:
        err["hint"] = hint
    if path:
        err["path"] = path
    return {"schema_version": SCHEMA_VERSION, "ok": False, "error": err}


def error_markdown(payload: dict) -> str:
    err = payload["error"]
    lines = [f"**Error (`{err['code']}`)**: {err['message']}"]
    if err.get("path"):
        lines.append(f"- Path: `{err['path']}`")
    if err.get("hint"):
        lines.append(f"- Hint: {err['hint']}")
    return "\n".join(lines)


def _check(paths: dict[str, str], units: str | None = None, sensitivity: str = "engineering") -> dict | None:
    """An error payload for arguments the worker would only fail on, or None if they're fine."""
    if units is not None and units not in MM_PER_UNIT:
        return make_error("invalid_argument", f"Unknown unit {units!r}.", hint=f"Use one of: {', '.join(MM_PER_UNIT)}")
    if sensitivity not in SENSITIVITY:
        return make_error("invalid_argument", f"Unknown sensitivity {sensitivity!r}.",
                          hint=f"Use one of: {', '.join(SENSITIVITY)}")
    for label, path in paths.items():
        if not os.path.exists(path):
            return make_error("file_not_found", f"File not found: {path}", path=path,
                              hint=f"Check the {label} file path. Relative paths are resolved from {os.getcwd()}.")
        if os.path.isdir(path):
            return make_error("invalid_argument", f"Expected a CAD file, got a folder: {path}", path=path)
        if detect(path) is None:
            return make_error("unsupported_format", f"Not a CAD file theseus can read: {path}", path=path,
                              hint=f"Supported: {', '.join(extensions())}")
    return None


class WarmEngine:
    """Runs operations on the worker one at a time (thread-safe), starting it when needed."""

    def __init__(self, default_timeout: float = DEFAULT_CALL_TIMEOUT_S) -> None:
        self.default_timeout = default_timeout
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._replies: queue.Queue[dict] = queue.Queue()
        self._stderr: collections.deque[str] = collections.deque(maxlen=50)
        self._calls = 0  # on the current worker
        self._closed = False
        atexit.register(self.close)

    def warm_async(self) -> None:
        """Start the worker in the background, so the first call doesn't wait for it."""
        def warm() -> None:
            with self._lock:
                try:
                    self._ensure_worker()
                except RuntimeError:
                    pass  # the first call reports it

        threading.Thread(target=warm, name="theseus-warm", daemon=True).start()

    def _ensure_worker(self) -> None:
        if self._closed:
            raise RuntimeError("the engine has been shut down")
        if self._proc is not None and self._proc.poll() is None:
            return
        self._discard_worker()
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(p for p in (_PACKAGE_PARENT, env.get("PYTHONPATH")) if p)
        proc = subprocess.Popen([sys.executable, "-m", "theseus._engine_worker"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                start_new_session=os.name == "posix")
        replies: queue.Queue[dict] = queue.Queue()
        stderr: collections.deque[str] = collections.deque(maxlen=50)

        def read_replies() -> None:
            for raw in proc.stdout:
                try:
                    replies.put(json.loads(raw))
                except json.JSONDecodeError:
                    stderr.append(raw.decode("utf-8", errors="replace").rstrip())
            replies.put({"_eof": True})

        def read_stderr() -> None:  # keeps the pipe drained; the tail explains a crash
            for raw in proc.stderr:
                stderr.append(raw.decode("utf-8", errors="replace").rstrip())

        threading.Thread(target=read_replies, daemon=True).start()
        threading.Thread(target=read_stderr, daemon=True).start()
        self._proc, self._replies, self._stderr, self._calls = proc, replies, stderr, 0
        try:
            ready = replies.get(timeout=STARTUP_TIMEOUT_S)
        except queue.Empty:
            ready = {}
        if not ready.get("ready"):
            self._discard_worker()
            raise RuntimeError(f"the geometry worker didn't start. {self._tail()}".strip())

    def _discard_worker(self) -> None:
        if self._proc is not None:
            if self._proc.poll() is None:
                kill_tree(self._proc)
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            self._proc = None

    def _tail(self) -> str:
        return " | ".join(list(self._stderr)[-5:])

    def call(self, op: str, params: dict, timeout: float | None = None) -> tuple[dict, str]:
        """Run one worker operation. Returns (payload, markdown); payload["ok"] says whether it worked."""
        timeout = self.default_timeout if timeout is None else timeout
        with self._lock:
            started = time.perf_counter()
            try:
                self._ensure_worker()
                cold_start = self._calls == 0
                self._proc.stdin.write((json.dumps({"op": op, "params": params}) + "\n").encode("utf-8"))
                self._proc.stdin.flush()
            except (RuntimeError, OSError) as e:
                self._discard_worker()
                return self._error("kernel_crash", f"Couldn't run '{op}': {e}", "Retry the call.")
            try:
                reply = self._replies.get(timeout=timeout)
            except queue.Empty:
                self._discard_worker()
                return self._error("timeout", f"'{op}' timed out after {timeout:g}s and was stopped.",
                                   "The file may be very large or complex. Restart with `theseus mcp --timeout "
                                   "SECONDS` to allow longer.")
            if reply.get("_eof"):
                proc = self._proc
                try:
                    code = proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    code = None
                self._discard_worker()
                crash = _crash_name(code) if code is not None else None
                details = f" Details: {self._tail()}" if self._tail() else ""
                return self._error("kernel_crash",
                                   f"The geometry kernel crashed ({crash or f'exit code {code}'}) during '{op}'.{details}",
                                   "The file may be malformed. The next call starts a fresh worker.")
            self._calls += 1
            payload = reply["payload"]
            if payload.get("ok"):
                payload.update(timing_ms=round((time.perf_counter() - started) * 1000, 1), cold_start=cold_start,
                               worker_pid=self._proc.pid)
            return payload, reply["markdown"]

    @staticmethod
    def _error(code: str, message: str, hint: str | None = None) -> tuple[dict, str]:
        payload = make_error(code, message, hint)
        return payload, error_markdown(payload)

    def inspect(self, path: str, units: str | None = None, timeout: float | None = None) -> tuple[dict, str]:
        err = _check({"input": path}, units)
        if err:
            return err, error_markdown(err)
        return self.call("inspect", {"path": path, "units": units}, timeout)

    def diff(self, old: str, new: str, sensitivity: str = "engineering", units: str | None = None,
             timeout: float | None = None) -> tuple[dict, str]:
        err = _check({"old": old, "new": new}, units, sensitivity)
        if err:
            return err, error_markdown(err)
        return self.call("diff", {"old": old, "new": new, "sensitivity": sensitivity, "units": units}, timeout)

    def render(self, old: str, new: str, units: str | None = None, out_dir: str | None = None,
               include_views: bool = False, timeout: float | None = None) -> tuple[dict, str]:
        err = _check({"old": old, "new": new}, units)
        if not err and out_dir and os.path.isfile(out_dir):
            err = make_error("invalid_argument", f"out_dir is a file, not a folder: {out_dir}", path=out_dir)
        if err:
            return err, error_markdown(err)
        return self.call("render", {"old": old, "new": new, "units": units, "out_dir": out_dir,
                                    "include_views": include_views}, timeout)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.stdin.close()  # the worker exits at end of input
                    self._proc.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            self._discard_worker()
