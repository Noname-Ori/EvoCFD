from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evocfd.contracts import FailureSignature, MCPAction, MCPResult, RepairPlan, Skill, ValidationFinding
from evocfd.mcp_server import MCPDispatcher
from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.foam_dict import find_named_block, named_blocks, primitive_entries, replace_nested_named_block_body
from evocfd.skills import (
    SkillPlanExecutor,
    SkillRegistry,
    evaluate_applicability,
    record_repair_skill_runtime_feedback,
    retrieve_skills,
)
from evocfd.skills.records import SkillRecord
from evocfd.traces import TraceStore


DETERMINISTIC_BASE_STATIC_REPAIR_SKILL_ID = "base_static_deterministic_repair_macro_v1"
POSTPROCESS_SLOW_CONVERGENCE_NUMERICAL_COMPANION_SKILL_ID = (
    "repair_postprocess_slow_convergence_relaxation_controls"
)
POSTPROCESS_CP_SCHEME_TREND_REPAIR_SKILL_ID = (
    "repair_postprocess_cp_stalled_sa_linearupwind_divschemes_v1"
)
OBSERVATION_REPAIR_TOOLS = {
    "inspect_case",
    "inspect_mesh_boundary",
    "inspect_boundary_condition_health",
    "inspect_control_dict_functions",
    "inspect_openfoam_dict",
    "inspect_numerical_settings",
    "read_openfoam_file",
    "validate_case_static",
    "analyze_solver_log",
    "assess_openfoam_convergence",
}


@dataclass(frozen=True)
class RepairAgentResult:
    status: str
    plan: RepairPlan | None = None
    results: list[MCPResult] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class _RepairSkillSource:
    skill: Skill
    registry: SkillRegistry
    version: str
    source: str
    record_feedback: bool = True


class RepairAgent:
    """Conservative repair agent for known validation findings."""

    def __init__(
        self,
        dispatcher: MCPDispatcher,
        *,
        trace_store: TraceStore | None = None,
        skill_registry: SkillRegistry | None = None,
        skill_registry_version: str = "baseline",
        base_guideline_registry: SkillRegistry | None = None,
        base_guideline_registry_version: str = "baseline",
        planning_client: Any | None = None,
        defer_skill_feedback_score: bool = False,
        skill_context_top_n: int = 3,
    ) -> None:
        self.dispatcher = dispatcher
        self.trace_store = trace_store
        self.skill_registry = skill_registry
        self.skill_registry_version = skill_registry_version
        self.base_guideline_registry = base_guideline_registry
        self.base_guideline_registry_version = base_guideline_registry_version
        self.planning_client = planning_client
        self.defer_skill_feedback_score = defer_skill_feedback_score
        self.skill_context_top_n = max(1, skill_context_top_n)

    def repair_static_findings(
        self,
        case_path: str,
        findings: list[ValidationFinding | dict[str, Any]],
        *,
        trace_id: str | None = None,
        external_repair_evidence: dict[str, Any] | None = None,
    ) -> RepairAgentResult:
        parsed = [item if isinstance(item, ValidationFinding) else ValidationFinding.model_validate(item) for item in findings]
        deterministic_base_available = self._has_deterministic_base_static_repair_skill()
        deterministic_static_repair_allowed = (
            deterministic_base_available or not _deterministic_base_static_repair_requires_skill()
        )
        deterministic_first_findings = [item for item in parsed if _is_deterministic_first_static_finding(item)]
        deterministic_plan = self._deterministic_static_repair_plan(
            deterministic_first_findings,
            enabled=deterministic_static_repair_allowed,
            attribute_to_base_skill=deterministic_base_available,
            stage="pre_skill_static_repair",
        )
        deterministic_result: RepairAgentResult | None = None
        run_deterministic_first = bool(deterministic_first_findings)
        if run_deterministic_first and deterministic_plan.modifications:
            deterministic_result = self._execute_static_repair_plan(case_path, deterministic_plan, trace_id=trace_id)
            if deterministic_result.status == "success":
                residual_findings = [
                    item
                    for item in _findings_not_addressed_by_static_plan(parsed, deterministic_plan)
                    if item.severity == "fatal"
                ]
                if not residual_findings:
                    return deterministic_result
                parsed = residual_findings
            failed_validation = _last_failed_static_feedback(deterministic_result)
            if failed_validation is not None:
                parsed = [
                    ValidationFinding.model_validate(item)
                    for item in failed_validation.artifacts.get("findings", [])
                ]
                continued = self._continue_deterministic_first_static_repair_after_failed_validation(
                    case_path,
                    deterministic_result,
                    trace_id=trace_id,
                    seen_plans=[deterministic_plan],
                    deterministic_static_repair_allowed=deterministic_static_repair_allowed,
                    attribute_to_base_skill=deterministic_base_available,
                )
                if continued is not None:
                    deterministic_result = continued
                    if deterministic_result.status == "success":
                        return deterministic_result
                    failed_validation = _last_failed_static_feedback(deterministic_result)
                    if failed_validation is not None:
                        parsed = [
                            ValidationFinding.model_validate(item)
                            for item in failed_validation.artifacts.get("findings", [])
                        ]
        static_validation = _static_validation_result_from_findings(parsed)
        signatures = _failure_signatures_from_static_findings(parsed)
        try:
            skill_result = self._try_repair_skills(
                case_path,
                signatures,
                execution_artifacts=_static_execution_artifacts(external_repair_evidence),
                analysis_results=[static_validation],
                trace_id=trace_id,
            )
        except Exception as exc:
            self._record_planning_exception(trace_id, "static_skill_guided_repair_planning", exc)
            skill_result = None
        if skill_result and skill_result.status == "success":
            if deterministic_result is not None:
                return RepairAgentResult(
                    status=skill_result.status,
                    plan=skill_result.plan,
                    results=[*deterministic_result.results, *skill_result.results],
                    diagnostics=[*deterministic_result.diagnostics, *skill_result.diagnostics],
                )
            return skill_result

        plan = self._deterministic_static_repair_plan(
            parsed,
            enabled=deterministic_static_repair_allowed,
            attribute_to_base_skill=deterministic_base_available,
            stage="post_guidance_static_repair",
        )
        if deterministic_result and plan.modifications == deterministic_plan.modifications:
            return deterministic_result
        if not plan.modifications:
            if self.planning_client and parsed:
                no_skill_result = self._execute_no_skill_llm_repair(
                    case_path,
                    signatures,
                    execution_artifacts=_static_execution_artifacts(external_repair_evidence),
                    analysis_results=[static_validation],
                    static_validation=static_validation,
                    trace_id=trace_id,
                )
                if no_skill_result.plan and no_skill_result.plan.modifications:
                    return no_skill_result
            if skill_result is not None and skill_result.results:
                if deterministic_result is not None:
                    return RepairAgentResult(
                        status=skill_result.status,
                        plan=skill_result.plan,
                        results=[*deterministic_result.results, *skill_result.results],
                        diagnostics=[*deterministic_result.diagnostics, *skill_result.diagnostics],
                    )
                return skill_result
            if deterministic_result is not None:
                return RepairAgentResult(
                    status=deterministic_result.status,
                    plan=deterministic_result.plan,
                    results=deterministic_result.results,
                    diagnostics=[
                        *deterministic_result.diagnostics,
                        {"type": "no_supported_residual_repair", "message": plan.diagnosis},
                    ],
                )
            return RepairAgentResult(
                status="skipped",
                plan=plan,
                diagnostics=[{"type": "no_supported_repair", "message": plan.diagnosis}],
            )

        result = self._execute_static_repair_plan(case_path, plan, trace_id=trace_id)
        if deterministic_result is not None:
            result = RepairAgentResult(
                status=result.status,
                plan=result.plan,
                results=[*deterministic_result.results, *result.results],
                diagnostics=result.diagnostics or deterministic_result.diagnostics,
            )
        if result.status == "success":
            return result
        continued = self._continue_static_repair_after_failed_validation(
            case_path,
            result,
            trace_id=trace_id,
            seen_plans=[plan],
            deterministic_static_repair_allowed=deterministic_static_repair_allowed,
            attribute_to_base_skill=deterministic_base_available,
        )
        return continued or result

    def _has_deterministic_base_static_repair_skill(self) -> bool:
        if self.base_guideline_registry is None:
            return False
        try:
            self.base_guideline_registry.load_active_skill(
                DETERMINISTIC_BASE_STATIC_REPAIR_SKILL_ID,
                version=self.base_guideline_registry_version,
            )
        except FileNotFoundError:
            return False
        return True

    def _deterministic_base_static_repair_allowed_tools(self) -> set[str]:
        if self.base_guideline_registry is None:
            return set()
        try:
            record = self.base_guideline_registry.load_active_skill_record(
                DETERMINISTIC_BASE_STATIC_REPAIR_SKILL_ID,
                version=self.base_guideline_registry_version,
            )
        except FileNotFoundError:
            record = None
        if record is not None:
            return _skill_allowed_tools(record.policy, record.mcp)
        try:
            skill = self.base_guideline_registry.load_active_skill(
                DETERMINISTIC_BASE_STATIC_REPAIR_SKILL_ID,
                version=self.base_guideline_registry_version,
            )
        except FileNotFoundError:
            return set()
        return _skill_allowed_tools(skill.policy, {})

    def _deterministic_static_repair_plan(
        self,
        findings: list[ValidationFinding],
        *,
        enabled: bool,
        attribute_to_base_skill: bool,
        stage: str,
    ) -> RepairPlan:
        if not enabled:
            return RepairPlan(
                diagnosis=(
                    "Deterministic static repair is configured to require the base router skill, "
                    "but that skill is not available."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "deterministic_static_repair_disabled"},
                modifications=[],
            )
        plan = self._plan_from_findings(findings)
        if attribute_to_base_skill:
            return _as_deterministic_base_static_skill_plan(
                plan,
                findings,
                stage=stage,
                allowed_tools=self._deterministic_base_static_repair_allowed_tools(),
            )
        return plan

    def _execute_static_repair_plan(
        self,
        case_path: str,
        plan: RepairPlan,
        *,
        trace_id: str | None,
    ) -> RepairAgentResult:
        if trace_id and self.trace_store:
            self.trace_store.append_repair_plan(trace_id, plan)
            self.trace_store.append_workflow_event(
                trace_id,
                {"type": "repair_agent_started", "diagnosis": plan.diagnosis},
            )
            skill_id = str(plan.skill_usage.get("skill_id") or "")
            if skill_id:
                self.trace_store.append_skill_event(
                    trace_id,
                    {
                        "type": "skill_invocation_started",
                        "skill_id": skill_id,
                        "skill_source": plan.skill_usage.get("skill_source"),
                        "skill_mode": plan.skill_usage.get("skill_mode"),
                        "strategy": plan.skill_usage.get("strategy"),
                        "trigger_finding_types": plan.skill_usage.get("trigger_finding_types", []),
                    },
                )

        results: list[MCPResult] = []
        diagnostics: list[dict[str, Any]] = []
        for modification in plan.modifications:
            arguments = _resolve_repair_arguments(modification.get("arguments", {}), case_path)
            if _is_blocked_existing_file_rewrite(modification["tool_name"], arguments):
                result = _blocked_existing_file_rewrite_result(
                    index=len(results),
                    tool_name=modification["tool_name"],
                    arguments=arguments,
                )
                results.append(result)
                diagnostics.extend(result.diagnostics)
                if trace_id and self.trace_store:
                    self.trace_store.append_tool_call(
                        trace_id,
                        MCPAction(
                            action_id=result.action_id,
                            tool_name=result.tool_name,
                            arguments=arguments,
                        ),
                        result,
                    )
                break
            result = self.dispatcher.dispatch(
                modification["tool_name"],
                _mcp_dispatch_arguments(modification["tool_name"], arguments),
                trace_id=trace_id,
            )
            results.append(result)
            if result.status != "success":
                diagnostics.extend(result.diagnostics)
                break
        if results and all(item.status == "success" for item in results):
            validation = self.dispatcher.dispatch(
                "validate_case_static",
                {"case_path": case_path},
                trace_id=trace_id,
            )
            results.append(validation)
            if validation.status != "success":
                diagnostics.extend(validation.diagnostics)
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
            skill_id = str(plan.skill_usage.get("skill_id") or "")
            if skill_id:
                self.trace_store.append_skill_event(
                    trace_id,
                    {
                        "type": "skill_invocation_finished",
                        "skill_id": skill_id,
                        "status": status,
                        "result_count": len(results),
                    },
                )
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "repair_agent_finished",
                    "status": status,
                    "result_count": len(results),
                },
            )
        return RepairAgentResult(status=status, plan=plan, results=results, diagnostics=diagnostics)

    def _continue_static_repair_after_failed_validation(
        self,
        case_path: str,
        result: RepairAgentResult,
        *,
        trace_id: str | None,
        seen_plans: list[RepairPlan],
        deterministic_static_repair_allowed: bool | None = None,
        attribute_to_base_skill: bool | None = None,
        allow_llm_fallback: bool = True,
        max_rounds: int = 5,
    ) -> RepairAgentResult | None:
        if _static_validation_disabled_by_ablation():
            return None
        if deterministic_static_repair_allowed is None:
            deterministic_base_available = self._has_deterministic_base_static_repair_skill()
            deterministic_static_repair_allowed = (
                deterministic_base_available or not _deterministic_base_static_repair_requires_skill()
            )
        if attribute_to_base_skill is None:
            attribute_to_base_skill = self._has_deterministic_base_static_repair_skill()
        combined = result
        seen = {_plan_modification_key(plan) for plan in seen_plans}
        for _round in range(max_rounds):
            failed_validation = _last_failed_static_feedback(combined)
            if failed_validation is None:
                return None
            raw_findings = failed_validation.artifacts.get("findings") or failed_validation.diagnostics
            if not raw_findings:
                return None
            findings = [
                item if isinstance(item, ValidationFinding) else ValidationFinding.model_validate(item)
                for item in raw_findings
            ]
            next_plan = self._deterministic_static_repair_plan(
                findings,
                enabled=deterministic_static_repair_allowed,
                attribute_to_base_skill=attribute_to_base_skill,
                stage="continued_static_repair",
            )
            key = _plan_modification_key(next_plan)
            if not next_plan.modifications or key in seen:
                if not allow_llm_fallback or not self.planning_client:
                    return combined if combined is not result else None
                signatures = _failure_signatures_from_static_findings(findings)
                try:
                    llm_result = self._execute_no_skill_llm_repair(
                        case_path,
                        signatures,
                        execution_artifacts=_static_execution_artifacts(None),
                        analysis_results=[failed_validation],
                        static_validation=failed_validation,
                        trace_id=trace_id,
                        allow_static_continuation=False,
                    )
                except Exception as exc:
                    self._record_planning_exception(trace_id, "continued_static_no_skill_repair_planning", exc)
                    return combined if combined is not result else None
                llm_key = _plan_modification_key(llm_result.plan) if llm_result.plan else ""
                if not llm_result.plan or not llm_result.plan.modifications or llm_key in seen:
                    return combined if combined is not result else None
                seen.add(llm_key)
                combined = RepairAgentResult(
                    status=llm_result.status,
                    plan=llm_result.plan,
                    results=[*combined.results, *llm_result.results],
                    diagnostics=llm_result.diagnostics or combined.diagnostics,
                )
                if llm_result.status == "success":
                    return combined
                continue
            seen.add(key)
            next_result = self._execute_static_repair_plan(case_path, next_plan, trace_id=trace_id)
            combined = RepairAgentResult(
                status=next_result.status,
                plan=next_result.plan,
                results=[*combined.results, *next_result.results],
                diagnostics=next_result.diagnostics or combined.diagnostics,
            )
            if next_result.status == "success":
                return combined
        return combined if combined is not result else None

    def _continue_deterministic_first_static_repair_after_failed_validation(
        self,
        case_path: str,
        result: RepairAgentResult,
        *,
        trace_id: str | None,
        seen_plans: list[RepairPlan],
        deterministic_static_repair_allowed: bool | None = None,
        attribute_to_base_skill: bool | None = None,
        max_rounds: int = 5,
    ) -> RepairAgentResult | None:
        if _static_validation_disabled_by_ablation():
            return None
        if deterministic_static_repair_allowed is None:
            deterministic_base_available = self._has_deterministic_base_static_repair_skill()
            deterministic_static_repair_allowed = (
                deterministic_base_available or not _deterministic_base_static_repair_requires_skill()
            )
        if attribute_to_base_skill is None:
            attribute_to_base_skill = self._has_deterministic_base_static_repair_skill()
        combined = result
        seen = {_plan_modification_key(plan) for plan in seen_plans}
        for _round in range(max_rounds):
            failed_validation = _last_failed_static_feedback(combined)
            if failed_validation is None:
                return None
            raw_findings = failed_validation.artifacts.get("findings") or failed_validation.diagnostics
            findings = [
                item if isinstance(item, ValidationFinding) else ValidationFinding.model_validate(item)
                for item in raw_findings or []
            ]
            deterministic_findings = [item for item in findings if _is_deterministic_first_static_finding(item)]
            if not deterministic_findings:
                return combined if combined is not result else None
            next_plan = self._deterministic_static_repair_plan(
                deterministic_findings,
                enabled=deterministic_static_repair_allowed,
                attribute_to_base_skill=attribute_to_base_skill,
                stage="continued_pre_skill_static_repair",
            )
            key = _plan_modification_key(next_plan)
            if not next_plan.modifications or key in seen:
                return combined if combined is not result else None
            seen.add(key)
            next_result = self._execute_static_repair_plan(case_path, next_plan, trace_id=trace_id)
            combined = RepairAgentResult(
                status=next_result.status,
                plan=next_result.plan,
                results=[*combined.results, *next_result.results],
                diagnostics=next_result.diagnostics or combined.diagnostics,
            )
            if next_result.status == "success":
                return combined
        return combined if combined is not result else None

    def repair_execution_failure(
        self,
        case_path: str,
        execution_result: MCPResult | dict[str, Any],
        *,
        trace_id: str | None = None,
    ) -> RepairAgentResult:
        artifacts = execution_result.artifacts if isinstance(execution_result, MCPResult) else execution_result
        log_files = [str(item) for item in artifacts.get("log_files", []) or []]
        if not log_files and artifacts.get("log_path"):
            log_files = [str(artifacts["log_path"])]
        solver = artifacts.get("solver")

        if trace_id and self.trace_store:
            self.trace_store.append_workflow_event(
                trace_id,
                {"type": "repair_agent_execution_started", "log_files": log_files, "solver": solver},
            )

        signatures, analysis_results = self._analyze_execution_logs(log_files, solver=solver, trace_id=trace_id)
        signatures.extend(_failure_signatures_from_external_repair_evidence(artifacts, solver=solver))

        def fallback_to_llm_resubmission(
            failed_result: RepairAgentResult,
            *,
            base_results: list[MCPResult],
            stage: str,
            execution_artifacts: dict[str, Any] | None = None,
        ) -> RepairAgentResult | None:
            if failed_result.status == "success" or not (self.planning_client and signatures):
                return None
            budget = 5
            feedback = _repair_resubmission_feedback_result(failed_result, resubmission=0, budget=budget)
            fallback_artifacts = _execution_artifacts_with_repair_resubmission_feedback(
                dict(execution_artifacts or artifacts),
                feedback,
                resubmission=0,
                budget=budget,
            )
            if trace_id and self.trace_store:
                self.trace_store.append_tool_call(
                    trace_id,
                    MCPAction(
                        action_id=feedback.action_id,
                        tool_name=feedback.tool_name,
                        arguments={"resubmission": 0, "budget": budget, "stage": stage},
                    ),
                    feedback,
                )
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "repair_agent_pre_solver_failure_llm_fallback",
                        "stage": stage,
                        "status": failed_result.status,
                        "diagnostics": feedback.diagnostics,
                    },
                )
            static_validation = self.dispatcher.dispatch(
                "validate_case_static",
                {"case_path": case_path},
                trace_id=trace_id,
                action_id=f"{stage}:llm-resubmission:static-validation",
            )
            try:
                return self._execute_no_skill_llm_repair(
                    case_path,
                    signatures,
                    execution_artifacts=fallback_artifacts,
                    analysis_results=[*base_results, *failed_result.results, feedback],
                    static_validation=static_validation,
                    trace_id=trace_id,
                    resubmission_budget=budget,
                )
            except Exception as exc:
                self._record_planning_exception(trace_id, f"{stage}:llm_resubmission_fallback", exc)
                return None

        exact_patch_signatures = [
            signature
            for signature in signatures
            if signature.error_type == "invalid_patch_field_type"
            and _replacement_patch_field_type(
                str(signature.evidence.get("invalid_patch_field_type") or "").strip(),
                [str(item) for item in signature.evidence.get("valid_patch_field_types") or []],
            )
        ]
        if exact_patch_signatures:
            plan = self._plan_from_failure_signatures(
                exact_patch_signatures,
                case_path=case_path,
                execution_artifacts=artifacts,
            )
            if plan.modifications:
                if trace_id and self.trace_store:
                    self.trace_store.append_repair_plan(trace_id, plan)
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": "repair_agent_exact_patch_field_plan",
                            "diagnosis": plan.diagnosis,
                        },
                    )
                execution = self._execute_repair_plan(case_path, plan, trace_id=trace_id)
                if execution.status != "success":
                    continued = self._continue_static_repair_after_failed_validation(
                        case_path,
                        execution,
                        trace_id=trace_id,
                        seen_plans=[plan],
                    )
                    if continued is not None:
                        execution = continued
                result = RepairAgentResult(
                    status=execution.status,
                    plan=execution.plan or plan,
                    results=[*analysis_results, *execution.results],
                    diagnostics=execution.diagnostics,
                )
                fallback = fallback_to_llm_resubmission(
                    result,
                    base_results=[],
                    stage="exact-patch-field-plan",
                )
                return fallback or result
        external_plan = _plan_from_external_repair_evidence(artifacts)
        if external_plan.modifications:
            if trace_id and self.trace_store:
                self.trace_store.append_repair_plan(trace_id, external_plan)
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "repair_agent_external_evidence_plan",
                        "diagnosis": external_plan.diagnosis,
                        "repair_memory": _summarize_external_repair_memory(artifacts),
                        "stage": "deterministic_first",
                    },
                )
            execution = self._execute_repair_plan(case_path, external_plan, trace_id=trace_id)
            if execution.status != "success":
                continued = self._continue_static_repair_after_failed_validation(
                    case_path,
                    execution,
                    trace_id=trace_id,
                    seen_plans=[external_plan],
                )
                if continued is not None:
                    execution = continued
            result = RepairAgentResult(
                status=execution.status,
                plan=external_plan,
                results=[*analysis_results, *execution.results],
                diagnostics=execution.diagnostics,
            )
            fallback = fallback_to_llm_resubmission(
                result,
                base_results=[],
                stage="deterministic-first-external-evidence-plan",
            )
            return fallback or result
        postprocess_scheme_skill = _postprocess_scheme_trend_repair_skill_from_evidence(artifacts)
        if postprocess_scheme_skill is not None:
            skill, skill_signature = postprocess_scheme_skill
            if trace_id and self.trace_store:
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "repair_agent_postprocess_scheme_trend_skill_selected",
                        "skill_id": skill.skill_id,
                        "diagnosis": skill.intent,
                        "stage": "deterministic_first",
                    },
                )
            execution = SkillPlanExecutor(
                self.dispatcher,
                trace_store=self.trace_store,
            ).execute(skill, _skill_execution_context(case_path, skill_signature), trace_id=trace_id)
            plan = RepairPlan(
                diagnosis=skill.intent,
                skill_usage={
                    "agent": "RepairAgent",
                    "skill_id": skill.skill_id,
                    "source": "intrinsic_postprocess_deterministic_skill",
                    "strategy": "postprocess_cp_scheme_trend_repair",
                    "signature": skill_signature.model_dump(mode="json"),
                },
                modifications=[
                    {"operation": "mcp_tool", "tool_name": action.tool_name, "arguments": action.arguments}
                    for action in execution.actions
                ],
            )
            if trace_id and self.trace_store:
                self.trace_store.append_repair_plan(trace_id, plan)
            result = RepairAgentResult(
                status=execution.status,
                plan=plan,
                results=[*analysis_results, *execution.results],
                diagnostics=execution.diagnostics,
            )
            fallback = fallback_to_llm_resubmission(
                result,
                base_results=[],
                stage="deterministic-first-postprocess-scheme-trend-plan",
            )
            return fallback or result
        deferred_skill_result: RepairAgentResult | None = None
        try:
            skill_result = self._try_repair_skills(
                case_path,
                signatures,
                execution_artifacts=artifacts,
                analysis_results=analysis_results,
                trace_id=trace_id,
            )
        except Exception as exc:
            self._record_planning_exception(trace_id, "skill_guided_repair_planning", exc)
            skill_result = None
        if skill_result:
            if skill_result.status == "success":
                return skill_result
            if not _has_external_numerical_repair_recommendation(artifacts):
                fallback = fallback_to_llm_resubmission(
                    skill_result,
                    base_results=analysis_results,
                    stage="skill-guided-repair",
                )
                return fallback or skill_result
            deferred_skill_result = skill_result

        external_plan = _plan_from_external_repair_evidence(artifacts)
        if external_plan.modifications:
            if trace_id and self.trace_store:
                self.trace_store.append_repair_plan(trace_id, external_plan)
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "repair_agent_external_evidence_plan",
                        "diagnosis": external_plan.diagnosis,
                        "repair_memory": _summarize_external_repair_memory(artifacts),
                    },
            )
            execution = self._execute_repair_plan(case_path, external_plan, trace_id=trace_id)
            if execution.status != "success":
                continued = self._continue_static_repair_after_failed_validation(
                    case_path,
                    execution,
                    trace_id=trace_id,
                    seen_plans=[external_plan],
                )
                if continued is not None:
                    execution = continued
            result = RepairAgentResult(
                status=execution.status,
                plan=external_plan,
                results=[
                    *(deferred_skill_result.results if deferred_skill_result is not None else analysis_results),
                    *execution.results,
                ],
                diagnostics=[
                    *(deferred_skill_result.diagnostics if deferred_skill_result is not None else []),
                    *execution.diagnostics,
                ],
            )
            fallback = fallback_to_llm_resubmission(
                result,
                base_results=[],
                stage="external-evidence-plan",
            )
            return fallback or result
        if deferred_skill_result:
            fallback = fallback_to_llm_resubmission(
                deferred_skill_result,
                base_results=analysis_results,
                stage="deferred-skill-guided-repair",
            )
            return fallback or deferred_skill_result
        if self.planning_client and signatures:
            static_validation = self.dispatcher.dispatch(
                "validate_case_static",
                {"case_path": case_path},
                trace_id=trace_id,
                action_id="no-skill-runtime-evidence:static-validation",
            )
            try:
                no_skill_result = self._execute_no_skill_llm_repair(
                    case_path,
                    signatures,
                    execution_artifacts=artifacts,
                    analysis_results=analysis_results,
                    static_validation=static_validation,
                    trace_id=trace_id,
                )
                if no_skill_result.plan and no_skill_result.plan.modifications:
                    return no_skill_result
                if any(
                    item.get("type")
                    in {
                        "postprocess_reference_spec_not_locally_repairable",
                        "postprocess_feedback_not_locally_repairable",
                    }
                    for item in no_skill_result.diagnostics
                ):
                    return no_skill_result
            except Exception as exc:
                self._record_planning_exception(trace_id, "no_skill_repair_planning", exc)

        plan = self._plan_from_failure_signatures(signatures, case_path=case_path, execution_artifacts=artifacts)
        if not plan.modifications:
            return RepairAgentResult(
                status="skipped",
                plan=plan,
                results=analysis_results,
                diagnostics=[{"type": "no_supported_repair", "message": plan.diagnosis}],
            )

        if trace_id and self.trace_store:
            self.trace_store.append_repair_plan(trace_id, plan)
            self.trace_store.append_workflow_event(
                trace_id,
                {"type": "repair_agent_execution_plan", "diagnosis": plan.diagnosis},
            )

        results = [*analysis_results]
        diagnostics: list[dict[str, Any]] = []
        for modification in plan.modifications:
            result = self.dispatcher.dispatch(
                modification["tool_name"],
                _mcp_dispatch_arguments(
                    modification["tool_name"],
                    {"case_path": case_path, **modification["arguments"]},
                ),
                trace_id=trace_id,
            )
            results.append(result)
            if result.status != "success":
                diagnostics.extend(result.diagnostics)
                break
        if not diagnostics:
            validation = self.dispatcher.dispatch("validate_case_static", {"case_path": case_path}, trace_id=trace_id)
            results.append(validation)
            if validation.status != "success":
                diagnostics.extend(validation.diagnostics)

        status = "success" if not diagnostics and results[-1].status == "success" else "failed"
        if trace_id and self.trace_store:
            self.trace_store.append_workflow_event(
                trace_id,
                {"type": "repair_agent_execution_finished", "status": status, "signature_count": len(signatures)},
            )
        return RepairAgentResult(status=status, plan=plan, results=results, diagnostics=diagnostics)

    def _record_planning_exception(self, trace_id: str | None, stage: str, exc: Exception) -> None:
        if trace_id and self.trace_store:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "repair_agent_llm_planning_failed",
                    "stage": stage,
                    "exception_type": type(exc).__name__,
                    "message": str(exc),
                },
            )

    def _plan_from_findings(self, findings: list[ValidationFinding]) -> RepairPlan:
        auto_fix_plan = _plan_from_auto_fixable_recommended_tools(findings)
        if auto_fix_plan is not None:
            return auto_fix_plan

        dimension_contract_findings = [
            item for item in findings if item.type == "field_dimension_contract_mismatch"
        ]
        if dimension_contract_findings:
            return RepairPlan(
                diagnosis=(
                    "Initial fields conflict with deterministic field or solver-family dimension contracts; "
                    "reconcile the bounded case-level violations before execution."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "reconcile_case_field_dimensions"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "reconcile_case_field_dimensions",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        phase_turbulence_modifications: list[dict[str, Any]] = []
        phase_turbulence_targets: list[str] = []
        for item in findings:
            if item.type != "missing_phase_turbulence_initial_fields":
                continue
            for suggestion in item.evidence.get("suggested_field_files", []):
                if not isinstance(suggestion, dict):
                    continue
                target = str(suggestion.get("target_relative_path") or "").strip()
                content = str(suggestion.get("content") or "").strip()
                template = str(suggestion.get("template_relative_path") or "").strip()
                if not target or not content or not template:
                    continue
                phase_turbulence_targets.append(target)
                phase_turbulence_modifications.append(
                    {
                        "operation": "mcp_tool",
                        "tool_name": "write_openfoam_file",
                        "arguments": {
                            "relative_path": target,
                            "content": content,
                        },
                    }
                )
        if phase_turbulence_modifications:
            return RepairPlan(
                diagnosis=(
                    "Phase turbulence properties imply missing phase-suffixed initial fields; clone existing "
                    "same-family phase field templates and revalidate."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "clone_phase_turbulence_sibling_fields"},
                modifications=[
                    *phase_turbulence_modifications,
                    {
                        "operation": "mcp_tool",
                        "tool_name": "reconcile_boundary_fields",
                        "arguments": {"field_paths": phase_turbulence_targets, "apply_missing": True},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        fvsolution_solver_compatibility_findings = [
            item
            for item in findings
            if (
                item.type
                in {
                    "fvsolution_combined_solver_preconditioner_token",
        "fvsolution_solver_preconditioner_incompatible",
        "fvsolution_missing_final_solver",
    }
                or (
                    item.type in {"dictionary_unquoted_regex_key", "post_patch_dictionary_unquoted_regex_key"}
                    and item.file == "system/fvSolution"
                )
            )
        ]
        if fvsolution_solver_compatibility_findings:
            return RepairPlan(
                diagnosis=(
                    "fvSolution contains solver blocks that OpenFOAM will not parse reliably, cannot use for "
                    "the selected matrix type, or lacks deterministic Final solver aliases; normalize only "
                    "the structural solver controls."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "normalize_fvsolution_solver_blocks"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "normalize_fvsolution_solver_blocks",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        turbulence_transport_findings = [
            item
            for item in findings
            if item.type
            in {
                "fvschemes_missing_turbulence_transport_div_scheme",
                "fvsolution_missing_turbulence_transport_solver",
                "fvschemes_missing_wall_distance_method",
            }
            and item.evidence.get("recommended_tool") == "normalize_turbulence_transport_numerics"
        ]
        if turbulence_transport_findings:
            return RepairPlan(
                diagnosis=(
                    "The selected turbulence model has deterministic transport numerics or wall-distance "
                    "entries missing; add only the model-required fvSchemes/fvSolution entries before broader repair."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "normalize_turbulence_transport_numerics"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "normalize_turbulence_transport_numerics",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        model_solver_field_findings = [
            item
            for item in findings
            if item.type == "missing_initial_field_from_solver_entry"
            and _missing_solver_fields_include_turbulence_model_alternatives(item)
        ]
        if model_solver_field_findings:
            return RepairPlan(
                diagnosis=(
                    "fvSolution solver regex keys may reference turbulence variables that are absent from 0/ "
                    "and mutually exclusive with the selected turbulence model; prune only model-incompatible "
                    "missing fields before considering field creation."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "normalize_fvsolution_model_solver_fields"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "normalize_fvsolution_model_solver_fields",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        anonymous_nested_boundary_findings = [
            item
            for item in findings
            if item.type == "boundary_field_anonymous_nested_patch_body" and item.file
        ]
        if anonymous_nested_boundary_findings:
            field_paths = sorted({str(item.file) for item in anonymous_nested_boundary_findings if item.file})
            return RepairPlan(
                diagnosis=(
                    "Boundary field patch bodies contain anonymous nested dictionaries; flatten all affected "
                    "patch bodies in each field file while preserving their existing entries."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "normalize_boundary_field_nested_patch_bodies"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "normalize_boundary_field_nested_patch_bodies",
                        "arguments": {"field_paths": field_paths},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        boundary_required_value_findings = [
            item
            for item in findings
            if item.type
            in {
                "boundary_patch_value_missing",
                "boundary_condition_required_entry_missing",
                "compressible_boundary_condition_gamma_missing",
            }
            and item.file
            and str(item.file).startswith("0/")
            and str(item.evidence.get("patch_type") or "")
            in {
                "calculated",
                "fixedValue",
                "uniformFixedValue",
                "totalPressure",
                "totalTemperature",
                "waveTransmissive",
                "inletOutlet",
                "freestreamPressure",
                "freestreamVelocity",
            }
        ]
        if boundary_required_value_findings:
            field_paths = sorted({str(item.file) for item in boundary_required_value_findings if item.file})
            return RepairPlan(
                diagnosis=(
                    "Boundary patch types require value-like entries that can be derived from same-field "
                    "evidence; fill only deterministic missing entries before broader boundary rewrites."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "normalize_boundary_patch_required_values"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "normalize_boundary_patch_required_values",
                        "arguments": {"field_paths": field_paths},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        nonwall_wall_function_findings = [
            item
            for item in findings
            if item.file
            and (
                (
                    item.type == "boundary_patch_type_mismatch"
                    and str(item.evidence.get("field_patch_type") or "").endswith("WallFunction")
                    and item.evidence.get("mesh_patch_type") != "wall"
                )
                or (
                    item.type == "boundary_patch_type_alias"
                    and item.evidence.get("recommended_tool") == "normalize_nonwall_wall_function_patch_types"
                )
            )
        ]
        if nonwall_wall_function_findings:
            field_paths = sorted({str(item.file) for item in nonwall_wall_function_findings if item.file})
            return RepairPlan(
                diagnosis=(
                    "A wall-function patchField is assigned to a mesh patch whose type is not wall; downgrade "
                    "only those incompatible patch entries using mesh patch type evidence."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "normalize_nonwall_wall_function_patch_types"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "normalize_nonwall_wall_function_patch_types",
                        "arguments": {"field_paths": field_paths},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        structural_modifications: list[dict[str, Any]] = []
        for item in findings:
            if item.type == "dictionary_macro_block_alias_regex_risk" and item.file:
                if item.evidence.get("recommended_tool") == "normalize_fvsolution_relaxation_factors_alias":
                    structural_modifications.append(
                        {
                            "operation": "mcp_tool",
                            "tool_name": "normalize_fvsolution_relaxation_factors_alias",
                            "arguments": {},
                        }
                    )
                    continue
                target_block = str(item.evidence.get("target_block") or item.location or "").strip()
                source_body = str(item.evidence.get("source_body") or "").strip()
                if target_block and source_body:
                    structural_modifications.append(
                        {
                            "operation": "mcp_tool",
                            "tool_name": "patch_dictionary_block",
                            "arguments": {
                                "relative_path": item.file,
                                "block_name": target_block,
                                "block_body": source_body,
                            },
                        }
                    )
        if structural_modifications:
            return RepairPlan(
                diagnosis="OpenFOAM dictionaries contain structurally invalid wrapper/alias blocks; normalize only the dictionary shape before execution.",
                skill_usage={"agent": "RepairAgent", "strategy": "normalize_dictionary_structural_wrappers"},
                modifications=[
                    *structural_modifications,
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )

        duplicate_thermotype_findings = [
            item
            for item in findings
            if item.type == "thermophysical_thermotype_duplicate"
            and item.file
            and item.evidence.get("suggested_content")
        ]
        if duplicate_thermotype_findings:
            finding = duplicate_thermotype_findings[0]
            return RepairPlan(
                diagnosis="thermophysicalProperties contains duplicate thermoType blocks; keep the complete block and remove redundant duplicates.",
                skill_usage={"agent": "RepairAgent", "strategy": "remove_duplicate_thermotype_blocks"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "write_openfoam_file",
                        "arguments": {
                            "relative_path": finding.file,
                            "content": str(finding.evidence["suggested_content"]),
                            "allow_existing_file_rewrite": True,
                            "rewrite_justification": (
                                "validate_case_static provided a complete suggested_content for removing duplicate "
                                "thermoType blocks while preserving the remaining thermophysicalProperties content."
                            ),
                        },
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )

        energy_temperature_findings = [
            item for item in findings if item.type == "thermophysical_energy_temperature_mismatch"
        ]
        if energy_temperature_findings:
            return RepairPlan(
                diagnosis=(
                    "perfectGas sensibleInternalEnergy has inconsistent initial energy and temperature fields; "
                    "delegate the deterministic thermophysical calculation to the MCP tool before numerical tuning."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "reconcile_perfect_gas_energy_temperature"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "reconcile_perfect_gas_energy_temperature",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        bounded_thermo_startup_findings = [
            item
            for item in findings
            if item.type in {"absolute_pressure_nonpositive", "thermophysical_temperature_nonpositive"}
            and item.evidence.get("recommended_tool") == "initialize_bounded_thermo_startup_fields"
        ]
        missing_thermo_energy_findings = [
            item
            for item in findings
            if item.type in {"missing_model_required_initial_fields", "missing_initial_field_from_solver_entry"}
            and "e" in {str(field) for field in item.evidence.get("missing_fields", [])}
        ]
        if bounded_thermo_startup_findings or missing_thermo_energy_findings:
            return RepairPlan(
                diagnosis=(
                    "perfectGas startup has non-positive p/T values or is missing the required sensibleInternalEnergy "
                    "0/e field; apply bounded positive p/T/e startup initialization before reference-field copying "
                    "or numerical tuning."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "initialize_bounded_thermo_startup_fields"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "initialize_bounded_thermo_startup_fields",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        positive_energy_findings = [
            item for item in findings if item.type == "thermophysical_internal_energy_nonpositive"
        ]
        if positive_energy_findings:
            return RepairPlan(
                diagnosis=(
                    "perfectGas sensibleInternalEnergy has non-positive 0/e startup values; "
                    "delegate the positive thermophysical initialization to the MCP tool before numerical tuning."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "initialize_positive_thermo_internal_energy"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "initialize_positive_thermo_internal_energy",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )

        startface_order_findings = [item for item in findings if item.type == "mesh_boundary_startface_order"]
        if startface_order_findings:
            return RepairPlan(
                diagnosis="polyMesh boundary patch blocks are not ordered by startFace; sort boundary patch blocks before execution.",
                skill_usage={"agent": "RepairAgent", "strategy": "sort_poly_mesh_boundary_by_start_face"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "sort_poly_mesh_boundary_by_start_face",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        duplicate_include_findings = [
            item
            for item in findings
            if item.type == "boundary_patch_duplicate_with_include"
            and item.file
            and item.evidence.get("patch")
        ]
        if duplicate_include_findings:
            return RepairPlan(
                diagnosis="Field-local include already defines a boundary patch; remove duplicate explicit patch blocks.",
                skill_usage={"agent": "RepairAgent", "strategy": "remove_duplicate_include_patch_blocks"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "remove_boundary_patch_block",
                        "arguments": {
                            "field_relative_path": item.file,
                            "patch_name": item.evidence["patch"],
                        },
                    }
                    for item in duplicate_include_findings
                ],
            )
        sampled_function_findings = [
            item for item in findings if item.type == "function_object_sampled_object_missing"
        ]
        sampled_modifications = _repair_missing_sampled_function_objects(sampled_function_findings)
        if sampled_modifications:
            return RepairPlan(
                diagnosis="Post-processing function objects reference sampled surface assets that are absent; remove only the offending optional sampled function-object blocks for smoke execution.",
                skill_usage={"agent": "RepairAgent", "strategy": "remove_missing_sampled_function_objects"},
                modifications=[
                    *sampled_modifications,
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        zero_alpha_phase_velocity_findings = [
            item
            for item in findings
            if item.type == "phase_mean_velocity_zero_alpha_risk"
            and item.file
            and item.evidence.get("patch")
        ]
        if zero_alpha_phase_velocity_findings:
            return RepairPlan(
                diagnosis=(
                    "outletPhaseMeanVelocity divides by the referenced phase fraction; when static evidence "
                    "shows that alpha field is uniformly zero, replace only those risky patch entries with "
                    "zeroGradient before execution."
                ),
                skill_usage={"agent": "RepairAgent", "strategy": "replace_zero_alpha_phase_mean_velocity"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "patch_boundary_field",
                        "arguments": {
                            "field_relative_path": item.file,
                            "patch_name": item.evidence["patch"],
                            "patch_body": "type            zeroGradient;",
                        },
                    }
                    for item in zero_alpha_phase_velocity_findings
                ]
                + [
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_modification_legality",
                        "arguments": {},
                    },
                ],
            )
        boundary_findings = [
            item
            for item in findings
            if item.type in {"boundary_field_inconsistent", "boundary_patch_type_mismatch"}
            and (
                item.evidence.get("missing_patches")
                or item.evidence.get("extra_patches")
                or item.evidence.get("mesh_patch")
            )
        ]
        if boundary_findings:
            files = sorted({item.file for item in boundary_findings if item.file})
            return RepairPlan(
                diagnosis="Boundary fields are missing mesh patches; add conservative patch entries.",
                skill_usage={"agent": "RepairAgent", "strategy": "reconcile_boundary_fields"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "infer_patch_roles",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "reconcile_boundary_fields",
                        "arguments": {"field_paths": files, "apply_missing": True},
                    },
                ],
            )
        fvoptions_findings = [
            item
            for item in findings
            if item.type == "fvoptions_missing_cell_zone" and item.evidence.get("option_block")
        ]
        if fvoptions_findings:
            return RepairPlan(
                diagnosis="fvOptions references cellZones not present in the mesh; remove all inherited missing-zone options in one bounded structural pass.",
                skill_usage={"agent": "RepairAgent", "strategy": "clear_missing_zone_fvoptions"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "remove_missing_zone_fvoptions",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        pressure_control_findings = [
            item
            for item in findings
            if item.type
            in {
                "fvsolution_pressure_reference_missing",
                "fvsolution_pressure_control_legacy_density_limit",
                "fvsolution_pressure_reference_zero_with_factor",
                "fvsolution_pressure_control_scalar_invalid",
                "fvsolution_pressure_control_duplicate_entry",
            }
        ]
        if pressure_control_findings:
            return RepairPlan(
                diagnosis="rhoSimpleFoam fvSolution pressure controls are incompatible with the current OpenFOAM pressure-limit contract; normalize SIMPLE pressure reference and limit entries.",
                skill_usage={"agent": "RepairAgent", "strategy": "normalize_rhosimplefoam_pressure_controls"},
                modifications=[
                    {
                        "operation": "mcp_tool",
                        "tool_name": "normalize_rhosimplefoam_pressure_controls",
                        "arguments": {},
                    },
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    },
                ],
            )
        return RepairPlan(
            diagnosis="No supported deterministic repair was found for the current validation findings.",
            skill_usage={"agent": "RepairAgent"},
        )

    def _analyze_execution_logs(
        self,
        log_files: list[str],
        *,
        solver: str | None,
        trace_id: str | None,
    ) -> tuple[list[FailureSignature], list[MCPResult]]:
        signatures: list[FailureSignature] = []
        results: list[MCPResult] = []
        for log_path in log_files:
            result = self.dispatcher.dispatch(
                "analyze_solver_log",
                {"log_path": log_path, "solver": solver},
                trace_id=trace_id,
            )
            results.append(result)
            if result.status != "success":
                continue
            for item in result.artifacts.get("failure_signatures", []):
                signatures.append(FailureSignature.model_validate(item))
        return signatures, results

    def _try_repair_skills(
        self,
        case_path: str,
        signatures: list[FailureSignature],
        *,
        execution_artifacts: dict[str, Any] | None = None,
        analysis_results: list[MCPResult] | None = None,
        trace_id: str | None,
    ) -> RepairAgentResult | None:
        if not self.skill_registry and not self.base_guideline_registry:
            return None
        include_postprocessing_skills = (
            _execution_artifacts_have_postprocess_feedback(execution_artifacts)
            and _execution_artifacts_postprocess_solver_succeeded(execution_artifacts)
        )
        skill_sources = self._repair_skill_sources(
            include_postprocessing=include_postprocessing_skills,
        )
        has_postprocess_feedback = _execution_artifacts_have_postprocess_feedback(execution_artifacts)
        skill_sources = [
            source
            for source in skill_sources
            if has_postprocess_feedback or not _skill_requires_postprocess_feedback(source.skill)
        ]
        skills = [source.skill for source in skill_sources]
        source_by_skill_id = {source.skill.skill_id: source for source in skill_sources}
        for signature in signatures:
            accepted_candidates = []
            for candidate in retrieve_skills(signature, skills):
                source = source_by_skill_id[candidate.skill.skill_id]
                if source.record_feedback:
                    source.registry.append_skill_history(
                        candidate.skill.skill_id,
                        {
                            "type": "retrieved",
                            "trace_id": trace_id,
                            "score": candidate.score,
                            "matched_evidence": candidate.matched_evidence,
                            "risk_flags": candidate.risk_flags,
                            "signature": signature.model_dump(mode="json"),
                            "source": source.source,
                        },
                        version=source.version,
                    )
                if trace_id and self.trace_store:
                    self.trace_store.append_skill_event(
                        trace_id,
                        {
                            "type": "retrieved",
                            "skill_id": candidate.skill.skill_id,
                            "score": candidate.score,
                            "matched_evidence": candidate.matched_evidence,
                            "source": source.source,
                        },
                    )
                decision = evaluate_applicability(candidate.skill, signature, self.dispatcher, case_path=case_path)
                if not decision.accepted:
                    if source.record_feedback:
                        source.registry.append_skill_history(
                            candidate.skill.skill_id,
                            {
                                "type": "policy_rejected",
                                "trace_id": trace_id,
                                "reasons": decision.reasons,
                                "signature": signature.model_dump(mode="json"),
                                "source": source.source,
                            },
                            version=source.version,
                        )
                    if trace_id and self.trace_store:
                        self.trace_store.append_skill_event(
                            trace_id,
                            {
                                "type": "policy_rejected",
                                "skill_id": candidate.skill.skill_id,
                                "reasons": decision.reasons,
                                "source": source.source,
                            },
                        )
                    if source.record_feedback:
                        try:
                            source.registry.update_skill_score(
                                candidate.skill.skill_id,
                                event_type="policy_rejected",
                                trace_id=trace_id,
                                outcome="policy_rejected",
                                version=source.version,
                            )
                        except FileNotFoundError:
                            pass
                    continue
                accepted_candidates.append((candidate, decision))

            if not accepted_candidates:
                continue

            base_macro_candidates = [
                item
                for item in accepted_candidates
                if source_by_skill_id[item[0].skill.skill_id].source == "base_macro_registry"
                and item[0].skill.policy.get("skill_mode") == "macro_tool_plan"
            ]
            if base_macro_candidates:
                base_macro_ids = {item[0].skill.skill_id for item in base_macro_candidates}
                accepted_candidates = [
                    *base_macro_candidates,
                    *[item for item in accepted_candidates if item[0].skill.skill_id not in base_macro_ids],
                ]

            if self.planning_client and not base_macro_candidates:
                guidance_candidates = [
                    (candidate, decision)
                    for candidate, decision in accepted_candidates
                    if candidate.skill.policy.get("skill_mode") != "macro_tool_plan"
                ]
                if guidance_candidates:
                    primary_candidate, primary_decision = guidance_candidates[0]
                    context_limit = self.skill_context_top_n
                    if include_postprocessing_skills:
                        context_limit = max(context_limit, 5)
                    context_candidates = guidance_candidates[:context_limit]
                    if include_postprocessing_skills:
                        context_ids = {candidate.skill.skill_id for candidate, _decision in context_candidates}
                        for candidate, decision in guidance_candidates[context_limit:]:
                            if candidate.skill.skill_id in context_ids:
                                continue
                            context_candidates.append((candidate, decision))
                            context_ids.add(candidate.skill.skill_id)
                    context_skill_ids = [
                        candidate.skill.skill_id
                        for candidate, _decision in context_candidates
                    ]
                    context_skill_roles = {
                        candidate.skill.skill_id: "accepted_companion"
                        for candidate, _decision in context_candidates[1:]
                    }
                    context_skill_ids, context_skill_roles = _with_postprocess_slow_convergence_numerical_companion(
                        context_skill_ids,
                        context_skill_roles,
                        execution_artifacts=execution_artifacts,
                        available_skill_ids=set(source_by_skill_id),
                    )
                    baseline_validation = self.dispatcher.dispatch(
                        "validate_case_static",
                        {"case_path": case_path},
                        trace_id=trace_id,
                        action_id=f"{primary_candidate.skill.skill_id}:runtime-feedback:before",
                    )
                    result = self._execute_skill_guided_llm_repair(
                        case_path,
                        primary_candidate.skill.skill_id,
                        signature,
                        context_skill_ids=context_skill_ids,
                        context_skill_roles=context_skill_roles,
                        execution_artifacts=execution_artifacts,
                        analysis_results=analysis_results or [],
                        static_validation=baseline_validation,
                        trace_id=trace_id,
                    )
                    if _plan_uses_skill(result.plan, primary_candidate.skill.skill_id):
                        primary_source = source_by_skill_id[primary_candidate.skill.skill_id]
                        self._record_skill_adoption(
                            primary_candidate.skill.skill_id,
                            trace_id,
                            primary_decision.reasons,
                            signature,
                            registry=primary_source.registry,
                            version=primary_source.version,
                            source=primary_source.source,
                            record_feedback=primary_source.record_feedback,
                        )
                        feedback = record_repair_skill_runtime_feedback(
                            registry=primary_source.registry,
                            dispatcher=self.dispatcher,
                            skill_id=primary_candidate.skill.skill_id,
                            case_path=case_path,
                            original_signatures=[signature],
                            execution_status=result.status,
                            execution_results=result.results,
                            version=primary_source.version,
                            trace_id=trace_id,
                            trace_store=self.trace_store,
                            baseline_validation=baseline_validation,
                            defer_score=self.defer_skill_feedback_score,
                        )
                        _append_feedback_validation(result.results, feedback.validation_result)
                    else:
                        self._record_skill_declined_by_llm(primary_candidate.skill.skill_id, trace_id, signature, result.plan)
                    return result

            for candidate, decision in accepted_candidates:
                source = source_by_skill_id[candidate.skill.skill_id]
                self._record_skill_adoption(
                    candidate.skill.skill_id,
                    trace_id,
                    decision.reasons,
                    signature,
                    registry=source.registry,
                    version=source.version,
                    source=source.source,
                    record_feedback=source.record_feedback,
                )
                baseline_validation = self.dispatcher.dispatch(
                    "validate_case_static",
                    {"case_path": case_path},
                    trace_id=trace_id,
                    action_id=f"{candidate.skill.skill_id}:runtime-feedback:before",
                )
                execution = SkillPlanExecutor(
                    self.dispatcher,
                    registry=source.registry if source.record_feedback else None,
                    trace_store=self.trace_store,
                    registry_version=source.version,
                ).execute(candidate.skill, _skill_execution_context(case_path, signature), trace_id=trace_id)
                if execution.status == "skipped":
                    continue
                execution_status = execution.status
                execution_diagnostics = list(execution.diagnostics)
                if _macro_static_failure_is_baseline_only(execution.results, baseline_validation):
                    execution_status = "success"
                    execution_diagnostics = [
                        item
                        for item in execution_diagnostics
                        if item.get("type") != "missing_initial_field_from_solver_entry"
                    ]
                if _macro_execution_has_no_effective_numerical_stabilization(execution.results):
                    execution_status = "failed"
                    execution_diagnostics.append(
                        {
                            "type": "no_effective_numerical_stabilization",
                            "message": "Numerical stabilization skill executed but all bounded numerical actions made no file changes.",
                            "skill_id": candidate.skill.skill_id,
                        }
                    )
                if source.record_feedback:
                    feedback = record_repair_skill_runtime_feedback(
                        registry=source.registry,
                        dispatcher=self.dispatcher,
                        skill_id=candidate.skill.skill_id,
                        case_path=case_path,
                        original_signatures=[signature],
                        execution_status=execution_status,
                        execution_results=execution.results,
                        version=source.version,
                        trace_id=trace_id,
                        trace_store=self.trace_store,
                        baseline_validation=baseline_validation,
                        defer_score=self.defer_skill_feedback_score,
                    )
                    _append_feedback_validation(execution.results, feedback.validation_result)
                plan = RepairPlan(
                    diagnosis=f"Applied repair skill {candidate.skill.skill_id} for {signature.error_type}.",
                    skill_usage={
                        "agent": "RepairAgent",
                        "skill_id": candidate.skill.skill_id,
                        "score": candidate.score,
                        "matched_evidence": candidate.matched_evidence,
                        "applicability_reasons": decision.reasons,
                        "source": source.source,
                    },
                    modifications=[
                        {"operation": "mcp_tool", "tool_name": action.tool_name, "arguments": action.arguments}
                        for action in execution.actions
                    ],
                )
                if trace_id and self.trace_store:
                    self.trace_store.append_repair_plan(trace_id, plan)
                return RepairAgentResult(
                    status=execution_status,
                    plan=plan,
                    results=execution.results,
                    diagnostics=execution_diagnostics,
                )
        return None

    def _repair_skill_sources(self, *, include_postprocessing: bool = False) -> list[_RepairSkillSource]:
        sources: list[_RepairSkillSource] = []
        if self.skill_registry is not None:
            sources.extend(
                _RepairSkillSource(
                    skill=skill,
                    registry=self.skill_registry,
                    version=self.skill_registry_version,
                    source="case_postprocessing_registry"
                    if skill.skill_type == "postprocessing"
                    else "case_registry",
                )
                for skill in self.skill_registry.load_active_skills(version=self.skill_registry_version)
                if skill.skill_type == "repair"
                or (include_postprocessing and skill.skill_type == "postprocessing")
            )
        seen = {source.skill.skill_id for source in sources}
        if self.base_guideline_registry is not None:
            for skill in self.base_guideline_registry.load_active_skills(version=self.base_guideline_registry_version):
                if skill.skill_type != "repair" or skill.policy.get("skill_mode") != "macro_tool_plan":
                    continue
                if skill.skill_id in seen:
                    continue
                seen.add(skill.skill_id)
                sources.append(
                    _RepairSkillSource(
                        skill=skill,
                        registry=self.base_guideline_registry,
                        version=self.base_guideline_registry_version,
                        source="base_macro_registry",
                        record_feedback=False,
                    )
                )
        return sources

    def _base_guideline_records(self, stage: str) -> list[SkillRecord]:
        if not self.base_guideline_registry:
            return []
        if _base_guideline_mode() in {"off", "protocol_only"}:
            return []
        records: list[SkillRecord] = []
        for skill in self.base_guideline_registry.load_active_skills(version=self.base_guideline_registry_version):
            if skill.skill_type != stage:
                continue
            try:
                records.append(
                    self.base_guideline_registry.load_active_skill_record(
                        skill.skill_id,
                        version=self.base_guideline_registry_version,
                    )
                )
            except FileNotFoundError:
                continue
        return records

    def _record_skill_adoption(
        self,
        skill_id: str,
        trace_id: str | None,
        reasons: list[str],
        signature: FailureSignature,
        *,
        registry: SkillRegistry | None = None,
        version: str | None = None,
        source: str = "case_registry",
        record_feedback: bool = True,
    ) -> None:
        registry = registry or self.skill_registry
        assert registry is not None
        if record_feedback:
            registry.append_skill_history(
                skill_id,
                {
                    "type": "adopted",
                    "trace_id": trace_id,
                    "reasons": reasons,
                    "signature": signature.model_dump(mode="json"),
                    "source": source,
                },
                version=version or self.skill_registry_version,
            )
        if trace_id and self.trace_store:
            self.trace_store.append_skill_event(
                trace_id,
                {
                    "type": "adopted",
                    "skill_id": skill_id,
                    "reasons": reasons,
                    "source": source,
                },
            )

    def _record_skill_declined_by_llm(
        self,
        skill_id: str,
        trace_id: str | None,
        signature: FailureSignature,
        plan: RepairPlan | None,
    ) -> None:
        assert self.skill_registry is not None
        event = {
            "type": "llm_declined_skill",
            "trace_id": trace_id,
            "signature": signature.model_dump(mode="json"),
            "diagnosis": plan.diagnosis if plan else None,
            "warnings": (plan.skill_usage.get("warnings", []) if plan else []),
        }
        self.skill_registry.append_skill_history(skill_id, event, version=self.skill_registry_version)
        if trace_id and self.trace_store:
            self.trace_store.append_skill_event(
                trace_id,
                {
                    "type": "llm_declined_skill",
                    "skill_id": skill_id,
                    "diagnosis": event["diagnosis"],
                    "warnings": event["warnings"],
                },
            )

    def _record_context_skill_retrieved(
        self,
        candidate,
        trace_id: str | None,
        signature: FailureSignature,
    ) -> None:
        assert self.skill_registry is not None
        event = {
            "type": "context_retrieved",
            "trace_id": trace_id,
            "score": candidate.score,
            "matched_evidence": candidate.matched_evidence,
            "risk_flags": candidate.risk_flags,
            "signature": signature.model_dump(mode="json"),
        }
        self.skill_registry.append_skill_history(
            candidate.skill.skill_id,
            event,
            version=self.skill_registry_version,
        )
        if trace_id and self.trace_store:
            self.trace_store.append_skill_event(
                trace_id,
                {
                    "type": "context_retrieved",
                    "skill_id": candidate.skill.skill_id,
                    "score": candidate.score,
                    "matched_evidence": candidate.matched_evidence,
                    "risk_flags": candidate.risk_flags,
                },
            )

    def _execute_skill_guided_llm_repair(
        self,
        case_path: str,
        skill_id: str,
        signature: FailureSignature,
        *,
        context_skill_ids: list[str] | None = None,
        context_skill_roles: dict[str, str] | None = None,
        execution_artifacts: dict[str, Any] | None = None,
        analysis_results: list[MCPResult] | None = None,
        static_validation: MCPResult | None = None,
        trace_id: str | None,
    ) -> RepairAgentResult:
        from .repair_planner import RepairLLMPlanner

        assert self.skill_registry is not None
        skill_record = self.skill_registry.load_active_skill_record(
            skill_id,
            version=self.skill_registry_version,
        )
        companion_records = []
        seen_skill_ids = {skill_id}
        for context_skill_id in context_skill_ids or []:
            if context_skill_id in seen_skill_ids:
                continue
            seen_skill_ids.add(context_skill_id)
            try:
                companion_records.append(
                    self.skill_registry.load_active_skill_record(
                        context_skill_id,
                        version=self.skill_registry_version,
                    )
                )
            except FileNotFoundError:
                continue
        planner = RepairLLMPlanner(self.planning_client)
        base_guideline_records = self._base_guideline_records("repair")
        plan = planner.plan(
            case_path=case_path,
            signature=signature,
            skill_record=skill_record,
            companion_skill_records=companion_records,
            companion_skill_context_roles=context_skill_roles,
            base_guideline_records=base_guideline_records,
            execution_artifacts=execution_artifacts,
            analysis_results=analysis_results,
            static_validation=static_validation,
        )
        plan, memory_limit_event = _limit_plan_by_repair_memory(plan, execution_artifacts)
        if trace_id and self.trace_store:
            if planner.last_evidence_packet is not None:
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "repair_agent_runtime_evidence_packet",
                        "strategy": "skill_guided_repair_planning",
                        "skill_id": skill_id,
                        "context_skill_ids": [record.metadata.get("skill_id") for record in companion_records],
                        "base_guideline_ids": [record.metadata.get("skill_id") for record in base_guideline_records],
                        "packet": _summarize_runtime_evidence_packet(planner.last_evidence_packet),
                    },
                )
            usage = getattr(self.planning_client, "last_usage", None)
            if usage is not None:
                self.trace_store.append_llm_call(
                    trace_id,
                    agent="repair_agent",
                    stage="skill_guided_repair_planning",
                    model=getattr(self.planning_client, "model", None),
                    usage=usage,
                    skill_ids=[skill_id, *[str(record.metadata.get("skill_id")) for record in companion_records]],
                )
            if base_guideline_records:
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "repair_base_guideline_context",
                        "strategy": "skill_guided_repair_planning",
                        "skill_ids": [record.metadata.get("skill_id") for record in base_guideline_records],
                        "version": self.base_guideline_registry_version,
                    },
                )
            self.trace_store.append_repair_plan(trace_id, plan)
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "repair_agent_llm_skill_plan",
                    "skill_id": skill_id,
                    "context_skill_ids": [record.metadata.get("skill_id") for record in companion_records],
                    "plan": plan.model_dump(mode="json"),
                },
            )
            if memory_limit_event is not None:
                self.trace_store.append_workflow_event(trace_id, memory_limit_event)

        if not plan.modifications:
            return RepairAgentResult(
                status="skipped",
                plan=plan,
                results=analysis_results or [],
                diagnostics=[{"type": "repair_memory_scope_blocked_plan", "message": plan.diagnosis}],
            )
        return self._execute_repair_plan(case_path, plan, trace_id=trace_id)

    def _execute_no_skill_llm_repair(
        self,
        case_path: str,
        signatures: list[FailureSignature],
        *,
        execution_artifacts: dict[str, Any] | None = None,
        analysis_results: list[MCPResult],
        static_validation: MCPResult | None = None,
        trace_id: str | None,
        allow_static_continuation: bool = True,
        allow_observation_replan: bool = True,
        resubmission_budget: int = 5,
    ) -> RepairAgentResult:
        from .repair_planner import RepairLLMPlanner

        feedback_results = list(analysis_results)
        current_artifacts = dict(execution_artifacts or {})
        seen_plan_keys: set[str] = set()
        last_result: RepairAgentResult | None = None
        budget = max(1, resubmission_budget)

        for submission in range(1, budget + 1):
            planner = RepairLLMPlanner(self.planning_client)
            base_guideline_records = self._base_guideline_records("repair")
            plan = planner.plan_without_skill(
                case_path=case_path,
                signatures=signatures,
                base_guideline_records=base_guideline_records,
                execution_artifacts=current_artifacts,
                analysis_results=feedback_results,
                static_validation=static_validation,
            )
            plan, memory_limit_event = _limit_plan_by_repair_memory(plan, current_artifacts)
            plan_key = _plan_modification_key(plan)
            duplicate_plan = bool(plan.modifications and plan_key in seen_plan_keys)
            if plan.modifications:
                seen_plan_keys.add(plan_key)

            if trace_id and self.trace_store:
                if planner.last_evidence_packet is not None:
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": "repair_agent_runtime_evidence_packet",
                            "strategy": "no_skill_repair_planning",
                            "resubmission": submission,
                            "resubmission_budget": budget,
                            "base_guideline_ids": [record.metadata.get("skill_id") for record in base_guideline_records],
                            "packet": _summarize_runtime_evidence_packet(planner.last_evidence_packet),
                        },
                    )
                usage = getattr(self.planning_client, "last_usage", None)
                if usage is not None:
                    self.trace_store.append_llm_call(
                        trace_id,
                        agent="repair_agent",
                        stage="no_skill_repair_planning",
                        model=getattr(self.planning_client, "model", None),
                        usage=usage,
                        skill_ids=[],
                    )
                if base_guideline_records:
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": "repair_base_guideline_context",
                            "strategy": "no_skill_repair_planning",
                            "skill_ids": [record.metadata.get("skill_id") for record in base_guideline_records],
                            "version": self.base_guideline_registry_version,
                        },
                    )
                self.trace_store.append_repair_plan(trace_id, plan)
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "repair_agent_llm_no_skill_plan",
                        "resubmission": submission,
                        "resubmission_budget": budget,
                        "duplicate_plan": duplicate_plan,
                        "plan": plan.model_dump(mode="json"),
                    },
                )
                if memory_limit_event is not None:
                    self.trace_store.append_workflow_event(trace_id, memory_limit_event)

            if duplicate_plan:
                last_result = RepairAgentResult(
                    status="skipped",
                    plan=plan,
                    results=feedback_results,
                    diagnostics=[
                        {
                            "type": "duplicate_repair_plan",
                            "message": "LLM resubmitted a repair plan already tried in this repair round.",
                            "resubmission": submission,
                        }
                    ],
                )
            elif not plan.modifications:
                terminal = _terminal_postprocess_no_local_repair_diagnostic(current_artifacts, plan)
                if terminal is not None:
                    if trace_id and self.trace_store:
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "repair_agent_postprocess_no_local_repair_terminal",
                                "diagnostic": terminal,
                                "plan": plan.model_dump(mode="json"),
                            },
                        )
                    return RepairAgentResult(
                        status="skipped",
                        plan=plan,
                        results=feedback_results,
                        diagnostics=[terminal],
                    )
                last_result = RepairAgentResult(
                    status="skipped",
                    plan=plan,
                    results=feedback_results,
                    diagnostics=[{"type": "no_llm_repair_plan", "message": plan.diagnosis}],
                )
            elif _plan_has_only_observation_tools(plan):
                observation = self._execute_observation_plan(case_path, plan, trace_id=trace_id)
                diagnostics = observation.diagnostics or [
                    {
                        "type": "observation_only_repair_plan",
                        "message": "LLM returned only inspection/read/validation tools and no concrete case edit.",
                    }
                ]
                last_result = RepairAgentResult(
                    status="skipped" if observation.status == "success" else observation.status,
                    plan=plan,
                    results=[*feedback_results, *observation.results],
                    diagnostics=diagnostics,
                )
            else:
                convergence_advisory = _postprocess_convergence_gate_diagnostic(current_artifacts, plan)
                if convergence_advisory is not None and trace_id and self.trace_store:
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": "repair_agent_postprocess_convergence_decision_advisory",
                            "diagnostic": convergence_advisory,
                            "plan": plan.model_dump(mode="json"),
                        },
                    )
                execution = self._execute_repair_plan(
                    case_path,
                    plan,
                    trace_id=trace_id,
                    allow_justified_existing_file_rewrite=(
                        (
                            self.base_guideline_registry is not None
                            or (self.skill_registry is None and self.base_guideline_registry is None)
                        )
                        and not _static_validation_disabled_by_ablation()
                    ),
                )
                if allow_static_continuation and execution.status != "success":
                    continued = self._continue_static_repair_after_failed_validation(
                        case_path,
                        execution,
                        trace_id=trace_id,
                        seen_plans=[plan],
                        allow_llm_fallback=False,
                        max_rounds=5,
                    )
                    if continued is not None:
                        execution = continued
                last_result = RepairAgentResult(
                    status=execution.status,
                    plan=execution.plan or plan,
                    results=[*feedback_results, *execution.results],
                    diagnostics=execution.diagnostics,
                )

            if last_result.status == "success":
                return last_result

            feedback = _repair_resubmission_feedback_result(
                last_result,
                resubmission=submission,
                budget=budget,
            )
            feedback_results = [*last_result.results, feedback]
            current_artifacts = _execution_artifacts_with_repair_resubmission_feedback(
                current_artifacts,
                feedback,
                resubmission=submission,
                budget=budget,
            )
            if trace_id and self.trace_store:
                self.trace_store.append_tool_call(
                    trace_id,
                    MCPAction(
                        action_id=feedback.action_id,
                        tool_name=feedback.tool_name,
                        arguments={"resubmission": submission, "budget": budget},
                    ),
                    feedback,
                )
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "repair_agent_llm_resubmission_feedback",
                        "resubmission": submission,
                        "resubmission_budget": budget,
                        "status": last_result.status,
                        "diagnostics": feedback.diagnostics,
                    },
                )

        exhausted = {
            "type": "repair_resubmission_budget_exhausted",
            "message": "RepairAgent exhausted its local LLM resubmission budget without a successful repair.",
            "budget": budget,
        }
        if trace_id and self.trace_store:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "repair_agent_llm_resubmission_budget_exhausted",
                    "resubmission_budget": budget,
                    "last_status": last_result.status if last_result is not None else None,
                    "diagnostic": exhausted,
                },
            )
        if last_result is not None:
            return RepairAgentResult(
                status=last_result.status,
                plan=last_result.plan,
                results=last_result.results,
                diagnostics=[*last_result.diagnostics, exhausted],
            )
        return RepairAgentResult(status="skipped", results=feedback_results, diagnostics=[exhausted])

    def _execute_observation_plan(
        self,
        case_path: str,
        plan: RepairPlan,
        *,
        trace_id: str | None,
    ) -> RepairAgentResult:
        results: list[MCPResult] = []
        diagnostics: list[dict[str, Any]] = []
        for index, modification in enumerate(plan.modifications):
            tool_name = str(modification.get("tool_name") or "")
            if tool_name not in OBSERVATION_REPAIR_TOOLS:
                diagnostics.append(
                    {
                        "type": "non_observation_tool_in_observation_plan",
                        "tool_name": tool_name,
                        "index": index,
                    }
                )
                break
            arguments = _resolve_repair_arguments(modification.get("arguments", {}), case_path)
            result = self.dispatcher.dispatch(
                tool_name,
                _mcp_dispatch_arguments(tool_name, {"case_path": case_path, **arguments}),
                trace_id=trace_id,
            )
            results.append(result)
            if result.status != "success":
                diagnostics.extend(result.diagnostics)
                break
        status = "success" if not diagnostics and results and results[-1].status == "success" else "failed"
        if trace_id and self.trace_store:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "repair_agent_observation_plan_finished",
                    "status": status,
                    "tool_names": [result.tool_name for result in results],
                },
            )
        return RepairAgentResult(status=status, plan=plan, results=results, diagnostics=diagnostics)

    def _execute_repair_plan(
        self,
        case_path: str,
        plan: RepairPlan,
        *,
        trace_id: str | None,
        allow_justified_existing_file_rewrite: bool = False,
    ) -> RepairAgentResult:
        results: list[MCPResult] = []
        diagnostics: list[dict[str, Any]] = []
        reference_candidates: list[dict[str, Any]] = []
        touched_fvsolution = False
        fvsolution_guard_ran = False
        for index, modification in enumerate(plan.modifications):
            arguments = _resolve_repair_arguments(modification.get("arguments", {}), case_path)
            if allow_justified_existing_file_rewrite:
                arguments = _with_controlled_existing_file_rewrite_arguments(
                    modification["tool_name"],
                    arguments,
                    plan=plan,
                )
            if _is_blocked_existing_file_rewrite(modification["tool_name"], arguments):
                result = _blocked_existing_file_rewrite_result(
                    index=index,
                    tool_name=modification["tool_name"],
                    arguments=arguments,
                )
                results.append(result)
                diagnostics.extend(result.diagnostics)
                if trace_id and self.trace_store:
                    self.trace_store.append_tool_call(
                        trace_id,
                        MCPAction(
                            action_id=result.action_id,
                            tool_name=result.tool_name,
                            arguments=arguments,
                        ),
                        result,
                    )
                break
            if _modification_touches_fvsolution(modification["tool_name"], arguments):
                touched_fvsolution = True
            bound = _bind_reference_copy_arguments(modification["tool_name"], arguments, reference_candidates)
            if bound is not None:
                result = bound
                results.append(result)
                if trace_id and self.trace_store:
                    self.trace_store.append_tool_call(
                        trace_id,
                        MCPAction(
                            action_id=result.action_id,
                            tool_name=result.tool_name,
                            arguments=arguments,
                        ),
                        result,
                    )
                if result.status != "success":
                    diagnostics.extend(result.diagnostics)
                    break
                continue
            if modification["tool_name"] == "validate_case_static" and touched_fvsolution and not fvsolution_guard_ran:
                guard = _normalize_fvsolution_final_solvers(Path(case_path))
                fvsolution_guard_ran = True
                results.append(guard)
                if trace_id and self.trace_store:
                    self.trace_store.append_tool_call(
                        trace_id,
                        MCPAction(
                            action_id=guard.action_id,
                            tool_name=guard.tool_name,
                            arguments={"case_path": case_path, "relative_path": "system/fvSolution"},
                        ),
                        guard,
                    )
                if guard.status != "success":
                    diagnostics.extend(guard.diagnostics)
                    break
            result = self.dispatcher.dispatch(
                modification["tool_name"],
                _mcp_dispatch_arguments(modification["tool_name"], arguments),
                trace_id=trace_id,
            )
            results.append(result)
            if _is_no_change_numerical_stabilization(modification["tool_name"], result):
                diagnostics.append(
                    {
                        "type": "no_effective_numerical_stabilization",
                        "message": "Bounded numerical stabilization action made no file changes.",
                        "tool_name": modification["tool_name"],
                    }
                )
                break
            if result.status == "success" and modification["tool_name"] == "find_reference_field_file":
                known_reference_files = {
                    str(item.get("reference_file")) for item in reference_candidates if item.get("reference_file")
                }
                reference_candidates.extend(
                    item
                    for item in _reference_candidates_from_result(result)
                    if str(item.get("reference_file")) not in known_reference_files
                )
            if (
                result.status != "success"
                and modification["tool_name"] == "read_openfoam_file"
                and _later_plan_writes_same_file(plan.modifications[index + 1 :], arguments)
            ):
                continue
            if result.status != "success" and modification["tool_name"] != "reconcile_boundary_fields":
                diagnostics.extend(result.diagnostics)
                break
        if not diagnostics and touched_fvsolution and not fvsolution_guard_ran:
            guard = _normalize_fvsolution_final_solvers(Path(case_path))
            results.append(guard)
            if trace_id and self.trace_store:
                self.trace_store.append_tool_call(
                    trace_id,
                    MCPAction(
                        action_id=guard.action_id,
                        tool_name=guard.tool_name,
                        arguments={"case_path": case_path, "relative_path": "system/fvSolution"},
                    ),
                    guard,
                )
            if guard.status != "success":
                diagnostics.extend(guard.diagnostics)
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
        ineffective_continue = _ineffective_continue_to_convergence_diagnostic(plan, results)
        if status == "success" and ineffective_continue is not None:
            status = "failed"
            diagnostics.append(ineffective_continue)
        return RepairAgentResult(status=status, plan=plan, results=results, diagnostics=diagnostics)

    def _plan_from_failure_signatures(
        self,
        signatures: list[FailureSignature],
        *,
        case_path: str,
        execution_artifacts: dict[str, Any] | None = None,
    ) -> RepairPlan:
        modifications: list[dict[str, Any]] = []
        used: list[dict[str, Any]] = []
        for signature in signatures:
            if signature.error_type == "missing_fa_mesh":
                repair = _repair_missing_fa_mesh(execution_artifacts=execution_artifacts)
            elif signature.error_type == "missing_fvsolution_entry":
                repair = _repair_missing_fvsolution_entry(
                    case_path,
                    signature,
                    execution_artifacts=execution_artifacts,
                )
            elif signature.error_type == "missing_fvschemes_entry":
                repair = _repair_missing_fvschemes_entry(case_path, signature)
            elif signature.error_type == "include_file_missing":
                repair = _repair_missing_include_file(case_path, signature)
            elif signature.error_type == "function_object_sample_cell_missing":
                repair = _repair_function_object_sample_cell_missing(case_path, signature)
            elif signature.error_type == "invalid_patch_field_type":
                repair = _repair_invalid_patch_field_type(case_path, signature)
            elif signature.error_type == "dictionary_entry_expected_primitive":
                repair = _repair_dictionary_entry_expected_primitive(case_path, signature)
            elif signature.error_type == "missing_dictionary_entry":
                repair = _repair_missing_dictionary_entry(case_path, signature)
            elif signature.error_type == "dictionary_invalid_file_name_expansion":
                repair = _repair_dictionary_invalid_file_name_expansion(case_path, signature)
            elif signature.error_type == "invalid_preconditioner_type":
                repair = _repair_invalid_preconditioner_type(signature)
            else:
                repair = None
            if repair:
                if isinstance(repair, list):
                    modifications.extend(repair)
                else:
                    modifications.append(repair)
                used.append(signature.model_dump(mode="json"))

        if modifications:
            if not any(item.get("tool_name") == "validate_case_static" for item in modifications):
                modifications.append(
                    {
                        "operation": "mcp_tool",
                        "tool_name": "validate_case_static",
                        "arguments": {},
                    }
                )
            return RepairPlan(
                diagnosis="Execution log contains supported missing OpenFOAM dictionary entries or utility-generated artifacts; repair them conservatively.",
                skill_usage={"agent": "RepairAgent", "strategy": "execution_log_signature_repair", "signatures": used},
                modifications=modifications,
            )
        return RepairPlan(
            diagnosis="No supported deterministic repair was found for the current execution failure signatures.",
            skill_usage={
                "agent": "RepairAgent",
                "signatures": [item.model_dump(mode="json") for item in signatures],
            },
        )


def _plan_from_external_repair_evidence(artifacts: dict[str, Any]) -> RepairPlan:
    external = artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return RepairPlan(
            diagnosis="No external repair evidence was available.",
            skill_usage={"agent": "RepairAgent", "strategy": "external_repair_evidence"},
        )
    memory = external.get("repair_memory")
    if _repair_memory_blocks_external_plan(memory):
        return RepairPlan(
            diagnosis=(
                "Repair memory indicates repeated rollback or unchanged failure; skip deterministic "
                "external numerical actions and require a changed strategy."
            ),
            skill_usage={
                "agent": "RepairAgent",
                "strategy": "external_repair_evidence_blocked_by_repair_memory",
            },
        )
    diagnostic = external.get("numerical_stability_diagnostic")
    if not isinstance(diagnostic, dict):
        return RepairPlan(
            diagnosis="No numerical-stability repair recommendation was available.",
            skill_usage={"agent": "RepairAgent", "strategy": "external_repair_evidence"},
        )
    actions = diagnostic.get("recommended_mcp_actions")
    if not isinstance(actions, list):
        actions = []
    modifications: list[dict[str, Any]] = []
    dropped_actions: list[str] = []
    for action in actions:
        if not isinstance(action, dict):
            continue
        tool_name = str(action.get("tool_name") or "")
        if tool_name not in {
            "patch_dictionary_entry",
            "initialize_bounded_thermo_startup_fields",
            "initialize_positive_thermo_internal_energy",
            "set_simple_numerical_stabilization",
            "set_limited_nonorthogonal_schemes",
            "set_internal_field_from_boundary_value",
            "set_limit_temperature_startup_guard",
            "set_limit_velocity_startup_guard",
            "apply_komega_sst_rans_template",
            "set_pressure_solver_fallback",
            "set_field_relaxation_factors",
            "raise_field_relaxation_factors",
            "set_transport_solver_fallback",
        }:
            continue
        if not _external_action_is_safe_deterministic(action):
            dropped_actions.append(tool_name)
            continue
        arguments = action.get("arguments") if isinstance(action.get("arguments"), dict) else {}
        allowed_arguments_by_tool = {
            "patch_dictionary_entry": ("relative_path", "key", "value"),
            "initialize_bounded_thermo_startup_fields": (
                "pressure_floor",
                "temperature_floor",
                "minimum_energy",
                "create_missing_energy",
            ),
            "initialize_positive_thermo_internal_energy": ("minimum_energy",),
            "set_simple_numerical_stabilization": (
                "p_relaxation",
                "equation_relaxation",
                "n_non_orthogonal_correctors",
            ),
            "set_field_relaxation_factors": ("field_relaxations", "equation_relaxations", "mirror_blocks"),
            "raise_field_relaxation_factors": ("field_relaxations", "equation_relaxations", "mirror_blocks"),
            "set_transport_solver_fallback": ("fields", "tolerance", "rel_tol"),
            "set_internal_field_from_boundary_value": (
                "field_name",
                "patch_name",
                "value_key",
                "allow_zero_value",
            ),
            "set_pressure_solver_fallback": ("include_dilu_pressure", "matrix_type"),
            "set_limit_temperature_startup_guard": ("min_temperature", "max_temperature"),
            "set_limit_velocity_startup_guard": ("max_velocity",),
            "apply_komega_sst_rans_template": ("omega_value", "conservative_startup"),
            "set_limited_nonorthogonal_schemes": (
                "limiter",
                "upwind_velocity",
                "upwind_turbulence",
                "upwind_compressible",
            ),
        }
        allowed_arguments = allowed_arguments_by_tool.get(tool_name, ())
        modifications.append(
            {
                "operation": "mcp_tool",
                "tool_name": tool_name,
                "arguments": {
                    key: arguments[key]
                    for key in allowed_arguments
                    if key in arguments
                },
            }
        )
    if modifications and not any(item.get("tool_name") == "validate_case_static" for item in modifications):
        modifications.append({"operation": "mcp_tool", "tool_name": "validate_case_static", "arguments": {}})
    return RepairPlan(
        diagnosis=str(
            diagnostic.get("summary")
            or "Apply bounded numerical-stability MCP actions recommended by the diagnostic agent."
        ),
        skill_usage={
            "agent": "RepairAgent",
            "strategy": "external_numerical_stability_recommendation",
            "diagnostic_status": diagnostic.get("status"),
            "dropped_non_deterministic_actions": dropped_actions,
        },
        modifications=modifications,
    )


def _postprocess_scheme_trend_repair_skill_from_evidence(
    artifacts: dict[str, Any],
) -> tuple[Skill, FailureSignature] | None:
    signature = _postprocess_scheme_trend_signature_from_evidence(artifacts)
    if signature is None:
        return None
    return _postprocess_cp_scheme_trend_repair_skill(), signature


def _postprocess_cp_scheme_trend_repair_skill() -> Skill:
    div_body = "\n".join(
        [
            "default none;",
            "div(phi,U) bounded Gauss linearUpwind grad(U);",
            "div(phi,nuTilda) bounded Gauss linearUpwind grad(nuTilda);",
            "div((nuEff*dev2(T(grad(U))))) Gauss linear;",
        ]
    )
    return Skill(
        skill_id=POSTPROCESS_CP_SCHEME_TREND_REPAIR_SKILL_ID,
        skill_type="repair",
        intent=(
            "Cp reference error has stalled while fvSchemes still uses first-order upwind for U and SA "
            "nuTilda transport; strictly replace divSchemes with bounded linearUpwind entries and remove "
            "stale inactive k/epsilon transport entries."
        ),
        retrieval_keys={
            "scope_level": "case_pattern",
            "error_types": ["postprocess_cp_scheme_trend_stalled"],
            "solvers": ["simpleFoam"],
            "files": ["system/fvSchemes"],
            "target_entries": ["divSchemes/div(phi,U)", "divSchemes/div(phi,nuTilda)"],
            "fields": ["U", "nuTilda"],
            "physics_tags": ["incompressible", "SpalartAllmaras"],
            "task_tags": ["postprocess_feedback", "cp_reference", "scheme_accuracy"],
            "hard_filters": {
                "require_file_overlap": True,
                "require_target_entry_overlap": True,
                "require_solver_overlap": True,
            },
        },
        policy={
            "skill_mode": "macro_tool_plan",
            "required_error_types": ["postprocess_cp_scheme_trend_stalled"],
            "allowed_tools": ["patch_dictionary_block", "validate_case_static"],
            "required_evidence": [
                "postprocess_trend_review.status=stalled",
                "quantity=Cp",
                "div(phi,U)=upwind",
                "div(phi,nuTilda)=upwind",
            ],
            "risk": {
                "level": "medium",
                "mutation_type": "numerical_scheme_accuracy_repair",
                "can_modify_case": True,
                "requires_llm_confirmation": False,
            },
        },
        tool_plan=[
            MCPAction(
                action_id="replace-divschemes-linearupwind",
                tool_name="patch_dictionary_block",
                arguments={
                    "case_path": "${case_path}",
                    "relative_path": "system/fvSchemes",
                    "block_name": "divSchemes",
                    "block_body": div_body,
                    "replace_block": True,
                },
            ),
            MCPAction(
                action_id="validate",
                tool_name="validate_case_static",
                arguments={"case_path": "${case_path}"},
            ),
        ],
    )


def _postprocess_scheme_trend_signature_from_evidence(
    artifacts: dict[str, Any],
) -> FailureSignature | None:
    external = artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return None
    memory = external.get("repair_memory")
    if _repair_memory_blocks_external_plan(memory):
        return None
    if not _external_solver_is_simplefoam(artifacts, external):
        return None
    feedback = external.get("postprocess_quality_feedback")
    if not isinstance(feedback, dict):
        return None
    convergence = feedback.get("convergence_assessment")
    if not isinstance(convergence, dict):
        return None
    trend = convergence.get("postprocess_trend_review")
    schemes = convergence.get("fv_schemes_accuracy")
    if not isinstance(trend, dict) or not isinstance(schemes, dict):
        return None
    if str(trend.get("status") or "").strip().lower() != "stalled":
        return None
    quantity = str(trend.get("quantity") or "").strip().lower()
    if quantity and quantity != "cp":
        return None
    paired_points = _safe_int_argument(trend.get("paired_points"))
    if paired_points is not None and paired_points < 8:
        return None
    missing = {str(item) for item in schemes.get("linear_upwind_missing") or []}
    upwind_entries = {str(item) for item in schemes.get("upwind_entries") or []}
    div_u = str(schemes.get("div(phi,U)") or "")
    div_nutilda = str(schemes.get("div(phi,nuTilda)") or "")
    has_u_low_order = "div(phi,U)" in missing or "div(phi,U)" in upwind_entries or "upwind" in div_u.lower()
    has_sa_low_order = (
        "div(phi,nuTilda)" in missing
        or "div(phi,nuTilda)" in upwind_entries
        or "upwind" in div_nutilda.lower()
    )
    if not has_u_low_order or not has_sa_low_order:
        return None
    return FailureSignature(
        error_type="postprocess_cp_scheme_trend_stalled",
        solver="simpleFoam",
        mentioned_files=["system/fvSchemes"],
        log_patterns=[
            "postprocess_trend_review.status=stalled",
            "quantity=Cp",
            "div(phi,U)=upwind",
            "div(phi,nuTilda)=upwind",
        ],
        physics_tags=["incompressible", "SpalartAllmaras"],
        evidence={
            "source": "external_repair_evidence.postprocess_quality_feedback",
            "quantity": trend.get("quantity"),
            "series_id": trend.get("series_id"),
            "previous_value": trend.get("previous_value"),
            "latest_value": trend.get("latest_value"),
            "relative_improvement": trend.get("relative_improvement"),
            "paired_points": trend.get("paired_points"),
            "target_entries": ["divSchemes/div(phi,U)", "divSchemes/div(phi,nuTilda)"],
            "dictionary_path": "system/fvSchemes/divSchemes",
            "linear_upwind_missing": sorted(missing),
            "upwind_entries": sorted(upwind_entries),
            "div(phi,U)": div_u,
            "div(phi,nuTilda)": div_nutilda,
            "stale_turbulence_entries": schemes.get("stale_turbulence_entries") or [],
            "required_evidence": [
                "postprocess_trend_review.status=stalled",
                "quantity=Cp",
                "div(phi,U)=upwind",
                "div(phi,nuTilda)=upwind",
            ],
        },
    )


def _external_solver_is_simplefoam(artifacts: dict[str, Any], external: dict[str, Any]) -> bool:
    solver = str(artifacts.get("solver") or "").strip().lower()
    if solver == "simplefoam":
        return True
    intent = external.get("case_intent")
    if not isinstance(intent, dict):
        return False
    candidates = [
        intent.get("solver_hint"),
        intent.get("solver"),
        intent.get("requested_solver"),
    ]
    physics = intent.get("physics") if isinstance(intent.get("physics"), dict) else {}
    candidates.extend([physics.get("solver"), physics.get("solver_hint")])
    return any(str(item or "").strip().lower() == "simplefoam" for item in candidates)


def _external_action_is_safe_deterministic(action: dict[str, Any]) -> bool:
    tool_name = str(action.get("tool_name") or "")
    arguments = action.get("arguments") if isinstance(action.get("arguments"), dict) else {}
    evidence = action.get("evidence") if isinstance(action.get("evidence"), dict) else {}
    if tool_name == "set_simple_numerical_stabilization":
        return _safe_simple_stabilization_arguments(arguments) and _has_numerical_stabilization_evidence(evidence)
    if tool_name == "initialize_bounded_thermo_startup_fields":
        return _has_bounded_thermo_startup_evidence(evidence)
    if tool_name == "initialize_positive_thermo_internal_energy":
        return _has_positive_thermo_initialization_evidence(evidence)
    if tool_name == "set_field_relaxation_factors":
        return _safe_field_relaxation_arguments(arguments) and _has_numerical_stabilization_evidence(evidence)
    if tool_name == "raise_field_relaxation_factors":
        return _safe_raise_field_relaxation_arguments(arguments) and _has_slow_convergence_relaxation_evidence(evidence)
    if tool_name == "set_transport_solver_fallback":
        return _safe_transport_solver_fallback_arguments(arguments) and (
            bool(evidence.get("transport_smooth_solver_blocks"))
            or bool(evidence.get("high_iteration_transport_fields"))
            or bool(evidence.get("has_fpe"))
        )
    if tool_name == "set_limited_nonorthogonal_schemes":
        return _safe_limited_nonorthogonal_arguments(arguments) and _has_limited_scheme_evidence(evidence)
    if tool_name == "set_pressure_solver_fallback":
        return bool(evidence.get("pressure_linear_solver_fpe_stack")) or (
            str(evidence.get("matrix_type") or "").lower() == "symmetric"
            and str(evidence.get("invalid_preconditioner") or "") == "DILU"
        ) or (
            str(evidence.get("matrix_type") or "").lower() == "asymmetric"
            and bool(evidence.get("pressure_gamg_blocks"))
        )
    if tool_name == "set_limit_velocity_startup_guard":
        max_velocity = _safe_float_argument(arguments.get("max_velocity"))
        return (
            (max_velocity is None or 1.0 <= max_velocity <= 5000.0)
            and _has_numerical_stabilization_evidence(evidence)
            and (
                bool(evidence.get("has_fpe"))
                or evidence.get("max_pressure_control_pmax") is not None
                or evidence.get("max_velocity_guard") is not None
            )
        )
    if tool_name != "set_internal_field_from_boundary_value":
        return False
    if not str(arguments.get("field_name") or "").strip() or not str(arguments.get("patch_name") or "").strip():
        return False
    return str(evidence.get("risk_type") or "") in {
        "inlet_velocity_initial_jump",
        "velocity_internal_field_exceeds_zero_boundary_values",
    }


def _safe_simple_stabilization_arguments(arguments: dict[str, Any]) -> bool:
    p_relaxation = _safe_float_argument(arguments.get("p_relaxation"))
    equation_relaxation = _safe_float_argument(arguments.get("equation_relaxation"))
    n_non_orthogonal = _safe_int_argument(arguments.get("n_non_orthogonal_correctors"))
    if p_relaxation is not None and not 0.05 <= p_relaxation <= 0.3:
        return False
    if equation_relaxation is not None and not 0.2 <= equation_relaxation <= 0.7:
        return False
    if n_non_orthogonal is not None and not 1 <= n_non_orthogonal <= 4:
        return False
    return True


def _has_positive_thermo_initialization_evidence(evidence: dict[str, Any]) -> bool:
    if evidence.get("recommended_tool") == "initialize_positive_thermo_internal_energy":
        return True
    current_min = _safe_float_argument(evidence.get("current_min_energy"))
    if current_min is not None and current_min <= 0:
        return True
    return str(evidence.get("reason") or "").lower().find("non-positive 0/e") >= 0


def _has_bounded_thermo_startup_evidence(evidence: dict[str, Any]) -> bool:
    if evidence.get("recommended_tool") == "initialize_bounded_thermo_startup_fields":
        return True
    reasons = " ".join(str(item) for item in evidence.get("reason_types") or [])
    reason = f"{evidence.get('reason') or ''} {reasons}".lower()
    return any(
        token in reason
        for token in (
            "absolute_pressure_nonpositive",
            "thermophysical_temperature_nonpositive",
            "non-positive 0/p",
            "non-positive 0/t",
        )
    )


def _safe_field_relaxation_arguments(arguments: dict[str, Any]) -> bool:
    field_relaxations = arguments.get("field_relaxations")
    equation_relaxations = arguments.get("equation_relaxations")
    if field_relaxations is not None and not _relaxation_map_in_bounds(field_relaxations, low=0.001, high=0.3):
        return False
    if equation_relaxations is not None and not _relaxation_map_in_bounds(equation_relaxations, low=0.001, high=0.7):
        return False
    mirror_blocks = arguments.get("mirror_blocks")
    if mirror_blocks is not None and not (
        isinstance(mirror_blocks, list)
        and all(re.fullmatch(r"relaxationFactors(?:-[A-Za-z_][\w.\-]*)?", str(item)) for item in mirror_blocks)
    ):
        return False
    return field_relaxations is not None or equation_relaxations is not None


def _safe_raise_field_relaxation_arguments(arguments: dict[str, Any]) -> bool:
    field_relaxations = arguments.get("field_relaxations")
    equation_relaxations = arguments.get("equation_relaxations")
    if field_relaxations is not None and not _relaxation_map_in_bounds(field_relaxations, low=0.05, high=0.5):
        return False
    if equation_relaxations is not None and not _relaxation_map_in_bounds(equation_relaxations, low=0.2, high=0.8):
        return False
    mirror_blocks = arguments.get("mirror_blocks")
    if mirror_blocks is not None and not (
        isinstance(mirror_blocks, list)
        and all(re.fullmatch(r"relaxationFactors(?:-[A-Za-z_][\w.\-]*)?", str(item)) for item in mirror_blocks)
    ):
        return False
    return field_relaxations is not None or equation_relaxations is not None


def _relaxation_map_in_bounds(value: Any, *, low: float, high: float) -> bool:
    if not isinstance(value, dict):
        return False
    for key, raw in value.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", str(key)):
            return False
        number = _safe_float_argument(raw)
        if number is None or not low <= number <= high:
            return False
    return True


def _safe_transport_solver_fallback_arguments(arguments: dict[str, Any]) -> bool:
    fields = arguments.get("fields")
    if fields is not None and not (
        isinstance(fields, list)
        and all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", str(item)) for item in fields)
    ):
        return False
    tolerance = _safe_float_argument(arguments.get("tolerance"))
    if tolerance is not None and not 1e-12 <= tolerance <= 1e-2:
        return False
    rel_tol = _safe_float_argument(arguments.get("rel_tol"))
    if rel_tol is not None and not 0.0 <= rel_tol <= 0.2:
        return False
    return True


def _safe_limited_nonorthogonal_arguments(arguments: dict[str, Any]) -> bool:
    limiter = _safe_float_argument(arguments.get("limiter"))
    if limiter is not None and not 0.0 <= limiter <= 1.0:
        return False
    for key in ("upwind_velocity", "upwind_turbulence", "upwind_compressible"):
        value = arguments.get(key)
        if value is not None and not isinstance(value, bool):
            return False
    return True


def _has_numerical_stabilization_evidence(evidence: dict[str, Any]) -> bool:
    risk_flags = [str(item) for item in evidence.get("mesh_risk_flags") or []]
    return (
        bool(evidence.get("has_fpe"))
        or bool(evidence.get("pressure_runaway_fpe"))
        or bool(evidence.get("turbulence_bounding_fpe"))
        or "high_non_orthogonality" in risk_flags
        or _safe_float_argument(evidence.get("max_pressure_control_pmax")) is not None
        or _safe_int_argument(evidence.get("max_iterations")) is not None
    )


def _has_slow_convergence_relaxation_evidence(evidence: dict[str, Any]) -> bool:
    text_parts = [
        evidence.get("reason"),
        evidence.get("summary"),
        evidence.get("diagnostic_summary"),
        evidence.get("recommended_action"),
    ]
    for key in ("reason_types", "log_patterns", "task_tags", "physics_tags"):
        values = evidence.get(key)
        if isinstance(values, list):
            text_parts.extend(values)
    text = " ".join(str(item) for item in text_parts if item is not None).lower()
    return any(
        marker in text
        for marker in (
            "slow convergence",
            "slow_convergence",
            "over-conservative",
            "over conservative",
            "convergence floor",
            "residuals plateau",
            "residuals are stalled",
            "not_converged",
            "stabilize_numerics",
        )
    )


def _has_limited_scheme_evidence(evidence: dict[str, Any]) -> bool:
    risk_flags = [str(item) for item in evidence.get("mesh_risk_flags") or []]
    return (
        "high_non_orthogonality" in risk_flags
        or _safe_float_argument(evidence.get("max_non_orthogonality")) is not None
        or _safe_float_argument(evidence.get("max_pressure_control_pmax")) is not None
        or _safe_float_argument(evidence.get("max_continuity_error")) is not None
        or bool(evidence.get("turbulence_bounding_fields"))
        or bool(evidence.get("aggressive_turbulence_div_schemes"))
    )


def _safe_float_argument(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_int_argument(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _limit_plan_by_repair_memory(
    plan: RepairPlan,
    execution_artifacts: dict[str, Any] | None,
) -> tuple[RepairPlan, dict[str, Any] | None]:
    constraints = _repair_memory_constraints(execution_artifacts)
    if not constraints:
        return plan, None
    allowed_files = [str(item).replace("\\", "/").strip("/") for item in constraints.get("allowed_files") or [] if item]
    if not allowed_files:
        return plan, None
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for modification in plan.modifications:
        if _modification_allowed_by_repair_memory(modification, allowed_files):
            kept.append(modification)
        else:
            dropped.append(modification)
    if not dropped:
        return plan, None
    limited_plan = RepairPlan(
        diagnosis=(
            f"{plan.diagnosis}\n\nRepair memory limited this plan after repeated regressions; "
            "only modifications targeting the current implicated file set were retained."
        ),
        skill_usage={
            **plan.skill_usage,
            "repair_memory_limited_plan": True,
            "repair_memory_limit_reason": constraints.get("reason"),
            "allowed_files": allowed_files,
            "dropped_modification_count": len(dropped),
        },
        modifications=kept,
        validation_steps=plan.validation_steps,
    )
    event = {
        "type": "repair_agent_plan_limited_by_memory",
        "reason": constraints.get("reason"),
        "allowed_files": allowed_files,
        "kept_count": len(kept),
        "dropped_count": len(dropped),
        "dropped_tools": [str(item.get("tool_name") or "") for item in dropped if isinstance(item, dict)],
    }
    return limited_plan, event


def _repair_memory_constraints(execution_artifacts: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(execution_artifacts, dict):
        return None
    external = execution_artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return None
    memory = external.get("repair_memory")
    if not isinstance(memory, dict):
        return None
    constraints = memory.get("repair_constraints")
    if not isinstance(constraints, dict):
        return None
    if constraints.get("mode") != "limited_after_repeated_regression":
        return None
    return constraints


def _modification_allowed_by_repair_memory(modification: dict[str, Any], allowed_files: list[str]) -> bool:
    if not isinstance(modification, dict):
        return False
    tool_name = str(modification.get("tool_name") or "")
    if tool_name in {"validate_case_static", "read_openfoam_file", "inspect_openfoam_case"}:
        return True
    target_files = _modification_target_files(modification)
    if not target_files:
        return False
    return any(_file_matches_allowed(target, allowed_files) for target in target_files)


def _modification_target_files(modification: dict[str, Any]) -> set[str]:
    arguments = modification.get("arguments") if isinstance(modification.get("arguments"), dict) else {}
    targets: set[str] = set()
    for key in ("relative_path", "field_relative_path", "target_relative_path", "target_file", "file", "path"):
        value = str(arguments.get(key) or "").replace("\\", "/").strip("/")
        if value:
            targets.add(value)
    field_name = str(arguments.get("field_name") or "").strip()
    if field_name:
        location = str(arguments.get("location") or "0").strip("/") or "0"
        targets.add(f"{location}/{field_name}")
    field_names = arguments.get("field_names")
    if isinstance(field_names, list):
        location = str(arguments.get("location") or "0").strip("/") or "0"
        targets.update(f"{location}/{str(item).strip()}" for item in field_names if str(item).strip())
    files = arguments.get("files")
    if isinstance(files, list):
        targets.update(str(item).replace("\\", "/").strip("/") for item in files if str(item).strip())
    tool_name = str(modification.get("tool_name") or "")
    if tool_name in {
        "normalize_rhosimplefoam_pressure_controls",
        "set_pressure_solver_fallback",
        "set_field_relaxation_factors",
        "raise_field_relaxation_factors",
        "set_transport_solver_fallback",
    }:
        targets.add("system/fvSolution")
    elif tool_name == "set_limit_velocity_startup_guard":
        targets.add("constant/fvOptions")
    elif tool_name == "set_simple_numerical_stabilization":
        targets.update({"system/fvSolution", "system/fvSchemes"})
    elif tool_name == "set_limited_nonorthogonal_schemes":
        targets.add("system/fvSchemes")
    return {target for target in targets if target}


def _file_matches_allowed(target: str, allowed_files: list[str]) -> bool:
    normalized = target.replace("\\", "/").strip("/")
    for allowed in allowed_files:
        candidate = allowed.replace("\\", "/").strip("/")
        if normalized == candidate or normalized.endswith(f"/{candidate}") or candidate.endswith(f"/{normalized}"):
            return True
    return False


def _static_execution_artifacts(external_repair_evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    artifacts: dict[str, Any] = {"status": "static_validation_failed"}
    if external_repair_evidence:
        artifacts["external_repair_evidence"] = dict(external_repair_evidence)
    return artifacts


def _repair_resubmission_feedback_result(
    result: RepairAgentResult,
    *,
    resubmission: int,
    budget: int,
) -> MCPResult:
    failed_tools = [
        {
            "tool_name": item.tool_name,
            "status": item.status,
            "diagnostics": item.diagnostics[:6],
            "artifacts": {
                key: value
                for key, value in item.artifacts.items()
                if key in {"findings", "changed", "target_path", "relative_path", "missing_fields", "summary"}
            },
        }
        for item in result.results
        if item.status != "success"
    ][-4:]
    diagnostics = result.diagnostics or [
        {
            "type": "repair_submission_failed",
            "message": "Repair submission did not produce a successful executable case modification.",
        }
    ]
    return MCPResult(
        action_id=f"repair_resubmission_feedback:{resubmission}",
        tool_name="repair_resubmission_feedback",
        status="failed",
        artifacts={
            "resubmission": resubmission,
            "budget": budget,
            "remaining": max(0, budget - resubmission),
            "previous_plan_diagnosis": result.plan.diagnosis if result.plan else None,
            "previous_plan_tools": [
                item.get("tool_name")
                for item in (result.plan.modifications if result.plan else [])
                if isinstance(item, dict)
            ],
            "failed_tools": failed_tools,
        },
        diagnostics=[
            {
                "type": "repair_resubmission_required",
                "message": (
                    "The previous repair submission failed before the next solver run. "
                    "Use the failed tool diagnostics and submit a different concrete edit plan."
                ),
                "resubmission": resubmission,
                "budget": budget,
                "remaining": max(0, budget - resubmission),
            },
            *diagnostics[:8],
        ],
    )


def _execution_artifacts_with_repair_resubmission_feedback(
    artifacts: dict[str, Any],
    feedback: MCPResult,
    *,
    resubmission: int,
    budget: int,
) -> dict[str, Any]:
    updated = dict(artifacts or {})
    external = dict(updated.get("external_repair_evidence") or {})
    previous = list(external.get("repair_resubmission_feedback") or [])
    previous.append(
        {
            "resubmission": resubmission,
            "budget": budget,
            "remaining": max(0, budget - resubmission),
            "diagnostics": feedback.diagnostics[:8],
            "artifacts": feedback.artifacts,
        }
    )
    external["repair_resubmission_feedback"] = previous[-5:]
    updated["external_repair_evidence"] = external
    return updated


def _summarize_external_repair_memory(artifacts: dict[str, Any]) -> dict[str, Any] | None:
    external = artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return None
    memory = external.get("repair_memory")
    if not isinstance(memory, dict):
        return None
    recommendation = memory.get("recommendation") if isinstance(memory.get("recommendation"), dict) else {}
    return {
        "current_attempt": memory.get("current_attempt"),
        "best_attempt": (memory.get("best_attempt") or {}).get("attempt")
        if isinstance(memory.get("best_attempt"), dict)
        else None,
        "rollback_count": memory.get("rollback_count"),
        "ineffective_count": memory.get("ineffective_count"),
        "recommendation": {
            "action": recommendation.get("action"),
            "reason": recommendation.get("reason"),
        },
    }


def _repair_memory_blocks_external_plan(memory: Any) -> bool:
    if not isinstance(memory, dict):
        return False
    rollback_count = int(memory.get("rollback_count") or 0)
    ineffective_count = int(memory.get("ineffective_count") or 0)
    recommendation = memory.get("recommendation") if isinstance(memory.get("recommendation"), dict) else {}
    action = str(recommendation.get("action") or "")
    if rollback_count >= 3 or ineffective_count >= 4:
        return True
    return action in {"rollback_to_best", "change_strategy"} and ineffective_count >= 3


def _has_external_numerical_repair_recommendation(artifacts: dict[str, Any]) -> bool:
    external = artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return False
    diagnostic = external.get("numerical_stability_diagnostic")
    if not isinstance(diagnostic, dict):
        return False
    actions = diagnostic.get("recommended_mcp_actions")
    if not isinstance(actions, list):
        return False
    return any(
        isinstance(action, dict)
        and str(action.get("tool_name") or "")
        in {
            "set_simple_numerical_stabilization",
            "set_limited_nonorthogonal_schemes",
            "set_internal_field_from_boundary_value",
            "set_pressure_solver_fallback",
            "set_field_relaxation_factors",
            "raise_field_relaxation_factors",
            "set_transport_solver_fallback",
        }
        for action in actions
    )


def _is_no_change_numerical_stabilization(tool_name: str, result: MCPResult) -> bool:
    if tool_name not in {
        "set_simple_numerical_stabilization",
        "set_limited_nonorthogonal_schemes",
        "set_internal_field_from_boundary_value",
        "set_pressure_solver_fallback",
        "set_field_relaxation_factors",
        "raise_field_relaxation_factors",
        "set_transport_solver_fallback",
    }:
        return False
    if result.status != "success":
        return False
    if any(item.get("type") == "no_change" for item in result.diagnostics):
        return True
    changed_count = result.artifacts.get("changed_count")
    return changed_count == 0


def _macro_execution_has_no_effective_numerical_stabilization(results: list[MCPResult]) -> bool:
    numerical_results = [
        result
        for result in results
        if result.tool_name
        in {
            "set_simple_numerical_stabilization",
            "set_limited_nonorthogonal_schemes",
            "set_internal_field_from_boundary_value",
            "set_pressure_solver_fallback",
            "set_field_relaxation_factors",
            "raise_field_relaxation_factors",
            "set_transport_solver_fallback",
        }
    ]
    if not numerical_results:
        return False
    return all(_is_no_change_numerical_stabilization(result.tool_name, result) for result in numerical_results)


def _macro_static_failure_is_baseline_only(results: list[MCPResult], baseline_validation: MCPResult | None) -> bool:
    if not _results_modified_case(results):
        return False
    final_validation = next(
        (result for result in reversed(results) if result.tool_name == "validate_case_static"),
        None,
    )
    if final_validation is None or final_validation.status == "success":
        return False
    baseline_keys = _fatal_static_finding_keys(baseline_validation)
    if not baseline_keys:
        return False
    final_keys = _fatal_static_finding_keys(final_validation)
    return bool(final_keys) and final_keys <= baseline_keys


def _fatal_static_finding_keys(result: MCPResult | None) -> set[tuple[str, str, str]]:
    if result is None:
        return set()
    raw_findings = result.artifacts.get("findings") if isinstance(result.artifacts, dict) else None
    if not isinstance(raw_findings, list):
        raw_findings = result.diagnostics
    keys: set[tuple[str, str, str]] = set()
    for item in raw_findings or []:
        finding = item if isinstance(item, dict) else getattr(item, "model_dump", lambda **_: {})()
        if finding.get("severity") != "fatal":
            continue
        keys.add(
            (
                str(finding.get("type") or ""),
                str(finding.get("file") or ""),
                str(finding.get("location") or ""),
            )
        )
    return keys


def _plan_modification_key(plan: RepairPlan) -> str:
    return repr(
        [
            (
                item.get("tool_name"),
                tuple(sorted((item.get("arguments") or {}).items())),
            )
            for item in plan.modifications
        ]
    )


def _failure_signatures_from_external_repair_evidence(
    artifacts: dict[str, Any],
    *,
    solver: str | None,
) -> list[FailureSignature]:
    external = artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return []
    signatures = _postprocess_failure_signatures_from_external_repair_evidence(external, solver=solver)
    convergence_signature = _solver_convergence_failure_signature_from_external_repair_evidence(
        artifacts,
        external,
        solver=solver,
    )
    if convergence_signature is not None:
        signatures.append(convergence_signature)
    diagnostic = external.get("numerical_stability_diagnostic")
    if not isinstance(diagnostic, dict):
        return signatures
    actions = diagnostic.get("recommended_mcp_actions")
    if not isinstance(actions, list):
        return signatures
    tool_names = {
        str(action.get("tool_name") or "")
        for action in actions
        if isinstance(action, dict)
    }
    if not tool_names & {
        "set_simple_numerical_stabilization",
        "set_limited_nonorthogonal_schemes",
        "set_internal_field_from_boundary_value",
        "set_pressure_solver_fallback",
        "set_field_relaxation_factors",
        "raise_field_relaxation_factors",
        "set_transport_solver_fallback",
    }:
        return signatures
    mesh_quality = diagnostic.get("mesh_quality") if isinstance(diagnostic.get("mesh_quality"), dict) else {}
    action_evidence = [
        action.get("evidence")
        for action in actions
        if isinstance(action, dict) and isinstance(action.get("evidence"), dict)
    ]
    metrics = mesh_quality.get("metrics") if isinstance(mesh_quality.get("metrics"), dict) else {}
    max_non_orthogonality = metrics.get("max_non_orthogonality") if isinstance(metrics, dict) else None
    risk_flags = mesh_quality.get("risk_flags") if isinstance(mesh_quality.get("risk_flags"), list) else []
    internal_field_actions = [
        action
        for action in actions
        if isinstance(action, dict) and action.get("tool_name") == "set_internal_field_from_boundary_value"
    ]
    pressure_solver_actions = [
        action
        for action in actions
        if isinstance(action, dict) and action.get("tool_name") == "set_pressure_solver_fallback"
    ]
    mesh_conditions = ["severe_non_orthogonality"] if not internal_field_actions else []
    if max_non_orthogonality is not None:
        mesh_conditions.append(f"checkMesh:max_non_orthogonality={max_non_orthogonality}")
    target_entries = [
        "SIMPLE/nNonOrthogonalCorrectors",
        "relaxationFactors/fields/p",
        "relaxationFactors/equations/(U|k|omega)",
        "laplacianSchemes/default",
        "snGradSchemes/default",
    ]
    mentioned_files = [
        "system/fvSolution",
        "system/fvSchemes",
        "constant/polyMesh/boundary",
    ]
    if internal_field_actions:
        for action in internal_field_actions:
            arguments = action.get("arguments") if isinstance(action.get("arguments"), dict) else {}
            field_name = str(arguments.get("field_name") or "U")
            mentioned_files.append(f"0/{field_name}")
            target_entries.append(f"0/{field_name}/internalField")
    if pressure_solver_actions:
        target_entries.append("solvers/(p|rho)")
    evidence = {
        "source": "external_repair_evidence",
        "diagnostic_status": diagnostic.get("status"),
        "summary": diagnostic.get("summary"),
        "recommended_mcp_actions": actions,
        "recommended_action_evidence": action_evidence,
        "mesh_quality": mesh_quality,
        "target_entries": target_entries,
        "mesh_features": risk_flags or ["high_non_orthogonality"],
        "mesh_conditions": mesh_conditions,
        "task_tags": ["numerical_stabilization", "startup_field_initialization"]
        if internal_field_actions
        else ["numerical_stabilization", "pressure_solver_fallback"]
        if pressure_solver_actions
        else ["numerical_stabilization"],
    }
    signatures.append(
        FailureSignature(
            error_type="numerical_instability",
            solver=solver,
            mentioned_files=sorted(set(mentioned_files)),
            log_patterns=[
                "floating point exception",
                "continuity error explosion",
                "high_non_orthogonality",
                "severe_non_orthogonality",
            ],
            evidence=evidence,
        )
    )
    return signatures


def _solver_convergence_failure_signature_from_external_repair_evidence(
    artifacts: dict[str, Any],
    external: dict[str, Any],
    *,
    solver: str | None,
) -> FailureSignature | None:
    feedback = external.get("solver_convergence_feedback")
    if not isinstance(feedback, dict):
        feedback = {}
    assessment = feedback.get("convergence_assessment")
    if not isinstance(assessment, dict):
        assessment = external.get("solver_convergence_assessment")
    if not isinstance(assessment, dict):
        assessment = artifacts.get("solver_convergence_assessment")
    if not isinstance(assessment, dict):
        return None
    status = str(assessment.get("status") or "").strip().lower()
    converged = assessment.get("converged")
    if status == "converged" or converged is True:
        return None

    diagnostic = external.get("numerical_stability_diagnostic")
    diagnostic = diagnostic if isinstance(diagnostic, dict) else {}
    numerical_status = str(
        external.get("numerical_stability_diagnostic_status")
        or diagnostic.get("status")
        or ""
    ).strip()
    residual_trend = assessment.get("residual_trend")
    residual_trend = residual_trend if isinstance(residual_trend, dict) else {}
    recommended_action = str(assessment.get("recommended_action") or "").strip()
    target_entries = [
        "system/controlDict/startFrom",
        "system/controlDict/endTime",
        "SIMPLE/residualControl",
        "PIMPLE/residualControl",
        "PISO/residualControl",
        "solvers/(p|U|nuTilda|k|omega|epsilon)",
    ]
    mentioned_files = ["system/controlDict", "system/fvSolution"]
    log_patterns = [
        "solver_convergence_feedback",
        "solver_not_converged",
        "not_converged",
        "residual",
        "continue_to_convergence",
    ]
    if status:
        log_patterns.append(f"solver_convergence_status={status}")
    if recommended_action:
        log_patterns.append(f"recommended_action={recommended_action}")
    if str(residual_trend.get("state") or "").strip():
        log_patterns.append(f"residual_trend={residual_trend.get('state')}")
    diagnostic_text = " ".join(
        str(item)
        for item in (
            diagnostic.get("summary"),
            numerical_status,
            diagnostic.get("reason"),
            assessment.get("reason"),
        )
        if item not in (None, "", [], {})
    ).lower()
    if "pressure" in diagnostic_text:
        log_patterns.extend(["pressure", "pressure_solver_stress"])
    if "continuity" in diagnostic_text:
        log_patterns.append("continuity error")
    if diagnostic:
        mentioned_files.append("system/fvSchemes")
        target_entries.extend(
            [
                "relaxationFactors",
                "SIMPLE/nNonOrthogonalCorrectors",
                "laplacianSchemes/default",
                "snGradSchemes/default",
            ]
        )
    evidence = {
        "source": "external_repair_evidence.solver_convergence_feedback",
        "message": feedback.get("message"),
        "summary": feedback.get("summary") if isinstance(feedback.get("summary"), dict) else {},
        "quality_mode": feedback.get("quality_mode"),
        "convergence_assessment": assessment,
        "residual_trend": residual_trend,
        "recommended_action": recommended_action,
        "numerical_stability_diagnostic_status": numerical_status,
        "numerical_stability_diagnostic": diagnostic,
        "target_entries": target_entries,
        "task_tags": [
            "solver_convergence",
            "run_to_convergence",
            "residual_plateau",
            "latest_time_continuation",
        ],
    }
    if diagnostic:
        evidence["task_tags"].append("numerical_stability_review")
    return FailureSignature(
        error_type="solver_not_converged",
        solver=solver,
        mentioned_files=sorted(set(mentioned_files)),
        log_patterns=sorted(set(log_patterns)),
        physics_tags=[
            "solver_convergence_feedback",
            "residual_convergence",
            "run_to_convergence",
        ],
        evidence={key: value for key, value in evidence.items() if value not in (None, "", [], {})},
    )


def _postprocess_failure_signatures_from_external_repair_evidence(
    external: dict[str, Any],
    *,
    solver: str | None,
) -> list[FailureSignature]:
    feedback = external.get("postprocess_quality_feedback")
    if not isinstance(feedback, dict):
        return []
    summary = feedback.get("summary") if isinstance(feedback.get("summary"), dict) else {}
    physical_feedback = [
        item for item in (feedback.get("physical_feedback") or []) if isinstance(item, dict)
    ][:8]
    series_comparisons = [
        item for item in (feedback.get("series_comparisons") or []) if isinstance(item, dict)
    ][:8]
    comparisons = [item for item in (feedback.get("comparisons") or []) if isinstance(item, dict)][:8]
    reference_spec = feedback.get("reference_spec") if isinstance(feedback.get("reference_spec"), dict) else {}
    convergence_assessment = (
        feedback.get("convergence_assessment") if isinstance(feedback.get("convergence_assessment"), dict) else {}
    )
    if not summary and not physical_feedback and not series_comparisons and not comparisons:
        return []

    quantities = sorted(
        {
            str(item.get("quantity") or item.get("series_id") or item.get("metric") or "").strip()
            for item in [*physical_feedback, *series_comparisons, *comparisons]
            if str(item.get("quantity") or item.get("series_id") or item.get("metric") or "").strip()
        }
    )
    bias_directions = sorted(
        {
            str(item.get("bias_direction") or "").strip()
            for item in physical_feedback
            if str(item.get("bias_direction") or "").strip()
        }
    )
    mentioned_files = {
        "system/controlDict",
        "system/fvSchemes",
        "system/fvSolution",
        "constant/transportProperties",
        "constant/turbulenceProperties",
        "constant/polyMesh/boundary",
        "0/U",
        "0/p",
        "0/nut",
        "0/nuTilda",
        "0/k",
        "0/epsilon",
        "0/omega",
    }
    physics_tags = ["postprocess_reference_feedback", "physical_quality_mismatch"]
    convergence_status = str(convergence_assessment.get("status") or "").strip()
    if convergence_status:
        physics_tags.append(f"convergence_{convergence_status}")
    for quantity in quantities:
        normalized = quantity.lower()
        if normalized in {"cf", "skinfriction", "skin_friction"} or "cf" in normalized:
            physics_tags.extend(["wall_friction", "rans_wall_treatment", "boundary_layer"])
        elif normalized in {"cp", "pressure_coefficient"} or "pressure" in normalized:
            physics_tags.extend(["pressure_distribution", "farfield_boundary_conditions"])
        else:
            physics_tags.append(normalized)
    physics_tags.extend(bias_directions)

    repair_focus = sorted(
        {
            str(focus)
            for item in physical_feedback
            for focus in (item.get("repair_focus") or [])
            if isinstance(focus, str) and focus
        }
    )
    evidence = {
        "source": "external_repair_evidence.postprocess_quality_feedback",
        "summary": summary,
        "message": feedback.get("message"),
        "physical_feedback": physical_feedback,
        "series_comparisons": series_comparisons,
        "comparisons": comparisons,
        "reference_spec": reference_spec,
        "convergence_assessment": convergence_assessment,
        "repair_focus": repair_focus,
    }
    return [
        FailureSignature(
            error_type="postprocess_physical_reference_mismatch"
            if physical_feedback
            else "postprocess_reference_mismatch",
            solver=solver,
            mentioned_files=sorted(mentioned_files),
            log_patterns=[
                "postprocess_reference_mismatch",
                "postprocess_series_physical_mismatch",
                *bias_directions,
            ],
            physics_tags=sorted(set(physics_tags)),
            evidence={key: value for key, value in evidence.items() if value not in (None, "", [], {})},
        )
    ]


def _empty_fvoptions_content() -> str:
    return """FoamFile
{
    version     2.0;
    format      ascii;
    class       dictionary;
    object      fvOptions;
}

// No finite-volume options are enabled for this mesh.
"""


def _repair_function_object_sample_cell_missing(case_path: str, signature: FailureSignature) -> dict[str, Any] | None:
    control = Path(case_path) / "system" / "controlDict"
    if not control.is_file():
        return None
    block_name = str(
        signature.evidence.get("block_name")
        or signature.evidence.get("function_name")
        or signature.evidence.get("sampled_function_object")
        or ""
    ).replace("\\", "/").strip("/")
    if block_name:
        if "/" not in block_name:
            block_name = f"functions/{block_name}"
        return {
            "operation": "mcp_tool",
            "tool_name": "remove_dictionary_block",
            "arguments": {
                "relative_path": "system/controlDict",
                "block_name": block_name,
            },
        }
    return None


def _repair_invalid_patch_field_type(case_path: str, signature: FailureSignature) -> list[dict[str, Any]] | None:
    invalid_type = str(signature.evidence.get("invalid_patch_field_type") or "").strip()
    valid_types = [str(item) for item in signature.evidence.get("valid_patch_field_types") or []]
    replacement = _replacement_patch_field_type(invalid_type, valid_types)
    if not invalid_type or not replacement:
        return None
    if invalid_type.startswith("freestream") and replacement == "freestream":
        field_path = _freestream_signature_field_path(signature)
        if field_path:
            return [
                {
                    "operation": "mcp_tool",
                    "tool_name": "normalize_invalid_freestream_patch_types",
                    "arguments": {"field_paths": [field_path]},
                }
            ]
        return [
            {
                "operation": "mcp_tool",
                "tool_name": "normalize_invalid_freestream_patch_types",
                "arguments": {},
            }
        ]
    root = Path(case_path)
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        return None
    modifications: list[dict[str, Any]] = []
    for field_file in sorted(path for path in zero_dir.iterdir() if path.is_file() and not path.name.endswith(".bak")):
        text = read_text(field_file)
        boundary = find_named_block(text, "boundaryField")
        if not boundary:
            continue
        for block in named_blocks(boundary.body):
            entries = primitive_entries(block.body)
            if entries.get("type") != invalid_type:
                continue
            body = _replace_patch_type_preserving_body(block.body, replacement)
            modifications.append(
                {
                    "operation": "mcp_tool",
                    "tool_name": "patch_boundary_field",
                    "arguments": {
                        "field_relative_path": field_file.relative_to(root).as_posix(),
                        "patch_name": block.name,
                        "patch_body": body,
                    },
                }
            )
    if not modifications:
        return None
    return modifications


def _freestream_signature_field_path(signature: FailureSignature) -> str:
    field_path = _signature_case_file(signature, default="")
    if field_path.startswith("0/") and field_path.count("/") == 1:
        return field_path
    location = str(signature.error_location or "").replace("\\", "/")
    match = re.search(r"(?:^|/)(0/[^/\s]+)(?:/boundaryField/|$)", location)
    return match.group(1) if match else ""


def _replacement_patch_field_type(invalid_type: str, valid_types: list[str]) -> str | None:
    valid = set(valid_types)
    namespaced_matches = sorted(
        candidate
        for candidate in valid
        if "::" in candidate and candidate.rsplit("::", 1)[-1] == invalid_type
    )
    if len(namespaced_matches) == 1:
        return namespaced_matches[0]
    if invalid_type.startswith("freestream") and "freestream" in valid:
        return "freestream"
    if invalid_type == "pressureOutlet" and "zeroGradient" in valid:
        return "zeroGradient"
    return None


def _replace_patch_type_preserving_body(body: str, replacement: str) -> str:
    if re.search(r"(?m)^(\s*)type\s+[^;]+;", body):
        return re.sub(r"(?m)^(\s*)type\s+[^;]+;", rf"\1type            {replacement};", body, count=1).strip()
    return f"type            {replacement};\n{body.strip()}".strip()


def _repair_missing_fvsolution_entry(
    case_path: str,
    signature: FailureSignature,
    *,
    execution_artifacts: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    entry = str(signature.evidence.get("entry", "")).strip()
    if not entry:
        return None
    relative_path = _signature_case_file(signature, default="system/fvSolution")
    if relative_path.startswith("system/fvSolution/"):
        relative_path = "system/fvSolution"
    if relative_path != "system/fvSolution":
        return None
    path = Path(case_path) / relative_path
    if not path.is_file():
        return None
    suggested_body = _explicit_suggested_block_body(signature.evidence)
    if not suggested_body and _allows_default_fvsolution_solver_repair(execution_artifacts):
        suggested_body = _default_fvsolution_solver_body(entry)
    if not suggested_body:
        return None
    text = read_text(path)
    solvers = find_named_block(text, "solvers")
    body = solvers.body if solvers else ""
    if find_named_block(body, entry):
        return None
    block_body = body.rstrip() + "\n" + _format_named_dictionary_block(entry, suggested_body)
    return {
        "operation": "mcp_tool",
        "tool_name": "patch_dictionary_block",
        "arguments": {
            "relative_path": relative_path,
            "block_name": "solvers",
            "block_body": block_body,
        },
    }


def _allows_default_fvsolution_solver_repair(execution_artifacts: dict[str, Any] | None) -> bool:
    if not isinstance(execution_artifacts, dict):
        return False
    external = execution_artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return False
    return bool(external.get("allow_default_fvsolution_solver_repair"))


def _plan_has_only_observation_tools(plan: RepairPlan) -> bool:
    if not plan.modifications:
        return False
    return all(str(item.get("tool_name") or "") in OBSERVATION_REPAIR_TOOLS for item in plan.modifications)


def _postprocess_convergence_gate_diagnostic(
    execution_artifacts: dict[str, Any] | None,
    plan: RepairPlan,
) -> dict[str, Any] | None:
    assessment = _postprocess_convergence_assessment_from_execution_artifacts(execution_artifacts)
    status = str(assessment.get("status") or "").strip()
    if status not in {"not_converged", "uncertain", "unknown"}:
        return None
    blocked = []
    allowed_intent_consistency_edits = []
    for item in plan.modifications:
        if not _is_postprocess_physical_setup_edit(item):
            continue
        record = {
            "tool_name": str(item.get("tool_name") or ""),
            "relative_path": _repair_modification_relative_path(item),
        }
        if _is_case_intent_boundary_consistency_edit(execution_artifacts, item):
            allowed_intent_consistency_edits.append(record)
            continue
        blocked.append(record)
    if not blocked:
        return None
    return {
        "type": "postprocess_convergence_decision_advisory",
        "message": (
            "Postprocess reference mismatch was evaluated before residual convergence was established. "
            "The plan contains physical setup edits, so the agent decision should explicitly justify why the "
            "evidence points to physical setup repair instead of solver continuation or numerical stabilization."
        ),
        "convergence_status": status,
        "recommended_action": assessment.get("recommended_action")
        or "extend_or_continue_solver_before_physical_repair",
        "physical_setup_modifications": blocked,
        "allowed_intent_consistency_edits": allowed_intent_consistency_edits,
        "max_latest_initial_residual": assessment.get("max_latest_initial_residual"),
        "latest_continuity": assessment.get("latest_continuity"),
    }


def _terminal_postprocess_no_local_repair_diagnostic(
    execution_artifacts: dict[str, Any] | None,
    plan: RepairPlan,
) -> dict[str, Any] | None:
    if plan.modifications:
        return None
    feedback = _postprocess_quality_feedback_from_artifacts(execution_artifacts)
    if not feedback:
        return None
    items = [
        item
        for key in ("physical_feedback", "series_comparisons", "comparisons")
        for item in (feedback.get(key) or [])
        if isinstance(item, dict)
    ]
    terminal_items = [
        item
        for item in items
        if _postprocess_feedback_item_is_not_locally_repairable(item)
    ]
    if not terminal_items:
        return None
    scopes = sorted(
        {
            str(item.get("repair_scope") or "").strip()
            for item in terminal_items
            if str(item.get("repair_scope") or "").strip()
        }
    )
    failure_classes = sorted(
        {
            str(item.get("failure_class") or item.get("postprocess_failure_class") or "").strip()
            for item in terminal_items
            if str(item.get("failure_class") or item.get("postprocess_failure_class") or "").strip()
        }
    )
    series_ids = sorted(
        {
            str(item.get("series_id") or item.get("quantity") or item.get("metric") or "").strip()
            for item in terminal_items
            if str(item.get("series_id") or item.get("quantity") or item.get("metric") or "").strip()
        }
    )
    if scopes == ["postprocess_reference_spec"] or failure_classes == ["postprocess_reference_series_empty"]:
        diagnostic_type = "postprocess_reference_spec_not_locally_repairable"
        message = (
            "Postprocess feedback indicates that the reference specification itself is incomplete or missing "
            "numeric reference data. The LLM returned no case-file modifications, which is a valid terminal "
            "outcome because OpenFOAM case files cannot create external reference points."
        )
        recommended_action = (
            "Populate postprocess_reference_spec.series.points or provide a readable reference file, then rerun "
            "postprocessing; do not resubmit local case-file repair attempts for this condition."
        )
    else:
        diagnostic_type = "postprocess_feedback_not_locally_repairable"
        message = (
            "Postprocess feedback identifies a comparison/extraction problem outside the local OpenFOAM case-file "
            "repair scope. The LLM returned no case-file modifications, which is a valid terminal outcome."
        )
        recommended_action = (
            "Repair the postprocess coordinate mapping, reference-to-result conversion, or unsupported series "
            "extractor in the postprocess layer, then rerun postprocessing; do not resubmit local case-file repair "
            "attempts for this condition."
        )
    return {
        "type": diagnostic_type,
        "message": message,
        "repair_scope": scopes[0] if len(scopes) == 1 else "postprocess_external_mapping_or_reference",
        "repair_scopes": scopes,
        "failure_classes": failure_classes,
        "series_ids": series_ids,
        "recommended_action": recommended_action,
    }


def _postprocess_feedback_item_is_not_locally_repairable(item: dict[str, Any]) -> bool:
    scope = str(item.get("repair_scope") or "").strip()
    failure_class = str(item.get("failure_class") or item.get("postprocess_failure_class") or "").strip()
    reason = str(item.get("reason") or "").strip().lower()
    if scope in {"postprocess_reference_spec", "postprocess_coordinate_mapping"}:
        return True
    if failure_class in {"postprocess_reference_series_empty", "postprocess_series_x_range_mismatch"}:
        return True
    if reason.startswith("unsupported actual series kind"):
        return True
    return False


def _postprocess_quality_feedback_from_artifacts(execution_artifacts: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(execution_artifacts, dict):
        return {}
    external = execution_artifacts.get("external_repair_evidence")
    if isinstance(external, dict) and isinstance(external.get("postprocess_quality_feedback"), dict):
        return external["postprocess_quality_feedback"]
    comparison = execution_artifacts.get("postprocess_comparison")
    if isinstance(comparison, dict):
        return comparison
    return {}


def _postprocess_convergence_assessment_from_execution_artifacts(
    execution_artifacts: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(execution_artifacts, dict):
        return {}
    external = execution_artifacts.get("external_repair_evidence")
    if isinstance(external, dict):
        feedback = external.get("postprocess_quality_feedback")
        if isinstance(feedback, dict) and isinstance(feedback.get("convergence_assessment"), dict):
            return feedback["convergence_assessment"]
    comparison = execution_artifacts.get("postprocess_comparison")
    if isinstance(comparison, dict) and isinstance(comparison.get("convergence_assessment"), dict):
        return comparison["convergence_assessment"]
    return {}


def _execution_artifacts_have_postprocess_feedback(execution_artifacts: dict[str, Any] | None) -> bool:
    if not isinstance(execution_artifacts, dict):
        return False
    external = execution_artifacts.get("external_repair_evidence")
    return isinstance(external, dict) and isinstance(external.get("postprocess_quality_feedback"), dict)


def _with_postprocess_slow_convergence_numerical_companion(
    context_skill_ids: list[str],
    context_skill_roles: dict[str, str],
    *,
    execution_artifacts: dict[str, Any] | None,
    available_skill_ids: set[str],
) -> tuple[list[str], dict[str, str]]:
    companion_id = POSTPROCESS_SLOW_CONVERGENCE_NUMERICAL_COMPANION_SKILL_ID
    if companion_id not in available_skill_ids or companion_id in context_skill_ids:
        return context_skill_ids, context_skill_roles
    if not _postprocess_slow_convergence_numerical_companion_needed(execution_artifacts):
        return context_skill_ids, context_skill_roles
    return (
        [*context_skill_ids, companion_id],
        {**context_skill_roles, companion_id: "accepted_companion"},
    )


def _postprocess_slow_convergence_numerical_companion_needed(
    execution_artifacts: dict[str, Any] | None,
) -> bool:
    if not _execution_artifacts_have_postprocess_feedback(execution_artifacts):
        return False
    if not isinstance(execution_artifacts, dict):
        return False
    external = execution_artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return False
    diagnostic = external.get("numerical_stability_diagnostic")
    if not isinstance(diagnostic, dict):
        return False
    status = str(external.get("numerical_stability_diagnostic_status") or diagnostic.get("status") or "").lower()
    postprocess_decision = external.get("postprocess_decision")
    decision = (
        str(postprocess_decision.get("decision") or "").lower()
        if isinstance(postprocess_decision, dict)
        else ""
    )
    if status not in {"diagnosis_only", "bounded_repair_possible"} and not (
        status == "insufficient_evidence" and decision == "stabilize_numerics"
    ):
        return False
    text = json.dumps(
        {
            "diagnostic": diagnostic,
            "postprocess": external.get("postprocess_quality_feedback"),
            "decision": postprocess_decision,
        },
        ensure_ascii=False,
        default=str,
    ).lower()
    slow_markers = (
        "slow",
        "stalled",
        "plateau",
        "convergence floor",
        "imperceptible",
        "over-conservative",
        "over conservative",
        "efficiency",
        "relaxation",
    )
    numerical_markers = ("not_converged", "uncertain", "residual", "convergence")
    return any(marker in text for marker in slow_markers) and any(marker in text for marker in numerical_markers)


def _execution_artifacts_postprocess_solver_succeeded(execution_artifacts: dict[str, Any] | None) -> bool:
    if not isinstance(execution_artifacts, dict):
        return False
    return str(execution_artifacts.get("solver_execution_status") or "").strip().lower() == "success"


def _skill_requires_postprocess_feedback(skill: Skill) -> bool:
    retrieval = skill.retrieval_keys if isinstance(skill.retrieval_keys, dict) else {}
    task_tags = {str(item) for item in retrieval.get("task_tags", []) if item}
    if "postprocess_feedback" in task_tags or "postprocess_repair" in task_tags:
        return True
    required = {str(item) for item in skill.policy.get("required_evidence", []) if item}
    return any("postprocess_quality_feedback" in item for item in required)


def _is_postprocess_physical_setup_edit(modification: dict[str, Any]) -> bool:
    tool_name = str(modification.get("tool_name") or "")
    if tool_name in {
        "apply_komega_sst_rans_template",
        "set_laminar_turbulence_for_compressible_smoke",
        "normalize_turbulence_model_names",
        "normalize_const_transport_viscosity",
        "normalize_turbulence_positive_initial_fields",
        "normalize_compressible_alphat_wall_functions",
        "normalize_nonwall_wall_function_patch_types",
        "patch_boundary_field",
        "create_field_file",
        "copy_field_file_from_reference",
        "reconcile_boundary_fields",
        "reconcile_perfect_gas_energy_temperature",
        "initialize_bounded_thermo_startup_fields",
        "initialize_positive_thermo_internal_energy",
        "set_internal_field_from_boundary_value",
    }:
        return True
    if tool_name not in {
        "write_openfoam_file",
        "patch_dictionary_entry",
        "patch_dictionary_block",
        "remove_dictionary_block",
        "remove_dictionary_include",
        "remove_boundary_patch_entry",
        "remove_boundary_patch_block",
    }:
        return False
    relative_path = _repair_modification_relative_path(modification)
    return _is_physical_setup_path(relative_path)


def _repair_modification_relative_path(modification: dict[str, Any]) -> str:
    arguments = modification.get("arguments") if isinstance(modification.get("arguments"), dict) else {}
    for key in (
        "relative_path",
        "field_relative_path",
        "target_relative_path",
        "source_relative_path",
    ):
        value = str(arguments.get(key) or "").replace("\\", "/").strip()
        if value:
            return value
    field_name = str(arguments.get("field_name") or "").strip()
    if field_name:
        location = str(arguments.get("location") or "0").strip("/") or "0"
        return f"{location}/{field_name}"
    return ""


def _is_case_intent_boundary_consistency_edit(
    execution_artifacts: dict[str, Any] | None,
    modification: dict[str, Any],
) -> bool:
    if not isinstance(execution_artifacts, dict):
        return False
    external = execution_artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return False
    intent = external.get("case_intent")
    if not isinstance(intent, dict):
        return False
    tool_name = str(modification.get("tool_name") or "")
    arguments = modification.get("arguments") if isinstance(modification.get("arguments"), dict) else {}
    if _repair_modification_relative_path(modification).replace("\\", "/").strip("/") != "0/U":
        return False
    if tool_name == "patch_dictionary_entry":
        key = str(arguments.get("key") or "").strip().lower()
        value = str(arguments.get("value") or "").strip().lower()
        return (
            key == "internalfield"
            and bool(value)
            and "uniform (0 0 0)" not in value
            and _case_intent_has_freestream_velocity_requirement(intent)
        )
    if tool_name != "patch_boundary_field":
        return False
    patch_name = str(arguments.get("patch_name") or "").strip().lower()
    patch_body = str(arguments.get("patch_body") or "").strip().lower()
    if not patch_name or not patch_body:
        return False
    requirements = intent.get("boundary_requirements")
    if not isinstance(requirements, list):
        return False
    for requirement in requirements:
        if not isinstance(requirement, dict):
            continue
        if str(requirement.get("patch") or "").strip().lower() != patch_name:
            continue
        required_type = str(requirement.get("type") or requirement.get("value") or "").strip().lower()
        if not required_type:
            continue
        if required_type in {"freestream", "free stream", "farfieldvelocity"}:
            if "fixedvalue" in patch_body and "uniform (0 0 0)" not in patch_body:
                return True
            if "freestreamvelocity" in patch_body or "pressureinletoutletvelocity" in patch_body:
                return True
        if required_type in {"slip", "symmetry", "symmetryplane", "farfield/slip"} and (
            "slip" in patch_body or "symmetryplane" in patch_body
        ):
            return True
        if required_type in {"noslip", "no-slip", "wall"} and "noslip" in patch_body:
            return True
        if required_type in {"empty", "2d"} and "empty" in patch_body:
            return True
    return False


def _case_intent_has_freestream_velocity_requirement(intent: dict[str, Any]) -> bool:
    requirements = intent.get("boundary_requirements")
    if not isinstance(requirements, list):
        return False
    for requirement in requirements:
        if not isinstance(requirement, dict):
            continue
        required_type = str(requirement.get("type") or requirement.get("value") or "").strip().lower()
        if required_type in {"freestream", "free stream", "farfieldvelocity"}:
            return True
    return False


def _is_physical_setup_path(relative_path: str) -> bool:
    normalized = relative_path.replace("\\", "/").strip("/")
    return normalized.startswith("0/") or normalized in {
        "constant/transportProperties",
        "constant/thermophysicalProperties",
        "constant/turbulenceProperties",
        "constant/RASProperties",
        "constant/fvOptions",
    }


def _repair_dictionary_invalid_file_name_expansion(case_path: str, signature: FailureSignature) -> dict[str, Any] | None:
    relative_path = _signature_case_file(signature, default="system/fvSolution")
    path = Path(case_path) / relative_path
    if not path.is_file():
        return None
    text = read_text(path)
    for match in re.finditer(r"(?m)^\s*([A-Za-z_][\w.\-]*)\s*\{\s*\$([A-Za-z_][\w.\-]*)\s*\}", text):
        target_block = match.group(1)
        source_block = match.group(2)
        source = find_named_block(text, source_block)
        if not source:
            continue
        if not re.search(r'(?m)^\s*"\.\*[^"]*"\s+(?:[^;{}]+;|\{)', source.body):
            continue
        return {
            "operation": "mcp_tool",
            "tool_name": "patch_dictionary_block",
            "arguments": {
                "relative_path": relative_path,
                "block_name": target_block,
                "block_body": source.body.strip(),
            },
        }
    return None


def _repair_invalid_preconditioner_type(signature: FailureSignature) -> dict[str, Any] | None:
    matrix_type = str(signature.evidence.get("matrix_type") or "").strip().lower()
    invalid = str(signature.evidence.get("invalid_preconditioner") or "").strip()
    if matrix_type != "symmetric" or invalid != "DILU":
        return None
    relative_path = _signature_case_file(signature, default="system/fvSolution")
    if not relative_path.startswith("system/fvSolution"):
        return None
    return {
        "operation": "mcp_tool",
        "tool_name": "set_pressure_solver_fallback",
        "arguments": {"include_dilu_pressure": True},
    }


def _modification_touches_fvsolution(tool_name: str, arguments: dict[str, Any]) -> bool:
    if tool_name == "validate_case_static":
        return False
    values = [str(value).replace("\\", "/") for value in arguments.values() if isinstance(value, (str, Path))]
    if any(value == "system/fvSolution" or value.endswith("/system/fvSolution") for value in values):
        return True
    if tool_name in {
        "replace_openfoam_dictionary_entry",
        "replace_openfoam_block",
        "patch_dictionary_block",
        "remove_dictionary_block",
        "write_openfoam_file",
        "normalize_rhosimplefoam_pressure_controls",
    }:
        if tool_name == "normalize_rhosimplefoam_pressure_controls":
            return True
        return any("fvSolution" in value for value in values)
    return False


def _findings_not_addressed_by_static_plan(
    findings: list[ValidationFinding],
    plan: RepairPlan,
) -> list[ValidationFinding]:
    touched_files: set[str] = set()
    tool_names = {str(modification.get("tool_name") or "") for modification in plan.modifications}
    for modification in plan.modifications:
        arguments = modification.get("arguments") or {}
        for key in ("relative_path", "field_relative_path", "target_relative_path"):
            value = arguments.get(key)
            if isinstance(value, list):
                for item in value:
                    normalized = str(item or "").replace("\\", "/").strip()
                    if normalized:
                        touched_files.add(normalized)
                continue
            normalized = str(value or "").replace("\\", "/").strip()
            if normalized:
                touched_files.add(normalized)
        field_paths = arguments.get("field_paths")
        if isinstance(field_paths, list):
            for value in field_paths:
                normalized = str(value or "").replace("\\", "/").strip()
                if normalized:
                    touched_files.add(normalized)
    touches_fvsolution = any(
        _modification_touches_fvsolution(
            str(modification.get("tool_name") or ""),
            modification.get("arguments") or {},
        )
        for modification in plan.modifications
    )
    reconciles_dimensions = any(
        str(modification.get("tool_name") or "") == "reconcile_case_field_dimensions"
        for modification in plan.modifications
    )
    residual = []
    for finding in findings:
        if reconciles_dimensions and finding.type == "field_dimension_contract_mismatch":
            continue
        if _static_finding_addressed_by_auto_tool(finding, tool_names, touched_files):
            continue
        if finding.type == "missing_phase_turbulence_initial_fields":
            suggested_targets = {
                str(item.get("target_relative_path") or "").replace("\\", "/").strip()
                for item in finding.evidence.get("suggested_field_files", [])
                if isinstance(item, dict)
            }
            if suggested_targets and suggested_targets.issubset(touched_files):
                continue
        finding_file = str(finding.file or "").replace("\\", "/")
        if touches_fvsolution and (
            finding.type.startswith("fvsolution_pressure_") or finding_file == "system/fvSolution"
        ):
            continue
        if finding_file and finding_file in touched_files:
            continue
        residual.append(finding)
    return residual


def _as_deterministic_base_static_skill_plan(
    plan: RepairPlan,
    findings: list[ValidationFinding],
    *,
    stage: str,
    allowed_tools: set[str],
) -> RepairPlan:
    if not plan.modifications or plan.skill_usage.get("skill_id"):
        return plan
    tool_plan_tools = _repair_plan_tool_names(plan)
    unauthorized_tools = sorted(set(tool_plan_tools) - set(allowed_tools))
    if unauthorized_tools:
        return RepairPlan(
            diagnosis=(
                f"{DETERMINISTIC_BASE_STATIC_REPAIR_SKILL_ID} is present, but it does not authorize "
                f"the deterministic static MCP tools: {', '.join(unauthorized_tools)}."
            ),
            skill_usage={
                **plan.skill_usage,
                "skill_id": DETERMINISTIC_BASE_STATIC_REPAIR_SKILL_ID,
                "skill_source": "base_guideline",
                "skill_mode": "macro_tool_plan",
                "strategy": plan.skill_usage.get("strategy", "deterministic_static_repair"),
                "stage": stage,
                "deterministic": True,
                "trigger_finding_types": sorted({item.type for item in findings}),
                "tool_plan_tools": tool_plan_tools,
                "allowed_tools": sorted(allowed_tools),
                "blocked_unauthorized_tools": unauthorized_tools,
            },
            modifications=[],
            validation_steps=plan.validation_steps,
        )
    return RepairPlan(
        diagnosis=plan.diagnosis,
        skill_usage={
            **plan.skill_usage,
            "skill_id": DETERMINISTIC_BASE_STATIC_REPAIR_SKILL_ID,
            "skill_source": "base_guideline",
            "skill_mode": "macro_tool_plan",
            "strategy": plan.skill_usage.get("strategy", "deterministic_static_repair"),
            "stage": stage,
            "deterministic": True,
            "trigger_finding_types": sorted({item.type for item in findings}),
            "tool_plan_tools": tool_plan_tools,
        },
        modifications=plan.modifications,
        validation_steps=plan.validation_steps,
    )


def _skill_allowed_tools(policy: dict[str, Any], mcp: dict[str, Any]) -> set[str]:
    values: set[str] = set()
    for source in (policy, mcp):
        raw = source.get("allowed_tools", [])
        if isinstance(raw, list):
            values.update(str(item) for item in raw if str(item).strip())
    return values


def _repair_plan_tool_names(plan: RepairPlan) -> list[str]:
    names: list[str] = []
    for item in plan.modifications:
        tool_name = str(item.get("tool_name") or "").strip()
        if tool_name:
            names.append(tool_name)
    for item in plan.validation_steps:
        tool_name = str(item.tool_name or "").strip()
        if tool_name:
            names.append(tool_name)
    return names


def _plan_from_auto_fixable_recommended_tools(findings: list[ValidationFinding]) -> RepairPlan | None:
    modifications: list[dict[str, Any]] = []
    seen_tools: set[str] = set()

    def add_tool(tool_name: str, arguments: dict[str, Any] | None = None) -> None:
        key = f"{tool_name}:{_stable_json_key(arguments or {})}"
        if key in seen_tools:
            return
        seen_tools.add(key)
        modifications.append(
            {
                "operation": "mcp_tool",
                "tool_name": tool_name,
                "arguments": arguments or {},
            }
        )

    alpha_field_paths = sorted(
        {
            str(item.file)
            for item in findings
            if item.file
            and item.type == "boundary_condition_required_entry_missing"
            and item.evidence.get("recommended_tool") == "normalize_alpha_contact_angle_boundary"
        }
    )
    if alpha_field_paths:
        add_tool("normalize_alpha_contact_angle_boundary", {"field_paths": alpha_field_paths})

    cyclic_acmi_field_paths = sorted(
        {
            str(item.file)
            for item in findings
            if item.file
            and item.type == "cyclic_acmi_nonoverlap_patch_order_risk"
            and item.evidence.get("recommended_tool") == "normalize_cyclic_acmi_patch_order"
        }
    )
    if cyclic_acmi_field_paths:
        add_tool("normalize_cyclic_acmi_patch_order", {"field_paths": cyclic_acmi_field_paths})

    if any(
        item.type == "local_include_file_missing"
        and item.evidence.get("recommended_tool") == "materialize_openfoam_include_file"
        for item in findings
    ):
        add_tool("materialize_openfoam_include_file")

    if any(
        item.type == "stale_refinement_level_file"
        and item.evidence.get("recommended_tool") == "remove_stale_refinement_level_files"
        for item in findings
    ):
        add_tool("remove_stale_refinement_level_files")

    orphan_initial_field_paths = sorted(
        {
            str(field_path).replace("\\", "/").strip()
            for item in findings
            if item.type == "orphan_initial_field_file"
            and item.evidence.get("recommended_tool") == "remove_orphan_initial_field_files"
            for field_path in item.evidence.get("field_paths", [])
            if str(field_path).replace("\\", "/").strip().startswith("0/")
        }
    )
    if orphan_initial_field_paths:
        add_tool("remove_orphan_initial_field_files", {"field_paths": orphan_initial_field_paths})

    if any(
        item.type == "control_dict_duplicate_top_level_entry"
        and item.evidence.get("recommended_tool") == "normalize_control_dict_duplicate_entries"
        for item in findings
    ):
        add_tool("normalize_control_dict_duplicate_entries")

    for item in findings:
        if (
            item.type != "control_dict_invalid_word_enum_value"
            or item.evidence.get("recommended_tool") != "patch_dictionary_entry"
        ):
            continue
        patch = item.evidence.get("recommended_patch")
        if not isinstance(patch, dict):
            continue
        relative_path = str(patch.get("relative_path") or item.file or "").replace("\\", "/").strip()
        key = str(patch.get("key") or item.location or "").strip()
        value = str(patch.get("value") or "").strip()
        if relative_path and key and value:
            add_tool(
                "patch_dictionary_entry",
                {"relative_path": relative_path, "key": key, "value": value},
            )

    freestream_field_paths = sorted(
        {
            str(item.file)
            for item in findings
            if item.file
            and item.type == "boundary_condition_required_block_missing"
            and item.evidence.get("recommended_tool") == "normalize_freestream_boundary_condition"
        }
    )
    if freestream_field_paths:
        add_tool("normalize_freestream_boundary_condition", {"field_paths": freestream_field_paths})

    required_value_field_paths = sorted(
        {
            str(item.file)
            for item in findings
            if item.file
            and str(item.file).startswith("0/")
            and item.evidence.get("recommended_tool") == "normalize_boundary_patch_required_values"
            and item.type
            in {
                "boundary_patch_value_missing",
                "boundary_condition_required_entry_missing",
                "compressible_boundary_condition_gamma_missing",
            }
        }
    )
    if required_value_field_paths:
        add_tool("normalize_boundary_patch_required_values", {"field_paths": required_value_field_paths})

    invalid_freestream_field_paths = sorted(
        {
            str(item.file)
            for item in findings
            if item.file
            and item.type == "invalid_freestream_patch_type"
            and item.evidence.get("recommended_tool") == "normalize_invalid_freestream_patch_types"
        }
    )
    if invalid_freestream_field_paths:
        add_tool("normalize_invalid_freestream_patch_types", {"field_paths": invalid_freestream_field_paths})

    if any(
        item.type == "thermophysical_energy_temperature_mismatch"
        and item.evidence.get("recommended_tool") == "reconcile_perfect_gas_energy_temperature"
        for item in findings
    ):
        add_tool("reconcile_perfect_gas_energy_temperature")
    if any(
        item.type in {"absolute_pressure_nonpositive", "thermophysical_temperature_nonpositive"}
        and item.evidence.get("recommended_tool") == "initialize_bounded_thermo_startup_fields"
        for item in findings
    ):
        add_tool("initialize_bounded_thermo_startup_fields")
    if any(
        item.type == "thermophysical_internal_energy_nonpositive"
        and item.evidence.get("recommended_tool") == "initialize_positive_thermo_internal_energy"
        for item in findings
    ):
        add_tool("initialize_positive_thermo_internal_energy")

    turbulence_field_paths = sorted(
        {
            str(item.file)
            for item in findings
            if item.file
            and item.type == "turbulence_initial_field_nonpositive"
            and item.evidence.get("recommended_tool") == "normalize_turbulence_positive_initial_fields"
        }
    )
    if turbulence_field_paths:
        add_tool("normalize_turbulence_positive_initial_fields", {"field_paths": turbulence_field_paths})

    if any(
        item.type == "thermal_shell_initial_fields_missing"
        and item.evidence.get("recommended_tool") == "materialize_thermal_shell_initial_fields"
        for item in findings
    ):
        add_tool("materialize_thermal_shell_initial_fields")

    if any(
        item.type == "fvdom_radiation_intensity_field_missing"
        and item.evidence.get("recommended_tool") == "materialize_fvdom_radiation_intensity_field"
        for item in findings
    ):
        add_tool("materialize_fvdom_radiation_intensity_field")

    alphat_field_paths = sorted(
        {
            str(item.file)
            for item in findings
            if item.file
            and item.type
            in {
                "compressible_alphat_wall_function_namespace_missing",
                "alphat_incompatible_patch_type",
            }
            and item.evidence.get("recommended_tool") == "normalize_compressible_alphat_wall_functions"
        }
    )
    if alphat_field_paths:
        add_tool("normalize_compressible_alphat_wall_functions", {"field_paths": alphat_field_paths})

    acmi_turbulence_field_paths = sorted(
        {
            str(item.file)
            for item in findings
            if item.file
            and item.type == "acmi_turbulence_constraint_patch_explicit"
            and item.evidence.get("recommended_tool") == "normalize_acmi_turbulence_constraint_patches"
        }
    )
    if acmi_turbulence_field_paths:
        add_tool("normalize_acmi_turbulence_constraint_patches", {"field_paths": acmi_turbulence_field_paths})

    if any(
        item.type
        in {
            "fvoptions_porosity_model_alias",
            "fvoptions_porosity_model_missing",
            "fvoptions_porosity_coeffs_layout_invalid",
            "fvoptions_porosity_darcy_tensor_vector_invalid",
        }
        and item.evidence.get("recommended_tool") == "normalize_openfoam2406_porosity_fvoptions"
        for item in findings
    ):
        add_tool("normalize_openfoam2406_porosity_fvoptions")

    if any(
        item.type == "turbulence_model_name_alias"
        and item.evidence.get("recommended_tool") == "normalize_turbulence_model_names"
        for item in findings
    ):
        add_tool("normalize_turbulence_model_names")

    if any(
        item.type
        in {
            "fvsolution_combined_solver_preconditioner_token",
            "fvsolution_solver_preconditioner_incompatible",
            "fvsolution_missing_final_solver",
            "dictionary_unquoted_regex_key",
            "post_patch_dictionary_unquoted_regex_key",
        }
        and item.file == "system/fvSolution"
        and item.evidence.get("recommended_tool") == "normalize_fvsolution_solver_blocks"
        for item in findings
    ):
        add_tool("normalize_fvsolution_solver_blocks")

    if any(
        item.type == "thermophysical_const_transport_nonpositive_mu"
        and item.evidence.get("recommended_tool") == "normalize_const_transport_viscosity"
        and item.evidence.get("suggested_mu") is not None
        for item in findings
    ):
        add_tool("normalize_const_transport_viscosity")

    if any(
        item.type == "fvsolution_pressure_reference_missing"
        and item.evidence.get("recommended_tool") == "ensure_pressure_reference_cell"
        for item in findings
    ):
        add_tool("ensure_pressure_reference_cell")

    if any(
        item.type
        in {
            "fvsolution_pressure_control_duplicate_entry",
            "fvsolution_pressure_control_scalar_invalid",
            "fvsolution_pressure_control_legacy_density_limit",
            "fvsolution_pressure_reference_zero_with_factor",
        }
        and item.evidence.get("recommended_tool") == "normalize_rhosimplefoam_pressure_controls"
        for item in findings
    ):
        add_tool("normalize_rhosimplefoam_pressure_controls")

    if any(
        item.type == "dictionary_macro_block_alias_regex_risk"
        and item.evidence.get("recommended_tool") == "normalize_fvsolution_relaxation_factors_alias"
        for item in findings
    ):
        add_tool("normalize_fvsolution_relaxation_factors_alias")

    if not modifications:
        return None
    return RepairPlan(
        diagnosis=(
            "Static validation reported low-risk auto-fixable findings with deterministic MCP tools; "
            "route them through the base deterministic static repair skill before LLM-guided repair."
        ),
        skill_usage={"agent": "RepairAgent", "strategy": "auto_fixable_static_recommended_tools"},
        modifications=[
            *modifications,
            {
                "operation": "mcp_tool",
                "tool_name": "validate_case_static",
                "arguments": {},
            },
        ],
    )


def _static_finding_addressed_by_auto_tool(
    finding: ValidationFinding,
    tool_names: set[str],
    touched_files: set[str],
) -> bool:
    finding_file = str(finding.file or "").replace("\\", "/")
    if (
        finding.type == "boundary_condition_required_entry_missing"
        and finding.evidence.get("recommended_tool") == "normalize_alpha_contact_angle_boundary"
        and "normalize_alpha_contact_angle_boundary" in tool_names
    ):
        return not finding_file or finding_file in touched_files
    if (
        finding.type
        in {
            "boundary_patch_value_missing",
            "boundary_condition_required_entry_missing",
            "compressible_boundary_condition_gamma_missing",
        }
        and finding.evidence.get("recommended_tool") == "normalize_boundary_patch_required_values"
        and "normalize_boundary_patch_required_values" in tool_names
    ):
        return not finding_file or finding_file in touched_files
    if (
        finding.type == "cyclic_acmi_nonoverlap_patch_order_risk"
        and "normalize_cyclic_acmi_patch_order" in tool_names
    ):
        return not finding_file or finding_file in touched_files
    if finding.type == "local_include_file_missing" and "materialize_openfoam_include_file" in tool_names:
        return True
    if finding.type == "stale_refinement_level_file" and "remove_stale_refinement_level_files" in tool_names:
        return True
    if "remove_orphan_initial_field_files" in tool_names and finding_file in touched_files:
        return finding.type in {
            "orphan_initial_field_file",
            "boundary_field_inconsistent",
            "boundary_patch_type_mismatch",
            "missing_boundary_field",
        }
    if (
        finding.type == "thermophysical_energy_temperature_mismatch"
        and "reconcile_perfect_gas_energy_temperature" in tool_names
    ):
        return True
    if (
        finding.type == "thermophysical_internal_energy_nonpositive"
        and "initialize_positive_thermo_internal_energy" in tool_names
    ):
        return True
    if (
        finding.type in {"absolute_pressure_nonpositive", "thermophysical_temperature_nonpositive"}
        and "initialize_bounded_thermo_startup_fields" in tool_names
    ):
        return True
    if (
        finding.type == "control_dict_duplicate_top_level_entry"
        and "normalize_control_dict_duplicate_entries" in tool_names
    ):
        return True
    if (
        finding.type == "control_dict_invalid_word_enum_value"
        and "patch_dictionary_entry" in tool_names
    ):
        return finding_file == "system/controlDict" or "system/controlDict" in touched_files
    if (
        finding.type == "boundary_condition_required_block_missing"
        and finding.evidence.get("recommended_tool") == "normalize_freestream_boundary_condition"
        and "normalize_freestream_boundary_condition" in tool_names
    ):
        return not finding_file or finding_file in touched_files
    if (
        finding.type == "invalid_freestream_patch_type"
        and finding.evidence.get("recommended_tool") == "normalize_invalid_freestream_patch_types"
        and "normalize_invalid_freestream_patch_types" in tool_names
    ):
        return not finding_file or finding_file in touched_files
    if (
        finding.type == "turbulence_initial_field_nonpositive"
        and "normalize_turbulence_positive_initial_fields" in tool_names
    ):
        return not finding_file or finding_file in touched_files
    if finding.type == "thermal_shell_initial_fields_missing" and "materialize_thermal_shell_initial_fields" in tool_names:
        return True
    if (
        finding.type == "fvdom_radiation_intensity_field_missing"
        and "materialize_fvdom_radiation_intensity_field" in tool_names
    ):
        return True
    if (
        finding.type
        in {
            "compressible_alphat_wall_function_namespace_missing",
            "alphat_incompatible_patch_type",
        }
        and "normalize_compressible_alphat_wall_functions" in tool_names
    ):
        return not finding_file or finding_file in touched_files
    if (
        finding.type == "acmi_turbulence_constraint_patch_explicit"
        and "normalize_acmi_turbulence_constraint_patches" in tool_names
    ):
        return not finding_file or finding_file in touched_files
    if (
        finding.type
        in {
            "fvoptions_porosity_model_alias",
            "fvoptions_porosity_model_missing",
            "fvoptions_porosity_coeffs_layout_invalid",
            "fvoptions_porosity_darcy_tensor_vector_invalid",
        }
        and "normalize_openfoam2406_porosity_fvoptions" in tool_names
    ):
        return True
    if finding.type == "turbulence_model_name_alias" and "normalize_turbulence_model_names" in tool_names:
        return True
    if (
        finding.type
        in {
            "fvsolution_combined_solver_preconditioner_token",
            "fvsolution_solver_preconditioner_incompatible",
            "fvsolution_missing_final_solver",
            "dictionary_unquoted_regex_key",
            "post_patch_dictionary_unquoted_regex_key",
        }
        and finding_file == "system/fvSolution"
        and "normalize_fvsolution_solver_blocks" in tool_names
    ):
        return True
    if (
        finding.type == "thermophysical_const_transport_nonpositive_mu"
        and "normalize_const_transport_viscosity" in tool_names
    ):
        return True
    if finding.type == "fvsolution_pressure_reference_missing" and "ensure_pressure_reference_cell" in tool_names:
        return True
    if (
        finding.type
        in {
            "fvsolution_pressure_reference_missing",
            "fvsolution_pressure_control_legacy_density_limit",
            "fvsolution_pressure_reference_zero_with_factor",
            "fvsolution_pressure_control_scalar_invalid",
            "fvsolution_pressure_control_duplicate_entry",
        }
        and "normalize_rhosimplefoam_pressure_controls" in tool_names
    ):
        return True
    return False


def _stable_json_key(value: dict[str, Any]) -> str:
    if not value:
        return "{}"
    parts: list[str] = []
    for key in sorted(value):
        raw = value[key]
        if isinstance(raw, list):
            encoded = ",".join(str(item) for item in raw)
        else:
            encoded = str(raw)
        parts.append(f"{key}={encoded}")
    return "|".join(parts)


def _normalize_rhosimplefoam_pressure_controls(case_path: Path) -> MCPResult:
    action_id = "normalize-rhosimplefoam-pressure-controls"
    tool_name = "normalize_rhosimplefoam_pressure_controls"
    control_dict = case_path / "system" / "controlDict"
    target = case_path / "system" / "fvSolution"
    if not control_dict.is_file() or not target.is_file():
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="skipped",
            artifacts={"target_path": str(target), "changed_entries": []},
        )
    if primitive_entries(read_text(control_dict)).get("application") != "rhoSimpleFoam":
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="skipped",
            artifacts={"target_path": str(target), "changed_entries": [], "reason": "not_rhosimplefoam"},
        )
    try:
        text = read_text(target)
        simple = find_named_block(text, "SIMPLE")
        if not simple:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="skipped",
                artifacts={"target_path": str(target), "changed_entries": [], "reason": "missing_SIMPLE_block"},
            )
        entries = primitive_entries(simple.body)
        body = simple.body
        changed: list[str] = []

        legacy_to_factor = {"rhoMin": "pMinFactor", "rhoMax": "pMaxFactor"}
        for legacy_entry, factor_entry in legacy_to_factor.items():
            legacy_value = entries.get(legacy_entry)
            if legacy_value and not entries.get(factor_entry):
                body = _upsert_primitive_entry(body, factor_entry, _extract_final_scalar(legacy_value) or legacy_value)
                changed.append(factor_entry)
            if legacy_value:
                body = _remove_primitive_entry(body, legacy_entry)
                changed.append(legacy_entry)

        entries = primitive_entries(body)
        if not entries.get("pRefCell") and not entries.get("pRefPoint"):
            body = _upsert_primitive_entry(body, "pRefCell", "0")
            changed.append("pRefCell")

        factor_entries = [name for name in ("pMinFactor", "pMaxFactor") if entries.get(name)]
        p_ref_value = entries.get("pRefValue")
        if not p_ref_value:
            fallback = _infer_nonzero_pressure_reference(case_path) if factor_entries else "0"
            if fallback is None:
                return MCPResult(
                    action_id=action_id,
                    tool_name=tool_name,
                    status="skipped",
                    artifacts={
                        "target_path": str(target),
                        "changed_entries": changed,
                        "reason": "missing_nonzero_pressure_reference",
                    },
                )
            body = _upsert_primitive_entry(body, "pRefValue", fallback)
            changed.append("pRefValue")
        elif factor_entries and _is_zero_scalar_text(p_ref_value):
            inferred = _infer_nonzero_pressure_reference(case_path)
            if inferred is None:
                return MCPResult(
                    action_id=action_id,
                    tool_name=tool_name,
                    status="skipped",
                    artifacts={
                        "target_path": str(target),
                        "changed_entries": changed,
                        "reason": "missing_nonzero_pressure_reference",
                    },
                )
            body = _upsert_primitive_entry(body, "pRefValue", inferred)
            changed.append("pRefValue")

        if changed:
            target.write_text(replace_nested_named_block_body(text, "SIMPLE", body.strip()), encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={"target_path": str(target), "changed_entries": changed},
        )
    except Exception as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            artifacts={"target_path": str(target)},
            diagnostics=[{"type": "rhosimplefoam_pressure_control_normalization_failed", "message": str(exc)}],
        )


def _upsert_primitive_entry(body: str, key: str, value: str) -> str:
    replacement = f"    {key:<16} {value};"
    pattern = re.compile(rf"(?m)^[ \t]*{re.escape(key)}[ \t]+[^;]+;[ \t]*(?://.*)?$")
    if pattern.search(body):
        return pattern.sub(replacement, body, count=1)
    return body.rstrip() + "\n" + replacement + "\n"


def _remove_primitive_entry(body: str, key: str) -> str:
    pattern = re.compile(rf"(?m)^[ \t]*{re.escape(key)}[ \t]+[^;]+;[ \t]*(?://.*)?\r?\n?")
    return pattern.sub("", body)


def _infer_nonzero_pressure_reference(case_path: Path) -> str | None:
    p_file = case_path / "0" / "p"
    if p_file.is_file():
        value = _extract_scalar_from_pressure_value(primitive_entries(read_text(p_file)).get("internalField"))
        if value and not _is_zero_scalar_text(value):
            return value
    return None


def _extract_scalar_from_pressure_value(value: str | None) -> str | None:
    if not value:
        return None
    match = re.match(r"uniform\s+([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)$", value.strip())
    if match:
        return match.group(1)
    if re.match(r"^[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?$", value.strip()):
        return value.strip()
    return None


def _extract_final_scalar(value: str | None) -> str | None:
    if not value:
        return None
    matches = re.findall(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", value)
    return matches[-1] if matches else None


def _is_zero_scalar_text(value: str | None) -> bool:
    if value is None:
        return False
    try:
        return float(value) == 0.0
    except ValueError:
        return False


def _normalize_fvsolution_final_solvers(case_path: Path) -> MCPResult:
    action_id = "normalize-fvsolution-final-solvers"
    tool_name = "normalize_fvsolution_final_solvers"
    target = case_path / "system" / "fvSolution"
    if not target.is_file():
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="skipped",
            artifacts={"target_path": str(target), "changed_entries": []},
        )
    try:
        text = read_text(target)
        solvers = find_named_block(text, "solvers")
        if not solvers:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="skipped",
                artifacts={"target_path": str(target), "changed_entries": [], "reason": "missing_solvers_block"},
            )
        changed: list[str] = []
        updated = text
        for final_name in _fvsolution_final_solver_names(solvers.body):
            current_solvers = find_named_block(updated, "solvers")
            if not current_solvers:
                break
            final_block = find_named_block(current_solvers.body, final_name)
            if not final_block:
                continue
            final_entries = primitive_entries(final_block.body)
            if final_entries.get("solver"):
                continue
            base_name = final_name[: -len("Final")]
            base_block = find_named_block(current_solvers.body, base_name)
            base_entries = primitive_entries(base_block.body) if base_block else {}
            if not base_entries.get("solver"):
                continue
            merged = _merged_final_solver_entries(final_name, base_entries, final_entries)
            updated = replace_nested_named_block_body(
                updated,
                f"solvers/{final_name}",
                _format_solver_entry_body(merged),
            )
            changed.append(final_name)
        if changed:
            target.write_text(updated, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={"target_path": str(target), "changed_entries": changed},
        )
    except Exception as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            artifacts={"target_path": str(target)},
            diagnostics=[{"type": "fvsolution_final_solver_normalization_failed", "message": str(exc)}],
        )


def _fvsolution_final_solver_names(solvers_body: str) -> list[str]:
    names: list[str] = []
    for match in re.finditer(r"(?m)^[ \t]*([A-Za-z_][\w.\-]*Final)[ \t]*(?:\r?\n[ \t]*)?\{", solvers_body):
        name = match.group(1)
        if name not in names:
            names.append(name)
    return names


def _merged_final_solver_entries(
    final_name: str,
    base_entries: dict[str, str],
    final_entries: dict[str, str],
) -> dict[str, str]:
    merged = dict(base_entries)
    merged.update(final_entries)
    return merged


def _format_solver_entry_body(entries: dict[str, str]) -> str:
    preferred = [
        "solver",
        "preconditioner",
        "smoother",
        "tolerance",
        "relTol",
        "nAlphaCorr",
        "nAlphaSubCycles",
        "cAlpha",
        "MULESCorr",
        "nLimiterIter",
        "cacheAgglomeration",
        "nCellsInCoarsestLevel",
        "agglomerator",
        "mergeLevels",
    ]
    ordered = [key for key in preferred if key in entries]
    ordered.extend(key for key in entries if key not in ordered)
    return "\n".join(f"    {key:<21} {entries[key]};" for key in ordered)


def _solver_block_body(block_text: str, block_name: str) -> str:
    block = find_named_block(block_text, block_name)
    return block.body.strip() if block else block_text.strip()


def _fvsolution_required_solver_entries(
    case_path: Path,
    fv_solution_text: str,
    triggering_entry: str,
    *,
    solver: str | None = None,
) -> list[str]:
    ordered: list[str] = [triggering_entry]
    if _is_interfoam_case(case_path, solver):
        for field_name in _interfoam_fvsolution_solver_entries(triggering_entry):
            if field_name not in ordered:
                ordered.append(field_name)
    for field_name in _existing_initial_field_names(case_path):
        if field_name not in ordered:
            ordered.append(field_name)
    if triggering_entry.startswith("cellMotionU") and "cellMotionU" not in ordered:
        ordered.append("cellMotionU")
    if any((case_path / "system" / "finite-area" / name).is_file() for name in ("faMeshDefinition", "faSchemes", "faSolution")):
        for field_name in ("cellMotionU", "U", "p"):
            if field_name not in ordered:
                ordered.append(field_name)
    for algorithm in ("SIMPLE", "PIMPLE", "PISO"):
        algorithm_block = find_named_block(fv_solution_text, algorithm)
        if not algorithm_block:
            continue
        residual = find_named_block(algorithm_block.body, "residualControl")
        if not residual:
            continue
        for item in _residual_control_fields(residual.body):
            if item not in ordered and (case_path / "0" / item).is_file():
                ordered.append(item)
    return ordered


def _is_interfoam_case(case_path: Path, solver: str | None) -> bool:
    if str(solver or "") == "interFoam":
        return True
    zero_dir = case_path / "0"
    return (zero_dir / "alpha.water").is_file() and (zero_dir / "p_rgh").is_file()


def _interfoam_fvsolution_solver_entries(triggering_entry: str) -> list[str]:
    entries = [
        "alpha.water",
        "alpha.waterFinal",
        "pcorr",
        "pcorrFinal",
        "p_rgh",
        "p_rghFinal",
        "U",
        "UFinal",
    ]
    if triggering_entry not in entries:
        return [triggering_entry, *entries]
    return entries


def _existing_initial_field_names(case_path: Path) -> list[str]:
    zero_dir = case_path / "0"
    if not zero_dir.is_dir():
        return []
    names = [
        path.name
        for path in sorted(zero_dir.iterdir())
        if path.is_file() and not path.name.endswith(".bak")
    ]
    priority = {"p": 0, "p_rgh": 1, "U": 2, "T": 3, "e": 4, "k": 5, "epsilon": 6, "omega": 7}
    return sorted(names, key=lambda item: (priority.get(item, 100), item.lower()))


def _residual_control_fields(body: str) -> list[str]:
    fields: list[str] = []
    for raw_name in re.findall(r'(?m)^\s*("?[\w|()]+?"?)\s+', body):
        name = raw_name.strip('"')
        if "|" in name:
            for part in re.findall(r"[A-Za-z_][\w]*", name):
                if part not in fields:
                    fields.append(part)
            continue
        if name not in fields:
            fields.append(name)
    return fields


def _repair_missing_sampled_function_objects(findings: list[ValidationFinding]) -> list[dict[str, Any]]:
    modifications: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for finding in findings:
        evidence = finding.evidence or {}
        actions = evidence.get("recommended_removal_actions")
        if isinstance(actions, list):
            for action in actions:
                if not isinstance(action, dict):
                    continue
                relative_path = str(action.get("relative_path") or "system/controlDict").replace("\\", "/")
                block_name = str(action.get("block_name") or "").replace("\\", "/").strip("/")
                if not block_name:
                    continue
                key = (relative_path, block_name)
                if key in seen:
                    continue
                seen.add(key)
                modifications.append(
                    {
                        "operation": "mcp_tool",
                        "tool_name": "remove_dictionary_block",
                        "arguments": {
                            "relative_path": relative_path,
                            "block_name": block_name,
                        },
                    }
                )
        blocks = evidence.get("recommended_removal_blocks")
        if isinstance(blocks, list):
            for block in blocks:
                block_name = str(block or "").replace("\\", "/").strip("/")
                if not block_name:
                    continue
                key = ("system/controlDict", block_name)
                if key in seen:
                    continue
                seen.add(key)
                modifications.append(
                    {
                        "operation": "mcp_tool",
                        "tool_name": "remove_dictionary_block",
                        "arguments": {
                            "relative_path": "system/controlDict",
                            "block_name": block_name,
                        },
                    }
                )
    return modifications


def _repair_dictionary_entry_expected_primitive(case_path: str, signature: FailureSignature) -> dict[str, Any] | None:
    entry_name = str(signature.evidence.get("entry_name") or "").strip()
    if entry_name != "inertSpecie":
        return None
    relative_path = None
    evidence_file = str(signature.evidence.get("file") or "").replace("\\", "/")
    if evidence_file.startswith(("constant/", "system/", "0/")):
        parts = evidence_file.split("/")
        if len(parts) >= 2:
            relative_path = "/".join(parts[:2])
    if relative_path is None:
        for file_name in signature.mentioned_files:
            relative_path = _case_relative_path(case_path, file_name)
            if relative_path:
                break
    if relative_path != "constant/thermophysicalProperties":
        return None
    inert_species = str(signature.evidence.get("suggested_value") or signature.evidence.get("value") or "").strip()
    if not inert_species:
        return None
    return {
        "operation": "mcp_tool",
        "tool_name": "patch_dictionary_entry",
        "arguments": {
            "relative_path": relative_path,
            "key": entry_name,
            "value": inert_species,
        },
    }


def _infer_inert_species(case_path: Path) -> str | None:
    zero_dir = case_path / "0"
    if not zero_dir.is_dir():
        return None
    field_names = {path.name for path in zero_dir.iterdir() if path.is_file() and not path.name.endswith(".bak")}
    for candidate in ("N2", "Ar", "He"):
        if candidate in field_names:
            return candidate
    return None


def _repair_missing_dictionary_entry(case_path: str, signature: FailureSignature) -> dict[str, Any] | None:
    entry = str(signature.evidence.get("entry") or "").strip()
    if entry != "species":
        return None
    relative_path = _signature_case_file(signature, default="constant/reactions")
    if relative_path != "constant/reactions":
        return None
    species = _explicit_species_from_evidence(signature.evidence)
    if not species:
        return None
    return {
        "operation": "mcp_tool",
        "tool_name": "patch_dictionary_entry",
        "arguments": {
            "relative_path": relative_path,
            "key": "species",
            "value": _openfoam_word_list(species),
        },
    }


def _explicit_species_from_evidence(evidence: dict[str, Any]) -> list[str]:
    raw = evidence.get("suggested_species")
    if raw is None:
        raw = evidence.get("species")
    if raw is None:
        return []
    if isinstance(raw, str):
        return re.findall(r"[A-Za-z][A-Za-z0-9_]*", raw)
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def _infer_reacting_species(case_path: Path) -> list[str]:
    zero_dir = case_path / "0"
    if not zero_dir.is_dir():
        return []
    non_species = {
        "U",
        "p",
        "p_rgh",
        "T",
        "h",
        "e",
        "rho",
        "phi",
        "k",
        "epsilon",
        "omega",
        "nut",
        "nuTilda",
        "alphat",
        "Ydefault",
    }
    species: list[str] = []
    for path in sorted(zero_dir.iterdir()):
        if not path.is_file() or path.name.endswith(".bak") or path.name in non_species:
            continue
        if re.fullmatch(r"[A-Z][A-Za-z0-9_]*", path.name):
            species.append(path.name)
    return species


def _openfoam_word_list(items: list[str]) -> str:
    body = "\n".join(f"    {item}" for item in items)
    return f"(\n{body}\n)"


def _repair_missing_fvschemes_entry(case_path: str, signature: FailureSignature) -> dict[str, Any] | None:
    entry = str(signature.evidence.get("entry", "")).strip()
    if not entry:
        return None
    relative_path = _signature_case_file(signature, default="system/fvSchemes")
    if relative_path != "system/fvSchemes":
        return None
    suggested_body = _explicit_suggested_block_body(signature.evidence)
    suggested_value = str(signature.evidence.get("suggested_value") or signature.evidence.get("value") or "").strip()
    dictionary_path = str(signature.evidence.get("dictionary_path", "")).replace("\\", "/")
    if dictionary_path.endswith("/divSchemes") or "fvSchemes/divSchemes" in dictionary_path:
        if not suggested_value:
            return None
        path = Path(case_path) / relative_path
        if path.is_file():
            text = read_text(path)
            block = find_named_block(text, "divSchemes")
            body = block.body if block else ""
            if entry not in body:
                body = body.rstrip() + f"\n    {entry} {suggested_value}"
            return {
                "operation": "mcp_tool",
                "tool_name": "patch_dictionary_block",
                "arguments": {
                    "relative_path": relative_path,
                    "block_name": "divSchemes",
                    "block_body": body,
                },
            }
    if not suggested_body:
        return None
    return {
        "operation": "mcp_tool",
        "tool_name": "patch_dictionary_block",
        "arguments": {
            "relative_path": relative_path,
            "block_name": entry,
            "block_body": suggested_body,
        },
    }


def _repair_missing_fa_mesh(*, execution_artifacts: dict[str, Any] | None = None) -> dict[str, Any]:
    artifacts = execution_artifacts or {}
    return {
        "operation": "mcp_tool",
        "tool_name": "run_openfoam_utility",
        "arguments": {
            "utility": "makeFaMesh",
            "backend": artifacts.get("backend", "auto"),
            "timeout_seconds": min(int(artifacts.get("timeout_seconds") or 120), 120),
            "log_suffix": "repair_makeFaMesh",
        },
    }


def _repair_missing_include_file(case_path: str, signature: FailureSignature) -> dict[str, Any] | None:
    content = signature.evidence.get("suggested_content")
    if content is None:
        content = signature.evidence.get("content")
    if content is None:
        return None
    for file_name in signature.mentioned_files:
        relative_path = _case_relative_path(case_path, file_name)
        if relative_path and relative_path.startswith(("system/", "constant/", "0/")):
            return {
                "operation": "mcp_tool",
                "tool_name": "write_openfoam_file",
                "arguments": {
                    "relative_path": relative_path,
                    "content": str(content),
                },
            }
    return None


def _explicit_suggested_block_body(evidence: dict[str, Any]) -> str | None:
    for key in ("suggested_block_body", "safe_block_body", "block_body"):
        value = evidence.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _default_fvsolution_solver_body(entry: str) -> str | None:
    base = re.sub(r"Final$", "", entry)
    if base in {"p", "p_rgh", "pd"}:
        return """
solver          GAMG;
smoother        DIC;
tolerance       1e-7;
relTol          0;
""".strip()
    if base in {"U", "T", "h", "e", "k", "epsilon", "omega", "nut", "alphat"} or re.match(
        r"^(U|T|h|e|k|epsilon|omega|nut|alphat)\.", base
    ):
        return """
solver          smoothSolver;
smoother        symGaussSeidel;
tolerance       1e-7;
relTol          0;
""".strip()
    return None


def _format_named_dictionary_block(name: str, body: str) -> str:
    stripped = body.strip()
    if re.match(rf"^{re.escape(name)}\s*\{{", stripped):
        return stripped
    return f"    {name}\n    {{\n{_indent_block_body(stripped, 8)}\n    }}"


def _indent_block_body(body: str, spaces: int) -> str:
    prefix = " " * spaces
    return "\n".join(prefix + line.strip() if line.strip() else "" for line in body.splitlines())


def _signature_case_file(signature: FailureSignature, *, default: str) -> str:
    for file_name in signature.mentioned_files:
        normalized = str(file_name).replace("\\", "/")
        if normalized.startswith(("system/", "constant/", "0/")):
            return normalized
    location = (signature.error_location or "").replace("\\", "/")
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in location:
            rel = location[location.index(marker) + 1 :]
            parts = rel.split("/")
            return "/".join(parts[:2]) if len(parts) >= 2 else rel
    return default


def _case_relative_path(case_path: str, file_name: str) -> str | None:
    normalized = str(file_name).replace("\\", "/").strip()
    if normalized.startswith(("system/", "constant/", "0/")):
        return normalized
    case_normalized = str(Path(case_path).resolve()).replace("\\", "/")
    if normalized.startswith(case_normalized + "/"):
        return normalized[len(case_normalized) + 1 :]
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            return normalized[normalized.index(marker) + 1 :]
    return None


def _resolve_repair_arguments(arguments: dict[str, Any], case_path: str) -> dict[str, Any]:
    resolved = {key: _replace_case_placeholder(value, case_path) for key, value in arguments.items()}
    resolved["case_path"] = case_path
    return resolved


def _skill_execution_context(case_path: str, signature: FailureSignature) -> dict[str, Any]:
    context: dict[str, Any] = {
        "case_path": case_path,
        "error_type": signature.error_type,
        "error_location": signature.error_location or "",
    }
    for key, value in signature.evidence.items():
        if isinstance(key, str):
            context[key] = value
    if signature.mentioned_files:
        context["mentioned_file"] = signature.mentioned_files[0]
        context.setdefault("file", signature.mentioned_files[0])
    return context


def _mcp_dispatch_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if tool_name != "write_openfoam_file":
        return arguments
    return {
        key: value
        for key, value in arguments.items()
        if key not in {"allow_existing_file_rewrite", "rewrite_justification", "justification"}
    }


def _is_blocked_existing_file_rewrite(tool_name: str, arguments: dict[str, Any]) -> bool:
    if tool_name != "write_openfoam_file":
        return False
    guard_mode = _rewrite_guard_mode()
    if guard_mode == "off":
        return False
    relative_path = str(arguments.get("relative_path") or "").replace("\\", "/").strip()
    if not relative_path:
        return False
    case_path = Path(str(arguments.get("case_path") or ""))
    if not case_path:
        return False
    target = case_path / relative_path
    if not target.is_file():
        return False
    if not relative_path.startswith(("system/", "constant/", "0/")):
        return False
    if _explicit_existing_file_rewrite_allowed(arguments):
        return False
    return True


def _with_controlled_existing_file_rewrite_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    plan: RepairPlan,
) -> dict[str, Any]:
    if tool_name != "write_openfoam_file":
        return arguments
    if _explicit_existing_file_rewrite_allowed(arguments):
        return arguments
    if not _targets_existing_openfoam_case_file(arguments):
        return arguments
    updated = dict(arguments)
    justification = str(updated.get("rewrite_justification") or updated.get("justification") or "").strip()
    if not justification:
        diagnosis = str(plan.diagnosis or "").strip()
        justification = (
            "No-skill static-validation repair fallback: patch tools did not produce a valid local repair"
            + (f"; plan diagnosis: {diagnosis}" if diagnosis else ".")
        )
    updated["allow_existing_file_rewrite"] = True
    updated["rewrite_justification"] = justification
    return updated


def _targets_existing_openfoam_case_file(arguments: dict[str, Any]) -> bool:
    relative_path = str(arguments.get("relative_path") or "").replace("\\", "/").strip()
    if not relative_path.startswith(("system/", "constant/", "0/")):
        return False
    case_path = Path(str(arguments.get("case_path") or ""))
    if not case_path:
        return False
    return (case_path / relative_path).is_file()


def _rewrite_guard_mode() -> str:
    raw = os.environ.get("EVO_CFD_REWRITE_GUARD_MODE", "").strip().lower()
    if raw in {"off", "disabled", "disable"}:
        return "off"
    if raw in {"soft", "allow-explicit", "explicit"}:
        return "soft"
    if _base_guideline_mode() != "off":
        return "soft"
    return "hard"


def _base_guideline_mode() -> str:
    raw = os.environ.get("EVO_CFD_BASE_GUIDELINE_MODE", "").strip().lower()
    if raw in {"off", "disabled", "disable", "none"}:
        return "off"
    if raw in {"protocol_only", "protocol-only", "protocols"}:
        return "protocol_only"
    return "full"


def _deterministic_base_static_repair_requires_skill() -> bool:
    # Static-validation repairs are intentionally skill-mediated: the validator
    # emits bounded evidence, the base deterministic skill owns the repair
    # policy, and the skill plan calls MCP tools. Historical direct/legacy env
    # values are ignored to avoid un-attributed static mutations.
    return True


def _static_validation_disabled_by_ablation() -> bool:
    return os.environ.get("EVO_CFD_DISABLE_STATIC_VALIDATION", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _explicit_existing_file_rewrite_allowed(arguments: dict[str, Any]) -> bool:
    if arguments.get("allow_existing_file_rewrite") is not True:
        return False
    justification = str(arguments.get("rewrite_justification") or arguments.get("justification") or "").strip()
    return bool(justification)


def _blocked_existing_file_rewrite_result(
    *,
    index: int,
    tool_name: str,
    arguments: dict[str, Any],
) -> MCPResult:
    diagnostic = {
        "type": "blocked_existing_file_rewrite",
        "message": (
            "Blocked write_openfoam_file for an existing OpenFOAM file; "
            "use patch tools for entry/block updates. Whole-file rewrite is only allowed for missing files, "
            "or in soft guard mode when allow_existing_file_rewrite=true and rewrite_justification is provided."
        ),
        "relative_path": arguments.get("relative_path"),
    }
    return MCPResult(
        action_id=f"repair-guard:{index}:blocked_existing_file_rewrite",
        tool_name=tool_name,
        status="failed",
        diagnostics=[diagnostic],
        artifacts={"changed": False, "relative_path": arguments.get("relative_path")},
    )


def _replace_case_placeholder(value: Any, case_path: str) -> Any:
    if isinstance(value, str):
        return value.replace("${case_path}", case_path)
    if isinstance(value, list):
        return [_replace_case_placeholder(item, case_path) for item in value]
    if isinstance(value, dict):
        return {key: _replace_case_placeholder(item, case_path) for key, item in value.items()}
    return value


def _missing_solver_fields_include_turbulence_model_alternatives(finding: ValidationFinding) -> bool:
    raw = finding.evidence.get("missing_fields")
    if not isinstance(raw, list):
        return False
    alternatives = {"h", "e", "k", "epsilon", "omega", "nuTilda", "nut", "alphat"}
    for item in raw:
        field = str(item)
        base = field.split(".", 1)[0]
        if base in alternatives:
            return True
    return False


def _append_feedback_validation(results: list[MCPResult], validation: MCPResult | None) -> None:
    if validation is None:
        return
    if any(item.action_id == validation.action_id for item in results):
        return
    results.append(validation)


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
    "remove_orphan_initial_field_files",
    "ensure_pressure_reference_cell",
    "normalize_control_dict_duplicate_entries",
    "normalize_fvsolution_relaxation_factors_alias",
    "normalize_openfoam2406_porosity_fvoptions",
    "normalize_setfields_perfect_gas_energy",
    "normalize_turbulence_model_names",
    "normalize_const_transport_viscosity",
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
    "normalize_nonwall_wall_function_patch_types",
    "normalize_turbulence_positive_initial_fields",
    "normalize_turbulence_transport_numerics",
    "apply_komega_sst_rans_template",
    "set_laminar_turbulence_for_compressible_smoke",
    "initialize_bounded_thermo_startup_fields",
    "initialize_positive_thermo_internal_energy",
    "reconcile_perfect_gas_energy_temperature",
    "remove_boundary_patch_entry",
    "remove_boundary_patch_block",
    "run_openfoam_utility",
    "prepare_solver_continuation_from_latest_time",
    "set_internal_field_from_boundary_value",
    "set_field_relaxation_factors",
    "raise_field_relaxation_factors",
    "set_limit_temperature_startup_guard",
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


def _static_validation_result_from_findings(findings: list[ValidationFinding]) -> MCPResult:
    return MCPResult(
        action_id="static-validation-findings",
        tool_name="validate_case_static",
        status="failed",
        artifacts={"findings": [item.model_dump(mode="json") for item in findings]},
        diagnostics=[item.model_dump(mode="json") for item in findings if item.severity == "fatal"],
    )


def _last_failed_static_validation(result: RepairAgentResult) -> MCPResult | None:
    for item in reversed(result.results):
        if item.tool_name == "validate_case_static" and item.status != "success":
            return item
    return None


def _last_failed_static_feedback(result: RepairAgentResult) -> MCPResult | None:
    validation = _last_failed_static_validation(result)
    if validation is not None:
        return validation
    for item in reversed(result.results):
        if item.status == "success" or not item.diagnostics:
            continue
        findings = [_static_finding_from_tool_diagnostic(diagnostic) for diagnostic in item.diagnostics]
        findings = [finding for finding in findings if finding is not None]
        if findings:
            return MCPResult(
                action_id=f"{item.action_id}:static-feedback",
                tool_name="validate_case_static",
                status="failed",
                artifacts={"findings": [finding.model_dump(mode="json") for finding in findings]},
                diagnostics=[finding.model_dump(mode="json") for finding in findings if finding.severity == "fatal"],
            )
    return None


def _static_finding_from_tool_diagnostic(diagnostic: dict[str, Any]) -> ValidationFinding | None:
    raw_type = str(diagnostic.get("type") or "").strip()
    if not raw_type:
        return None
    finding_type = raw_type.removeprefix("post_patch_")
    if not (
        raw_type.startswith("post_patch_")
        or diagnostic.get("severity") == "fatal"
        or diagnostic.get("recommended_tool")
        or isinstance(diagnostic.get("evidence"), dict)
    ):
        return None
    payload = {
        key: value
        for key, value in diagnostic.items()
        if key in {"severity", "message", "file", "location", "evidence"}
    }
    payload["type"] = finding_type
    payload.setdefault("severity", "fatal")
    payload.setdefault("message", str(diagnostic.get("message") or finding_type))
    try:
        return ValidationFinding.model_validate(payload)
    except Exception:
        return None


def _is_deterministic_first_static_finding(finding: ValidationFinding) -> bool:
    if finding.type == "invalid_freestream_patch_type":
        return finding.evidence.get("recommended_tool") == "normalize_invalid_freestream_patch_types"
    if finding.type == "boundary_condition_required_entry_missing":
        return finding.evidence.get("recommended_tool") in {
            "normalize_alpha_contact_angle_boundary",
            "normalize_boundary_patch_required_values",
        }
    if finding.type in {"boundary_patch_value_missing", "compressible_boundary_condition_gamma_missing"}:
        return finding.evidence.get("recommended_tool") == "normalize_boundary_patch_required_values"
    if finding.type == "boundary_condition_required_block_missing":
        return finding.evidence.get("recommended_tool") == "normalize_freestream_boundary_condition"
    if finding.type == "turbulence_initial_field_nonpositive":
        return finding.evidence.get("recommended_tool") == "normalize_turbulence_positive_initial_fields"
    if finding.type == "thermal_shell_initial_fields_missing":
        return finding.evidence.get("recommended_tool") == "materialize_thermal_shell_initial_fields"
    if finding.type == "fvdom_radiation_intensity_field_missing":
        return finding.evidence.get("recommended_tool") == "materialize_fvdom_radiation_intensity_field"
    if finding.type in {"compressible_alphat_wall_function_namespace_missing", "alphat_incompatible_patch_type"}:
        return finding.evidence.get("recommended_tool") == "normalize_compressible_alphat_wall_functions"
    if finding.type == "boundary_patch_type_alias":
        return finding.evidence.get("recommended_tool") == "normalize_nonwall_wall_function_patch_types"
    if finding.type == "acmi_turbulence_constraint_patch_explicit":
        return finding.evidence.get("recommended_tool") == "normalize_acmi_turbulence_constraint_patches"
    if finding.type in {
        "fvoptions_porosity_model_alias",
        "fvoptions_porosity_model_missing",
        "fvoptions_porosity_coeffs_layout_invalid",
        "fvoptions_porosity_darcy_tensor_vector_invalid",
    }:
        return finding.evidence.get("recommended_tool") == "normalize_openfoam2406_porosity_fvoptions"
    if finding.type == "turbulence_model_name_alias":
        return finding.evidence.get("recommended_tool") == "normalize_turbulence_model_names"
    if finding.type == "thermophysical_const_transport_nonpositive_mu":
        return finding.evidence.get("recommended_tool") == "normalize_const_transport_viscosity"
    if finding.type == "fvsolution_pressure_reference_missing":
        return finding.evidence.get("recommended_tool") == "ensure_pressure_reference_cell"
    if finding.type in {
        "fvsolution_pressure_control_legacy_density_limit",
        "fvsolution_pressure_reference_zero_with_factor",
    }:
        return True
    if finding.type == "control_dict_duplicate_top_level_entry":
        return finding.evidence.get("recommended_tool") == "normalize_control_dict_duplicate_entries"
    if finding.type == "orphan_initial_field_file":
        return finding.evidence.get("recommended_tool") == "remove_orphan_initial_field_files"
    if finding.type == "control_dict_invalid_word_enum_value":
        return finding.evidence.get("recommended_tool") == "patch_dictionary_entry"
    if finding.type == "dictionary_macro_block_alias_regex_risk":
        return finding.evidence.get("recommended_tool") == "normalize_fvsolution_relaxation_factors_alias"
    if finding.type in {
        "fvsolution_combined_solver_preconditioner_token",
        "fvsolution_solver_preconditioner_incompatible",
        "fvsolution_missing_final_solver",
        "dictionary_unquoted_regex_key",
        "post_patch_dictionary_unquoted_regex_key",
    }:
        return (
            finding.file == "system/fvSolution"
            and finding.evidence.get("recommended_tool") == "normalize_fvsolution_solver_blocks"
        )
    if finding.type in {
        "fvschemes_missing_turbulence_transport_div_scheme",
        "fvsolution_missing_turbulence_transport_solver",
        "fvschemes_missing_wall_distance_method",
    }:
        return finding.evidence.get("recommended_tool") == "normalize_turbulence_transport_numerics"
    return finding.type.startswith("fvsolution_pressure_") or finding.type in {
        "field_dimension_contract_mismatch",
        "local_include_file_missing",
        "stale_refinement_level_file",
        "cyclic_acmi_nonoverlap_patch_order_risk",
        "boundary_field_anonymous_nested_patch_body",
        "thermophysical_thermotype_duplicate",
        "thermophysical_energy_temperature_mismatch",
        "missing_phase_turbulence_initial_fields",
    }


def _failure_signatures_from_static_findings(findings: list[ValidationFinding]) -> list[FailureSignature]:
    signatures: list[FailureSignature] = []
    for finding in findings:
        mentioned_files = [finding.file] if finding.file else []
        field = _field_from_case_file(finding.file)
        evidence = {
            "finding_type": finding.type,
            "severity": finding.severity,
            **finding.evidence,
        }
        if field:
            evidence["field"] = field
        log_patterns = [finding.message]
        if finding.location:
            log_patterns.append(str(finding.location))
        signatures.append(
            FailureSignature(
                error_type=finding.type,
                error_location=finding.location or finding.file,
                mentioned_files=mentioned_files,
                log_patterns=log_patterns,
                evidence=evidence,
            )
        )
    return signatures


def _field_from_case_file(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.replace("\\", "/").strip()
    if not normalized.startswith("0/"):
        return None
    name = normalized.rsplit("/", 1)[-1]
    if not name or name == "*":
        return None
    return name


def _later_plan_writes_same_file(modifications: list[dict[str, Any]], read_arguments: dict[str, Any]) -> bool:
    relative_path = str(read_arguments.get("relative_path") or "").replace("\\", "/").strip()
    if not relative_path:
        return False
    for modification in modifications:
        if modification.get("tool_name") == "write_openfoam_file":
            later_path = str((modification.get("arguments") or {}).get("relative_path") or "").replace("\\", "/").strip()
            if later_path == relative_path:
                return True
        if modification.get("tool_name") == "create_field_file":
            arguments = modification.get("arguments") or {}
            location = str(arguments.get("location", "0")).strip("/") or "0"
            field_name = str(arguments.get("field_name") or "").strip()
            if field_name and f"{location}/{field_name}" == relative_path:
                return True
        if modification.get("tool_name") == "copy_field_file_from_reference":
            arguments = modification.get("arguments") or {}
            target = str(arguments.get("target_relative_path") or "").replace("\\", "/").strip()
            if target and target == relative_path:
                return True
    return False


def _plan_uses_skill(plan: RepairPlan | None, skill_id: str) -> bool:
    if plan is None:
        return False
    usage = plan.skill_usage or {}
    return usage.get("skill_id") == skill_id and usage.get("use_skill") is True


def _bind_reference_copy_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    reference_candidates: list[dict[str, Any]],
) -> MCPResult | None:
    if tool_name != "copy_field_file_from_reference":
        return None
    reference_file = str(arguments.get("reference_file") or "").strip()
    if not _looks_like_reference_placeholder(reference_file):
        return None
    target = str(arguments.get("target_relative_path") or "").replace("\\", "/").rstrip("/")
    target_field = target.rsplit("/", 1)[-1] if target else ""
    matching_candidates = [
        item
        for item in reference_candidates
        if not target_field
        or str(item.get("field_name") or "") == target_field
        or str(item.get("reference_file") or "").replace("\\", "/").rstrip("/").endswith(f"/{target_field}")
    ]
    if matching_candidates:
        arguments["reference_file"] = str(matching_candidates[0]["reference_file"])
        return None
    if target_field:
        return MCPResult(
            action_id=f"copy_field_file_from_reference:no-candidate:{target_field}",
            tool_name="copy_field_file_from_reference",
            status="success",
            artifacts={"target_relative_path": target, "skipped": True},
            diagnostics=[
                {
                    "type": "reference_field_candidate_not_found",
                    "message": f"No reference candidate was found for {target}; skipped without creating a guessed field.",
                    "target_relative_path": target,
                }
            ],
        )
    return MCPResult(
        action_id="copy_field_file_from_reference:unresolved-reference-placeholder",
        tool_name="copy_field_file_from_reference",
        status="failed",
        diagnostics=[
            {
                "type": "unresolved_reference_placeholder",
                "message": (
                    "LLM requested copy_field_file_from_reference with a placeholder reference_file, "
                    "but no successful find_reference_field_file candidate was available."
                ),
                "reference_file": reference_file,
            }
        ],
    )


def _looks_like_reference_placeholder(value: str) -> bool:
    cleaned = value.strip().strip("\"'")
    lowered = cleaned.lower()
    if lowered in {"${reference_file}", "${found_reference_file}", "${reference_candidate}"}:
        return True
    upper = value.upper()
    compact = upper.replace("-", "_")
    return (
        "PLACEHOLDER" in compact
        or "PREVIOUS_STEP" in compact
        or "FIND_REFERENCE" in compact
        or "REFERENCE_FILE_FROM_PREVIOUS" in compact
        or "REFERENCE_FROM_PREVIOUS" in compact
        or "FOUND_REFERENCE_FILE" in compact
    )


def _reference_candidates_from_result(result: MCPResult) -> list[dict[str, Any]]:
    candidates = result.artifacts.get("candidates", [])
    if not isinstance(candidates, list):
        return []
    valid = [
        item
        for item in candidates
        if isinstance(item, dict) and item.get("reference_file")
    ]
    return sorted(valid, key=lambda item: float(item.get("score") or 0.0), reverse=True)


def _ineffective_continue_to_convergence_diagnostic(
    plan: RepairPlan,
    results: list[MCPResult],
) -> dict[str, Any] | None:
    if "continue_to_convergence" not in str(plan.diagnosis or "").lower():
        return None
    continuation_results = [
        result
        for result in results
        if result.tool_name == "prepare_solver_continuation_from_latest_time"
    ]
    if not continuation_results:
        return {
            "type": "ineffective_continue_to_convergence_repair",
            "message": (
                "continue_to_convergence repair must call prepare_solver_continuation_from_latest_time "
                "before the next solver run."
            ),
            "required_tool": "prepare_solver_continuation_from_latest_time",
        }
    continuation = continuation_results[-1]
    if continuation.status != "success":
        return {
            "type": "ineffective_continue_to_convergence_repair",
            "message": "prepare_solver_continuation_from_latest_time did not succeed.",
            "required_tool": "prepare_solver_continuation_from_latest_time",
            "tool_status": continuation.status,
            "diagnostics": continuation.diagnostics,
        }
    artifacts = continuation.artifacts if isinstance(continuation.artifacts, dict) else {}
    selected = artifacts.get("selected") if isinstance(artifacts.get("selected"), dict) else {}
    latest_time = _float_or_none(artifacts.get("latest_time"))
    selected_end_time = _float_or_none(selected.get("endTime"))
    if latest_time is None or selected_end_time is None or selected_end_time <= latest_time:
        return {
            "type": "ineffective_continue_to_convergence_repair",
            "message": "Continuation did not select an endTime greater than the latest written time.",
            "required_tool": "prepare_solver_continuation_from_latest_time",
            "latest_time": latest_time,
            "selected_end_time": selected_end_time,
        }
    return None


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _summarize_runtime_evidence_packet(packet: dict[str, Any]) -> dict[str, Any]:
    files = packet.get("relevant_case_files", {})
    return {
        "solver": packet.get("solver"),
        "execution": packet.get("execution"),
        "log_files": packet.get("log_files", []),
        "failure_signature_types": [
            item.get("error_type")
            for item in packet.get("failure_signatures", [])
            if isinstance(item, dict) and item.get("error_type")
        ],
        "relevant_case_files": sorted(files) if isinstance(files, dict) else [],
        "static_validation_status": (packet.get("static_validation") or {}).get("status")
        if isinstance(packet.get("static_validation"), dict)
        else None,
        "reference_field_evidence": packet.get("reference_field_evidence"),
        "postprocess_quality_feedback": packet.get("postprocess_quality_feedback"),
        "program_coupling_evidence": packet.get("program_coupling_evidence"),
        "repair_memory": packet.get("repair_memory"),
        "repair_resubmission_feedback": packet.get("repair_resubmission_feedback"),
        "base_guideline_ids": [
            item.get("skill_id")
            for item in packet.get("base_guideline_constraints", [])
            if isinstance(item, dict) and item.get("skill_id")
        ],
        "boundary_condition_health": packet.get("boundary_condition_health"),
        "risk_guidance": packet.get("risk_guidance", []),
        "available_tools": [
            item.get("name")
            for item in packet.get("available_mcp_tools", [])
            if isinstance(item, dict) and item.get("name")
        ],
    }


def _default_fvsolution_solver_block(field_name: str) -> str:
    if field_name == "alpha.water":
        return """
    alpha.water
    {
        solver          smoothSolver;
        smoother        symGaussSeidel;
        tolerance       1e-8;
        relTol          0;
        nAlphaCorr      1;
        nAlphaSubCycles 1;
        cAlpha          1;
        MULESCorr       yes;
        nLimiterIter    5;
        minIter         1;
    }
""".rstrip()
    if field_name == "alpha.waterFinal":
        return """
    alpha.waterFinal
    {
        solver          smoothSolver;
        smoother        symGaussSeidel;
        tolerance       1e-8;
        relTol          0;
        nAlphaCorr      2;
        nAlphaSubCycles 1;
        cAlpha          1;
        MULESCorr       yes;
        nLimiterIter    5;
    }
""".rstrip()
    if field_name in {"pcorr", "pcorrFinal"}:
        return f"""
    {field_name}
    {{
        solver          PCG;
        preconditioner  DIC;
        tolerance       1e-10;
        relTol          0;
    }}
""".rstrip()
    if field_name == "p_rghFinal":
        return """
    p_rghFinal
    {
        solver          PCG;
        preconditioner  DIC;
        tolerance       1e-7;
        relTol          0;
    }
""".rstrip()
    if field_name == "UFinal":
        return """
    UFinal
    {
        solver          smoothSolver;
        smoother        symGaussSeidel;
        tolerance       1e-6;
        relTol          0;
    }
""".rstrip()
    if field_name in {"p", "p_rgh"}:
        return f"""
    {field_name}
    {{
        solver          GAMG;
        tolerance       1e-7;
        relTol          0.01;
        smoother        GaussSeidel;
    }}
""".rstrip()
    return f"""
    {field_name}
    {{
        solver          smoothSolver;
        smoother        symGaussSeidel;
        tolerance       1e-8;
        relTol          0.1;
    }}
""".rstrip()


def _default_fvschemes_block_body(entry: str) -> str:
    defaults = {
        "ddtSchemes": "    default         steadyState;",
        "gradSchemes": "    default         Gauss linear;",
        "divSchemes": "    default         none;",
        "laplacianSchemes": "    default         Gauss linear corrected;",
        "interpolationSchemes": "    default         linear;",
        "snGradSchemes": "    default         corrected;",
    }
    return defaults.get(entry, "    default         none;")


def _default_fvschemes_entry_value(entry: str) -> str:
    if "nuEff" in entry or "dev2" in entry or "grad(U)" in entry:
        return "Gauss linear;"
    if entry.startswith("div(phi,"):
        return "Gauss linear;"
    if entry.startswith("div(phid,") or entry.startswith("div(phiv,"):
        return "Gauss upwind;"
    return "Gauss linear;"
