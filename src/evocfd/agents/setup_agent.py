from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evocfd.contracts import (
    AssumptionRecord,
    CaseIntent,
    MCPResult,
    ReferenceCaseCandidate,
    SetupAgentPlan,
)
from evocfd.mcp_server import MCPDispatcher
from evocfd.traces import TraceStore

DETERMINISTIC_SETUP_GUARD_SKILL_ID = "base_setup_deterministic_guard_router_v1"


@dataclass(frozen=True)
class SetupContext:
    case_path: Path
    intent: CaseIntent | None = None
    reference: ReferenceCaseCandidate | None = None
    reference_source_path: Path | None = None
    assumptions: list[AssumptionRecord] = field(default_factory=list)
    setup_skills: list[dict[str, Any]] = field(default_factory=list)
    base_guidelines: list[dict[str, Any]] = field(default_factory=list)
    postprocessing_enabled: bool = True

    def summary(self) -> dict[str, Any]:
        return {
            "case_path": str(self.case_path),
            "case_id": self.intent.case_id if self.intent else None,
            "solver_hint": self.intent.solver_hint if self.intent else None,
            "physics_tags": self.intent.physics_tags if self.intent else [],
            "boundary_requirement_count": len(self.intent.boundary_requirements) if self.intent else 0,
            "postprocess_request_count": len(self.intent.postprocess_requests) if self.intent else 0,
            "postprocess_request_items": [
                str(item.item) for item in self.intent.postprocess_requests
            ] if self.intent else [],
            "reference_case_id": self.reference.case_id if self.reference else None,
            "reference_case_path": self.reference.case_path if self.reference else None,
            "reference_source_path": str(self.reference_source_path) if self.reference_source_path else None,
            "assumption_count": len(self.assumptions),
            "retrieved_setup_skill_count": len(self.setup_skills),
            "retrieved_setup_skill_ids": [str(item.get("skill_id")) for item in self.setup_skills],
            "base_guideline_count": len(self.base_guidelines),
            "base_guideline_ids": [str(item.get("skill_id")) for item in self.base_guidelines],
            "postprocessing_enabled": self.postprocessing_enabled,
            "inherited_assumption_keys": [
                item.key for item in self.assumptions if item.source == "reference_case"
            ],
        }


@dataclass(frozen=True)
class SetupAgentResult:
    status: str
    plan: SetupAgentPlan | None = None
    results: list[MCPResult] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)

    @property
    def static_validation(self) -> MCPResult | None:
        for result in reversed(self.results):
            if result.tool_name == "validate_case_static":
                return result
        return None


class SetupAgent:
    """Prepare a constructed case using explicit OpenFOAM-MCP tools."""

    def __init__(
        self,
        dispatcher: MCPDispatcher,
        *,
        trace_store: TraceStore | None = None,
        planning_client: Any | None = None,
    ) -> None:
        self.dispatcher = dispatcher
        self.trace_store = trace_store
        self.planning_client = planning_client

    def prepare(
        self,
        case_path: str,
        *,
        trace_id: str | None = None,
        reconcile_missing_boundary_patches: bool = True,
    ) -> SetupAgentResult:
        return self.prepare_context(
            SetupContext(case_path=Path(case_path)),
            trace_id=trace_id,
            reconcile_missing_boundary_patches=reconcile_missing_boundary_patches,
        )

    def prepare_context(
        self,
        context: SetupContext,
        *,
        trace_id: str | None = None,
        reconcile_missing_boundary_patches: bool = True,
    ) -> SetupAgentResult:
        case_path = str(context.case_path)
        if trace_id and self.trace_store:
            self.trace_store.append_workflow_event(
                trace_id,
                {"type": "setup_agent_started", "context": context.summary()},
            )

        if self.planning_client:
            try:
                return self._prepare_with_llm_plan(context, trace_id=trace_id)
            except Exception as exc:
                retrieved_skill_ids = [
                    str(item.get("skill_id"))
                    for item in context.setup_skills
                    if item.get("skill_id")
                ]
                llm_diagnostic = {
                    "type": "setup_agent_llm_failed",
                    "message": str(exc),
                    "exception_type": type(exc).__name__,
                    "retrieved_setup_skill_count": len(retrieved_skill_ids),
                    "retrieved_setup_skill_ids": retrieved_skill_ids,
                }
                adoption_diagnostic = {
                    "type": "setup_skill_adoption_blocked",
                    "message": "setup skills were retrieved but no setup LLM plan completed, so none could be declared adopted",
                    "reason": "setup_agent_llm_failed",
                    "retrieved_setup_skill_count": len(retrieved_skill_ids),
                    "retrieved_setup_skill_ids": retrieved_skill_ids,
                }
                if trace_id and self.trace_store:
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": "setup_agent_llm_failed",
                            "diagnostics": [llm_diagnostic],
                            "context": context.summary(),
                        },
                    )
                    if retrieved_skill_ids:
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "setup_skill_adoption_blocked",
                                "reason": "setup_agent_llm_failed",
                                "retrieved_setup_skill_ids": retrieved_skill_ids,
                            },
                        )
                llm_diagnostics = [llm_diagnostic]
                if retrieved_skill_ids:
                    llm_diagnostics.append(adoption_diagnostic)
        else:
            llm_diagnostics = []

        results: list[MCPResult] = []
        diagnostics: list[dict[str, Any]] = list(llm_diagnostics)
        deterministic_setup_skill_id = _available_deterministic_setup_guard_skill_id(context)
        if deterministic_setup_skill_id and trace_id and self.trace_store:
            self.trace_store.append_skill_event(
                trace_id,
                {
                    "type": "skill_invocation_started",
                    "skill_id": deterministic_setup_skill_id,
                    "source": "setup_agent_default_deterministic_guard",
                    "skill_mode": "deterministic_router",
                    "strategy": "inspect_reconcile_validate_default_setup",
                },
            )
        default_actions = [
            ("inspect_case", {"case_path": case_path}),
            ("infer_patch_roles", {"case_path": case_path}),
        ]
        if deterministic_setup_skill_id and reconcile_missing_boundary_patches:
            default_actions.append(
                (
                    "reconcile_boundary_fields",
                    {
                        "case_path": case_path,
                        "apply_missing": reconcile_missing_boundary_patches,
                    },
                )
            )
        elif reconcile_missing_boundary_patches:
            diagnostics.append(
                {
                    "type": "deterministic_setup_guard_skipped",
                    "message": (
                        "reconcile_boundary_fields was skipped because the base deterministic setup guard "
                        "skill is not available in this context."
                    ),
                    "required_skill_id": DETERMINISTIC_SETUP_GUARD_SKILL_ID,
                }
            )
        default_actions.append(("validate_case_static", {"case_path": case_path}))
        for tool_name, arguments in default_actions:
            result = self.dispatcher.dispatch(tool_name, arguments, trace_id=trace_id)
            results.append(result)
            if result.status != "success":
                diagnostics.extend(result.diagnostics)
                if tool_name not in {"reconcile_boundary_fields"}:
                    break

        if not diagnostics and _results_modified_case(results):
            legality = self.dispatcher.dispatch(
                "validate_case_modification_legality",
                {"case_path": case_path},
                trace_id=trace_id,
            )
            results.append(legality)
            if legality.status != "success":
                diagnostics.extend(legality.diagnostics)

        status = "success" if results and results[-1].tool_name == "validate_case_static" and results[-1].status == "success" else "failed"
        if results and results[-1].tool_name == "validate_case_modification_legality":
            status = "success" if results[-1].status == "success" else "failed"
        if trace_id and self.trace_store:
            if deterministic_setup_skill_id:
                self.trace_store.append_skill_event(
                    trace_id,
                    {
                        "type": "adopted",
                        "skill_id": deterministic_setup_skill_id,
                        "source": "setup_agent_default_deterministic_guard",
                        "status": status,
                    },
                )
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "setup_agent_finished",
                    "status": status,
                    "result_count": len(results),
                    "adopted_setup_skill_ids": [],
                    "retrieved_setup_skill_ids": context.summary().get("retrieved_setup_skill_ids", []),
                    "context": context.summary(),
                },
            )
        return SetupAgentResult(status=status, results=results, diagnostics=diagnostics)

    def _prepare_with_llm_plan(
        self,
        context: SetupContext,
        *,
        trace_id: str | None,
    ) -> SetupAgentResult:
        from .setup_planner import SetupLLMPlanner

        def record_profile(profile: dict[str, Any], retry_reason: str | None) -> None:
            if trace_id and self.trace_store:
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "setup_agent_prompt_profile",
                        "profile": profile,
                        "retry_reason": retry_reason,
                    },
                )

        planner = SetupLLMPlanner(self.planning_client, profile_callback=record_profile)
        plan = planner.plan(context)
        if trace_id and self.trace_store:
            _append_deterministic_setup_skill_events(
                self.trace_store,
                trace_id,
                context,
                plan,
                status="planned",
            )
            usage = getattr(self.planning_client, "last_usage", None)
            if usage is not None:
                self.trace_store.append_llm_call(
                    trace_id,
                    agent="setup_agent",
                    stage="setup_planning",
                    model=getattr(self.planning_client, "model", None),
                    usage=usage,
                )
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "setup_agent_llm_plan",
                    "plan": plan.model_dump(mode="json"),
                    "context": context.summary(),
                },
            )
        results: list[MCPResult] = []
        diagnostics: list[dict[str, Any]] = []
        revision_used = False
        static_revision_used = False
        while True:
            revised_plan: SetupAgentPlan | None = None
            for index, action in enumerate(plan.actions):
                arguments = _resolve_setup_arguments(action.arguments, context)
                result = self.dispatcher.dispatch(
                    action.tool_name,
                    arguments,
                    trace_id=trace_id,
                    action_id=action.action_id,
                )
                results.append(result)
                if result.status == "success" or action.tool_name == "reconcile_boundary_fields":
                    continue
                if action.tool_name == "validate_openfoam_file_content" and not revision_used:
                    revision_used = True
                    if trace_id and self.trace_store:
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "setup_agent_preflight_failed",
                                "failed_action_id": action.action_id,
                                "diagnostics": result.diagnostics,
                            },
                        )
                    revised_plan = planner.revise_after_preflight_failure(
                        context,
                        previous_plan=plan,
                        failed_result=result,
                        executed_results=results,
                    )
                    if trace_id and self.trace_store:
                        usage = getattr(self.planning_client, "last_usage", None)
                        if usage is not None:
                            self.trace_store.append_llm_call(
                                trace_id,
                                agent="setup_agent",
                                stage="setup_planning_revision",
                                model=getattr(self.planning_client, "model", None),
                                usage=usage,
                            )
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "setup_agent_llm_revised_plan",
                                "plan": revised_plan.model_dump(mode="json"),
                                "context": context.summary(),
                            },
                        )
                    break
                if action.tool_name == "validate_case_static" and not static_revision_used and index == len(plan.actions) - 1:
                    static_revision_used = True
                    if trace_id and self.trace_store:
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "setup_agent_static_validation_failed",
                                "failed_action_id": action.action_id,
                                "diagnostics": result.diagnostics,
                            },
                        )
                    revised_plan = planner.revise_after_static_validation_failure(
                        context,
                        previous_plan=plan,
                        failed_result=result,
                        executed_results=results,
                    )
                    if trace_id and self.trace_store:
                        usage = getattr(self.planning_client, "last_usage", None)
                        if usage is not None:
                            self.trace_store.append_llm_call(
                                trace_id,
                                agent="setup_agent",
                                stage="setup_planning_static_revision",
                                model=getattr(self.planning_client, "model", None),
                                usage=usage,
                            )
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "setup_agent_llm_static_revised_plan",
                                "plan": revised_plan.model_dump(mode="json"),
                                "context": context.summary(),
                            },
                        )
                    break
                diagnostics.extend(result.diagnostics)
                if _is_nonblocking_setup_diagnostic(action.tool_name, has_remaining=index < len(plan.actions) - 1):
                    continue
                break
            if revised_plan is None:
                break
            plan = revised_plan
        if not diagnostics and _results_modified_case(results):
            legality = self.dispatcher.dispatch(
                "validate_case_modification_legality",
                {"case_path": str(context.case_path)},
                trace_id=trace_id,
            )
            results.append(legality)
            if legality.status != "success":
                diagnostics.extend(legality.diagnostics)
        status = "success" if results and results[-1].tool_name == "validate_case_static" and results[-1].status == "success" else "failed"
        if results and results[-1].tool_name == "validate_case_modification_legality":
            status = "success" if results[-1].status == "success" else "failed"
        if trace_id and self.trace_store:
            _append_deterministic_setup_skill_events(
                self.trace_store,
                trace_id,
                context,
                plan,
                status=status,
                result_count=len(results),
            )
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "setup_agent_finished",
                    "status": status,
                    "result_count": len(results),
                    "adopted_setup_skill_ids": plan.adopted_setup_skill_ids,
                    "retrieved_setup_skill_ids": context.summary().get("retrieved_setup_skill_ids", []),
                    "context": context.summary(),
                },
            )
        return SetupAgentResult(status=status, plan=plan, results=results, diagnostics=diagnostics)


def _is_nonblocking_setup_diagnostic(tool_name: str, *, has_remaining: bool) -> bool:
    if not has_remaining:
        return False
    return tool_name in {"validate_case_static"}


def _available_deterministic_setup_guard_skill_id(context: SetupContext) -> str | None:
    for item in context.base_guidelines:
        if str(item.get("skill_id") or "") == DETERMINISTIC_SETUP_GUARD_SKILL_ID:
            return DETERMINISTIC_SETUP_GUARD_SKILL_ID
    return None


def _append_deterministic_setup_skill_events(
    trace_store: TraceStore,
    trace_id: str,
    context: SetupContext,
    plan: SetupAgentPlan,
    *,
    status: str,
    result_count: int | None = None,
) -> None:
    skill_id = _available_deterministic_setup_guard_skill_id(context)
    if not skill_id or skill_id not in plan.adopted_setup_skill_ids:
        return
    event = {
        "type": "adopted",
        "skill_id": skill_id,
        "source": "setup_planner_deterministic_guard_router",
        "skill_mode": "deterministic_router",
        "status": status,
        "action_ids": [
            action.action_id
            for action in plan.actions
            if action.action_id.startswith(("llm-setup:auto:", "llm-setup:guard:"))
        ],
        "tool_names": [
            action.tool_name
            for action in plan.actions
            if action.action_id.startswith(("llm-setup:auto:", "llm-setup:guard:"))
        ],
    }
    if result_count is not None:
        event["result_count"] = result_count
    trace_store.append_skill_event(trace_id, event)


MODIFYING_TOOLS = {
    "reconcile_boundary_fields",
    "create_field_file",
    "copy_field_file_from_reference",
    "write_openfoam_file",
    "patch_dictionary_entry",
    "patch_dictionary_block",
    "patch_boundary_field",
    "remove_dictionary_block",
    "remove_missing_zone_fvoptions",
    "ensure_pressure_reference_cell",
    "normalize_control_dict_duplicate_entries",
    "normalize_fvsolution_relaxation_factors_alias",
    "normalize_fvsolution_solver_blocks",
    "normalize_openfoam2406_porosity_fvoptions",
    "normalize_setfields_perfect_gas_energy",
    "normalize_turbulence_model_names",
    "normalize_const_transport_viscosity",
    "materialize_thermal_shell_initial_fields",
    "materialize_fvdom_radiation_intensity_field",
    "normalize_compressible_alphat_wall_functions",
    "normalize_acmi_turbulence_constraint_patches",
    "normalize_fvsolution_model_solver_fields",
    "normalize_boundary_patch_required_values",
    "normalize_boundary_patch_type_shorthand",
    "normalize_thermo_psi_boundary_fields",
    "normalize_freestream_boundary_condition",
    "normalize_invalid_freestream_patch_types",
    "initialize_bounded_thermo_startup_fields",
    "initialize_positive_thermo_internal_energy",
    "normalize_nonwall_wall_function_patch_types",
    "normalize_turbulence_positive_initial_fields",
    "normalize_turbulence_transport_numerics",
    "reconcile_perfect_gas_energy_temperature",
    "remove_boundary_patch_entry",
    "remove_boundary_patch_block",
    "set_solver_smoke_controls",
    "set_internal_field_from_boundary_value",
    "set_field_relaxation_factors",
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


def _resolve_setup_arguments(arguments: dict[str, Any], context: SetupContext) -> dict[str, Any]:
    resolved = _replace_placeholders(arguments, {"case_path": str(context.case_path)})
    if "case_path" not in resolved:
        resolved["case_path"] = str(context.case_path)
    return resolved


def _replace_placeholders(value: Any, replacements: dict[str, str]) -> Any:
    if isinstance(value, str):
        result = value
        for key, replacement in replacements.items():
            result = result.replace("${" + key + "}", replacement)
        return result
    if isinstance(value, list):
        return [_replace_placeholders(item, replacements) for item in value]
    if isinstance(value, dict):
        return {key: _replace_placeholders(item, replacements) for key, item in value.items()}
    return value
