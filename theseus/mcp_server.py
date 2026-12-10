"""`theseus mcp`: an MCP server over stdio, so AI agents can see what changed in a CAD file.

The tools run in a warm worker process (theseus.engine): the geometry kernel loads once, and a
crash or hang on a bad file costs one error result, not the server.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
import time
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import Field, ValidationError

import theseus
from theseus.engine import (DEFAULT_CALL_TIMEOUT_S, DEFAULT_RENDER_TIMEOUT_S, MAX_TIMEOUT_S, MIN_TIMEOUT_S,
                             WarmEngine, error_markdown, make_error)
from theseus.integrate import theseus_argv

# Plain strings, checked in the engine: an unknown value comes back as an invalid_argument result
# that lists the allowed ones, not as the SDK's raw validation text.

UNITS_HELP = ("Length unit for files that don't store one (STL, OBJ, PLY, OFF, BREP, a 3MF without a unit): one "
              "of mm, cm, m, in, ft, um. STEP and IGES always keep their own unit; a 3MF or GLB keeps its stated "
              "unit unless the other file shows it's wrong by exactly that factor.")
SENSITIVITY_HELP = ("What counts as a change, one of: 'engineering' (default: changes under 0.01 mm are ignored), "
                    "'fine' (0.001 mm) or 'exact' (anything above what the file can represent).")
PATH_HELP = ("Path to the {what}. Use an absolute path; a relative one is resolved against the MCP server's "
             "working directory, which is probably not yours.")
TECHNICAL_HELP = "Use face-level CAD wording (plane, cylinder, re-trimmed faces) instead of plain sentences."
TIMEOUT_HELP = (f"Give up on this call after this many seconds ({MIN_TIMEOUT_S:g}-{MAX_TIMEOUT_S:g}). "
                "Default {default:g}. Raise it for very large files. The first call after the server "
                "starts also waits a few seconds for the geometry engine to load.")
DEBUG_HELP = "Include timing and worker details under a 'debug' key."
EXPECT_HELP = ("What you meant to change, as a list of short sentences such as ['hole at (50, 25) wider by 2 mm', "
               "'slot 3 mm narrower', 'fillet radius 3 to 5', 'hole moved from (40, 25) to (60, 25)'] (or one "
               "string, one per line). Each may name a feature (hole, slot, boss, pocket, fillet, chamfer ...), "
               "a position as (x, y) or (x, y, z), a direction (wider, shorter, added ...) and an amount, a "
               "from-to pair ('8 -> 10', 'from 8 to 10') or a size (Ø8, R3). ALL AMOUNTS ARE IN MM, and a bare "
               "number means mm (cm and in are converted). The result then has 'unexpected_changes' (changes "
               "that match none of your sentences: look at these first) and 'unmet_expectations' (what you "
               "expected but the diff did not show); the full list stays in 'changes'. Anything ambiguous is "
               "reported as unexpected. An empty expect ('' or []) is the same as leaving it out: nothing is "
               "checked and a note says so.")
READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)


def _timeout_field(default: float):
    return Field(description=TIMEOUT_HELP.format(default=default))


def _failure(op: str, e: Exception) -> CallToolResult:
    payload = make_error("internal_error", f"{op} failed unexpectedly: {type(e).__name__}: {e}",
                         "Retry the call. If it keeps failing, report it with the file type and size.")
    return _result(payload, error_markdown(payload))


def _result(payload: dict, markdown: str, images: list[str] = (), debug: bool = False) -> CallToolResult:
    """Markdown in the text block, the same data as JSON only in structured_content (sending both
    as text doubles what an agent has to read), then any images."""
    if not debug:
        payload = {k: v for k, v in payload.items() if k != "debug"}
    content: list = [TextContent(type="text", text=markdown)]
    for path in images:
        with open(path, "rb") as f:
            content.append(ImageContent(type="image", data=base64.b64encode(f.read()).decode("ascii"),
                                        mime_type="image/png"))
    return CallToolResult(content=content, structured_content=payload, is_error=not payload.get("ok"))


_NEEDS = {"inspect_cad": "the full path to the CAD file ('path')",
          "diff_cad": "both 'old' and 'new' (full paths to the two versions)",
          "render_cad_diff": "both 'old' and 'new' (full paths to the two versions)"}


def _bad_arguments(tool: str, exc: ValidationError) -> CallToolResult:
    """A plain invalid_argument result in place of the SDK's raw pydantic text."""
    missing = [".".join(map(str, e["loc"])) for e in exc.errors() if e.get("type") == "missing"]
    wrong = [e for e in exc.errors() if e.get("type") != "missing"]
    if missing:
        names = " and ".join(f"'{m}'" for m in missing)
        message = f"{tool} needs {_NEEDS.get(tool, 'more arguments')}. {names} {'is' if len(missing) == 1 else 'are'} missing."
    else:
        message = "; ".join(f"'{'.'.join(map(str, e['loc']))}': {e['msg'].lower()}" for e in wrong[:3])
        message = f"{tool} got an argument it can't use: {message}."
    payload = make_error("invalid_argument", message, "See the tool's parameter descriptions for what each one takes.")
    return _result(payload, error_markdown(payload))


class _Server(MCPServer):
    async def call_tool(self, name, arguments, context=None):
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if isinstance(exc.__cause__, ValidationError):
                return _bad_arguments(name, exc.__cause__)
            raise


def create_server(engine: WarmEngine) -> MCPServer:
    server = _Server(
        "theseus",
        version=theseus.__version__,
        instructions=("theseus shows what changed in a CAD file. Use inspect_cad to read a part. After every "
                      "edit, call diff_cad on the before and after files (pass `expect` with what you meant to "
                      "change, and read 'unexpected_changes'). Call render_cad_diff only when you need to see it. "
                      "Always pass absolute paths. The first call after the server starts also waits "
                      "a few seconds while the geometry engine loads."),
    )

    @server.tool(annotations=READ_ONLY)
    async def inspect_cad(
        path: Annotated[str, Field(description=PATH_HELP.format(what="CAD file"))],
        units: Annotated[str | None, Field(description=UNITS_HELP)] = None,
        technical: Annotated[bool, Field(description="Also list every face (long).")] = False,
        timeout_s: Annotated[float, _timeout_field(DEFAULT_CALL_TIMEOUT_S)] = DEFAULT_CALL_TIMEOUT_S,
        debug: Annotated[bool, Field(description=DEBUG_HELP)] = False,
    ) -> CallToolResult:
        """Describe one CAD file (STEP, IGES, BREP, STL, 3MF, GLB, PLY, OBJ, OFF): size, volume, units,
        number of solids, validity, holes and fillets (summarised). Lengths in mm."""
        try:
            return _result(*await asyncio.to_thread(engine.guarded, "inspect_cad", engine.inspect, path, units,
                                                    timeout_s, technical), debug=debug)
        except Exception as e:  # noqa: BLE001 - never a bare "Error executing tool"
            return _failure("inspect_cad", e)

    @server.tool(annotations=READ_ONLY)
    async def diff_cad(
        old: Annotated[str, Field(description=PATH_HELP.format(what="version before the edit"))],
        new: Annotated[str, Field(description=PATH_HELP.format(what="version after the edit"))],
        expect: Annotated[str | list[str] | None, Field(description=EXPECT_HELP)] = None,
        sensitivity: Annotated[str, Field(description=SENSITIVITY_HELP)] = "engineering",
        units: Annotated[str | None, Field(description=UNITS_HELP)] = None,
        technical: Annotated[bool, Field(description=TECHNICAL_HELP)] = False,
        timeout_s: Annotated[float, _timeout_field(DEFAULT_CALL_TIMEOUT_S)] = DEFAULT_CALL_TIMEOUT_S,
        debug: Annotated[bool, Field(description=DEBUG_HELP)] = False,
    ) -> CallToolResult:
        """Compare two versions of a CAD file: a verdict (identical, changed, moved, mirrored, micro ...),
        a one-line summary, and each change in plain words ('hole got 2 mm wider') with where (at, mm) and
        how much (mm, sev). Pass `expect` (amounts in mm) to also get 'unexpected_changes': the ones you did
        not intend, or null with a note when theseus couldn't check. The first call after the server starts
        also waits a few seconds for the geometry engine. Fast, no images; repeating a call on unchanged
        files is nearly instant. Lengths in mm."""
        try:
            return _result(*await asyncio.to_thread(engine.guarded, "diff_cad", engine.diff, old, new, sensitivity,
                                                    units, timeout_s, technical, expect), debug=debug)
        except Exception as e:  # noqa: BLE001
            return _failure("diff_cad", e)

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False))
    async def render_cad_diff(
        old: Annotated[str, Field(description=PATH_HELP.format(what="version before the edit"))],
        new: Annotated[str, Field(description=PATH_HELP.format(what="version after the edit"))],
        units: Annotated[str | None, Field(description=UNITS_HELP)] = None,
        include_views: Annotated[bool, Field(description="Also return the front/top/right/iso views sheet (slower).")] = False,
        include_viewer: Annotated[bool, Field(description="Also write an interactive viewer.html (about 700 KB).")] = False,
        out_dir: Annotated[str | None, Field(description="Folder to write the images to (default: a temp folder "
                                                         "specific to this pair of files).")] = None,
        technical: Annotated[bool, Field(description=TECHNICAL_HELP)] = False,
        timeout_s: Annotated[float, _timeout_field(DEFAULT_RENDER_TIMEOUT_S)] = DEFAULT_RENDER_TIMEOUT_S,
        debug: Annotated[bool, Field(description=DEBUG_HELP)] = False,
    ) -> CallToolResult:
        """Before, after and what-changed images of a CAD change, returned inline as PNGs, with the same
        summary and changes as diff_cad. Slower and costs more tokens than diff_cad: call it only when you
        need to look."""
        try:
            payload, markdown = await asyncio.to_thread(engine.guarded, "render_cad_diff", engine.render, old, new,
                                                        units, out_dir, include_views, timeout_s, include_viewer,
                                                        technical)
            shown = [payload["images"][k] for k in payload.get("inline_images", [])]
            return _result(payload, markdown, shown, debug=debug)
        except Exception as e:  # noqa: BLE001
            return _failure("render_cad_diff", e)

    return server


def run_stdio(timeout: float = DEFAULT_CALL_TIMEOUT_S, prewarm: bool = True) -> int:
    engine = WarmEngine(default_timeout=timeout)
    if prewarm:
        engine.warm_async()
    try:
        asyncio.run(create_server(engine).run_stdio_async())
    finally:
        engine.close()
    return 0


# --- `theseus mcp --check` ---------------------------------------------------------------------


def config_blocks() -> list[tuple[str, str, str]]:
    """(client, where it goes, text to paste) for each supported MCP client."""
    argv = theseus_argv()  # this install's own theseus, never an older one first on PATH
    command, args = argv[0], [*argv[1:], "mcp"]
    entry = {"command": command, "args": args}
    servers = json.dumps({"mcpServers": {"theseus": entry}}, indent=2)
    vscode = json.dumps({"servers": {"theseus": {"type": "stdio", **entry}}}, indent=2)
    quoted = " ".join(f'"{a}"' if " " in a else a for a in [command, *args])
    return [
        ("Claude Desktop", "claude_desktop_config.json (Settings > Developer > Edit Config), then restart", servers),
        ("Claude Code", "run in a terminal", f"claude mcp add theseus -- {quoted}"),
        ("Cursor", ".cursor/mcp.json (or ~/.cursor/mcp.json)", servers),
        ("VS Code", ".vscode/mcp.json", vscode),
        ("Windsurf", "~/.codeium/windsurf/mcp_config.json", servers),
    ]


_CUBE = """solid {name}
{facets}endsolid {name}
"""


def _box_stl(name: str, size: float) -> str:
    """A closed ASCII STL box with its corner at the origin, written by hand (no CAD library)."""
    v = [(x * size, y * size, z * size) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    facets = ""
    for a, b, c, d in quads:
        for tri in ((a, b, c), (a, c, d)):
            facets += "facet normal 0 0 0\n outer loop\n" + "".join(
                f"  vertex {v[i][0]} {v[i][1]} {v[i][2]}\n" for i in tri) + " endloop\nendfacet\n"
    return _CUBE.format(name=name, facets=facets)


def mcp_check(out=print) -> int:
    """Print ready-to-paste config for each MCP client, then diff two tiny generated parts through
    the same warm engine the server uses. Returns 0 if the self-test worked, 1 if not."""
    out(f"theseus {theseus.__version__} MCP server. Add it to your AI client with one of:\n")
    for client, where, text in config_blocks():
        out(f"--- {client}: {where}\n{text}\n")
    out("Self-test: comparing two generated 20 mm and 22 mm cubes ...")
    ok, took, markdown = self_test()
    out(markdown)
    out(f"\nSelf-test passed in {took:.1f} s." if ok else
        "\nSelf-test FAILED: the server could not compare two files. Reinstall with "
        "`pipx install --force theseus-cad`, then run this check again.")
    return 0 if ok else 1


def self_test() -> tuple[bool, float, str]:
    """Diff two tiny generated cubes through the same warm engine the server uses.
    Returns (worked, seconds, the markdown an agent would get)."""
    engine = WarmEngine(default_timeout=120.0)
    try:
        with tempfile.TemporaryDirectory(prefix="theseus-check-") as tmp:
            paths = []
            for name, size in (("cube20", 20), ("cube22", 22)):
                path = os.path.join(tmp, name + ".stl")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(_box_stl(name, size))
                paths.append(path)
            started = time.perf_counter()
            payload, markdown = engine.diff(paths[0], paths[1])
            took = time.perf_counter() - started
    except Exception as e:  # noqa: BLE001 - a check reports any failure instead of crashing
        return False, 0.0, f"error: {e}"
    finally:
        engine.close()
    ok = bool(payload.get("ok")) and payload.get("verdict") not in ("identical", "unchanged")
    return ok, took, markdown
