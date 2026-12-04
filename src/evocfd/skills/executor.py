from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from evocfd.contracts import MCPAction, MCPResult, Skill
from evocfd.mcp_server import MCPDispatcher
from evocfd.traces import TraceStore

from .registry import SkillRegistry


@dataclass(frozen=True)
class SkillExecutionResult:
    skill_id: str
    status: str
    actions: list[MCPAction] = field(default_factory=list)
    results: list[MCPResult] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


class SkillPlanExecutor:
    def __init__(
        self,
        dispatcher: MCPDispatcher,
        *,
        registry: SkillRegistry | None = None,
        trace_store: TraceStore | None = None,
        registry_version: str = "baseline",
    ) -> None:
        self.dispatcher = dispatcher
        self.registry = registry
        self.trace_store = trace_store
        self.registry_version = registry_version

    def execute(
        self,
        skill: Skill,
        context: dict[str, Any],
        *,
        trace_id: str | None = None,
        stop_on_failure: bool = True,
    ) -> SkillExecutionResult:
        actions: list[MCPAction] = []
        results: list[MCPResult] = []
        diagnostics: list[dict[str, Any]] = []

        if trace_id and self.trace_store:
            self.trace_store.append_skill_event(
                trace_id,
                {"type": "skill_invocation_started", "skill_id": skill.skill_id},
            )

        allowed_tools = set(skill.policy.get("allowed_tools", []))
        for index, action_template in enumerate(skill.tool_plan):
            if allowed_tools and action_template.tool_name not in allowed_tools:
                diagnostics.append(
                    {
                        "type": "skill_tool_not_allowed",
                        "message": f"skill {skill.skill_id} attempted disallowed MCP tool: {action_template.tool_name}",
                        "tool_name": action_template.tool_name,
                    }
                )
                break
            action = MCPAction(
                action_id=f"{skill.skill_id}:{index}:{action_template.tool_name}",
                tool_name=action_template.tool_name,
                arguments=_resolve_placeholders(action_template.arguments, context),
                preconditions=action_template.preconditions,
                constraints=action_template.constraints,
            )
            actions.append(action)
            result = self.dispatcher.dispatch(
                action.tool_name,
                action.arguments,
                trace_id=trace_id,
                action_id=action.action_id,
            )
            results.append(result)
            if result.status != "success":
                diagnostics.extend(result.diagnostics)
                if stop_on_failure:
                    break

        case_path = context.get("case_path")
        if case_path and not diagnostics and _results_modified_case(results):
            action = MCPAction(
                action_id=f"{skill.skill_id}:modification-legality",
                tool_name="validate_case_modification_legality",
                arguments={"case_path": str(case_path)},
            )
            actions.append(action)
            result = self.dispatcher.dispatch(
                action.tool_name,
                action.arguments,
                trace_id=trace_id,
                action_id=action.action_id,
            )
            results.append(result)
            if result.status != "success":
                diagnostics.extend(result.diagnostics)

        status = "success" if results and all(item.status == "success" for item in results) else "failed"
        if not skill.tool_plan:
            status = "skipped"
            diagnostics.append({"type": "empty_skill_plan", "message": "skill has no MCP tool plan"})

        if trace_id and self.trace_store:
            self.trace_store.append_skill_event(
                trace_id,
                {
                    "type": "skill_invocation_finished",
                    "skill_id": skill.skill_id,
                    "status": status,
                    "result_count": len(results),
                },
            )
        if self.registry:
            self.registry.append_skill_history(
                skill.skill_id,
                {
                    "type": "invocation",
                    "status": status,
                    "trace_id": trace_id,
                    "result_count": len(results),
                },
                version=self.registry_version,
            )

        return SkillExecutionResult(
            skill_id=skill.skill_id,
            status=status,
            actions=actions,
            results=results,
            diagnostics=diagnostics,
        )


def _resolve_placeholders(value: Any, context: dict[str, Any]) -> Any:
    if isinstance(value, str):
        if value.startswith("${") and value.endswith("}"):
            key = value[2:-1]
            if key not in context:
                raise KeyError(f"missing skill context value: {key}")
            return context[key]
        result = value
        for key, replacement in context.items():
            result = result.replace("${" + key + "}", str(replacement))
        return result
    if isinstance(value, list):
        return [_resolve_placeholders(item, context) for item in value]
    if isinstance(value, dict):
        return {key: _resolve_placeholders(item, context) for key, item in value.items()}
    return value


MODIFYING_TOOLS = {
    "reconcile_boundary_fields",
    "create_field_file",
    "copy_field_file_from_reference",
    "write_openfoam_file",
    "patch_dictionary_entry",
    "patch_dictionary_block",
    "patch_boundary_field",
    "remove_control_dict_functions",
    "remove_dictionary_block",
    "remove_missing_zone_fvoptions",
    "ensure_pressure_reference_cell",
    "normalize_openfoam2406_porosity_fvoptions",
    "normalize_setfields_perfect_gas_energy",
    "normalize_turbulence_model_names",
    "materialize_thermal_shell_initial_fields",
    "materialize_fvdom_radiation_intensity_field",
    "normalize_compressible_alphat_wall_functions",
    "normalize_acmi_turbulence_constraint_patches",
    "normalize_fvsolution_model_solver_fields",
    "normalize_boundary_field_nested_patch_bodies",
    "normalize_boundary_patch_required_values",
    "normalize_boundary_patch_type_shorthand",
    "normalize_thermo_psi_boundary_fields",
    "normalize_freestream_boundary_condition",
    "normalize_invalid_freestream_patch_types",
    "initialize_positive_thermo_internal_energy",
    "normalize_nonwall_wall_function_patch_types",
    "normalize_turbulence_positive_initial_fields",
    "reconcile_perfect_gas_energy_temperature",
    "remove_boundary_patch_entry",
    "remove_boundary_patch_block",
    "run_openfoam_utility",
    "set_solver_smoke_controls",
    "set_internal_field_from_boundary_value",
    "set_field_relaxation_factors",
    "raise_field_relaxation_factors",
    "set_limit_velocity_startup_guard",
    "set_limited_nonorthogonal_schemes",
    "set_pressure_solver_fallback",
    "set_simple_numerical_stabilization",
    "set_transport_solver_fallback",
}


def _results_modified_case(results: list[MCPResult]) -> bool:
    for result in results:
        if result.tool_name not in MODIFYING_TOOLS or result.status != "success":
            continue
        artifacts = result.artifacts or {}
        if artifacts.get("changed") is False:
            continue
        return True
    return False
