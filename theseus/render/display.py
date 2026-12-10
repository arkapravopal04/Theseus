"""Pick a rendering backend that can actually draw on this machine.

VTK draws properly (a real depth buffer, anti-aliasing, millions of triangles in about a
second), but on Linux it needs an X display, and with no display and no EGL/OSMesa it
crashes the process outright rather than raising. So a backend is chosen up front:

  - macOS / Windows: VTK renders offscreen natively.
  - Linux with $DISPLAY: VTK.
  - Linux without one but with Xvfb installed (GitHub's Ubuntu runners have it): start a
    private virtual display for this process and its children, then VTK.
  - otherwise: the matplotlib backend, which always works but sorts whole triangles by depth.

Having a display isn't proof VTK can use it (a stale $DISPLAY from an SSH session, missing GL
libraries), and finding out in-process would kill the process — so VTK is first tried once in a
throwaway process. The verdict is exported as THESEUS_RENDERER for worker processes to inherit;
setting THESEUS_RENDERER=vtk|mpl yourself overrides the choice (and skips the check). The verdict
is also cached on disk (see _vtk_works); delete display-probe.json in the theseus cache dir to re-probe.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

_xvfb: subprocess.Popen | None = None
_backend: str | None = None


def _start_xvfb() -> bool:
    global _xvfb
    read_fd, write_fd = os.pipe()
    try:
        # -displayfd: Xvfb picks a free display number and writes it to the pipe once ready.
        proc = subprocess.Popen(
            ["Xvfb", "-displayfd", str(write_fd), "-screen", "0", "4096x4096x24", "-nolisten", "tcp"],
            pass_fds=(write_fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        os.close(read_fd)
        os.close(write_fd)
        return False
    os.close(write_fd)
    with os.fdopen(read_fd) as pipe:
        number = pipe.readline().strip()
    if not number.isdigit():
        proc.kill()
        return False
    _xvfb = proc
    os.environ["DISPLAY"] = f":{number}"  # inherited by worker processes too
    atexit.register(_stop_xvfb, proc)
    return True


def _stop_xvfb(proc: subprocess.Popen) -> None:
    # A render window still open on this display must go first (see vtk_backend.close_window),
    # whatever order the exit handlers happen to run in.
    vtk_backend = sys.modules.get("theseus.render.vtk_backend")
    if vtk_backend is not None:
        vtk_backend.close_window()
    proc.terminate()


# Exits non-zero (or crashes) unless VTK gets a usable OpenGL context. On a Windows machine with
# no GPU driver only OpenGL 1.1 exists: VTK then "renders" nothing without failing, hence the
# explicit SupportsOpenGL check — and warnings off, so it can't open an error dialog and hang.
_PROBE = (
    "import sys\n"
    "import vtkmodules.vtkRenderingOpenGL2\n"
    "from vtkmodules.vtkCommonCore import vtkObject\n"
    "from vtkmodules.vtkRenderingCore import vtkRenderer, vtkRenderWindow\n"
    "vtkObject.GlobalWarningDisplayOff()\n"
    "w = vtkRenderWindow(); w.SetOffScreenRendering(1); w.AddRenderer(vtkRenderer()); w.SetSize(8, 8); w.Render()\n"
    "sys.exit(0 if w.SupportsOpenGL() else 3)\n"
)


def _probe_vtk() -> bool | None:
    """True if VTK can draw, False if it can't, None if the probe timed out (a cold or virus-scanned
    first VTK import can take that long; it says nothing about whether VTK works)."""
    try:
        return subprocess.run([sys.executable, "-c", _PROBE], capture_output=True, timeout=60).returncode == 0
    except subprocess.TimeoutExpired:
        return None
    except OSError:
        return False


_CACHE_TTL_S = 14 * 24 * 3600  # a working VTK stays working
_FAIL_TTL_S = 24 * 3600  # a failure is re-checked daily: a driver update or new VTK may fix it


def _ttl(entry: dict) -> float:
    return _CACHE_TTL_S if entry.get("vtk") else _FAIL_TTL_S


def _cache_file() -> str:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "theseus", "display-probe.json")


def _cache_key() -> str:
    """What the verdict depends on: this interpreter, the VTK build, the OS, whether a display exists, and the probe script itself."""
    from importlib import metadata

    try:
        vtk_version = metadata.version("vtk")
    except metadata.PackageNotFoundError:
        vtk_version = "none"
    parts = (sys.executable, sys.version, vtk_version, sys.platform, bool(os.environ.get("DISPLAY")), _PROBE)
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:24]


def _vtk_works() -> bool:
    """The probe's verdict, cached on disk (per interpreter/VTK/OS) so it runs once, not on every
    compare: a pass for 14 days, a failure for 1 day, a timeout not at all. Any trouble reading or
    writing the cache just means probing."""
    path, key = _cache_file(), _cache_key()
    try:
        with open(path, encoding="utf-8") as f:
            entry = json.load(f).get(key)
        if entry and time.time() - entry["at"] < _ttl(entry):
            return bool(entry["vtk"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    works = _probe_vtk()
    if works is None:
        return False  # timed out: use matplotlib this time, but don't remember it
    try:
        try:
            with open(path, encoding="utf-8") as f:
                cache = json.load(f)
            if not isinstance(cache, dict):
                cache = {}
        except (OSError, ValueError):
            cache = {}
        cache = {k: v for k, v in cache.items() if isinstance(v, dict) and time.time() - v.get("at", 0) < _ttl(v)}
        cache[key] = {"vtk": works, "at": time.time()}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        os.replace(tmp, path)
    except OSError:
        pass
    return works


def backend() -> str:
    """'vtk' or 'mpl'. May start an Xvfb server (once per process tree) as a side effect."""
    global _backend
    if _backend is None:
        forced = os.environ.get("THESEUS_RENDERER")
        if forced in ("vtk", "mpl"):
            _backend = forced
        else:
            has_display = (sys.platform in ("darwin", "win32") or bool(os.environ.get("DISPLAY"))
                           or (shutil.which("Xvfb") is not None and _start_xvfb()))
            _backend = "vtk" if has_display and _vtk_works() else "mpl"
            os.environ["THESEUS_RENDERER"] = _backend  # workers inherit the verdict instead of re-checking
    return _backend
