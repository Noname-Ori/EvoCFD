from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from evocfd.contracts import MCPResult, RepairPlan
from evocfd.mcp_server import MCPDispatcher


@dataclass(frozen=True)
class RepairApplicationResult:
    status: str
    results: list[MCPResult] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


class RepairPlanApplier:
    """Apply already-structured repair plans through OpenFOAM-MCP tools."""

    def __init__(self, dispatcher: MCPDispatcher) -> None:
        self.dispatcher = dispatcher

    def apply(
        self,
        plan: RepairPlan,
        *,
        case_path: str,
        trace_id: str | None = None,
    ) -> RepairApplicationResult:
        results: list[MCPResult] = []
        diagnostics: list[dict[str, Any]] = []
        for modification in plan.modifications:
            tool_name, arguments = self._modification_to_tool_call(modification, case_path)
            if not tool_name:
                diagnostics.append(
                    {
                        "type": "unsupported_modification",
                        "message": f"unsupported repair operation: {modification.get('operation')}",
                        "modification": modification,
                    }
                )
                continue
            result = self.dispatcher.dispatch(tool_name, arguments, trace_id=trace_id)
            results.append(result)
            if result.status != "success":
                diagnostics.extend(result.diagnostics)
                break
        status = "success" if not diagnostics and all(item.status == "success" for item in results) else "failed"
        return RepairApplicationResult(status=status, results=results, diagnostics=diagnostics)

    def _modification_to_tool_call(
        self,
        modification: dict[str, Any],
        case_path: str,
    ) -> tuple[str | None, dict[str, Any]]:
        operation = modification.get("operation")
        if operation == "mcp_tool":
            return (
                modification["tool_name"],
                {"case_path": case_path, **modification.get("arguments", {})},
            )
        if operation == "rewrite_file":
            return (
                "write_openfoam_file",
                {
                    "case_path": case_path,
                    "relative_path": modification["target_file"],
                    "content": modification["content"],
                },
            )
        if operation == "patch_dictionary_entry":
            return (
                "patch_dictionary_entry",
                {
                    "case_path": case_path,
                    "relative_path": modification["target_file"],
                    "key": modification["key"],
                    "value": modification["value"],
                },
            )
        if operation == "patch_dictionary_block":
            return (
                "patch_dictionary_block",
                {
                    "case_path": case_path,
                    "relative_path": modification["target_file"],
                    "block_name": modification["block_name"],
                    "block_body": modification["block_body"],
                },
            )
        if operation == "patch_boundary_field":
            return (
                "patch_boundary_field",
                {
                    "case_path": case_path,
                    "field_relative_path": modification["target_file"],
                    "patch_name": modification["patch_name"],
                    "patch_body": modification["patch_body"],
                },
            )
        return None, {}
