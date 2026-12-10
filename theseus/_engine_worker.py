"""The warm worker behind theseus.engine: loads the geometry kernel once, then answers one JSON
request per line on stdin with one JSON reply per line, until stdin closes.

C++ libraries (OpenCascade, VTK) print straight to file descriptor 1, which would corrupt the
replies. So replies go to a duplicate of fd 1, and fd 1 itself is pointed at stderr.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import tempfile
import time
import traceback


def main() -> int:
    replies = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    def reply(payload: dict, markdown: str) -> None:
        replies.write((json.dumps({"payload": payload, "markdown": markdown}, ensure_ascii=False) + "\n").encode())

    import copy
    import hashlib

    from theseus.agent import diff_payload, inspect_file, inspect_markdown, render_payload
    from theseus.analyze import analyze_pair
    from theseus.engine import error_markdown, file_stamp, make_error
    from theseus.load import LoadError
    from theseus.publish import slug

    def error(code: str, message: str, hint: str | None = None, path: str | None = None) -> None:
        payload = make_error(code, message, hint, path)
        reply(payload, error_markdown(payload))

    cache: dict = {}  # (old, new, units) + file stamps -> (analysis, models); the newest few
    cache_size = 3

    def analyze(p: dict):
        """(result, models, cache_hit, stamps), or None after replying with why a file couldn't be
        loaded. The analysis doesn't depend on sensitivity, so diff_cad and render_cad_diff on the
        same pair (and units) share it until a file's content changes (engine.file_stamp hashes it).
        Callers get a deep copy of the result: nothing they do can reach the cached one. The
        models are shared and must only be read."""
        stamps = (file_stamp(p["old"]), file_stamp(p["new"]))
        key = (*stamps, p.get("units"))
        if key in cache:
            result, models = cache.pop(key)
            cache[key] = (result, models)  # most recent last
            return copy.deepcopy(result), models, True, stamps
        result, models = analyze_pair(p["old"], p["new"], units=p.get("units"))
        for side in ("old", "new"):
            if result[f"{side}_error"]:
                error("parse_error", f"Couldn't read the {side} file: {result[f'{side}_error']}",
                      "Check that it's a complete, valid CAD export.", p[side])
                return None
        cache[key] = (result, models)
        while len(cache) > cache_size:
            cache.pop(next(iter(cache)))
        return copy.deepcopy(result), models, False, stamps

    def finish(payload: dict, markdown: str, hit: bool) -> None:
        payload["debug"] = {"analysis_cached": hit}
        reply(payload, markdown)

    display_started = False
    replies.write((json.dumps({"ready": True}) + "\n").encode())
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        request = json.loads(line)
        op, p = request["op"], request.get("params") or {}
        try:
            if op == "inspect":
                try:
                    data = inspect_file(p["path"], p.get("units"), bool(p.get("technical")))
                except LoadError as e:
                    error("parse_error", str(e), "Check that it's a complete, valid CAD export.", p["path"])
                else:
                    reply(data, inspect_markdown(data))
            elif op == "diff":
                analyzed = analyze(p)
                if analyzed:
                    payload, md = diff_payload(p["old"], p["new"], analyzed[0], p.get("sensitivity", "engineering"),
                                               bool(p.get("technical")), p.get("expect"))
                    finish(payload, md, analyzed[2])
            elif op == "render":
                if not display_started:
                    from theseus.render import display

                    display.backend()  # a virtual display on headless Linux, started once
                    display_started = True
                analyzed = analyze(p)
                if analyzed:
                    result, models, hit, stamps = analyzed
                    name = os.path.basename(p["new"])
                    # One folder per pair and file contents, so different comparisons don't overwrite each other.
                    pair = "|".join(map(str, (*stamps[0], *stamps[1])))
                    out_dir = p.get("out_dir") or os.path.join(
                        tempfile.gettempdir(), "theseus", "mcp",
                        f"{slug(name)}-{hashlib.sha1(pair.encode()).hexdigest()[:8]}")
                    os.makedirs(out_dir, exist_ok=True)
                    want_viewer = bool(p.get("include_viewer"))
                    try:
                        from theseus.images import render_file_images

                        result["images"] = render_file_images(
                            models["old"], models["new"], result["precise"], out_dir, title=name,
                            views_sheet=bool(p.get("include_views")), technical=bool(p.get("technical")),
                            viewer=want_viewer)
                    except Exception as e:  # noqa: BLE001 - the text result stands without pictures
                        traceback.print_exc()
                        result["images"], result["images_error"] = {}, f"{type(e).__name__}: {e}"
                    viewer = os.path.join(out_dir, "viewer.html")
                    if not want_viewer and os.path.exists(viewer):
                        os.remove(viewer)  # a reused folder keeps no stale page
                    if not result["images"]:
                        error("render_error", f"Couldn't draw the images: {result.get('images_error') or 'nothing drawn'}",
                              "diff_cad still works without images.", p["new"])
                    else:
                        inline = ["before", "after", "diff"] + (["views"] if p.get("include_views") else [])
                        payload, md = render_payload(p["old"], p["new"], result, out_dir, result["images"], inline,
                                                     bool(p.get("technical")))
                        finish(payload, md, hit)
            elif op == "_test_crash" and os.environ.get("THESEUS_ENGINE_TEST_HOOKS") == "1":
                os.kill(os.getpid(), signal.SIGSEGV) if os.name == "posix" else os._exit(-1073741819)  # 0xC0000005
            elif op == "_test_hang" and os.environ.get("THESEUS_ENGINE_TEST_HOOKS") == "1":
                time.sleep(float(p.get("seconds", 10)))
            else:
                error("invalid_argument", f"Unknown operation {op!r}")
        except Exception as e:  # noqa: BLE001 — one bad request mustn't take the worker down
            traceback.print_exc()
            error("internal_error", f"{type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
