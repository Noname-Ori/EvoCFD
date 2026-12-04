from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from evocfd.analysis.log_analysis import analyze_log_file
from evocfd.contracts import MCPResult
from evocfd.mcp_server.tools.common import ToolError, read_text, tail_text


def analyze_solver_log(
    log_path: str | Path,
    *,
    solver: str | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "analyze_solver_log"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        path = Path(log_path).expanduser().resolve()
        if not path.is_file():
            raise ToolError(f"log file does not exist: {path}")
        text = read_text(path)
        signatures = analyze_log_file(path, solver=solver)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "log_path": str(path),
                "tail": tail_text(text),
                "failure_signatures": [item.model_dump(mode="json") for item in signatures],
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )
