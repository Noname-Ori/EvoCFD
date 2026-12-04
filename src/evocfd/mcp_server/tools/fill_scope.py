from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult
from evocfd.openfoam_schema import load_fill_scope, validate_case_fill_scope

from .common import ToolError, resolve_case_path
from .validation import static_validation_disabled_by_ablation, static_validation_skipped_result


def validate_fill_scope(
    case_path: str | Path,
    schema_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "validate_fill_scope"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    if static_validation_disabled_by_ablation():
        return static_validation_skipped_result(
            tool_name,
            action_id,
            extra_artifacts={"schema_path": str(schema_path)},
        )
    try:
        root = resolve_case_path(case_path)
        schema_file = Path(schema_path).expanduser().resolve()
        if not schema_file.is_file():
            raise ToolError(f"fill scope schema does not exist: {schema_file}")
        scope = load_fill_scope(schema_file)
        findings = validate_case_fill_scope(root, scope)
        status = "failed" if any(item.severity == "fatal" for item in findings) else "success"
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts={
                "schema_id": scope.schema_id,
                "findings": [item.model_dump(mode="json") for item in findings],
            },
            diagnostics=[item.model_dump(mode="json") for item in findings if item.severity == "fatal"],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )
