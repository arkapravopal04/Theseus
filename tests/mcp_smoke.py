"""Talk to an installed `theseus mcp` the way an AI app does: start it over stdio, list the tools,
and ask diff_cad about two files. Used by CI on the built wheel (not collected by pytest).

    python tests/mcp_smoke.py <theseus executable> <old file> <new file>
"""

from __future__ import annotations

import asyncio
import os
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def main(exe: str, old: str, new: str) -> int:
    params = StdioServerParameters(command=exe, args=["mcp"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = sorted(t.name for t in (await session.list_tools()).tools)
            print("tools:", ", ".join(names))
            if names != ["diff_cad", "inspect_cad", "render_cad_diff"]:
                print("unexpected tool list", file=sys.stderr)
                return 1
            result = await session.call_tool("diff_cad", {"old": os.path.abspath(old), "new": os.path.abspath(new)})
            text = "\n".join(getattr(c, "text", "") for c in result.content)
            print(text[:400])
            failed = getattr(result, "is_error", None) or getattr(result, "isError", False)
            if failed or "changed" not in text:
                print("diff_cad did not report the change", file=sys.stderr)
                return 1
    print("MCP smoke test passed")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # "→" on a Windows console
    sys.exit(asyncio.run(main(*sys.argv[1:4])))
