"""Standard MCP stdio adapter over the existing traced local dispatcher."""
from __future__ import annotations

import argparse
import inspect
from pathlib import Path
from typing import get_type_hints
from uuid import uuid4

from evocfd.contracts import MCPResult
from evocfd.mcp_server.dispatcher import MCPDispatcher
from evocfd.mcp_server.schemas import OPENFOAM_MCP_TOOLS
from evocfd.paths import workspace_root
from evocfd.traces import TraceStore


def create_server(trace_root: Path | None = None):
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError('Install the MCP extra: pip install "evocfd[mcp]"') from exc
    store = TraceStore(trace_root or workspace_root() / "artifacts/mcp_traces")
    dispatcher = MCPDispatcher(trace_store=store)
    server = FastMCP("EvoCFD OpenFOAM tools")
    for name, function in dispatcher._tools.items():
        def make_tool(tool_name, target):
            def invoke(**arguments):
                trace_id = "mcp-" + uuid4().hex
                store.create(trace_id, Path(str(arguments.get("case_path", "tool"))).name)
                result = dispatcher.dispatch(tool_name, arguments, trace_id=trace_id)
                result.artifacts.setdefault("mcp_trace_id", trace_id)
                return result
            hints = get_type_hints(target)
            signature = inspect.signature(target)
            invoke.__name__ = tool_name
            invoke.__signature__ = signature.replace(parameters=[
                parameter.replace(annotation=hints.get(key, parameter.annotation))
                for key, parameter in signature.parameters.items() if key != "action_id"
            ], return_annotation=MCPResult)
            invoke.__annotations__ = {k: v for k, v in hints.items() if k != "action_id"}
            return invoke
        server.add_tool(make_tool(name, function), name=name,
            description=str(OPENFOAM_MCP_TOOLS[name]["description"]), structured_output=True)
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evocfd-mcp")
    parser.add_argument("--trace-root", type=Path)
    args = parser.parse_args(argv)
    create_server(args.trace_root).run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
