from __future__ import annotations

from uuid import uuid4

from evocfd.contracts import MCPResult
from evocfd.mcp_server.schemas import OPENFOAM_MCP_TOOLS


def list_mcp_tools(*, action_id: str | None = None) -> MCPResult:
    tool_name = "list_mcp_tools"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    tools = [
        {
            "name": name,
            "description": schema.get("description", ""),
            "required": list(schema.get("required", [])),
        }
        for name, schema in sorted(OPENFOAM_MCP_TOOLS.items())
        if name != "list_mcp_tools"
    ]
    return MCPResult(
        action_id=action_id,
        tool_name=tool_name,
        status="success",
        artifacts={"tools": tools, "tool_count": len(tools)},
    )
