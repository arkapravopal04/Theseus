"""One warm geometry worker (theseus._engine_worker) kept alive across MCP tool calls.

Loading OpenCascade takes seconds, so the worker loads it once and serves every call after that.
It is still a separate process, as in theseus.isolate: a file that crashes or hangs the kernel
costs one error result, and the next call starts a fresh worker.
"""

from __future__ import annotations

import atexit
import collections
import copy
import difflib
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time

from theseus.compare import SENSITIVITY
from theseus.formats import detect, extensions, is_candidate, unreadable_reason
from theseus.formats.units import MM_PER_UNIT
from theseus.isolate import _PACKAGE_PARENT, _crash_name, kill_tree

DEFAULT_CALL_TIMEOUT_S = 120.0
DEFAULT_RENDER_TIMEOUT_S = 300.0
STARTUP_TIMEOUT_S = 60.0
SCHEMA_VERSION = 1
MIN_TIMEOUT_S, MAX_TIMEOUT_S = 10.0, 600.0  # what a tool call may ask for
NEAR_MISS_SCAN_LIMIT = 2000  # directory entries looked at for "did you mean"
RENDER_CACHE_SIZE = 8
HASH_CHUNK = 1 << 20
COLD_NOTE_S = 8.0  # a first call slower than this gets a note about the engine loading
COLD_NOTE = ("Note: this was the first call since the server started, so it also loaded the geometry engine. "
             "Later calls are faster.")


def make_error(code: str, message: str, hint: str | None = None, path: str | None = None) -> dict:
    """code: file_not_found, unsupported_format, parse_error, invalid_argument, permission_denied,
    render_error, kernel_crash, timeout or internal_error."""
    err = {"code": code, "message": message}
    if hint:
        err["hint"] = hint
    if path:
        err["path"] = path
    return {"ok": False, "error": err}


def error_markdown(payload: dict) -> str:
    err = payload["error"]
    lines = [f"**Error (`{err['code']}`)**: {err['message']}"]
    if err.get("path"):
        lines.append(f"- Path: `{err['path']}`")
    if err.get("hint"):
        lines.append(f"- Hint: {err['hint']}")
    return "\n".join(lines)


def _near_misses(path: str, limit: int = 3) -> list[str]:
    """Files next to where `path` should be whose names are close to it: "did you mean ...?".
    Never raises and never opens a file: it looks at names and extensions only, scans a capped
    number of entries, and skips anything it can't stat (a home folder holds files like NTUSER.DAT)."""
    try:
        folder, name = os.path.split(path)
        cad = []
        with os.scandir(folder or ".") as entries:
            for i, entry in enumerate(entries):
                if i >= NEAR_MISS_SCAN_LIMIT:
                    break
                try:
                    if is_candidate(entry.name) and entry.is_file():
                        cad.append(entry.name)
                except OSError:
                    continue
        close = difflib.get_close_matches(name, cad, n=limit, cutoff=0.5)
        if not close:  # same stem, other extension; or the name inside a longer one
            stem = os.path.splitext(name)[0].lower()
            close = [n for n in cad if stem and (stem in n.lower() or os.path.splitext(n)[0].lower() in stem)][:limit]
        return [os.path.join(folder, n) for n in close]
    except Exception:  # noqa: BLE001 - a suggestion must never turn a "not found" into a crash
        return []


def _not_found(label: str, given: str, resolved: str) -> dict:
    parts = []
    if given.startswith("~"):
        parts.append(f"{given!r} was expanded to {resolved}. Pass an absolute path.")
    elif not os.path.isabs(given):
        parts.append(f"The relative path {given!r} was resolved against the server's working directory "
                     f"({os.getcwd()}) to {resolved}. Pass an absolute path.")
    else:
        parts.append(f"No file at that path: check the {label} path.")
    folder = os.path.dirname(resolved)
    if not os.path.isdir(folder):
        parts.append(f"The folder {folder} doesn't exist either.")
    else:
        close = _near_misses(resolved)
        if close:
            parts.append("Did you mean: " + ", ".join(close) + "?")
    return make_error("file_not_found", f"File not found: {resolved}", path=resolved, hint=" ".join(parts))


def _check(paths: dict[str, str], units: str | None = None,
           sensitivity: str = "engineering") -> tuple[dict | None, dict[str, str]]:
    """(an error payload for arguments the worker would only fail on or None, the paths made
    absolute). Relative paths resolve against the server's working directory; ~ is expanded."""
    if units is not None and units.strip().lower() not in MM_PER_UNIT:
        return make_error("invalid_argument", f"Unknown units {units!r}.",
                          hint=f"Use one of: {', '.join(MM_PER_UNIT)} (or leave units out)."), paths
    if sensitivity.strip().lower() not in SENSITIVITY:
        return make_error("invalid_argument", f"Unknown sensitivity {sensitivity!r}.",
                          hint=f"Use one of: {', '.join(SENSITIVITY)}."), paths
    for label, path in paths.items():
        if not isinstance(path, str) or not path.strip():
            return make_error("invalid_argument", f"No file given for {label}.",
                              hint="Pass the absolute path of a CAD file (STEP, IGES, BREP, STL, 3MF, GLB, PLY, OBJ, OFF)."), paths
    resolved = {label: os.path.abspath(os.path.expanduser(path.strip().strip('"'))) for label, path in paths.items()}
    for label, path in resolved.items():
        if not os.path.exists(path):
            return _not_found(label, paths[label].strip(), path), resolved
        if os.path.isdir(path):
            return make_error("invalid_argument", f"That's a folder, not a file: {path}", path=path,
                              hint=f"Pass the CAD file itself (for example {os.path.join(path, 'part.step')})."), resolved
        try:
            fmt = detect(path)
        except PermissionError:
            return make_error("permission_denied", f"Not allowed to read {path}.", path=path,
                              hint="Check the file's permissions, or whether another program has it locked."), resolved
        except OSError as e:
            return make_error("invalid_argument", f"Can't read {path}: {e.strerror or e}.", path=path), resolved
        if fmt is None:
            return make_error("unsupported_format", unreadable_reason(path), path=path,
                              hint=f"Supported: {', '.join(extensions())}"), resolved
    return None, resolved


def _check_timeout(timeout: float | None) -> dict | None:
    if timeout is None:
        return None
    try:
        ok = MIN_TIMEOUT_S <= float(timeout) <= MAX_TIMEOUT_S
    except (TypeError, ValueError):
        ok = False
    if ok:
        return None
    return make_error("invalid_argument", f"timeout_s {timeout!r} is out of range.",
                      hint=f"Use a number of seconds from {MIN_TIMEOUT_S:g} to {MAX_TIMEOUT_S:g}.")


def file_stamp(path: str) -> tuple:
    """What a cached result for `path` is keyed on: (absolute path, mtime_ns, size, content hash).
    The hash matters: a file rewritten with new content but the same size and mtime (cp -p, rsync -t,
    a git or zip restore, a coarse-mtime network share) must never be served an old result. blake2b
    reads about 300 MB/s here (a 40 MB STEP costs ~0.13 s), small next to any analysis."""
    path = os.path.abspath(path)
    st = os.stat(path)
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        while chunk := f.read(HASH_CHUNK):
            h.update(chunk)
    return (path, st.st_mtime_ns, st.st_size, h.hexdigest())


def _image_stamps(paths) -> tuple | None:
    """(path, mtime_ns, size) of each image, or None if one is gone."""
    try:
        return tuple((p, os.stat(p).st_mtime_ns, os.stat(p).st_size) for p in sorted(paths))
    except OSError:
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
        self._render_cache: collections.OrderedDict = collections.OrderedDict()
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
                if timeout < MAX_TIMEOUT_S:
                    hint = (f"The file may be very large or complex. Retry with a larger timeout_s "
                            f"(for example {int(min(MAX_TIMEOUT_S, timeout * 3))}), or compare simpler or smaller files.")
                else:
                    hint = "The file may be very large or complex. Try comparing simpler or smaller files."
                return self._error("timeout", f"'{op}' timed out after {timeout:g}s and was stopped.", hint)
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
            payload, markdown = reply["payload"], reply["markdown"]
            took = time.perf_counter() - started
            if cold_start and took > COLD_NOTE_S and payload.get("ok"):
                markdown += "\n" + COLD_NOTE
            if payload.get("ok"):
                payload["debug"] = {**payload.get("debug", {}), "schema_version": SCHEMA_VERSION,
                                    "timing_ms": round((time.perf_counter() - started) * 1000, 1),
                                    "cold_start": cold_start, "worker_pid": self._proc.pid}
            return payload, markdown

    def guarded(self, op: str, fn, *args, **kwargs) -> tuple[dict, str]:
        """Run `fn` (one of inspect, diff or render) so that nothing it raises escapes as a bare
        tool error: an unexpected exception becomes an internal_error result."""
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            return self._error("internal_error", f"{op} failed unexpectedly: {type(e).__name__}: {e}",
                               "Retry the call. If it keeps failing, report it with the file type and size.")

    @staticmethod
    def _error(code: str, message: str, hint: str | None = None) -> tuple[dict, str]:
        payload = make_error(code, message, hint)
        return payload, error_markdown(payload)

    def inspect(self, path: str, units: str | None = None, timeout: float | None = None,
                technical: bool = False) -> tuple[dict, str]:
        units = units.strip().lower() if isinstance(units, str) and units.strip() else None
        err, paths = _check({"input": path}, units)
        err = err or _check_timeout(timeout)
        if err:
            return err, error_markdown(err)
        return self.call("inspect", {"path": paths["input"], "units": units, "technical": technical}, timeout)

    def diff(self, old: str, new: str, sensitivity: str = "engineering", units: str | None = None,
             timeout: float | None = None, technical: bool = False, expect=None) -> tuple[dict, str]:
        units = units.strip().lower() if isinstance(units, str) and units.strip() else None
        sensitivity = sensitivity.strip().lower() if isinstance(sensitivity, str) and sensitivity.strip() else "engineering"
        err, paths = _check({"old": old, "new": new}, units, sensitivity)
        err = err or _check_timeout(timeout)
        if err:
            return err, error_markdown(err)
        return self.call("diff", {"old": paths["old"], "new": paths["new"], "sensitivity": sensitivity,
                                  "units": units, "technical": technical, "expect": expect}, timeout)

    def render(self, old: str, new: str, units: str | None = None, out_dir: str | None = None,
               include_views: bool = False, timeout: float | None = None, include_viewer: bool = False,
               technical: bool = False) -> tuple[dict, str]:
        units = units.strip().lower() if isinstance(units, str) and units.strip() else None
        err, paths = _check({"old": old, "new": new}, units)
        err = err or _check_timeout(timeout)
        if not err and out_dir and out_dir.strip():
            out_dir = os.path.abspath(os.path.expanduser(out_dir.strip()))
            err = self._check_out_dir(out_dir)
        else:
            out_dir = None
        if err:
            return err, error_markdown(err)
        key = self._render_key(paths, units, out_dir, include_views, include_viewer, technical)
        hit = self._render_cache.get(key) if key else None
        # The images must be the very files this call wrote: another pair rendered into the same
        # out_dir since then overwrote them, and that must not come back as this pair's pictures.
        if hit and _image_stamps(hit[0]["images"].values()) == hit[2]:
            payload, markdown = copy.deepcopy(hit[0]), hit[1]
            stale = os.path.join(payload["out_dir"], "viewer.html")
            if "viewer" not in payload["images"] and os.path.exists(stale):
                try:
                    os.remove(stale)  # a reused folder keeps no page from another call
                except OSError:
                    pass
            payload["debug"] = {**payload.get("debug", {}), "render_cached": True, "timing_ms": 0.0}
            return payload, markdown
        payload, markdown = self.call("render", {"old": paths["old"], "new": paths["new"], "units": units,
                                                 "out_dir": out_dir, "include_views": include_views,
                                                 "include_viewer": include_viewer, "technical": technical},
                                      DEFAULT_RENDER_TIMEOUT_S if timeout is None else timeout)
        images = _image_stamps(payload["images"].values()) if key and payload.get("ok") else None
        if images is not None:
            self._render_cache[key] = (copy.deepcopy(payload), markdown, images)
            while len(self._render_cache) > RENDER_CACHE_SIZE:
                self._render_cache.pop(next(iter(self._render_cache)))
        return payload, markdown

    @staticmethod
    def _check_out_dir(out_dir: str) -> dict | None:
        """An error for an out_dir that is a file or can't be created and written to, else None."""
        if os.path.isfile(out_dir):
            return make_error("invalid_argument", f"out_dir is a file, not a folder: {out_dir}", path=out_dir,
                              hint="Pass a folder path, or leave out_dir to use a temp folder.")
        try:
            os.makedirs(out_dir, exist_ok=True)
            if not os.access(out_dir, os.W_OK):
                raise PermissionError(out_dir)
        except OSError as e:
            drive = os.path.splitdrive(out_dir)[0]
            why = "the drive doesn't exist" if drive and not os.path.exists(drive + os.sep) else (e.strerror or str(e))
            return make_error("invalid_argument", f"Can't write images to out_dir {out_dir}: {why}.", path=out_dir,
                              hint="Pass a folder you can write to (for example one under your project), "
                                   "or leave out_dir out to use a temp folder.")
        return None

    @staticmethod
    def _render_key(paths: dict, units, out_dir, include_views, include_viewer, technical):
        try:
            stamps = tuple(file_stamp(p) for p in (paths["old"], paths["new"]))
        except OSError:
            return None
        return (stamps, units, out_dir, bool(include_views), bool(include_viewer), bool(technical))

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
