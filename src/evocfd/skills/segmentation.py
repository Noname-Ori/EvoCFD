from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from evocfd.contracts import MCPAction, MCPResult, WorkflowTrace


SegmentType = Literal["setup", "repair", "validation", "postprocessing", "workflow"]


@dataclass(frozen=True)
class TraceSegment:
    segment_id: str
    segment_type: SegmentType
    trace_id: str
    start_index: int
    end_index: int
    trigger: dict[str, Any] = field(default_factory=dict)
    actions: list[MCPAction] = field(default_factory=list)
    results: list[MCPResult] = field(default_factory=list)
    outcome: str = "unknown"
    evidence: dict[str, Any] = field(default_factory=dict)


REPAIR_MODIFICATION_TOOLS = {
    "write_openfoam_file",
    "patch_dictionary_entry",
    "patch_dictionary_block",
    "remove_control_dict_functions",
    "remove_dictionary_block",
    "patch_boundary_field",
    "remove_boundary_patch_entry",
    "reconcile_boundary_fields",
    "create_field_file",
    "set_internal_field_from_boundary_value",
    "set_limit_velocity_startup_guard",
    "set_simple_numerical_stabilization",
    "set_limited_nonorthogonal_schemes",
}


def segment_setup_trace(trace: WorkflowTrace) -> list[TraceSegment]:
    """Extract a coarse setup segment from reference construction through static validation."""

    if not trace.actions:
        return []
    end_index: int | None = None
    for index, (action, result) in enumerate(zip(trace.actions, trace.results, strict=False)):
        if action.tool_name == "validate_case_static" and result.status == "success":
            end_index = index
            break
    if end_index is None:
        return []
    construction_events = [
        event
        for event in trace.workflow_events
        if event.get("type") in {"reference_retrieval", "case_construction", "reference_inheritance", "setup_agent_llm_plan"}
    ]
    if not construction_events and not any(action.tool_name in {"write_openfoam_file", "create_field_file"} for action in trace.actions[: end_index + 1]):
        return []
    segment_actions = trace.actions[: end_index + 1]
    segment_results = trace.results[: end_index + 1]
    generated_or_modified_files = sorted(
        {
            item
            for item in (
                _case_file_from_result_or_action(action, result)
                for action, result in zip(segment_actions, segment_results, strict=False)
            )
            if item
        }
    )
    return [
        TraceSegment(
            segment_id=f"{trace.trace_id}:setup:0",
            segment_type="setup",
            trace_id=trace.trace_id,
            start_index=0,
            end_index=end_index,
            trigger={
                "intent": trace.intent.model_dump(mode="json") if trace.intent else None,
                "workflow_events": construction_events,
            },
            actions=segment_actions,
            results=segment_results,
            outcome="success",
            evidence={
                "case_id": trace.case_id,
                "intent": trace.intent.model_dump(mode="json") if trace.intent else None,
                "generated_or_modified_files": generated_or_modified_files,
                "mcp_tools": [action.tool_name for action in segment_actions],
                "mesh_conditions": _mesh_conditions_from_results(segment_results),
            },
        )
    ]


def segment_repair_trace(trace: WorkflowTrace) -> list[TraceSegment]:
    """Extract coarse repair segments from observable MCP action/result pairs."""

    pairs = list(zip(trace.actions, trace.results, strict=False))
    segments: list[TraceSegment] = []
    active_start: int | None = None
    trigger: dict[str, Any] = {}
    for index, (action, result) in enumerate(pairs):
        if active_start is None and _is_repair_trigger(action, result):
            active_start = index
            trigger = _trigger_from_result(action, result)
            continue
        if active_start is None:
            continue
        if index <= active_start:
            continue
        if _is_success_boundary(action, result):
            segment_actions = [item[0] for item in pairs[active_start + 1 : index + 1]]
            segment_results = [item[1] for item in pairs[active_start + 1 : index + 1]]
            if any(item.tool_name in REPAIR_MODIFICATION_TOOLS for item in segment_actions):
                segment_id = f"{trace.trace_id}:repair:{len(segments)}"
                segments.append(
                    TraceSegment(
                        segment_id=segment_id,
                        segment_type="repair",
                        trace_id=trace.trace_id,
                        start_index=active_start,
                        end_index=index,
                        trigger=trigger,
                        actions=segment_actions,
                        results=segment_results,
                        outcome="success",
                        evidence={
                            "case_id": trace.case_id,
                            "modification_tools": [
                                item.tool_name
                                for item in segment_actions
                                if item.tool_name in REPAIR_MODIFICATION_TOOLS
                            ],
                            "repair_context": _repair_context_evidence(pairs, active_start),
                        },
                    )
                )
                active_start = None
                trigger = {}
                continue
            # Pre-repair evidence collection can include successful static validation.
            # Do not close the repair segment until an actual modification has been observed.
            continue
        elif _is_repair_trigger(action, result):
            active_start = index
            trigger = _trigger_from_result(action, result)
    return segments


def _is_repair_trigger(action: MCPAction, result: MCPResult) -> bool:
    if action.tool_name == "analyze_solver_log" and result.artifacts.get("failure_signatures"):
        return True
    if result.status == "success":
        return False
    if action.tool_name in {"run_openfoam_solver", "validate_case_static"}:
        return True
    return False


def _is_success_boundary(action: MCPAction, result: MCPResult) -> bool:
    if result.status != "success":
        return False
    if action.tool_name == "run_openfoam_solver":
        return True
    if action.tool_name == "validate_case_static":
        return True
    return False


def _trigger_from_result(action: MCPAction, result: MCPResult) -> dict[str, Any]:
    return {
        "tool_name": action.tool_name,
        "status": result.status,
        "diagnostics": result.diagnostics,
        "failure_signatures": result.artifacts.get("failure_signatures", []),
        "findings": result.artifacts.get("findings", []),
        "tail": result.artifacts.get("tail"),
    }


def _repair_context_evidence(
    pairs: list[tuple[MCPAction, MCPResult]],
    active_start: int,
) -> dict[str, Any]:
    context: dict[str, Any] = {
        "mesh_quality": {},
        "numerical_settings": {},
        "residual_instability": {},
        "case_files": {},
    }
    window_start = max(0, active_start - 12)
    for action, result in pairs[window_start : active_start + 1]:
        if action.tool_name == "summarize_check_mesh_log" and result.status == "success":
            context["mesh_quality"] = result.artifacts
        elif action.tool_name == "inspect_numerical_settings" and result.status == "success":
            context["numerical_settings"] = result.artifacts
        elif action.tool_name == "summarize_residual_instability" and result.status == "success":
            context["residual_instability"] = result.artifacts
        elif action.tool_name in {"inspect_case", "inspect_mesh_boundary"} and result.status == "success":
            context["case_files"][action.tool_name] = result.artifacts
    return {key: value for key, value in context.items() if value not in ({}, [], None)}


def _case_file_from_result_or_action(action: MCPAction, result: MCPResult) -> str | None:
    for value in (
        result.artifacts.get("relative_path"),
        result.artifacts.get("target_path"),
        action.arguments.get("relative_path"),
        action.arguments.get("field_relative_path"),
    ):
        if value:
            return _normalize_case_file_signal(str(value))
    if action.tool_name == "create_field_file" and action.arguments.get("field_name"):
        location = str(action.arguments.get("location", "0")).strip("/") or "0"
        return f"{location}/{action.arguments['field_name']}"
    return None


def _mesh_conditions_from_results(results: list[MCPResult]) -> list[str]:
    conditions: set[str] = set()
    for result in results:
        artifacts = result.artifacts
        patches = artifacts.get("patches")
        if isinstance(patches, list):
            names = []
            for patch in patches:
                if isinstance(patch, dict) and patch.get("name"):
                    names.append(str(patch["name"]))
            if names:
                conditions.add("patches:" + ",".join(sorted(names)))
        roles = artifacts.get("patch_roles")
        if isinstance(roles, dict):
            conditions.add("roles:" + ",".join(f"{key}={value}" for key, value in sorted(roles.items())))
    return sorted(conditions)


def _normalize_case_file_signal(value: str) -> str:
    normalized = value.replace("\\", "/").strip().strip('"')
    for marker in ("system/", "constant/", "0/"):
        if normalized.startswith(marker):
            return normalized.split(" at line ", 1)[0]
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            return normalized[normalized.index(marker) + 1 :].split(" at line ", 1)[0]
    return normalized
