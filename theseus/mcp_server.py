"""`theseus mcp`: an MCP server over stdio, so AI agents can see what changed in a CAD file.

The tools run in a warm worker process (theseus.engine): the geometry kernel loads once, and a
crash or hang on a bad file costs one error result, not the server.
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import Field

import theseus
from theseus.engine import DEFAULT_CALL_TIMEOUT_S, WarmEngine

Units = Literal["mm", "cm", "m", "in", "ft", "um"]
Sensitivity = Literal["engineering", "fine", "exact"]

UNITS_HELP = ("Length unit for formats that don't record one (STL, OBJ, PLY, OFF, BREP). "
              "Ignored by STEP, IGES, 3MF and GLB, which declare their own.")
SENSITIVITY_HELP = ("What counts as a change: 'engineering' (10 µm / 0.1%), 'fine' (1 µm / 0.01%) "
                    "or 'exact' (anything above what the file can represent).")
READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)


def _result(payload: dict, markdown: str, images: list[str] = ()) -> CallToolResult:
    """Markdown for reading, the same data as JSON for checking, then any images."""
    content: list = [TextContent(type="text", text=markdown),
                     TextContent(type="text", text=json.dumps(payload, indent=2, ensure_ascii=False))]
    for path in images:
        with open(path, "rb") as f:
            content.append(ImageContent(type="image", data=base64.b64encode(f.read()).decode("ascii"),
                                        mime_type="image/png"))
    return CallToolResult(content=content, structured_content=payload, is_error=not payload.get("ok"))


def create_server(engine: WarmEngine) -> MCPServer:
    server = MCPServer(
        "theseus",
        version=theseus.__version__,
        instructions=("theseus shows what changed in a CAD file. Use inspect_cad to read a part, diff_cad "
                      "after every edit to check that only what you meant to change changed, and "
                      "render_cad_diff only when you need to see it."),
    )

    @server.tool(annotations=READ_ONLY)
    async def inspect_cad(
        path: Annotated[str, Field(description="Path to the CAD file.")],
        units: Annotated[Units | None, Field(description=UNITS_HELP)] = None,
    ) -> CallToolResult:
        """Describe one CAD file (STEP, IGES, BREP, STL, 3MF, GLB, PLY, OBJ, OFF): size, bounding box,
        volume, surface area, solids, validity, faces, holes and fillets. Lengths in mm."""
        return _result(*await asyncio.to_thread(engine.inspect, path, units))

    @server.tool(annotations=READ_ONLY)
    async def diff_cad(
        old: Annotated[str, Field(description="Path to the version before the edit.")],
        new: Annotated[str, Field(description="Path to the version after the edit.")],
        sensitivity: Annotated[Sensitivity, Field(description=SENSITIVITY_HELP)] = "engineering",
        units: Annotated[Units | None, Field(description=UNITS_HELP)] = None,
    ) -> CallToolResult:
        """Compare two versions of a CAD file geometrically: the verdict (identical, moved, mirrored,
        micro, changed...), the largest deviation, and every difference with what, where and how much.
        Fast, no images. Lengths in mm."""
        return _result(*await asyncio.to_thread(engine.diff, old, new, sensitivity, units))

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False))
    async def render_cad_diff(
        old: Annotated[str, Field(description="Path to the version before the edit.")],
        new: Annotated[str, Field(description="Path to the version after the edit.")],
        units: Annotated[Units | None, Field(description=UNITS_HELP)] = None,
        include_views: Annotated[bool, Field(description="Also return the front/top/right/iso views sheet.")] = False,
        out_dir: Annotated[str | None, Field(description="Folder to write the images to (default: a temp folder).")] = None,
    ) -> CallToolResult:
        """Before, after and difference images of a CAD change, returned inline as PNGs. Slower and
        costs more tokens than diff_cad: call it only when you need to look."""
        payload, markdown = await asyncio.to_thread(engine.render, old, new, units, out_dir, include_views)
        shown = [payload["images"][k] for k in payload.get("inline_images", [])]
        return _result(payload, markdown, shown)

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
