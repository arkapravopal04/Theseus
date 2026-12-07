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

    from theseus.agent import diff_payload, inspect_file, inspect_markdown, render_payload
    from theseus.engine import error_markdown, make_error
    from theseus.analyze import analyze_pair, render_images
    from theseus.load import LoadError
    from theseus.publish import slug

    def error(code: str, message: str, hint: str | None = None, path: str | None = None) -> None:
        payload = make_error(code, message, hint, path)
        reply(payload, error_markdown(payload))

    def analyze(p: dict):
        """analyze_pair, or None after replying with why a file couldn't be loaded."""
        result, models = analyze_pair(p["old"], p["new"], units=p.get("units"))
        for side in ("old", "new"):
            if result[f"{side}_error"]:
                error("parse_error", f"Couldn't read the {side} file: {result[f'{side}_error']}",
                      "Check that it's a complete, valid CAD export.", p[side])
                return None
        return result, models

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
                    data = inspect_file(p["path"], p.get("units"))
                except LoadError as e:
                    error("parse_error", str(e), "Check that it's a complete, valid CAD export.", p["path"])
                else:
                    reply(data, inspect_markdown(data))
            elif op == "diff":
                analyzed = analyze(p)
                if analyzed:
                    reply(*diff_payload(p["old"], p["new"], analyzed[0], p.get("sensitivity", "engineering")))
            elif op == "render":
                if not display_started:
                    from theseus.render import display

                    display.backend()  # a virtual display on headless Linux, started once
                    display_started = True
                analyzed = analyze(p)
                if analyzed:
                    result, models = analyzed
                    name = os.path.basename(p["new"])
                    # Default: the same folder each time for the same file, so renders don't pile up.
                    out_dir = p.get("out_dir") or os.path.join(tempfile.gettempdir(), "theseus", "mcp", slug(name))
                    os.makedirs(out_dir, exist_ok=True)
                    render_images(result, models, out_dir, title=name, views_sheet=bool(p.get("include_views")))
                    if not result["images"]:
                        error("render_error", f"Couldn't draw the images: {result['images_error'] or 'nothing drawn'}",
                              "diff_cad still works without images.", p["new"])
                    else:
                        inline = ["before", "after", "diff"] + (["views"] if p.get("include_views") else [])
                        reply(*render_payload(p["old"], p["new"], result, out_dir, result["images"], inline))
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
