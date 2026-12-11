# /// script
# requires-python = ">=3.11"
# dependencies = ["jevlin>=0.2.0", "mcp==2.3.0"]
# ///
"""A stdio MCP server that offers `search` and `read` with a dated cutoff.

The tool list comes from `AsyncToolSet.definitions("mcp")` and every call goes through `AsyncToolSet.call`. The
cutoff is set by whoever starts the server: `--as-of`, or the `JEVLIN_AS_OF` variable. No tool has a date argument.
Keys: `JEVLIN_API_KEY`, or `JEVLIN_KEY_FILE` (a path); neither is printed. One tool set serves the whole process,
so its search and read budgets cover every client call until the server exits.

    python mcp_server.py --as-of 2026-03-01T00:00:00Z
"""
import argparse
import os

import anyio
from jevlin import AsyncClient, KeySource
from jevlin.tools import AsyncToolSet
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import CallToolRequestParams, CallToolResult, ListToolsResult, PaginatedRequestParams, TextContent, Tool


def build_server(tools: AsyncToolSet) -> Server:
    listed = [
        Tool(name=d["name"], description=d["description"], input_schema=d["inputSchema"])
        for d in tools.definitions("mcp")
    ]

    async def list_tools(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        return ListToolsResult(tools=listed)

    async def call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        # an unknown name, a wrong argument or a spent budget comes back as the tool's own error observation
        observation = await tools.call(params.name, params.arguments or {})
        return CallToolResult(content=[TextContent(type="text", text=observation)])

    return Server("jevlin-dated-search", on_list_tools=list_tools, on_call_tool=call_tool)


async def serve(tools: AsyncToolSet) -> None:
    server = build_server(tools)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--as-of", default=os.environ.get("JEVLIN_AS_OF"), help="the cutoff, RFC 3339 with Z or offset")
    args = parser.parse_args()
    if not args.as_of:
        parser.error("set --as-of or JEVLIN_AS_OF: the operator, not the model, picks the cutoff")
    path = os.environ.get("JEVLIN_KEY_FILE")
    client = AsyncClient(key=KeySource.from_file(path)) if path else AsyncClient()  # else JEVLIN_API_KEY
    anyio.run(serve, AsyncToolSet(client, as_of=args.as_of))


if __name__ == "__main__":
    main()
