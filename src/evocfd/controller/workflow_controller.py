from __future__ import annotations

import base64
import json
import math
import re
import shutil
import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from evocfd.agents import NumericalStabilityDiagnosticAgent, PostprocessDecisionAgent, RepairAgent
from evocfd.contracts import FailureSignature, MCPResult
from evocfd.mcp_server import MCPDispatcher
from evocfd.mcp_server.tools.foam_dict import parse_boundary_field
from evocfd.skills import SkillRegistry, evaluate_applicability, finalize_deferred_repair_skill_feedback, retrieve_skills
from evocfd.traces import TraceStore


DEFAULT_CONVERGENCE_RESIDUAL_THRESHOLD = 1e-6
CONTINUITY_ERROR_NUMERICAL_INSTABILITY_THRESHOLD = 1e4
POSTPROCESS_CONTINUITY_NUMERICAL_STRESS_THRESHOLD = 1e-3
SOLVER_ITERATION_STRESS_THRESHOLD = 1000
SOLVER_RESIDUAL_STRESS_THRESHOLD = 1e-2
POSTPROCESS_BEST_CHECKPOINT_DIR = "postprocess_best_checkpoint"
RESIDUAL_PLATEAU_MIN_SAMPLES = 10
RESIDUAL_PLATEAU_MAX_WINDOW = 200
RESIDUAL_PLATEAU_MAX_RELATIVE_IMPROVEMENT = 0.005
RESIDUAL_PLATEAU_MAX_RELATIVE_WORSENING = 0.005
RESIDUAL_PLATEAU_MAX_COEFFICIENT_OF_VARIATION = 0.10
RESIDUAL_PLATEAU_REFERENCE_BAND_MULTIPLIER = 100.0
RESIDUAL_VLM_GATE_DIR = "residual_vlm_gate"
RESIDUAL_VLM_PLOT_MIN_LOG_SPAN_DECADES = 0.12
RESIDUAL_VLM_PLOT_LOG_PADDING_FRACTION = 0.08
DEFAULT_RESIDUAL_VLM_MODEL = "ZHIPU/GLM-5.3-Flash"
DEFAULT_RESIDUAL_VLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
CONSERVATIVE_PLATEAU_MIN_CONFIRMATION_NODES = 1
CONSERVATIVE_PLATEAU_NEAR_ITERATION_FRACTION = 0.90
CONSERVATIVE_PLATEAU_NEAR_ITERATION_MIN_COUNT = 3
CONSERVATIVE_PLATEAU_RECENT_RECORD_WINDOW = 24
CONSERVATIVE_PLATEAU_ADAPTIVE_ITERATION_CAP_MIN = 300


@dataclass(frozen=True)
class WorkflowBudget:
    max_repair_attempts: int = 5
    solver_timeout_seconds: int = 120
    backend: str = "auto"
    require_static_validation_before_solver: bool = True
    skill_context_top_n: int = 3
    external_repair_evidence: dict[str, Any] = field(default_factory=dict)
    smoke_end_time: float | None = None
    smoke_write_interval: float | None = None
    smoke_max_steps: int | None = None
    run_to_convergence: bool = False
    convergence_end_time: float | None = None
    convergence_write_interval: float | None = None
    convergence_residual_threshold: float = DEFAULT_CONVERGENCE_RESIDUAL_THRESHOLD
    clean_outputs_before_solver: bool = False
    enable_postprocess_feedback: bool = True
    repair_postprocess_failures: bool = True
    enable_postprocess_decision_agent: bool = True
    postprocess_reference_spec: dict[str, Any] = field(default_factory=dict)
    postprocess_quality_mode: str = "strict"
    postprocess_default_series_mare_tolerance: float | None = 0.05
    max_solver_continuations: int = 2
    max_uncertain_solver_continuations_before_agent: int = 2
    max_high_continuity_solver_continuations_before_agent: int = 1
    high_continuity_delegation_threshold: float = 1e-3
    max_slow_convergence_solver_continuations_before_agent: int = 4
    slow_convergence_recent_window: int = 4
    slow_convergence_min_improvement_ratio: float = 1.2
    slow_convergence_low_solver_iteration_threshold: int = 250
    solver_continuation_additional_time: float | None = None
    solver_continuation_write_interval: float | None = None
    solver_continuation_fraction_of_latest_time: float | None = 0.5
    enable_residual_vlm_convergence_gate: bool = False
    residual_vlm_model: str = DEFAULT_RESIDUAL_VLM_MODEL
    residual_vlm_base_url: str = DEFAULT_RESIDUAL_VLM_BASE_URL
    residual_vlm_timeout_seconds: int = 120
    residual_vlm_max_tokens: int = 4096


@dataclass(frozen=True)
class WorkflowRunResult:
    trace_id: str
    case_path: Path
    status: str
    final_execution: MCPResult | None = None
    static_validation: MCPResult | None = None
    repair_results: list[Any] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class _BestAttempt:
    attempt: int
    snapshot_path: Path
    execution: MCPResult
    metrics: dict[str, Any]
    solver_state_checkpoint: Path | None = None


@dataclass
class _RepairMemory:
    attempts: list[dict[str, Any]] = field(default_factory=list)
    transitions: list[dict[str, Any]] = field(default_factory=list)
    last_repair: dict[str, Any] | None = None
    rollback_count: int = 0
    ineffective_count: int = 0


@dataclass
class _WorkflowResumeState:
    solver_attempt: int = 0
    repair_attempts: int = 0
    direct_numerical_repairs: int = 0
    solver_continuations: int = 0
    repair_memory: _RepairMemory = field(default_factory=_RepairMemory)
    best_attempt: _BestAttempt | None = None


class WorkflowController:
    """Bounded setup/execution/repair loop for an existing OpenFOAM case."""

    def __init__(
        self,
        *,
        dispatcher: MCPDispatcher,
        trace_store: TraceStore,
        skill_registry: SkillRegistry | None = None,
        skill_registry_version: str = "baseline",
        base_guideline_registry: SkillRegistry | None = None,
        base_guideline_registry_version: str = "baseline",
        repair_client: object | None = None,
        residual_vlm_client: object | None = None,
        budget: WorkflowBudget | None = None,
    ) -> None:
        self.dispatcher = dispatcher
        self.trace_store = trace_store
        self.skill_registry = skill_registry
        self.skill_registry_version = skill_registry_version
        self.base_guideline_registry = base_guideline_registry
        self.base_guideline_registry_version = base_guideline_registry_version
        self.repair_client = repair_client
        self.residual_vlm_client = residual_vlm_client
        self.budget = budget or WorkflowBudget()
        self._preserve_solver_controls_once = False
        self._preserve_solver_outputs_once = False
        self._continuation_mode_active = False
        self._clean_restart_after_physical_repair_once = False

    def run_existing_case(
        self,
        case_path: str | Path,
        *,
        trace_id: str | None = None,
        solver: str | None = None,
        log_suffix_prefix: str = "workflow",
        resume_workflow_state: bool = False,
        retry_last_solver_attempt: bool = False,
        resume_active_continuation: bool = False,
    ) -> WorkflowRunResult:
        root = Path(case_path).resolve()
        trace_id = trace_id or f"workflow-{uuid4().hex[:12]}"
        existing_workflow_events: list[dict[str, Any]] = []
        try:
            existing_trace = self.trace_store.load(trace_id)
            existing_workflow_events = [dict(event) for event in existing_trace.workflow_events]
        except FileNotFoundError:
            self.trace_store.create(trace_id, root.name)
        resume_state = (
            _workflow_resume_state_from_events(
                existing_workflow_events,
                retry_last_solver_attempt=retry_last_solver_attempt,
            )
            if resume_workflow_state
            else _WorkflowResumeState()
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_started",
                "case_path": str(root),
                "budget": self.budget.__dict__,
            },
        )
        if resume_workflow_state:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_state_resumed_from_trace",
                    "source_event_count": len(existing_workflow_events),
                    "solver_attempt": resume_state.solver_attempt,
                    "repair_attempts": resume_state.repair_attempts,
                    "direct_numerical_repairs": resume_state.direct_numerical_repairs,
                    "solver_continuations": resume_state.solver_continuations,
                    "retry_last_solver_attempt": retry_last_solver_attempt,
                    "resume_active_continuation": resume_active_continuation,
                    "best_attempt": (
                        {
                            "attempt": resume_state.best_attempt.attempt,
                            "run_metrics": resume_state.best_attempt.metrics,
                            "snapshot_path": str(resume_state.best_attempt.snapshot_path),
                            "solver_state_checkpoint": (
                                str(resume_state.best_attempt.solver_state_checkpoint)
                                if resume_state.best_attempt.solver_state_checkpoint is not None
                                else None
                            ),
                        }
                        if resume_state.best_attempt is not None
                        else None
                    ),
                    "repair_memory": {
                        "attempt_count": len(resume_state.repair_memory.attempts),
                        "transition_count": len(resume_state.repair_memory.transitions),
                        "rollback_count": resume_state.repair_memory.rollback_count,
                        "ineffective_count": resume_state.repair_memory.ineffective_count,
                    },
                },
            )

        if solver:
            self._lock_solver_application(root, solver, trace_id)

        skill_assisted_workflow = self._has_skill_context()
        initial_repair_results: list[Any] = []
        static_validation: MCPResult | None = None
        if self.budget.require_static_validation_before_solver:
            static_validation = self.dispatcher.dispatch(
                "validate_case_static",
                {"case_path": str(root)},
                trace_id=trace_id,
            )
            if static_validation.status != "success":
                repair = RepairAgent(
                    self.dispatcher,
                    trace_store=self.trace_store,
                    skill_registry=self.skill_registry,
                    skill_registry_version=self.skill_registry_version,
                    base_guideline_registry=self.base_guideline_registry,
                    base_guideline_registry_version=self.base_guideline_registry_version,
                    planning_client=self.repair_client,
                    defer_skill_feedback_score=True,
                    skill_context_top_n=self.budget.skill_context_top_n,
                ).repair_static_findings(
                    str(root),
                    static_validation.artifacts.get("findings", []),
                    trace_id=trace_id,
                    external_repair_evidence=_workflow_external_repair_evidence(self.budget),
                )
                if repair.status != "success":
                    if not skill_assisted_workflow:
                        return self._finish(
                            trace_id,
                            root,
                            "failed",
                            static_validation=static_validation,
                            repair_results=[repair],
                            diagnostics=repair.diagnostics,
                        )
                    initial_repair_results.append(repair)
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": "workflow_initial_static_repair_failed_solver_fallback",
                            "reason": (
                                "static repair did not produce a valid case; continue to solver/runtime feedback "
                                "under the normal repair budget instead of ending the full workflow early"
                            ),
                            "diagnostics": repair.diagnostics,
                        },
                    )

        repair_results: list[Any] = list(initial_repair_results)
        final_execution: MCPResult | None = None
        repair_attempts = resume_state.repair_attempts
        solver_attempt = resume_state.solver_attempt
        direct_numerical_repairs = resume_state.direct_numerical_repairs
        solver_continuations = resume_state.solver_continuations
        numerical_diagnostic_evidence: dict[str, Any] | None = None
        best_attempt: _BestAttempt | None = resume_state.best_attempt
        repair_memory = resume_state.repair_memory
        postprocess_quality_history: list[dict[str, Any]] = []
        if resume_active_continuation:
            self._continuation_mode_active = True
            self._preserve_solver_controls_once = True
            self._preserve_solver_outputs_once = True
        while True:
            if solver:
                self._lock_solver_application(root, solver, trace_id)
            self._prepare_solver_smoke_run(root, trace_id)
            self._prepare_postprocessing_for_solver(root, trace_id)
            attempt_snapshot = self._snapshot_case_state(root, trace_id, solver_attempt)
            execution = self.dispatcher.dispatch(
                "run_openfoam_solver",
                {
                    "case_path": str(root),
                    "solver": solver,
                    "backend": self.budget.backend,
                    "timeout_seconds": self.budget.solver_timeout_seconds,
                    "log_suffix": f"{log_suffix_prefix}_attempt{solver_attempt}",
                    "disable_function_objects": _disable_function_objects_for_solver(self.budget),
                },
                trace_id=trace_id,
            )
            attempt_metrics = _execution_run_metrics(execution)
            attempt_record = _repair_memory_attempt_record(
                attempt=solver_attempt,
                execution=execution,
                metrics=attempt_metrics,
                snapshot_path=attempt_snapshot,
            )
            if repair_memory.attempts:
                repair_memory.transitions.append(
                    _repair_memory_transition_record(repair_memory.attempts[-1], attempt_record)
                )
            repair_memory.attempts.append(attempt_record)
            if best_attempt is None or _is_better_attempt(
                attempt_metrics,
                best_attempt.metrics,
                prefer_stabilized_numerical=skill_assisted_workflow,
            ):
                best_attempt = _BestAttempt(
                    attempt=solver_attempt,
                    snapshot_path=attempt_snapshot,
                    execution=execution,
                    metrics=attempt_metrics,
                )
                best_update_event: dict[str, Any] | None = {
                    "type": "workflow_best_attempt_updated",
                    "attempt": solver_attempt,
                    "run_metrics": attempt_metrics,
                    "snapshot_path": str(attempt_snapshot),
                }
            else:
                best_update_event = None

            repair_source_execution = execution
            postprocess_decision_result = None
            progressing_solver_timeout = (
                execution.status != "success"
                and self.budget.run_to_convergence
                and _is_progressing_solver_timeout(execution)
            )
            if (
                execution.status != "success"
                and not progressing_solver_timeout
                and best_attempt is not None
                and solver_attempt != best_attempt.attempt
                and _is_regression(
                    attempt_metrics,
                    best_attempt.metrics,
                    tolerate_near_numerical_progress=skill_assisted_workflow,
                )
            ):
                self._restore_best_attempt_state(root, best_attempt)
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "workflow_rollback_to_best_attempt",
                        "from_attempt": solver_attempt,
                        "to_attempt": best_attempt.attempt,
                        "current_run_metrics": attempt_metrics,
                        "best_run_metrics": best_attempt.metrics,
                        "snapshot_path": str(best_attempt.snapshot_path),
                        "solver_state_checkpoint": (
                            str(best_attempt.solver_state_checkpoint)
                            if best_attempt.solver_state_checkpoint is not None
                            else None
                        ),
                    },
                )
                repair_source_execution = _merge_external_repair_evidence(
                    best_attempt.execution,
                    {
                        "best_so_far_rollback": {
                            "rolled_back_from_attempt": solver_attempt,
                            "best_attempt": best_attempt.attempt,
                            "regressed_run_metrics": attempt_metrics,
                            "best_run_metrics": best_attempt.metrics,
                            "reason": "latest solver attempt regressed versus best-so-far; continue repair from restored best case state",
                            "solver_state_checkpoint": (
                                str(best_attempt.solver_state_checkpoint)
                                if best_attempt.solver_state_checkpoint is not None
                                else None
                            ),
                        }
                    },
                )
                repair_memory.rollback_count += 1
            else:
                repair_memory.rollback_count = 0
            repair_memory.ineffective_count = _trailing_transition_decision_count(
                repair_memory.transitions,
                "change_strategy",
            )
            final_execution = repair_source_execution
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_solver_attempt",
                    "attempt": solver_attempt,
                    "status": execution.status,
                    "solver": execution.artifacts.get("solver"),
                    "log_files": execution.artifacts.get("log_files", []),
                    "run_metrics": attempt_metrics,
                    "snapshot_path": str(attempt_snapshot),
                    "best_attempt": best_attempt.attempt if best_attempt else None,
                },
            )
            if best_update_event:
                self.trace_store.append_workflow_event(trace_id, best_update_event)
            if progressing_solver_timeout:
                convergence_assessment = _progressing_timeout_convergence_assessment(execution, self.budget)
                continuation = self._prepare_unconverged_solver_continuation(
                    root,
                    convergence_assessment,
                    trace_id,
                    solver_continuations=solver_continuations,
                    source="progressing_solver_timeout",
                )
                if continuation is not None:
                    repair_results.append(continuation)
                    solver_continuations += 1
                    solver_attempt += 1
                    continue
                repair_source_execution = _merge_external_repair_evidence(
                    _solver_convergence_feedback_execution_result(
                        execution,
                        convergence_assessment=convergence_assessment,
                    ),
                    {
                        "postprocess_quality_feedback": {
                            "summary": {"failed": 0, "missing": 0, "passed": 0, "total": 0},
                            "comparisons": [],
                            "series_comparisons": [],
                            "physical_feedback": [],
                            "quality_mode": "convergence",
                            "convergence_assessment": convergence_assessment,
                            "message": (
                                "The solver timed out while still advancing. Treat this as an incomplete "
                                "run-to-convergence solve; prefer latestTime continuation before physical edits."
                            ),
                        }
                    },
                )
                final_execution = repair_source_execution
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "workflow_progressing_timeout_requires_convergence_repair",
                        "convergence_assessment": convergence_assessment,
                    },
                )
            if execution.status == "success":
                convergence_assessment: dict[str, Any] | None = None
                postprocess_feedback: MCPResult | None = None
                if self.budget.run_to_convergence:
                    convergence_assessment = _strict_run_to_convergence_assessment(
                        self._assess_solver_convergence_for_postprocess(root, execution, trace_id)
                    )
                    if _postprocess_convergence_requires_repair(convergence_assessment):
                        if _should_probe_postprocess_before_auto_continuation(
                            root,
                            self.trace_store.load(trace_id).workflow_events,
                            self.budget,
                            solver_continuations=solver_continuations,
                        ):
                            postprocess_feedback = self._run_postprocess_feedback(root, trace_id)
                            if postprocess_feedback is not None:
                                probe_record = _postprocess_quality_history_record(
                                    solver_attempt=solver_attempt,
                                    execution=execution,
                                    comparison=postprocess_feedback,
                                    convergence_assessment=convergence_assessment,
                                )
                                saved_history = _postprocess_quality_history_from_saved_comparisons(root)
                                trend_review = _postprocess_trend_review(
                                    [*saved_history, *postprocess_quality_history, probe_record],
                                    tolerance=self.budget.postprocess_default_series_mare_tolerance,
                                )
                                if trend_review is not None:
                                    fv_schemes_summary = _fv_schemes_accuracy_summary(root)
                                    convergence_assessment = {
                                        **convergence_assessment,
                                        "postprocess_trend_review": trend_review,
                                        "fv_schemes_accuracy": fv_schemes_summary,
                                        "recommended_action": (
                                            "numerical_or_scheme_quality_review_before_more_continuation"
                                        ),
                                        "reason": (
                                            "postprocess target improvement has stalled across comparable "
                                            "checkpoints; review numerical scheme quality before spending "
                                            "more continuation budget"
                                        ),
                                    }
                                    self.trace_store.append_workflow_event(
                                        trace_id,
                                        {
                                            "type": "workflow_postprocess_trend_review",
                                            "status": trend_review.get("status"),
                                            "trend_review": trend_review,
                                            "fv_schemes_accuracy": fv_schemes_summary,
                                            "recommended_action": convergence_assessment.get("recommended_action"),
                                        },
                                    )
                        if _postprocess_feedback_satisfies_requested_targets(postprocess_feedback):
                            self.trace_store.append_workflow_event(
                                trace_id,
                                {
                                    "type": "workflow_postprocess_passed_before_auto_continuation",
                                    "reason": (
                                        "postprocess reference targets are already satisfied; "
                                        "skip automatic residual-only continuation and let "
                                        "postprocess decision handling choose the final action"
                                    ),
                                    "summary": postprocess_feedback.artifacts.get("summary"),
                                    "convergence_assessment": convergence_assessment,
                                },
                            )
                        else:
                            continuation = self._prepare_unconverged_solver_continuation(
                                root,
                                convergence_assessment,
                                trace_id,
                                solver_continuations=solver_continuations,
                                source="run_to_convergence_gate",
                            )
                            if continuation is not None:
                                repair_results.append(continuation)
                                solver_continuations += 1
                                solver_attempt += 1
                                continue
                            repair_source_execution = _merge_external_repair_evidence(
                                _solver_convergence_feedback_execution_result(
                                    execution,
                                    convergence_assessment=convergence_assessment,
                                ),
                                {
                                    "postprocess_quality_feedback": {
                                        "summary": {"failed": 0, "missing": 0, "passed": 0, "total": 0},
                                        "comparisons": [],
                                        "series_comparisons": [],
                                        "physical_feedback": [],
                                        "quality_mode": "convergence",
                                        "convergence_assessment": convergence_assessment,
                                        "message": (
                                            "Run-to-convergence mode requires residual convergence before success. "
                                            "If residuals are not converged or convergence is uncertain, prioritize "
                                            "a bounded controlDict endTime/writeInterval continuation before any "
                                            "physical setup edits."
                                        ),
                                    }
                                },
                            )
                            final_execution = repair_source_execution
                            self.trace_store.append_workflow_event(
                                trace_id,
                                {
                                    "type": "workflow_solver_convergence_failed",
                                    "convergence_assessment": convergence_assessment,
                                },
                            )
                            if repair_attempts >= self.budget.max_repair_attempts:
                                return self._finish(
                                    trace_id,
                                    root,
                                    "not_converged",
                                    final_execution=repair_source_execution,
                                    static_validation=static_validation,
                                    repair_results=repair_results,
                                    diagnostics=repair_source_execution.diagnostics,
                                )
                    else:
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "workflow_solver_convergence_satisfied",
                                "convergence_assessment": convergence_assessment,
                            },
                        )
                if postprocess_feedback is None:
                    postprocess_feedback = self._run_postprocess_feedback(root, trace_id)
                if (
                    postprocess_feedback is None
                    and convergence_assessment is not None
                    and _postprocess_convergence_requires_repair(convergence_assessment)
                ):
                    postprocess_feedback = MCPResult(
                        action_id=f"solver_convergence_feedback:{execution.action_id}",
                        tool_name="solver_convergence_feedback",
                        status="failed",
                        artifacts={
                            "summary": {"failed": 0, "missing": 0, "passed": 0, "total": 0},
                            "comparisons": [],
                            "series_comparisons": [],
                            "physical_feedback": [],
                            "quality_mode": "convergence",
                        },
                        diagnostics=repair_source_execution.diagnostics,
                    )
                if postprocess_feedback is None:
                    return self._finish(
                        trace_id,
                        root,
                        "success",
                        final_execution=execution,
                        static_validation=static_validation,
                        repair_results=repair_results,
                        diagnostics=[*execution.diagnostics, *(postprocess_feedback.diagnostics if postprocess_feedback else [])],
                    )
                if convergence_assessment is None:
                    convergence_assessment = self._assess_solver_convergence_for_postprocess(root, execution, trace_id)
                postprocess_quality_history.append(
                    _postprocess_quality_history_record(
                        solver_attempt=solver_attempt,
                        execution=execution,
                        comparison=postprocess_feedback,
                        convergence_assessment=convergence_assessment,
                    )
                )
                postprocess_quality_metrics = _postprocess_quality_attempt_metrics(postprocess_feedback)
                if postprocess_quality_metrics:
                    attempt_metrics = {
                        **attempt_metrics,
                        "postprocess_quality": postprocess_quality_metrics,
                    }
                    if repair_memory.attempts:
                        repair_memory.attempts[-1]["run_metrics"] = attempt_metrics
                    if best_attempt is None or _is_better_attempt(
                        attempt_metrics,
                        best_attempt.metrics,
                        prefer_stabilized_numerical=skill_assisted_workflow,
                    ):
                        solver_state_checkpoint = self._archive_postprocess_best_solver_state(
                            root,
                            trace_id,
                            attempt=solver_attempt,
                            attempt_snapshot=attempt_snapshot,
                            execution=execution,
                            comparison=postprocess_feedback,
                            convergence_assessment=convergence_assessment,
                            metrics=attempt_metrics,
                        )
                        best_attempt = _BestAttempt(
                            attempt=solver_attempt,
                            snapshot_path=attempt_snapshot,
                            execution=execution,
                            metrics=attempt_metrics,
                            solver_state_checkpoint=solver_state_checkpoint,
                        )
                        event = {
                            "type": "workflow_best_attempt_updated",
                            "attempt": solver_attempt,
                            "source": "postprocess_quality",
                            "run_metrics": attempt_metrics,
                            "snapshot_path": str(attempt_snapshot),
                            "solver_state_checkpoint": (
                                str(solver_state_checkpoint) if solver_state_checkpoint is not None else None
                            ),
                        }
                        self.trace_store.append_workflow_event(trace_id, event)
                if _postprocess_convergence_requires_repair(convergence_assessment):
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": (
                                "workflow_solver_convergence_decision_delegated"
                                if _is_solver_convergence_feedback_only(postprocess_feedback)
                                else "workflow_postprocess_convergence_decision_delegated"
                            ),
                            "reason": (
                                "run-to-convergence feedback requires a decision: continue to convergence, "
                                "review numerical controls, or stabilize a likely divergent run"
                            ),
                            "solver_continuations": solver_continuations,
                            "max_solver_continuations": self.budget.max_solver_continuations,
                            "convergence_assessment": convergence_assessment,
                        },
                    )
                if postprocess_feedback.status in {"success", "skipped"} and not _postprocess_convergence_requires_repair(convergence_assessment):
                    return self._finish(
                        trace_id,
                        root,
                        "success",
                        final_execution=execution,
                        static_validation=static_validation,
                        repair_results=repair_results,
                        diagnostics=[*execution.diagnostics, *postprocess_feedback.diagnostics],
                    )
                convergence_only_feedback = _is_solver_convergence_feedback_only(postprocess_feedback)
                quality_execution = (
                    _solver_convergence_feedback_execution_result(
                        execution,
                        convergence_assessment=convergence_assessment,
                    )
                    if convergence_only_feedback
                    else _postprocess_feedback_execution_result(
                        execution,
                        postprocess_feedback,
                        convergence_assessment=convergence_assessment,
                    )
                )
                feedback_evidence_key = (
                    "solver_convergence_feedback" if convergence_only_feedback else "postprocess_quality_feedback"
                )
                feedback_evidence_message = (
                    "Solver completed, but residual convergence is not ready. With no active "
                    "postprocess reference target, use residual trend/stability evidence to choose "
                    "continuation or numerical-control repair; do not treat this as a physical "
                    "reference mismatch."
                    if convergence_only_feedback
                    else (
                        "Solver completed, but requested physical reference quantities did not match. "
                        "First judge residual convergence from convergence_assessment and compare the current "
                        "postprocess metrics against history. If the solve is not strictly converged and the "
                        "postprocess error is improving after continuation/stabilization, continue toward "
                        "convergence before physical setup, boundary-condition, normalization, mesh, or "
                        "turbulence/model edits."
                    )
                )
                repair_source_execution = _merge_external_repair_evidence(
                    quality_execution,
                    {
                        feedback_evidence_key: {
                            "summary": postprocess_feedback.artifacts.get("summary"),
                            "comparisons": postprocess_feedback.artifacts.get("comparisons", []),
                            "series_comparisons": postprocess_feedback.artifacts.get("series_comparisons", []),
                            "physical_feedback": postprocess_feedback.artifacts.get("physical_feedback", []),
                            "reference_spec": postprocess_feedback.artifacts.get("reference_spec"),
                            "quality_mode": postprocess_feedback.artifacts.get("quality_mode"),
                            "convergence_assessment": convergence_assessment,
                            "history": postprocess_quality_history[-6:],
                            "message": feedback_evidence_message,
                        }
                    },
                )
                final_execution = repair_source_execution
                if self.budget.enable_postprocess_decision_agent and not convergence_only_feedback:
                    postprocess_decision_result = PostprocessDecisionAgent(
                        planning_client=self.repair_client,
                        trace_store=self.trace_store,
                    ).decide(
                        root,
                        execution=execution,
                        comparison=postprocess_feedback,
                        convergence_assessment=convergence_assessment,
                        history=postprocess_quality_history[-6:],
                        trace_id=trace_id,
                    )
                    repair_results.append(postprocess_decision_result)
                    repair_source_execution = _merge_external_repair_evidence(
                        repair_source_execution,
                        {
                            "postprocess_decision": {
                                "decision": postprocess_decision_result.decision,
                                "confidence": postprocess_decision_result.confidence,
                                "reason": postprocess_decision_result.reason,
                                "report": postprocess_decision_result.report,
                            }
                        },
                    )
                    final_execution = repair_source_execution
                    if postprocess_decision_result.decision == "accept":
                        accepted_execution = _merge_external_repair_evidence(
                            execution,
                            {"postprocess_decision": {
                                "decision": "accept",
                                "confidence": postprocess_decision_result.confidence,
                                "reason": postprocess_decision_result.reason,
                                "report": postprocess_decision_result.report,
                            }},
                        )
                        return self._finish(
                            trace_id,
                            root,
                            "success",
                            final_execution=accepted_execution,
                            static_validation=static_validation,
                            repair_results=repair_results,
                            diagnostics=accepted_execution.diagnostics,
                        )
                    if postprocess_decision_result.decision == "select_best_checkpoint":
                        if best_attempt is not None:
                            self._restore_best_attempt_state(root, best_attempt)
                            repair_source_execution = _merge_external_repair_evidence(
                                best_attempt.execution,
                                {
                                    "selected_best_postprocess_checkpoint": {
                                        "selected_from_attempt": solver_attempt,
                                        "best_attempt": best_attempt.attempt,
                                        "best_run_metrics": best_attempt.metrics,
                                        "snapshot_path": str(best_attempt.snapshot_path),
                                        "solver_state_checkpoint": (
                                            str(best_attempt.solver_state_checkpoint)
                                            if best_attempt.solver_state_checkpoint is not None
                                            else None
                                        ),
                                        "reason": postprocess_decision_result.reason,
                                    }
                                },
                            )
                            self.trace_store.append_workflow_event(
                                trace_id,
                                {
                                    "type": "workflow_select_best_postprocess_checkpoint",
                                    "from_attempt": solver_attempt,
                                    "to_attempt": best_attempt.attempt,
                                    "best_run_metrics": best_attempt.metrics,
                                    "snapshot_path": str(best_attempt.snapshot_path),
                                    "solver_state_checkpoint": (
                                        str(best_attempt.solver_state_checkpoint)
                                        if best_attempt.solver_state_checkpoint is not None
                                        else None
                                    ),
                                    "reason": postprocess_decision_result.reason,
                                },
                            )
                            return self._finish(
                                trace_id,
                                root,
                                "postprocess_best_checkpoint_selected",
                                final_execution=repair_source_execution,
                                static_validation=static_validation,
                                repair_results=repair_results,
                                diagnostics=repair_source_execution.diagnostics,
                            )
                    if postprocess_decision_result.decision == "continue_solver":
                        continuation = self._prepare_unconverged_solver_continuation(
                            root,
                            convergence_assessment,
                            trace_id,
                            solver_continuations=solver_continuations,
                            source="postprocess_decision_agent",
                        )
                        if continuation is not None:
                            repair_results.append(continuation)
                            solver_continuations += 1
                            solver_attempt += 1
                            continue
                        if solver_continuations >= self.budget.max_solver_continuations:
                            return self._finish(
                                trace_id,
                                root,
                                "postprocess_failed",
                                final_execution=repair_source_execution,
                                static_validation=static_validation,
                                repair_results=repair_results,
                                diagnostics=repair_source_execution.diagnostics,
                            )
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": (
                            "workflow_solver_convergence_requires_repair"
                            if convergence_only_feedback
                            else "workflow_postprocess_quality_failed"
                        ),
                        "summary": postprocess_feedback.artifacts.get("summary"),
                        "convergence_assessment": convergence_assessment,
                        "diagnostics": postprocess_feedback.diagnostics,
                    },
                )
                if repair_attempts >= self.budget.max_repair_attempts:
                    return self._finish(
                        trace_id,
                        root,
                        "not_converged" if convergence_only_feedback else "postprocess_failed",
                        final_execution=repair_source_execution,
                        static_validation=static_validation,
                        repair_results=repair_results,
                        diagnostics=repair_source_execution.diagnostics,
                    )
                if not self.budget.repair_postprocess_failures and not convergence_only_feedback:
                    return self._finish(
                        trace_id,
                        root,
                        "postprocess_failed",
                        final_execution=repair_source_execution,
                        static_validation=static_validation,
                        repair_results=repair_results,
                        diagnostics=repair_source_execution.diagnostics,
                    )
            hard_stop = _repair_memory_hard_stop_reason(repair_memory)
            if hard_stop and best_attempt is not None and repair_attempts >= self.budget.max_repair_attempts:
                self._restore_best_attempt_state(root, best_attempt)
                final_execution = _merge_external_repair_evidence(
                    best_attempt.execution,
                    {
                        "finalized_best_so_far": {
                            "reason": hard_stop,
                            "best_attempt": best_attempt.attempt,
                            "best_run_metrics": best_attempt.metrics,
                            "rollback_count": repair_memory.rollback_count,
                            "ineffective_count": repair_memory.ineffective_count,
                            "snapshot_path": str(best_attempt.snapshot_path),
                            "solver_state_checkpoint": (
                                str(best_attempt.solver_state_checkpoint)
                                if best_attempt.solver_state_checkpoint is not None
                                else None
                            ),
                        }
                    },
                )
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "workflow_finalize_best_so_far",
                        "reason": hard_stop,
                        "best_attempt": best_attempt.attempt,
                        "best_run_metrics": best_attempt.metrics,
                        "rollback_count": repair_memory.rollback_count,
                        "ineffective_count": repair_memory.ineffective_count,
                        "snapshot_path": str(best_attempt.snapshot_path),
                        "solver_state_checkpoint": (
                            str(best_attempt.solver_state_checkpoint)
                            if best_attempt.solver_state_checkpoint is not None
                            else None
                        ),
                    },
                )
                break
            if hard_stop and best_attempt is not None:
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "workflow_best_attempt_hard_stop_deferred",
                        "reason": hard_stop,
                        "repair_attempts": repair_attempts,
                        "max_repair_attempts": self.budget.max_repair_attempts,
                        "best_attempt": best_attempt.attempt,
                        "best_run_metrics": best_attempt.metrics,
                    },
                )
            if _has_numerical_instability(repair_source_execution) or (
                postprocess_decision_result is not None
                and postprocess_decision_result.decision == "stabilize_numerics"
            ):
                diagnostic = NumericalStabilityDiagnosticAgent(
                    self.dispatcher,
                    trace_store=self.trace_store,
                    planning_client=self.repair_client,
                ).diagnose(root, repair_source_execution, trace_id=trace_id)
                repair_results.append(diagnostic)
                numerical_diagnostic_evidence = {
                    "numerical_stability_diagnostic": diagnostic.report,
                    "numerical_stability_diagnostic_status": diagnostic.status,
                    "numerical_stability_diagnostic_diagnostics": diagnostic.diagnostics,
                }
                if diagnostic.status != "bounded_repair_possible":
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": "workflow_numerical_diagnostic_general_repair_fallback",
                            "diagnostic_status": diagnostic.status,
                            "reason": "numerical diagnostic did not produce a bounded direct repair; continuing with general repair evidence until repair budget is exhausted",
                            "repair_attempts": repair_attempts,
                            "max_repair_attempts": self.budget.max_repair_attempts,
                        },
                    )
                else:
                    direct_skill_ids = self._record_direct_numerical_skill_events(
                        diagnostic.report,
                        trace_id,
                        solver=str(repair_source_execution.artifacts.get("solver") or solver or ""),
                    )
                    direct_budget_exhausted = skill_assisted_workflow and direct_numerical_repairs >= 2
                    direct_results = (
                        self._apply_bounded_numerical_actions(root, diagnostic.report, trace_id)
                        if direct_skill_ids and not direct_budget_exhausted
                        else []
                    )
                    if not direct_skill_ids:
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "workflow_direct_numerical_repair_skipped",
                                "reason": "no_numerical_skill_adopted",
                            },
                        )
                    elif direct_budget_exhausted:
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "workflow_direct_numerical_repair_skipped",
                                "reason": "direct_numerical_budget_exhausted",
                                "direct_numerical_repairs": direct_numerical_repairs,
                                "message": (
                                    "bounded deterministic numerical repairs have been tried repeatedly; "
                                    "fall back to general repair so the LLM can change boundary/field strategy"
                                ),
                            },
                        )
                    if direct_results:
                        repair_results.extend(direct_results)
                        repair_attempts += 1
                        direct_numerical_repairs += 1
                        self.trace_store.append_workflow_event(
                            trace_id,
                            {
                                "type": "workflow_direct_numerical_repair",
                                "attempt": repair_attempts,
                                "tool_names": [result.tool_name for result in direct_results],
                                "statuses": [result.status for result in direct_results],
                                "adopted_skill_ids": direct_skill_ids,
                            },
                        )
                        if all(result.status == "success" for result in direct_results):
                            self._prepare_direct_numerical_repair_continuation(root, trace_id)
                            if skill_assisted_workflow and direct_numerical_repairs >= 2:
                                self.trace_store.append_workflow_event(
                                    trace_id,
                                    {
                                        "type": "workflow_direct_numerical_repair_general_fallback",
                                        "reason": "direct_numerical_budget_reached_after_successful_tool_application",
                                        "direct_numerical_repairs": direct_numerical_repairs,
                                        "message": (
                                            "keep the bounded numerical edits in the case, but ask the repair agent "
                                            "for a changed strategy before spending the remaining solver budget"
                                        ),
                                    },
                                )
                            else:
                                solver_attempt += 1
                                continue
            if repair_attempts >= self.budget.max_repair_attempts:
                break

            repair_evidence = _workflow_external_repair_evidence(self.budget)
            if numerical_diagnostic_evidence:
                repair_evidence.update(numerical_diagnostic_evidence)
            repair_evidence["allow_default_fvsolution_solver_repair"] = True
            memory_packet = _repair_memory_packet(
                repair_memory,
                best_attempt=best_attempt,
                current_attempt=solver_attempt,
            )
            repair_evidence["repair_memory"] = memory_packet
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_repair_memory",
                    "current_attempt": solver_attempt,
                    "packet": memory_packet,
                },
            )
            execution_for_repair = _merge_external_repair_evidence(repair_source_execution, repair_evidence)
            repair_dispatcher = _ContinuationPolicyDispatcher(
                self.dispatcher,
                root=root,
                budget=self.budget,
                trace_store=self.trace_store,
            )
            repair = RepairAgent(
                repair_dispatcher,
                trace_store=self.trace_store,
                skill_registry=self.skill_registry,
                skill_registry_version=self.skill_registry_version,
                base_guideline_registry=self.base_guideline_registry,
                base_guideline_registry_version=self.base_guideline_registry_version,
                planning_client=self.repair_client,
                defer_skill_feedback_score=True,
                skill_context_top_n=self.budget.skill_context_top_n,
            ).repair_execution_failure(str(root), execution_for_repair, trace_id=trace_id)
            repair_results.append(repair)
            repair_attempts += 1
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_repair_attempt",
                    "attempt": repair_attempts,
                    "status": repair.status,
                    "diagnosis": repair.plan.diagnosis if repair.plan else None,
                },
            )
            repair_memory.last_repair = _repair_memory_repair_record(repair_attempts, repair)
            if repair.status == "success":
                if _repair_requires_clean_restart(repair):
                    self._mark_clean_restart_after_physical_repair(
                        trace_id,
                        attempt=repair_attempts,
                        repair=repair,
                    )
                elif _repair_requests_physical_configuration_continuation(repair):
                    self._continuation_mode_active = True
                    self._preserve_solver_controls_once = True
                    self._preserve_solver_outputs_once = True
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": "workflow_postprocess_physical_configuration_continuation_adopted",
                            "attempt": repair_attempts,
                            "reason": (
                                "repair modified physical configuration but explicitly requested continuation "
                                "from latestTime; preserve solver outputs and controls for the next run"
                            ),
                        },
                    )
                else:
                    if _repair_extends_control_dict_end_time(repair):
                        self._preserve_solver_controls_once = True
                    if _repair_prepares_solver_continuation(repair):
                        self._continuation_mode_active = True
                        self._preserve_solver_outputs_once = True
                if (
                    not self._continuation_mode_active
                    and not self._preserve_solver_controls_once
                    and _repair_changes_case_state(repair)
                ):
                    self._continuation_mode_active = False
                    self._preserve_solver_controls_once = False
                    self._preserve_solver_outputs_once = False
                solver_attempt += 1
                continue

            failed_validation = _last_failed_static_validation(repair)
            if failed_validation is None or repair_attempts >= self.budget.max_repair_attempts:
                break
            static_repair_evidence = _workflow_external_repair_evidence(self.budget)
            static_memory_packet = _repair_memory_packet(
                repair_memory,
                best_attempt=best_attempt,
                current_attempt=solver_attempt,
            )
            static_repair_evidence["repair_memory"] = static_memory_packet
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_repair_memory",
                    "current_attempt": solver_attempt,
                    "packet": static_memory_packet,
                    "source": "post_repair_static_validation",
                },
            )
            static_repair = RepairAgent(
                repair_dispatcher,
                trace_store=self.trace_store,
                skill_registry=self.skill_registry,
                skill_registry_version=self.skill_registry_version,
                base_guideline_registry=self.base_guideline_registry,
                base_guideline_registry_version=self.base_guideline_registry_version,
                planning_client=self.repair_client,
                defer_skill_feedback_score=True,
                skill_context_top_n=self.budget.skill_context_top_n,
            ).repair_static_findings(
                str(root),
                failed_validation.artifacts.get("findings", []),
                trace_id=trace_id,
                external_repair_evidence=static_repair_evidence,
            )
            repair_results.append(static_repair)
            repair_attempts += 1
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_repair_attempt",
                    "attempt": repair_attempts,
                    "status": static_repair.status,
                    "diagnosis": static_repair.plan.diagnosis if static_repair.plan else None,
                    "source": "post_repair_static_validation",
                },
            )
            repair_memory.last_repair = _repair_memory_repair_record(repair_attempts, static_repair)
            if static_repair.status != "success":
                if skill_assisted_workflow and repair_attempts < self.budget.max_repair_attempts:
                    self.trace_store.append_workflow_event(
                        trace_id,
                        {
                            "type": "workflow_post_repair_static_repair_failed_solver_fallback",
                            "reason": (
                                "static repair failed after a runtime repair; run the current case once so "
                                "OpenFOAM can expose a concrete runtime error for the next repair step"
                            ),
                            "diagnostics": static_repair.diagnostics,
                        },
                    )
                    solver_attempt += 1
                    continue
                break
            if _repair_requires_clean_restart(static_repair):
                self._mark_clean_restart_after_physical_repair(
                    trace_id,
                    attempt=repair_attempts,
                    repair=static_repair,
                    source="post_repair_static_validation",
                )
            elif _repair_requests_physical_configuration_continuation(static_repair):
                self._continuation_mode_active = True
                self._preserve_solver_controls_once = True
                self._preserve_solver_outputs_once = True
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "workflow_postprocess_physical_configuration_continuation_adopted",
                        "attempt": repair_attempts,
                        "source": "post_repair_static_validation",
                        "reason": (
                            "static follow-up repair includes a prior physical-configuration continuation "
                            "decision; keep latestTime continuation mode active"
                        ),
                    },
                    )
            else:
                if _repair_extends_control_dict_end_time(static_repair):
                    self._preserve_solver_controls_once = True
                if _repair_prepares_solver_continuation(static_repair):
                    self._continuation_mode_active = True
                    self._preserve_solver_outputs_once = True
            if (
                not self._continuation_mode_active
                and not self._preserve_solver_controls_once
                and _repair_changes_case_state(static_repair)
            ):
                self._continuation_mode_active = False
                self._preserve_solver_controls_once = False
                self._preserve_solver_outputs_once = False
            solver_attempt += 1

        diagnostics = final_execution.diagnostics if final_execution else []
        return self._finish(
            trace_id,
            root,
            _failed_workflow_status(final_execution),
            final_execution=final_execution,
            static_validation=static_validation,
            repair_results=repair_results,
            diagnostics=diagnostics,
        )

    def _finish(
        self,
        trace_id: str,
        case_path: Path,
        status: str,
        *,
        final_execution: MCPResult | None = None,
        static_validation: MCPResult | None = None,
        repair_results: list[Any] | None = None,
        diagnostics: list[dict[str, Any]] | None = None,
    ) -> WorkflowRunResult:
        trace = self.trace_store.load(trace_id)
        finalized_feedback: list[dict[str, object]] = []
        if self.skill_registry is not None:
            finalized_feedback = finalize_deferred_repair_skill_feedback(
                registry=self.skill_registry,
                trace_store=self.trace_store,
                trace_id=trace_id,
                workflow_status=status,
                version=self.skill_registry_version,
            )
        event = {
            "type": "workflow_finished",
            "status": status,
            "openfoam_executions": sum(1 for item in trace.actions if item.tool_name == "run_openfoam_solver"),
            "static_validations": sum(1 for item in trace.actions if item.tool_name == "validate_case_static"),
            "repair_attempts": len([plan for plan in trace.repair_plans if plan.modifications]),
            "mcp_actions": len(trace.actions),
            "finalized_skill_feedback_count": len(finalized_feedback),
        }
        self.trace_store.append_workflow_event(trace_id, event)
        return WorkflowRunResult(
            trace_id=trace_id,
            case_path=case_path,
            status=status,
            final_execution=final_execution,
            static_validation=static_validation,
            repair_results=repair_results or [],
            diagnostics=diagnostics or [],
        )

    def _has_skill_context(self) -> bool:
        return self.skill_registry is not None or self.base_guideline_registry is not None

    def _run_postprocess_feedback(self, root: Path, trace_id: str) -> MCPResult | None:
        if not self.budget.enable_postprocess_feedback:
            return None
        reference_spec = _workflow_postprocess_reference_spec(self.budget)
        if not reference_spec:
            return None
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_postprocess_feedback_started",
                "reference_series": len(reference_spec.get("series", [])),
                "reference_metrics": len(reference_spec.get("metrics", [])),
            },
        )
        extracted = self.dispatcher.dispatch(
            "extract_openfoam_postprocessing_results",
            {"case_path": str(root)},
            trace_id=trace_id,
        )
        if extracted.status != "success":
            return extracted
        comparison = self.dispatcher.dispatch(
            "compare_postprocessing_results",
            {
                "case_path": str(root),
                "reference_spec": reference_spec,
                "quality_mode": self.budget.postprocess_quality_mode,
            },
            trace_id=trace_id,
        )
        self.dispatcher.dispatch(
            "render_postprocessing_report",
            {"case_path": str(root)},
            trace_id=trace_id,
        )
        self.dispatcher.dispatch(
            "render_postprocessing_visualization",
            {"case_path": str(root)},
            trace_id=trace_id,
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_postprocess_feedback_finished",
                "status": comparison.status,
                "quality_mode": comparison.artifacts.get("quality_mode"),
                "summary": comparison.artifacts.get("summary"),
            },
        )
        return comparison

    def _assess_solver_convergence_for_postprocess(
        self,
        root: Path,
        execution: MCPResult,
        trace_id: str,
    ) -> dict[str, Any]:
        log_path = _execution_log_path(execution)
        arguments: dict[str, Any] = {
            "case_path": str(root),
            "residual_threshold": self.budget.convergence_residual_threshold,
        }
        if log_path:
            arguments["log_path"] = log_path
        result = self.dispatcher.dispatch("assess_openfoam_convergence", arguments, trace_id=trace_id)
        assessment = _postprocess_convergence_assessment_from_result(result, execution)
        assessment = _apply_conservative_plateau_confirmation_gate(
            root,
            execution,
            assessment,
            self.trace_store.load(trace_id).workflow_events,
        )
        assessment = self._apply_residual_vlm_convergence_gate(root, execution, assessment, trace_id)
        self.dispatcher.dispatch(
            "render_postprocessing_visualization",
            {"case_path": str(root)},
            trace_id=trace_id,
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_postprocess_convergence_assessed",
                "status": assessment.get("status"),
                "converged": assessment.get("converged"),
                "max_latest_initial_residual": assessment.get("max_latest_initial_residual"),
                "latest_continuity": assessment.get("latest_continuity"),
                "recommended_action": assessment.get("recommended_action"),
                "reason": assessment.get("reason"),
                "residual_trend": assessment.get("residual_trend"),
                "conservative_plateau": assessment.get("conservative_plateau"),
                "residual_vlm_gate": assessment.get("residual_vlm_gate"),
                "log_path": assessment.get("log_path"),
            },
        )
        return assessment

    def _apply_residual_vlm_convergence_gate(
        self,
        root: Path,
        execution: MCPResult,
        assessment: dict[str, Any],
        trace_id: str,
    ) -> dict[str, Any]:
        if not _requires_residual_vlm_convergence_gate(self.budget):
            return assessment
        gate = _run_residual_vlm_gate(
            root,
            execution,
            assessment,
            client=self._residual_vlm_convergence_client(),
            model=self.budget.residual_vlm_model,
            max_tokens=self.budget.residual_vlm_max_tokens,
        )
        usage = gate.pop("_usage", None)
        if usage is not None:
            self.trace_store.append_llm_call(
                trace_id,
                agent="residual_vlm_convergence_gate",
                stage="verify_residual_plateau",
                model=gate.get("model"),
                usage=usage,
            )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_residual_vlm_gate_finished",
                "accepted": gate.get("accepted"),
                "deterministic_converged": gate.get("deterministic_converged"),
                "visual_pass": gate.get("visual_pass"),
                "visual_state": gate.get("visual_state"),
                "plot_path": gate.get("plot_path"),
                "data_path": gate.get("data_path"),
                "reason": gate.get("reason"),
                "diagnostics": gate.get("diagnostics"),
            },
        )
        updated = {**assessment, "residual_vlm_gate": gate}
        if not bool(assessment.get("converged")) or str(assessment.get("status") or "").lower() != "converged":
            return updated
        if bool(gate.get("accepted")):
            return updated
        reason = (
            "deterministic residual criteria passed, but the residual-tail VLM gate did not confirm "
            "a stable final plateau"
        )
        diagnostics = [
            *(assessment.get("diagnostics") or []),
            {
                "type": "residual_vlm_gate_rejected",
                "message": reason,
                "visual_state": gate.get("visual_state"),
                "visual_pass": gate.get("visual_pass"),
                "plot_path": gate.get("plot_path"),
                "data_path": gate.get("data_path"),
                "gate_reason": gate.get("reason"),
            },
        ]
        return {
            **updated,
            "status": "not_converged",
            "converged": False,
            "reason": reason,
            "recommended_action": "extend_or_continue_solver_before_physical_repair",
            "diagnostics": diagnostics,
        }

    def _residual_vlm_convergence_client(self) -> object:
        if self.residual_vlm_client is None:
            from evocfd.agent import OpenAICompatibleVisionClient

            self.residual_vlm_client = OpenAICompatibleVisionClient.from_env(
                model=self.budget.residual_vlm_model,
                base_url=self.budget.residual_vlm_base_url,
                timeout_seconds=self.budget.residual_vlm_timeout_seconds,
                max_tokens=self.budget.residual_vlm_max_tokens,
            )
        return self.residual_vlm_client


    def _prepare_unconverged_solver_continuation(
        self,
        root: Path,
        convergence_assessment: dict[str, Any],
        trace_id: str,
        *,
        solver_continuations: int,
        source: str,
    ) -> MCPResult | None:
        if _convergence_assessment_requests_numerical_stabilization(convergence_assessment):
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_solver_continuation_deferred_to_agent",
                    "source": source,
                    "solver_continuations": solver_continuations,
                    "convergence_assessment": convergence_assessment,
                    "reason": (
                        "convergence assessment found numerical-stability stress; run numerical "
                        "diagnosis or repair before extending the same solution"
                    ),
                },
            )
            return None
        if _convergence_assessment_requests_postprocess_trend_review(convergence_assessment):
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_solver_continuation_deferred_to_agent",
                    "source": source,
                    "solver_continuations": solver_continuations,
                    "convergence_assessment": convergence_assessment,
                    "reason": (
                        "postprocess target improvement has stalled across comparable checkpoints; "
                        "delegate numerical scheme review instead of blind continuation"
                    ),
                },
            )
            return None
        if (
            (
                convergence_assessment.get("status") == "uncertain"
                or convergence_assessment.get("strict_original_status") == "uncertain"
            )
            and solver_continuations >= self.budget.max_uncertain_solver_continuations_before_agent
        ):
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_solver_continuation_deferred_to_agent",
                    "source": source,
                    "solver_continuations": solver_continuations,
                    "max_uncertain_solver_continuations_before_agent": (
                        self.budget.max_uncertain_solver_continuations_before_agent
                    ),
                    "convergence_assessment": convergence_assessment,
                    "reason": (
                        "residuals are below the loose gate but remain above the requested threshold after "
                        "multiple automatic continuations; delegate the next decision to the repair agent"
                    ),
                },
            )
            return None
        max_latest_continuity = _as_float(convergence_assessment.get("max_latest_continuity_error"))
        max_historical_continuity = _as_float(convergence_assessment.get("max_continuity_error"))
        latest_continuity_high = (
            max_latest_continuity is not None
            and math.isfinite(max_latest_continuity)
            and abs(max_latest_continuity) > self.budget.high_continuity_delegation_threshold
        )
        historical_continuity_unstable = (
            max_historical_continuity is not None
            and math.isfinite(max_historical_continuity)
            and abs(max_historical_continuity) >= CONTINUITY_ERROR_NUMERICAL_INSTABILITY_THRESHOLD
        )
        if (
            (latest_continuity_high or historical_continuity_unstable)
            and solver_continuations >= self.budget.max_high_continuity_solver_continuations_before_agent
        ):
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_solver_continuation_deferred_to_agent",
                    "source": source,
                    "solver_continuations": solver_continuations,
                    "max_high_continuity_solver_continuations_before_agent": (
                        self.budget.max_high_continuity_solver_continuations_before_agent
                    ),
                    "high_continuity_delegation_threshold": self.budget.high_continuity_delegation_threshold,
                    "convergence_assessment": convergence_assessment,
                    "reason": (
                        "continuity errors remain high after an automatic continuation; delegate the next "
                        "decision to the repair agent instead of only extending runtime"
                    ),
                },
            )
            return None
        high_iteration_review = _high_iteration_solver_stress_review(
            self.trace_store.load(trace_id).workflow_events,
            self.budget,
            solver_continuations=solver_continuations,
        )
        if high_iteration_review:
            convergence_assessment.update(
                {
                    "recommended_action": "numerical_solver_stress_review_before_continuation",
                    "reason": (
                        "one or more solver equations repeatedly reached the linear-solver iteration "
                        "limit; delegate numerical solver-control review before spending more runtime"
                    ),
                    "numerical_stability": high_iteration_review,
                    "diagnostics": [
                        *(convergence_assessment.get("diagnostics") or []),
                        {
                            "type": "solver_high_iteration_stress",
                            "message": (
                                "recent solver attempts contain equations at the linear-solver iteration "
                                "limit; review solver/relaxation controls before blind continuation"
                            ),
                            "recommended_action": "numerical_solver_stress_review_before_continuation",
                            "high_iteration_fields": high_iteration_review.get("high_iteration_fields"),
                            "raw_high_iteration_fields": high_iteration_review.get("raw_high_iteration_fields"),
                            "field_counts": high_iteration_review.get("field_counts"),
                        },
                    ],
                }
            )
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_solver_continuation_deferred_to_agent",
                    "source": source,
                    "solver_continuations": solver_continuations,
                    "max_high_continuity_solver_continuations_before_agent": (
                        self.budget.max_high_continuity_solver_continuations_before_agent
                    ),
                    "convergence_assessment": convergence_assessment,
                    "reason": (
                        "linear solver iteration-limit stress persisted after automatic continuation; "
                        "delegate numerical repair instead of only extending runtime"
                    ),
                },
            )
            return None
        numerical_issue_review = _numerical_issue_efficiency_review(
            root,
            self.trace_store.load(trace_id).workflow_events,
            convergence_assessment,
            self.budget,
            solver_continuations=solver_continuations,
        )
        if numerical_issue_review:
            convergence_assessment.update(
                {
                    "recommended_action": "numerical_efficiency_review_before_continuation",
                    "reason": (
                        "the solver has already continued, but residual progress and expensive linear-solver "
                        "work suggest a numerical-control issue; delegate review before spending more runtime"
                    ),
                    "numerical_efficiency": numerical_issue_review,
                    "diagnostics": [
                        *(convergence_assessment.get("diagnostics") or []),
                        {
                            "type": "solver_numerical_efficiency_suspicious",
                            "message": (
                                "automatic continuation paused because residual progress is poor while "
                                "linear-solver work is persistently expensive"
                            ),
                            "recommended_action": "numerical_efficiency_review_before_continuation",
                            "recent_residuals": numerical_issue_review.get("recent_residuals"),
                            "improvement_ratios": numerical_issue_review.get("improvement_ratios"),
                            "solver_stress": numerical_issue_review.get("solver_stress"),
                            "conservative_relaxation": numerical_issue_review.get("conservative_relaxation"),
                        },
                    ],
                }
            )
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_solver_continuation_deferred_to_agent",
                    "source": source,
                    "solver_continuations": solver_continuations,
                    "convergence_assessment": convergence_assessment,
                    "reason": (
                        "residual progress is poor while linear-solver work is expensive; delegate numerical "
                        "review instead of using the remaining automatic continuation budget"
                    ),
                },
            )
            return None
        slow_convergence_review = _slow_convergence_efficiency_review(
            root,
            self.trace_store.load(trace_id).workflow_events,
            convergence_assessment,
            self.budget,
            solver_continuations=solver_continuations,
        )
        if slow_convergence_review:
            convergence_assessment.update(
                {
                    "recommended_action": "numerical_efficiency_review_before_continuation",
                    "reason": (
                        "residuals are still above the strict threshold, but recent continuations show "
                        "low improvement while continuity and linear-solver stress are safe; review "
                        "over-conservative numerical controls before spending more solver budget"
                    ),
                    "numerical_efficiency": slow_convergence_review,
                    "diagnostics": [
                        *(convergence_assessment.get("diagnostics") or []),
                        {
                            "type": "solver_numerical_efficiency_stalled",
                            "message": (
                                "recent residual improvement is too small for automatic continuation; "
                                "delegate relaxation/solver-control review before more runtime"
                            ),
                            "recommended_action": "numerical_efficiency_review_before_continuation",
                            "recent_residuals": slow_convergence_review.get("recent_residuals"),
                            "improvement_ratios": slow_convergence_review.get("improvement_ratios"),
                            "conservative_relaxation": slow_convergence_review.get("conservative_relaxation"),
                        },
                    ],
                }
            )
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_solver_continuation_deferred_to_agent",
                    "source": source,
                    "solver_continuations": solver_continuations,
                    "max_slow_convergence_solver_continuations_before_agent": (
                        self.budget.max_slow_convergence_solver_continuations_before_agent
                    ),
                    "convergence_assessment": convergence_assessment,
                    "reason": (
                        "stable residual convergence has become inefficient under conservative numerical "
                        "controls; delegate to postprocess decision/repair before only extending runtime"
                    ),
                },
            )
            return None
        if solver_continuations >= self.budget.max_solver_continuations:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_solver_continuation_budget_exhausted",
                    "source": source,
                    "solver_continuations": solver_continuations,
                    "max_solver_continuations": self.budget.max_solver_continuations,
                    "convergence_assessment": convergence_assessment,
                },
            )
            return None
        remaining_end_time = _remaining_control_dict_end_time(root)
        arguments: dict[str, Any] = {
            "case_path": str(root),
            "residual_threshold": self.budget.convergence_residual_threshold,
        }
        continuation_target_policy: dict[str, Any]
        if remaining_end_time is not None:
            arguments["end_time"] = remaining_end_time
            continuation_target_policy = {
                "basis": "preserve_active_control_dict_end_time",
                "end_time": remaining_end_time,
            }
        else:
            additional_time = _solver_continuation_additional_time(root, self.budget)
            arguments["additional_time"] = additional_time
            continuation_target_policy = {
                "basis": "extend_from_latest_time",
                "additional_time": additional_time,
            }
        write_interval = (
            self.budget.solver_continuation_write_interval
            if self.budget.solver_continuation_write_interval is not None
            else self.budget.convergence_write_interval
        )
        if write_interval is not None:
            arguments["write_interval"] = write_interval
        result = self.dispatcher.dispatch(
            "prepare_solver_continuation_from_latest_time",
            arguments,
            trace_id=trace_id,
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_solver_continuation_prepared",
                "source": source,
                "status": result.status,
                "solver_continuations": solver_continuations + (1 if result.status == "success" else 0),
                "max_solver_continuations": self.budget.max_solver_continuations,
                "convergence_status": convergence_assessment.get("status"),
                "recommended_action": convergence_assessment.get("recommended_action"),
                "arguments": arguments,
                "continuation_target_policy": continuation_target_policy,
                "artifacts": result.artifacts,
                "diagnostics": result.diagnostics,
            },
        )
        if result.status != "success":
            return None
        self._continuation_mode_active = True
        self._preserve_solver_controls_once = True
        self._preserve_solver_outputs_once = True
        return result

    def _prepare_direct_numerical_repair_continuation(self, root: Path, trace_id: str) -> MCPResult | None:
        latest_time = _latest_numeric_time_directory(root)
        if latest_time is None or latest_time <= 0:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_direct_numerical_repair_continuation_skipped",
                    "reason": "no_positive_latest_time_directory",
                },
            )
            return None
        arguments: dict[str, Any] = {
            "case_path": str(root),
            "residual_threshold": self.budget.convergence_residual_threshold,
        }
        remaining_end_time = _remaining_control_dict_end_time(root)
        if remaining_end_time is not None:
            arguments["end_time"] = remaining_end_time
        else:
            arguments["additional_time"] = _solver_continuation_additional_time(root, self.budget)
        write_interval = (
            self.budget.solver_continuation_write_interval
            if self.budget.solver_continuation_write_interval is not None
            else self.budget.convergence_write_interval
        )
        if write_interval is not None:
            arguments["write_interval"] = write_interval
        result = self.dispatcher.dispatch(
            "prepare_solver_continuation_from_latest_time",
            arguments,
            trace_id=trace_id,
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_direct_numerical_repair_continuation_prepared",
                "status": result.status,
                "latest_time": latest_time,
                "arguments": arguments,
                "artifacts": result.artifacts,
                "diagnostics": result.diagnostics,
            },
        )
        if result.status == "success":
            self._continuation_mode_active = True
            self._preserve_solver_controls_once = True
            self._preserve_solver_outputs_once = True
        return result


    def _prepare_solver_smoke_run(self, root: Path, trace_id: str) -> None:
        cleaned_for_physical_restart = self._prepare_clean_restart_after_physical_repair(root, trace_id)
        if (
            self.budget.clean_outputs_before_solver
            and not cleaned_for_physical_restart
            and not self._preserve_solver_outputs_once
            and not self._continuation_mode_active
        ):
            self.dispatcher.dispatch(
                "clean_case_outputs",
                {"case_path": str(root), "dry_run": False, "preserve_logs": True},
                trace_id=trace_id,
            )
        elif self._preserve_solver_outputs_once or self._continuation_mode_active:
            self._preserve_solver_outputs_once = False
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_clean_outputs_skipped",
                    "reason": (
                        "preserve_active_solver_continuation"
                        if self._continuation_mode_active
                        else "preserve_latest_time_for_solver_continuation"
                    ),
                },
            )
        if self.budget.run_to_convergence:
            self._prepare_solver_convergence_run(root, trace_id)
            self._remove_inherited_function_objects_for_convergence(root, trace_id)
            self._prepare_initialization_utilities(root, trace_id)
            return
        if not _uses_smoke_controls(self.budget):
            self._prepare_initialization_utilities(root, trace_id)
            return
        if self._preserve_solver_controls_once:
            self._preserve_solver_controls_once = False
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_smoke_controls_skipped",
                    "reason": "preserve_repair_extended_control_dict_end_time",
                },
            )
            self._prepare_initialization_utilities(root, trace_id)
            return
        self.dispatcher.dispatch(
            "set_solver_smoke_controls",
            {
                "case_path": str(root),
                "end_time": self.budget.smoke_end_time,
                "write_interval": self.budget.smoke_write_interval,
                "max_steps": self.budget.smoke_max_steps,
                "start_time": 0,
                "reset_start_from": True,
            },
            trace_id=trace_id,
        )
        self._prepare_initialization_utilities(root, trace_id)

    def _mark_clean_restart_after_physical_repair(
        self,
        trace_id: str,
        *,
        attempt: int,
        repair: Any,
        source: str | None = None,
    ) -> None:
        self._clean_restart_after_physical_repair_once = True
        self._continuation_mode_active = False
        self._preserve_solver_controls_once = False
        self._preserve_solver_outputs_once = False
        plan = getattr(repair, "plan", None)
        modifications = getattr(plan, "modifications", []) if plan is not None else []
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_physical_repair_clean_restart_required",
                "attempt": attempt,
                "source": source,
                "reason": (
                    "repair modified physical case inputs; discard old solver time directories and restart "
                    "from time 0 instead of continuing from latestTime"
                ),
                "touched_files": sorted(_repair_plan_touched_files(modifications))[:20]
                if isinstance(modifications, list)
                else [],
            },
        )

    def _prepare_clean_restart_after_physical_repair(self, root: Path, trace_id: str) -> bool:
        if not self._clean_restart_after_physical_repair_once:
            return False
        self._clean_restart_after_physical_repair_once = False
        self._continuation_mode_active = False
        self._preserve_solver_controls_once = False
        self._preserve_solver_outputs_once = False
        cleanup = self.dispatcher.dispatch(
            "clean_case_outputs",
            {"case_path": str(root), "dry_run": False, "preserve_logs": True},
            trace_id=trace_id,
            action_id="workflow:clean_outputs_after_physical_repair",
        )
        reset = self.dispatcher.dispatch(
            "set_solver_smoke_controls",
            {"case_path": str(root), "start_time": 0, "reset_start_from": True},
            trace_id=trace_id,
            action_id="workflow:reset_start_after_physical_repair",
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_physical_repair_clean_restart_prepared",
                "cleanup_status": cleanup.status,
                "cleanup_artifacts": cleanup.artifacts,
                "reset_status": reset.status,
                "reset_changed": reset.artifacts.get("changed") if isinstance(reset.artifacts, dict) else {},
                "diagnostics": [*cleanup.diagnostics, *reset.diagnostics],
            },
        )
        return True

    def _prepare_solver_convergence_run(self, root: Path, trace_id: str) -> None:
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_run_to_convergence_enabled",
                "residual_threshold": self.budget.convergence_residual_threshold,
                "end_time": self.budget.convergence_end_time,
                "write_interval": self.budget.convergence_write_interval,
            },
        )
        if self._preserve_solver_controls_once or self._continuation_mode_active:
            self._preserve_solver_controls_once = False
            extension: MCPResult | None = None
            if self._continuation_mode_active:
                extension = self._extend_active_solver_continuation_if_needed(root, trace_id)
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_convergence_controls_skipped",
                    "reason": (
                        "preserve_active_solver_continuation"
                        if self._continuation_mode_active
                        else "preserve_repair_extended_control_dict_end_time"
                    ),
                    "continuation_extension": extension.artifacts if extension is not None else None,
                    "continuation_extension_status": extension.status if extension is not None else None,
                },
            )
            return
        if (
            self.budget.convergence_end_time is None
            and self.budget.convergence_write_interval is None
            and self.budget.convergence_residual_threshold is None
        ):
            return
        preserve_existing_solver_start = (
            self.budget.convergence_end_time is None and _latest_numeric_time_directory(root) is not None
        )
        arguments: dict[str, Any] = {
            "case_path": str(root),
            "start_time": None if preserve_existing_solver_start else 0,
            "reset_start_from": not preserve_existing_solver_start,
            "residual_threshold": self.budget.convergence_residual_threshold,
        }
        if self.budget.convergence_end_time is not None:
            arguments["end_time"] = self.budget.convergence_end_time
        if self.budget.convergence_write_interval is not None:
            arguments["write_interval"] = self.budget.convergence_write_interval
        result = self.dispatcher.dispatch(
            "set_solver_smoke_controls",
            arguments,
            trace_id=trace_id,
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_convergence_controls_applied",
                "status": result.status,
                "changed": result.artifacts.get("changed") if isinstance(result.artifacts, dict) else {},
                "fvSolutionResidualControl": (
                    result.artifacts.get("fvSolutionResidualControl") if isinstance(result.artifacts, dict) else {}
                ),
                "diagnostics": result.diagnostics,
            },
        )

    def _extend_active_solver_continuation_if_needed(self, root: Path, trace_id: str) -> MCPResult | None:
        latest_time = _latest_numeric_time_directory(root)
        if latest_time is None or latest_time <= 0:
            return None
        control_dict = root / "system" / "controlDict"
        end_time = _control_dict_numeric_entry(control_dict, "endTime")
        if end_time is not None and end_time > latest_time:
            return None
        additional_time = _solver_continuation_additional_time(root, self.budget)
        arguments: dict[str, Any] = {
            "case_path": str(root),
            "additional_time": additional_time,
            "residual_threshold": self.budget.convergence_residual_threshold,
        }
        write_interval = (
            self.budget.solver_continuation_write_interval
            if self.budget.solver_continuation_write_interval is not None
            else self.budget.convergence_write_interval
        )
        if write_interval is not None:
            arguments["write_interval"] = write_interval
        result = self.dispatcher.dispatch(
            "prepare_solver_continuation_from_latest_time",
            arguments,
            trace_id=trace_id,
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_active_solver_continuation_extended",
                "status": result.status,
                "latest_time": latest_time,
                "previous_end_time": end_time,
                "arguments": arguments,
                "artifacts": result.artifacts,
                "diagnostics": result.diagnostics,
            },
        )
        return result

    def _prepare_postprocessing_for_solver(self, root: Path, trace_id: str) -> None:
        if not self.budget.enable_postprocess_feedback:
            return
        requests = _workflow_postprocess_requests(self.budget)
        if not requests:
            return
        cleanup = self.dispatcher.dispatch(
            "remove_control_dict_functions",
            {"case_path": str(root)},
            trace_id=trace_id,
            action_id="workflow:remove_inherited_function_objects_for_postprocessing",
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_inherited_function_objects_removed_for_postprocessing",
                "status": cleanup.status,
                "artifacts": cleanup.artifacts,
                "diagnostics": cleanup.diagnostics,
            },
        )
        result = self.dispatcher.dispatch(
            "upsert_openfoam_postprocessing",
            {"case_path": str(root), "postprocess_requests": requests},
            trace_id=trace_id,
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_postprocess_prepared",
                "status": result.status,
                "target_ids": result.artifacts.get("target_ids", []),
                "function_object_names": result.artifacts.get("function_object_names", []),
                "diagnostics": result.diagnostics,
            },
        )

    def _remove_inherited_function_objects_for_convergence(self, root: Path, trace_id: str) -> None:
        result = self.dispatcher.dispatch(
            "remove_control_dict_functions",
            {"case_path": str(root)},
            trace_id=trace_id,
            action_id="workflow:remove_inherited_function_objects_for_convergence",
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_inherited_function_objects_removed_for_convergence",
                "status": result.status,
                "artifacts": result.artifacts,
                "diagnostics": result.diagnostics,
            },
        )

    def _prepare_initialization_utilities(self, root: Path, trace_id: str) -> None:
        self.dispatcher.dispatch(
            "normalize_thermo_psi_boundary_fields",
            {"case_path": str(root)},
            trace_id=trace_id,
        )
        self.dispatcher.dispatch(
            "normalize_boundary_patch_type_shorthand",
            {"case_path": str(root)},
            trace_id=trace_id,
        )
        if (root / "system" / "setFieldsDict").is_file():
            self.dispatcher.dispatch(
                "normalize_setfields_perfect_gas_energy",
                {"case_path": str(root)},
                trace_id=trace_id,
            )
            self.dispatcher.dispatch(
                "run_openfoam_utility",
                {
                    "case_path": str(root),
                    "utility": "setFields",
                    "backend": self.budget.backend,
                    "timeout_seconds": min(120, self.budget.solver_timeout_seconds),
                    "log_suffix": "workflow_pre_solver",
                },
                trace_id=trace_id,
            )

    def _apply_bounded_numerical_actions(
        self,
        root: Path,
        report: dict[str, Any],
        trace_id: str,
    ) -> list[MCPResult]:
        allowed_tools = {
            "set_solver_smoke_controls",
            "set_simple_numerical_stabilization",
            "initialize_positive_thermo_internal_energy",
            "set_field_relaxation_factors",
            "set_limit_velocity_startup_guard",
            "set_limited_nonorthogonal_schemes",
            "set_pressure_solver_fallback",
            "set_transport_solver_fallback",
            "stabilize_spalart_allmaras_nutilda_transport",
            "set_internal_field_from_boundary_value",
        }
        results: list[MCPResult] = []
        raw_actions = report.get("recommended_mcp_actions")
        if not isinstance(raw_actions, list):
            return results
        for action in raw_actions:
            if not isinstance(action, dict):
                continue
            tool_name = str(action.get("tool_name") or "")
            if tool_name not in allowed_tools:
                continue
            arguments = action.get("arguments") if isinstance(action.get("arguments"), dict) else {}
            result = self.dispatcher.dispatch(
                tool_name,
                {"case_path": str(root), **arguments},
                trace_id=trace_id,
            )
            results.append(result)
            if result.status != "success":
                break
        return results

    def _record_direct_numerical_skill_events(
        self,
        report: dict[str, Any],
        trace_id: str,
        *,
        solver: str,
    ) -> list[str]:
        signature = _direct_numerical_failure_signature(report, solver=solver)
        if signature is None:
            return []
        skill_sources: list[tuple[SkillRegistry, str, str, str]] = []
        if self.base_guideline_registry is not None:
            skill_sources.append(
                (
                    self.base_guideline_registry,
                    self.base_guideline_registry_version,
                    "base_guideline",
                    "direct_numerical_diagnostic_base",
                )
            )
        if self.skill_registry is not None:
            skill_sources.append(
                (
                    self.skill_registry,
                    self.skill_registry_version,
                    "skill_registry",
                    "direct_numerical_diagnostic",
                )
            )
        if not skill_sources:
            return []
        adopted: list[str] = []
        seen_skill_ids: set[str] = set()
        for registry, version, registry_source, event_source in skill_sources:
            try:
                skills = registry.load_active_skills(version=version)
            except FileNotFoundError:
                continue
            retrieved = sorted(
                retrieve_skills(signature, skills),
                key=lambda item: (
                    item.skill.policy.get("skill_mode") != "deterministic_router",
                    -item.score,
                ),
            )[: self.budget.skill_context_top_n]
            for candidate in retrieved:
                skill_id = candidate.skill.skill_id
                if skill_id in seen_skill_ids:
                    continue
                seen_skill_ids.add(skill_id)
                retrieved_event = {
                    "type": "retrieved",
                    "trace_id": trace_id,
                    "score": candidate.score,
                    "matched_evidence": candidate.matched_evidence,
                    "risk_flags": candidate.risk_flags,
                    "signature": signature.model_dump(mode="json"),
                    "source": event_source,
                    "registry_source": registry_source,
                }
                registry.append_skill_history(skill_id, retrieved_event, version=version)
                self.trace_store.append_skill_event(
                    trace_id,
                    {
                        "type": "retrieved",
                        "skill_id": skill_id,
                        "score": candidate.score,
                        "matched_evidence": candidate.matched_evidence,
                        "risk_flags": candidate.risk_flags,
                        "source": event_source,
                        "registry_source": registry_source,
                    },
                )
                decision = evaluate_applicability(candidate.skill, signature, self.dispatcher)
                if not decision.accepted:
                    rejected_event = {
                        "type": "policy_rejected",
                        "trace_id": trace_id,
                        "reasons": decision.reasons,
                        "signature": signature.model_dump(mode="json"),
                        "source": event_source,
                        "registry_source": registry_source,
                    }
                    registry.append_skill_history(
                        skill_id,
                        rejected_event,
                        version=version,
                    )
                    self.trace_store.append_skill_event(
                        trace_id,
                        {
                            "type": "policy_rejected",
                            "skill_id": skill_id,
                            "reasons": decision.reasons,
                            "source": event_source,
                            "registry_source": registry_source,
                        },
                    )
                    continue
                adopted.append(skill_id)
                adopted_event = {
                    "type": "adopted",
                    "trace_id": trace_id,
                    "reasons": decision.reasons,
                    "signature": signature.model_dump(mode="json"),
                    "source": event_source,
                    "registry_source": registry_source,
                }
                registry.append_skill_history(skill_id, adopted_event, version=version)
                self.trace_store.append_skill_event(
                    trace_id,
                    {
                        "type": "adopted",
                        "skill_id": skill_id,
                        "reasons": decision.reasons,
                        "source": event_source,
                        "registry_source": registry_source,
                    },
                )
                break
            if adopted:
                break
        return adopted

    def _lock_solver_application(self, root: Path, solver: str, trace_id: str) -> MCPResult:
        control_dict = root / "system" / "controlDict"
        if control_dict.is_file() and _control_dict_application(control_dict) == solver:
            return MCPResult(
                action_id=f"lock_solver_application:{uuid4().hex}",
                tool_name="lock_solver_application",
                status="success",
                artifacts={
                    "case_path": str(root),
                    "relative_path": "system/controlDict",
                    "changed": False,
                    "locked_solver": solver,
                    "previous_application": solver,
                },
            )
        result = self.dispatcher.dispatch(
            "lock_solver_application",
            {"case_path": str(root), "solver": solver},
            trace_id=trace_id,
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_solver_locked",
                "solver": solver,
                "status": result.status,
                "changed": result.artifacts.get("changed"),
                "previous_application": result.artifacts.get("previous_application"),
            },
        )
        return result

    def _snapshot_case_state(self, root: Path, trace_id: str, attempt: int) -> Path:
        snapshot_root = self.trace_store.root / "_workflow_checkpoints" / _checkpoint_trace_key(trace_id) / f"a{attempt:02d}"
        if snapshot_root.exists():
            shutil.rmtree(snapshot_root)
        snapshot_root.mkdir(parents=True, exist_ok=True)
        for name in ("0", "system"):
            source = root / name
            if source.exists():
                _copytree_allow_transient_missing(source, snapshot_root / name)
        constant_source = root / "constant"
        if constant_source.exists():
            _copytree_allow_transient_missing(
                constant_source,
                snapshot_root / "constant",
                ignore=shutil.ignore_patterns("polyMesh"),
            )
        return snapshot_root

    def _restore_case_state(self, root: Path, snapshot_root: Path) -> None:
        for name in ("0", "system"):
            target = root / name
            source = snapshot_root / name
            if target.exists():
                shutil.rmtree(target)
            if source.exists():
                shutil.copytree(source, target)
        constant_target = root / "constant"
        constant_source = snapshot_root / "constant"
        if constant_source.exists():
            constant_target.mkdir(exist_ok=True)
            for item in constant_target.iterdir():
                if item.name == "polyMesh":
                    continue
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
            for item in constant_source.iterdir():
                destination = constant_target / item.name
                if item.is_dir():
                    shutil.copytree(item, destination)
                else:
                    shutil.copy2(item, destination)

    def _archive_postprocess_best_solver_state(
        self,
        root: Path,
        trace_id: str,
        *,
        attempt: int,
        attempt_snapshot: Path,
        execution: MCPResult,
        comparison: MCPResult,
        convergence_assessment: dict[str, Any],
        metrics: dict[str, Any],
    ) -> Path | None:
        latest = _latest_numeric_time_directory_path(root)
        if latest is None or latest[0] <= 0:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_postprocess_best_solver_state_archive_skipped",
                    "attempt": attempt,
                    "reason": "no_positive_complete_latest_time_directory",
                },
            )
            return None
        latest_time, latest_path = latest
        checkpoint_root = root / POSTPROCESS_BEST_CHECKPOINT_DIR
        tmp_root = root / f".pbc_tmp_{uuid4().hex[:8]}"
        trash_root: Path | None = None
        try:
            if tmp_root.exists():
                shutil.rmtree(tmp_root)
            state_root = tmp_root / "case_state"
            state_root.mkdir(parents=True, exist_ok=True)
            for name in ("0", "constant", "system"):
                source = root / name
                if source.exists():
                    _copytree_allow_transient_missing(source, state_root / name)
            _copytree_allow_transient_missing(latest_path, state_root / latest_path.name)
            metadata = {
                "schema": "evocfd.postprocess_best_solver_checkpoint.v1",
                "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "case_path": str(root),
                "attempt": attempt,
                "latest_time": latest_time,
                "latest_time_directory": latest_path.name,
                "attempt_snapshot": str(attempt_snapshot),
                "execution_status": execution.status,
                "run_metrics": _compact_run_metrics(metrics),
                "postprocess_quality": metrics.get("postprocess_quality"),
                "comparison_status": comparison.status,
                "comparison_summary": comparison.artifacts.get("summary"),
                "convergence_assessment": convergence_assessment,
            }
            (tmp_root / "metadata.json").write_text(
                json.dumps(metadata, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            output_path = comparison.artifacts.get("output_path")
            if isinstance(output_path, str) and output_path:
                comparison_path = Path(output_path)
                if comparison_path.is_file():
                    shutil.copy2(comparison_path, tmp_root / "postprocess_comparison.json")
            if checkpoint_root.exists():
                trash_root = root / f".pbc_old_{uuid4().hex[:8]}"
                try:
                    checkpoint_root.rename(trash_root)
                except OSError:
                    shutil.rmtree(checkpoint_root, ignore_errors=True)
                    if checkpoint_root.exists():
                        raise
            tmp_root.rename(checkpoint_root)
            if trash_root is not None:
                shutil.rmtree(trash_root, ignore_errors=True)
        except OSError as exc:
            if tmp_root.exists():
                shutil.rmtree(tmp_root, ignore_errors=True)
            if trash_root is not None and trash_root.exists() and not checkpoint_root.exists():
                try:
                    trash_root.rename(checkpoint_root)
                except OSError:
                    pass
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "workflow_postprocess_best_solver_state_archive_failed",
                    "attempt": attempt,
                    "reason": type(exc).__name__,
                    "message": str(exc),
                },
            )
            return None
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "workflow_postprocess_best_solver_state_archived",
                "attempt": attempt,
                "latest_time": latest_time,
                "latest_time_directory": latest_path.name,
                "checkpoint_path": str(checkpoint_root),
            },
        )
        return checkpoint_root

    def _restore_best_attempt_state(self, root: Path, best_attempt: _BestAttempt) -> None:
        if (
            best_attempt.solver_state_checkpoint is not None
            and self._restore_postprocess_best_solver_state(root, best_attempt.solver_state_checkpoint)
        ):
            return
        self._restore_case_state(root, best_attempt.snapshot_path)

    def _restore_postprocess_best_solver_state(self, root: Path, checkpoint_root: Path) -> bool:
        state_root = checkpoint_root / "case_state"
        metadata_path = checkpoint_root / "metadata.json"
        if not state_root.is_dir():
            return False
        latest_time_directory: str | None = None
        if metadata_path.is_file():
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                metadata = {}
            if isinstance(metadata, dict) and isinstance(metadata.get("latest_time_directory"), str):
                latest_time_directory = metadata["latest_time_directory"]
        copied_time_dirs: set[str] = set()
        for item in state_root.iterdir():
            if item.is_dir() and _is_numeric_time_name(item.name) and item.name != "0":
                copied_time_dirs.add(item.name)
        if latest_time_directory:
            copied_time_dirs.add(latest_time_directory)
        if not copied_time_dirs:
            return False
        staged_root = root / f".best_restore_tmp_{uuid4().hex[:8]}"
        backup_root = root / f".best_restore_backup_{uuid4().hex[:8]}"
        staged_names: list[str] = []
        try:
            staged_root.mkdir()
            for name in ("0", "constant", "system"):
                source = state_root / name
                if not source.exists():
                    continue
                _copytree_allow_transient_missing(source, staged_root / name)
                staged_names.append(name)
            for name in sorted(copied_time_dirs, key=lambda value: _as_float(value) or 0.0):
                source = state_root / name
                if not source.exists():
                    continue
                _copytree_allow_transient_missing(source, staged_root / name)
                staged_names.append(name)
        except (OSError, shutil.Error):
            shutil.rmtree(staged_root, ignore_errors=True)
            return False
        active_time_dirs = {
            item.name
            for item in root.iterdir()
            if item.is_dir() and _is_numeric_time_name(item.name) and item.name != "0"
        }
        replace_names = [*staged_names, *sorted(active_time_dirs - set(staged_names), key=lambda value: _as_float(value) or 0.0)]
        moved_to_backup: list[str] = []
        try:
            backup_root.mkdir()
            for name in replace_names:
                target = root / name
                if target.exists():
                    target.rename(backup_root / name)
                    moved_to_backup.append(name)
            for item in staged_root.iterdir():
                item.rename(root / item.name)
            shutil.rmtree(staged_root, ignore_errors=True)
            shutil.rmtree(backup_root, ignore_errors=True)
            return True
        except OSError:
            for name in staged_names:
                restored_target = root / name
                if restored_target.exists():
                    shutil.rmtree(restored_target, ignore_errors=True)
            for name in reversed(moved_to_backup):
                backup = backup_root / name
                target = root / name
                if backup.exists() and not target.exists():
                    backup.rename(target)
            shutil.rmtree(staged_root, ignore_errors=True)
            shutil.rmtree(backup_root, ignore_errors=True)
            return False


class _ContinuationPolicyDispatcher:
    def __init__(
        self,
        dispatcher: MCPDispatcher,
        *,
        root: Path,
        budget: WorkflowBudget,
        trace_store: TraceStore,
    ) -> None:
        self._dispatcher = dispatcher
        self._root = root
        self._budget = budget
        self._trace_store = trace_store

    def dispatch(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        trace_id: str | None = None,
        action_id: str | None = None,
    ) -> MCPResult:
        adjusted_arguments = arguments
        policy: dict[str, Any] | None = None
        if tool_name == "prepare_solver_continuation_from_latest_time":
            adjusted_arguments, policy = _apply_solver_continuation_fraction_policy(
                self._root,
                arguments,
                self._budget,
            )
            if policy is not None and trace_id:
                self._trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "workflow_solver_continuation_fraction_policy_applied",
                        **policy,
                    },
                )
        return self._dispatcher.dispatch(
            tool_name,
            adjusted_arguments,
            trace_id=trace_id,
            action_id=action_id,
        )


def _copytree_allow_transient_missing(
    source: Path,
    destination: Path,
    *,
    ignore: Any | None = None,
) -> None:
    try:
        shutil.copytree(source, destination, ignore=ignore)
    except shutil.Error as exc:
        errors = exc.args[0] if exc.args else []
        if not errors or not all(_is_transient_copy_missing_error(item) for item in errors):
            raise


def _is_transient_copy_missing_error(item: Any) -> bool:
    try:
        _src, _dst, message = item
    except Exception:
        return False
    text = str(message).lower()
    return "winerror 3" in text or "no such file or directory" in text or "cannot find the path" in text


def _checkpoint_trace_key(trace_id: str) -> str:
    digest = hashlib.sha1(trace_id.encode("utf-8")).hexdigest()[:12]
    return f"t-{digest}"


def _control_dict_application(control_dict: Path) -> str | None:
    try:
        text = control_dict.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = control_dict.read_text(errors="replace")
    match = re.search(r"(?m)^\s*application\s+([^;{}\s]+)\s*;", text)
    return match.group(1).strip() if match else None


def _last_failed_static_validation(repair: Any) -> MCPResult | None:
    for result in reversed(getattr(repair, "results", []) or []):
        if (
            isinstance(result, MCPResult)
            and result.tool_name == "validate_case_static"
            and result.status != "success"
        ):
            return result
    return None


def _repair_extends_control_dict_end_time(repair: Any) -> bool:
    plan = getattr(repair, "plan", None)
    modifications = getattr(plan, "modifications", []) if plan is not None else []
    if not isinstance(modifications, list):
        return False
    for item in modifications:
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get("tool_name") or "")
        if tool_name == "prepare_solver_continuation_from_latest_time":
            return True
        if tool_name != "patch_dictionary_entry":
            continue
        arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
        relative_path = str(arguments.get("relative_path") or "").replace("\\", "/").strip("/")
        key = str(arguments.get("key") or "").strip()
        if relative_path == "system/controlDict" and key == "endTime":
            return True
    return False


def _repair_prepares_solver_continuation(repair: Any) -> bool:
    plan = getattr(repair, "plan", None)
    modifications = getattr(plan, "modifications", []) if plan is not None else []
    if not isinstance(modifications, list):
        return False
    return any(
        isinstance(item, dict) and str(item.get("tool_name") or "") == "prepare_solver_continuation_from_latest_time"
        for item in modifications
    )


def _repair_requests_physical_configuration_continuation(repair: Any) -> bool:
    results = getattr(repair, "results", []) or []
    if isinstance(results, list):
        for result in results:
            if not isinstance(result, MCPResult):
                continue
            artifacts = result.artifacts if isinstance(result.artifacts, dict) else {}
            if str(artifacts.get("postprocess_repair_decision") or "") == "physical_configuration_continue":
                return True
            if str(artifacts.get("repair_run_mode") or "") == "continuation_from_latest_time":
                return True
    plan = getattr(repair, "plan", None)
    modifications = getattr(plan, "modifications", []) if plan is not None else []
    if not isinstance(modifications, list):
        return False
    for item in modifications:
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get("tool_name") or "")
        arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
        if str(arguments.get("postprocess_repair_decision") or "") == "physical_configuration_continue":
            return True
        if str(arguments.get("repair_run_mode") or "") == "continuation_from_latest_time":
            return True
    return False


def _repair_requires_clean_restart(repair: Any) -> bool:
    plan = getattr(repair, "plan", None)
    modifications = getattr(plan, "modifications", []) if plan is not None else []
    if not isinstance(modifications, list):
        return False
    if not _repair_changes_case_state(repair):
        return False
    return any(_repair_modification_requires_clean_restart(item, repair) for item in modifications if isinstance(item, dict))


def _repair_modification_requires_clean_restart(item: dict[str, Any], repair: Any) -> bool:
    tool_name = str(item.get("tool_name") or "")
    arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
    if tool_name == "patch_boundary_field":
        field_path = str(arguments.get("field_relative_path") or "").replace("\\", "/").strip("/")
        if field_path.startswith("0/") and _patch_boundary_field_keeps_constraint_type(item, repair):
            return False
    return any(_repair_touched_path_requires_clean_restart(path) for path in _repair_modification_touched_files(item))


_CONSTRAINT_FIELD_PATCH_TYPES_WITHOUT_PHYSICAL_VALUES = {
    "empty",
    "symmetry",
    "symmetryplane",
    "wedge",
}


def _patch_boundary_field_keeps_constraint_type(item: dict[str, Any], repair: Any) -> bool:
    arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
    patch_name = str(arguments.get("patch_name") or "").strip()
    if not patch_name:
        return False
    result = _repair_result_for_patch_boundary_field(item, repair)
    if result is None:
        return False
    artifacts = result.artifacts if isinstance(result.artifacts, dict) else {}
    backup_path = Path(str(artifacts.get("backup_path") or ""))
    target_path = Path(str(artifacts.get("target_path") or ""))
    if not backup_path.is_file() or not target_path.is_file():
        return False
    try:
        before = parse_boundary_field(backup_path.read_text(encoding="utf-8", errors="replace"))
        after = parse_boundary_field(target_path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False
    before_type = str((before.get(patch_name) or {}).get("type") or "").strip()
    after_type = str((after.get(patch_name) or {}).get("type") or "").strip()
    if not before_type or before_type != after_type:
        return False
    return before_type.lower() in _CONSTRAINT_FIELD_PATCH_TYPES_WITHOUT_PHYSICAL_VALUES


def _repair_result_for_patch_boundary_field(item: dict[str, Any], repair: Any) -> MCPResult | None:
    arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
    field_path = str(arguments.get("field_relative_path") or "").replace("\\", "/").strip("/")
    if not field_path:
        return None
    results = getattr(repair, "results", []) or []
    for result in results:
        if not isinstance(result, MCPResult) or result.tool_name != "patch_boundary_field":
            continue
        artifacts = result.artifacts if isinstance(result.artifacts, dict) else {}
        target_path = str(artifacts.get("target_path") or "").replace("\\", "/")
        if target_path.endswith("/" + field_path):
            return result
    return None


def _repair_modification_touched_files(item: dict[str, Any]) -> set[str]:
    return _repair_plan_touched_files([item])


def _repair_touched_path_requires_clean_restart(path: str) -> bool:
    rel = str(path or "").replace("\\", "/").strip("/")
    if not rel:
        return False
    if rel.startswith("0/"):
        return True
    if rel.startswith("constant/"):
        return True
    if rel.startswith("system/fvOptions"):
        return True
    if re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?/", rel):
        return True
    return False


_NON_MUTATING_REPAIR_TOOLS = {
    "analyze_solver_log",
    "assess_openfoam_convergence",
    "collect_postprocessing_outputs",
    "compare_postprocessing_results",
    "extract_openfoam_postprocessing_results",
    "infer_patch_roles",
    "inspect_case",
    "inspect_mesh_boundary",
    "inspect_openfoam_dict",
    "read_openfoam_file",
    "render_postprocessing_report",
    "render_postprocessing_visualization",
    "validate_case_modification_legality",
    "validate_case_static",
}


def _repair_changes_case_state(repair: Any) -> bool:
    plan = getattr(repair, "plan", None)
    modifications = getattr(plan, "modifications", []) if plan is not None else []
    if not isinstance(modifications, list):
        return False
    for item in modifications:
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get("tool_name") or "")
        if not tool_name or tool_name in _NON_MUTATING_REPAIR_TOOLS:
            continue
        if tool_name == "prepare_solver_continuation_from_latest_time":
            continue
        return True
    return False


def _merge_external_repair_evidence(result: MCPResult, evidence: dict[str, Any]) -> MCPResult:
    if not evidence:
        return result
    artifacts = dict(result.artifacts)
    existing = artifacts.get("external_repair_evidence")
    if isinstance(existing, dict):
        merged = {**existing, **evidence}
    else:
        merged = dict(evidence)
    artifacts["external_repair_evidence"] = merged
    return MCPResult(
        action_id=result.action_id,
        tool_name=result.tool_name,
        status=result.status,
        artifacts=artifacts,
        diagnostics=result.diagnostics,
    )


def _workflow_external_repair_evidence(budget: WorkflowBudget) -> dict[str, Any]:
    evidence = dict(budget.external_repair_evidence)
    reference_spec = _workflow_postprocess_reference_spec(budget)
    if reference_spec and "postprocess_reference_spec" not in evidence:
        evidence["postprocess_reference_spec"] = reference_spec
    return evidence


def _workflow_postprocess_reference_spec(budget: WorkflowBudget) -> dict[str, Any]:
    if not budget.enable_postprocess_feedback:
        return {}
    if budget.postprocess_reference_spec:
        return dict(budget.postprocess_reference_spec)
    evidence = budget.external_repair_evidence
    intent = evidence.get("case_intent") if isinstance(evidence, dict) else None
    if not isinstance(intent, dict):
        return {}
    references = intent.get("postprocess_references", [])
    if not isinstance(references, list) or not references:
        requests = _workflow_intent_postprocess_requests(budget)
        if not requests:
            return {}
        return {
            "source": "case_intent.postprocess_requests.availability",
            "metrics": [{"metric": "postprocess.output_available", "expected": 1.0, "tolerance_abs": 0.0}],
        }
    metrics: list[dict[str, Any]] = []
    series: list[dict[str, Any]] = []
    for reference in references:
        if not isinstance(reference, dict):
            continue
        kind = str(reference.get("kind") or "").lower()
        if kind == "scalar" or reference.get("metric"):
            metric = str(reference.get("metric") or "").strip()
            if not metric:
                continue
            metrics.append(
                {
                    "metric": metric,
                    "expected": reference.get("expected"),
                    "tolerance_abs": reference.get("tolerance_abs"),
                    "tolerance_rel": reference.get("tolerance_rel"),
                }
            )
            continue
        spec = {
            "series_id": reference.get("reference_id"),
            "quantity": reference.get("quantity"),
            "points": reference.get("points", []),
            "file_path": reference.get("file_path"),
            "independent_variable": reference.get("independent_variable", "x"),
            "tolerance_rmse": reference.get("tolerance_rmse"),
            "tolerance_mean_abs_relative": reference.get("tolerance_mean_abs_relative"),
            "normalization": reference.get("normalization", {}),
            "actual": reference.get("actual", {}),
        }
        if (
            budget.postprocess_quality_mode == "strict"
            and budget.postprocess_default_series_mare_tolerance is not None
        ):
            current_mare_tolerance = spec.get("tolerance_mean_abs_relative")
            try:
                current_mare_tolerance_value = (
                    float(current_mare_tolerance)
                    if current_mare_tolerance is not None
                    else None
                )
            except (TypeError, ValueError):
                current_mare_tolerance_value = None
            if current_mare_tolerance_value is None:
                spec["tolerance_mean_abs_relative"] = budget.postprocess_default_series_mare_tolerance
        series.append({key: value for key, value in spec.items() if value not in (None, [], {})})
    payload: dict[str, Any] = {"source": "case_intent.postprocess_references"}
    if metrics:
        payload["metrics"] = metrics
    if series:
        payload["series"] = series
    return payload


def _workflow_postprocess_requests(budget: WorkflowBudget) -> list[dict[str, Any]]:
    if not budget.enable_postprocess_feedback:
        return []
    requests: list[dict[str, Any]] = _workflow_intent_postprocess_requests(budget)
    reference_spec = _workflow_postprocess_reference_spec(budget)
    for spec in reference_spec.get("series", []) if isinstance(reference_spec.get("series"), list) else []:
        if not isinstance(spec, dict):
            continue
        quantity = str(spec.get("quantity") or "").strip().lower()
        actual = spec.get("actual") if isinstance(spec.get("actual"), dict) else {}
        kind = str(actual.get("kind") or spec.get("actual_kind") or "").strip()
        if kind == "wall_cf_from_wall_shear" or quantity in {
            "cf",
            "skinfriction",
            "skin_friction",
            "cp",
            "pressure_coefficient",
        }:
            patch = str(actual.get("patch") or spec.get("patch") or "").strip()
            request: dict[str, Any] = {"item": "wall_cp_cf"}
            if patch:
                request["patches"] = [patch]
            request["fields"] = ["Cp"] if quantity in {"cp", "pressure_coefficient"} else ["Cf"]
            requests.append(request)
        elif quantity in {"yplus", "y_plus"}:
            request = {"item": "y_plus"}
            patch = str(actual.get("patch") or spec.get("patch") or "").strip()
            if patch:
                request["patches"] = [patch]
            requests.append(request)
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for request in requests:
        key = repr(sorted(request.items()))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(request)
    return deduped


def _workflow_intent_postprocess_requests(budget: WorkflowBudget) -> list[dict[str, Any]]:
    evidence = budget.external_repair_evidence
    intent = evidence.get("case_intent") if isinstance(evidence, dict) else None
    if not isinstance(intent, dict) or not isinstance(intent.get("postprocess_requests"), list):
        return []
    requests: list[dict[str, Any]] = []
    for item in intent["postprocess_requests"]:
        if isinstance(item, dict) and item.get("item"):
            requests.append(dict(item))
    return requests


def _postprocess_convergence_requires_repair(assessment: dict[str, Any] | None) -> bool:
    if not isinstance(assessment, dict):
        return True
    return str(assessment.get("status") or "").lower() != "converged"


def _requires_residual_vlm_convergence_gate(budget: WorkflowBudget) -> bool:
    return bool(budget.enable_residual_vlm_convergence_gate)


def _postprocess_feedback_satisfies_requested_targets(feedback: MCPResult | None) -> bool:
    if feedback is None or feedback.status not in {"success", "skipped"}:
        return False
    artifacts = feedback.artifacts if isinstance(feedback.artifacts, dict) else {}
    summary = artifacts.get("summary") if isinstance(artifacts.get("summary"), dict) else {}
    return (
        summary.get("total", 0) != 0
        and summary.get("failed") == 0
        and summary.get("missing") == 0
    )


def _is_solver_convergence_feedback_only(feedback: MCPResult | None) -> bool:
    if feedback is None:
        return False
    if feedback.tool_name == "solver_convergence_feedback":
        return True
    artifacts = feedback.artifacts if isinstance(feedback.artifacts, dict) else {}
    summary = artifacts.get("summary") if isinstance(artifacts.get("summary"), dict) else {}
    return (
        str(artifacts.get("quality_mode") or "").lower() == "convergence"
        and summary.get("total", 0) == 0
        and not artifacts.get("series_comparisons")
        and not artifacts.get("comparisons")
    )


def _should_probe_postprocess_before_auto_continuation(
    root: Path,
    workflow_events: list[dict[str, Any]],
    budget: WorkflowBudget,
    *,
    solver_continuations: int,
) -> bool:
    if not _workflow_postprocess_reference_spec(budget):
        return False
    if _effective_solver_continuations(workflow_events, solver_continuations) >= 1:
        return True
    latest_time = _latest_numeric_time_directory(root)
    return latest_time is not None and latest_time >= 10000


def _convergence_assessment_requests_postprocess_trend_review(convergence_assessment: dict[str, Any]) -> bool:
    trend = convergence_assessment.get("postprocess_trend_review")
    if not isinstance(trend, dict):
        return False
    if str(trend.get("status") or "").lower() != "stalled":
        return False
    return str(convergence_assessment.get("recommended_action") or "") in {
        "numerical_or_scheme_quality_review_before_more_continuation",
        "numerical_efficiency_review_before_continuation",
    }


def _postprocess_quality_history_from_saved_comparisons(root: Path, *, limit: int = 8) -> list[dict[str, Any]]:
    history_root = root / "postprocess_history"
    if not history_root.is_dir():
        return []
    comparison_files = sorted(
        history_root.glob("*/postprocess_comparison.json"),
        key=lambda path: path.stat().st_mtime if path.exists() else 0.0,
    )
    records: list[dict[str, Any]] = []
    for path in comparison_files[-limit:]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        series_items = [
            _compact_postprocess_history_series(item)
            for item in data.get("series_comparisons", []) or []
            if isinstance(item, dict)
        ][:6]
        if not any(series_items):
            continue
        records.append(
            {
                "solver_attempt": None,
                "solver_status": "unknown",
                "last_time": None,
                "comparison_status": data.get("status"),
                "summary": data.get("summary"),
                "quality_mode": data.get("quality_mode"),
                "series": [item for item in series_items if item],
                "source_path": str(path),
            }
        )
    return records


def _postprocess_trend_review(
    history: list[dict[str, Any]],
    *,
    tolerance: float | None,
) -> dict[str, Any] | None:
    records: list[dict[str, Any]] = []
    for record in history:
        series = _first_postprocess_history_series(record)
        if not series:
            continue
        metric = _postprocess_series_primary_metric(series)
        value = _as_float(series.get(metric))
        if value is None or value <= 0 or not math.isfinite(value):
            continue
        tolerance_key = "tolerance_rmse" if metric == "rmse" else "tolerance_mean_abs_relative"
        records.append(
            {
                "time": _as_float(record.get("last_time")),
                "quantity": series.get("quantity"),
                "series_id": series.get("series_id"),
                "metric": metric,
                "value": value,
                "mean_abs_relative_error": _as_float(series.get("mean_abs_relative_error")),
                "rmse": _as_float(series.get("rmse")),
                "bias_percent": _as_float(series.get("bias_percent")),
                "bias_direction": series.get("bias_direction"),
                "paired_points": _as_float(series.get("paired_points")),
                "tolerance": _as_float(series.get(tolerance_key))
                or (tolerance if metric == "mean_abs_relative_error" else None),
                "tolerance_mean_abs_relative": _as_float(series.get("tolerance_mean_abs_relative")) or tolerance,
                "tolerance_rmse": _as_float(series.get("tolerance_rmse")),
            }
        )
    if len(records) < 2:
        return None
    previous = records[-2]
    latest = records[-1]
    if previous.get("metric") != latest.get("metric"):
        return None
    previous_value = _as_float(previous.get("value"))
    latest_value = _as_float(latest.get("value"))
    if previous_value is None or latest_value is None or previous_value <= 0:
        return None
    relative_improvement = (previous_value - latest_value) / abs(previous_value)
    paired_points_comparable = _paired_points_comparable(previous, latest)
    bias_direction_stable = _bias_direction_stable(previous, latest)
    effective_tolerance = _as_float(latest.get("tolerance"))
    still_failed = effective_tolerance is None or latest_value > effective_tolerance
    stalled = (
        still_failed
        and paired_points_comparable
        and relative_improvement < 0.02
    )
    if not stalled:
        return None
    return {
        "status": "stalled",
        "quantity": latest.get("quantity"),
        "series_id": latest.get("series_id"),
        "metric": latest.get("metric"),
        "previous_time": previous.get("time"),
        "latest_time": latest.get("time"),
        "previous_value": previous_value,
        "latest_value": latest_value,
        "relative_improvement": relative_improvement,
        "stalled_relative_improvement_threshold": 0.02,
        "bias_direction_stable": bias_direction_stable,
        "paired_points_comparable": paired_points_comparable,
        "paired_points": latest.get("paired_points"),
        "tolerance_mean_abs_relative": latest.get("tolerance_mean_abs_relative"),
        "tolerance_rmse": latest.get("tolerance_rmse"),
        "tolerance": effective_tolerance,
        "recommended_action": "numerical_or_scheme_quality_review_before_more_continuation",
        "reason": f"postprocess {latest.get('metric')} improved by less than 2% between comparable checkpoints",
    }


def _first_postprocess_history_series(record: dict[str, Any]) -> dict[str, Any] | None:
    for series in record.get("series", []) or []:
        if (
            isinstance(series, dict)
            and _as_float(series.get(_postprocess_series_primary_metric(series))) is not None
        ):
            return series
    return None


def _postprocess_series_primary_metric(series: dict[str, Any]) -> str:
    metric = str(series.get("quality_primary_metric") or "").strip().lower()
    if metric in {"rmse", "mean_abs_relative_error"}:
        return metric
    return "mean_abs_relative_error"


def _paired_points_comparable(previous: dict[str, Any], latest: dict[str, Any]) -> bool:
    previous_points = _as_float(previous.get("paired_points"))
    latest_points = _as_float(latest.get("paired_points"))
    if previous_points is None or latest_points is None:
        return True
    return int(previous_points) == int(latest_points)


def _bias_direction_stable(previous: dict[str, Any], latest: dict[str, Any]) -> bool:
    previous_direction = str(previous.get("bias_direction") or "")
    latest_direction = str(latest.get("bias_direction") or "")
    if previous_direction and latest_direction:
        return previous_direction == latest_direction
    previous_bias = _as_float(previous.get("bias_percent"))
    latest_bias = _as_float(latest.get("bias_percent"))
    if previous_bias is None or latest_bias is None:
        return False
    return previous_bias == 0 or latest_bias == 0 or (previous_bias > 0) == (latest_bias > 0)


def _fv_schemes_accuracy_summary(root: Path) -> dict[str, Any]:
    fv_schemes = root / "system" / "fvSchemes"
    if not fv_schemes.is_file():
        return {"available": False}
    try:
        text = fv_schemes.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"available": False, "error": type(exc).__name__}
    active_transport_fields, model = _active_turbulence_transport_fields(root)
    known_transport_fields = {"k", "epsilon", "omega", "nuTilda", "R", "v2", "f"}
    div_keys = [
        "div(phi,U)",
        *[f"div(phi,{field})" for field in sorted(known_transport_fields)],
        "div((nuEff*dev2(T(grad(U)))))",
        "div(((rho*nuEff)*dev2(T(grad(U)))))",
    ]
    div_schemes = {
        key: _foam_statement_after_key(text, key)
        for key in div_keys
    }
    active_transport_entries = [f"div(phi,{field})" for field in sorted(active_transport_fields)]
    stale_turbulence_entries = [
        f"div(phi,{field})"
        for field in sorted(known_transport_fields - active_transport_fields)
        if _foam_statement_after_key(text, f"div(phi,{field})")
    ]
    upwind_entries = [
        key
        for key, value in div_schemes.items()
        if isinstance(value, str) and "upwind" in value and "linearUpwind" not in value
    ]
    linear_upwind_missing = [
        key
        for key in ["div(phi,U)", *active_transport_entries]
        if not (isinstance(div_schemes.get(key), str) and "linearUpwind" in div_schemes[key])
    ]
    focus = ["audit div(phi,U) convection accuracy"]
    focus.extend(f"audit {entry} transport accuracy" for entry in active_transport_entries)
    if stale_turbulence_entries:
        focus.append("remove stale inactive turbulence divSchemes entries")
    compact_div_schemes = {key: value for key, value in div_schemes.items() if value}
    return {
        "available": True,
        "turbulence_model": model,
        "active_transport_fields": sorted(active_transport_fields),
        "active_transport_entries": active_transport_entries,
        "div_schemes": compact_div_schemes,
        **compact_div_schemes,
        "stale_turbulence_entries": stale_turbulence_entries,
        "upwind_entries": upwind_entries,
        "linear_upwind_missing": linear_upwind_missing,
        "recommended_focus": focus,
    }


def _active_turbulence_transport_fields(root: Path) -> tuple[set[str], str | None]:
    model = _turbulence_model_name(root)
    compact = re.sub(r"[^A-Za-z0-9]+", "", model or "").lower()
    if compact in {"laminar", "none"}:
        return set(), model
    model_fields = {
        "spalartallmaras": {"nuTilda"},
        "spalartallmarasddes": {"nuTilda"},
        "spalartallmarasiddes": {"nuTilda"},
        "kepsilon": {"k", "epsilon"},
        "realizableke": {"k", "epsilon"},
        "rngkepsilon": {"k", "epsilon"},
        "komega": {"k", "omega"},
        "komegasst": {"k", "omega"},
        "sst": {"k", "omega"},
        "lrrepsilon": {"k", "epsilon"},
        "qzeta": {"k", "epsilon"},
        "v2f": {"k", "epsilon", "v2", "f"},
        "lrr": {"R", "epsilon"},
        "ssg": {"R", "epsilon"},
    }.get(compact)
    if model_fields is not None:
        return set(model_fields), model
    zero_dir = root / "0"
    inferred = {
        field
        for field in ("nuTilda", "k", "epsilon", "omega", "R", "v2", "f")
        if (zero_dir / field).is_file()
    }
    return inferred, model


def _turbulence_model_name(root: Path) -> str | None:
    candidates = [
        root / "constant" / "turbulenceProperties",
        root / "constant" / "RASProperties",
        root / "constant" / "LESProperties",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for key in ("RASModel", "LESModel", "model", "simulationType"):
            value = _foam_statement_after_key(text, key)
            if value and not value.startswith("$"):
                return value.split()[0]
    return None


def _foam_statement_after_key(text: str, key: str) -> str | None:
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])\s+([^;]+);")
    match = pattern.search(text)
    if not match:
        return None
    return " ".join(match.group(1).split())


def _slow_convergence_efficiency_review(
    root: Path,
    workflow_events: list[dict[str, Any]],
    convergence_assessment: dict[str, Any],
    budget: WorkflowBudget,
    *,
    solver_continuations: int,
) -> dict[str, Any] | None:
    effective_solver_continuations = _effective_solver_continuations(workflow_events, solver_continuations)
    if effective_solver_continuations < budget.max_slow_convergence_solver_continuations_before_agent:
        return None
    if str(convergence_assessment.get("status") or "").lower() != "not_converged":
        return None
    if _convergence_assessment_requests_numerical_stabilization(convergence_assessment):
        return None
    current_residual = _as_float(convergence_assessment.get("max_latest_initial_residual"))
    if current_residual is None or not math.isfinite(current_residual):
        return None
    if current_residual <= budget.convergence_residual_threshold:
        return None
    max_latest_continuity = _max_latest_continuity_from_assessment(convergence_assessment)
    continuity_safe_threshold = budget.high_continuity_delegation_threshold * 0.1
    if max_latest_continuity is None or abs(max_latest_continuity) > continuity_safe_threshold:
        return None
    residual_history = _recent_convergence_residual_history(
        workflow_events,
        window=max(2, budget.slow_convergence_recent_window),
    )
    if len(residual_history) < max(2, budget.slow_convergence_recent_window):
        return None
    improvement_ratios = _residual_improvement_ratios(residual_history)
    if not improvement_ratios:
        return None
    if any(ratio > budget.slow_convergence_min_improvement_ratio for ratio in improvement_ratios):
        return None
    solver_stress = _recent_solver_stress_summary(workflow_events, budget)
    if not solver_stress.get("low_solver_stress"):
        return None
    relaxation = _conservative_relaxation_summary(root)
    if not relaxation.get("over_conservative"):
        return None
    return {
        "present": True,
        "reason": "stable residuals are improving too slowly under conservative SIMPLE controls",
        "recent_residuals": residual_history,
        "improvement_ratios": improvement_ratios,
        "min_required_improvement_ratio": budget.slow_convergence_min_improvement_ratio,
        "max_latest_continuity_error": max_latest_continuity,
        "continuity_safe_threshold": continuity_safe_threshold,
        "solver_stress": solver_stress,
        "conservative_relaxation": relaxation,
    }


def _numerical_issue_efficiency_review(
    root: Path,
    workflow_events: list[dict[str, Any]],
    convergence_assessment: dict[str, Any],
    budget: WorkflowBudget,
    *,
    solver_continuations: int,
) -> dict[str, Any] | None:
    effective_solver_continuations = _effective_solver_continuations(workflow_events, solver_continuations)
    if effective_solver_continuations < 1:
        return None
    if str(convergence_assessment.get("status") or "").lower() != "not_converged":
        return None
    if _convergence_assessment_requests_numerical_stabilization(convergence_assessment):
        return None
    current_residual = _as_float(convergence_assessment.get("max_latest_initial_residual"))
    if current_residual is None or current_residual <= budget.convergence_residual_threshold:
        return None
    if not math.isfinite(current_residual):
        return None
    max_latest_continuity = _max_latest_continuity_from_assessment(convergence_assessment)
    continuity_safe_threshold = budget.high_continuity_delegation_threshold * 0.1
    if max_latest_continuity is None or abs(max_latest_continuity) > continuity_safe_threshold:
        return None
    residual_history = _recent_convergence_residual_history(
        workflow_events,
        window=max(2, min(budget.slow_convergence_recent_window, 4)),
    )
    if len(residual_history) < 2:
        return None
    improvement_ratios = _residual_improvement_ratios(residual_history)
    if not improvement_ratios:
        return None
    residual_worsened = any(ratio < 0.98 for ratio in improvement_ratios)
    weak_improvement = all(ratio <= 1.05 for ratio in improvement_ratios)
    if not (residual_worsened or weak_improvement):
        return None
    solver_stress = _recent_solver_stress_summary(workflow_events, budget)
    max_iterations = _as_float(solver_stress.get("max_linear_solver_iterations"))
    expensive_threshold = max(300.0, float(budget.slow_convergence_low_solver_iteration_threshold))
    expensive_but_not_capped = (
        max_iterations is not None
        and math.isfinite(max_iterations)
        and expensive_threshold <= max_iterations < SOLVER_ITERATION_STRESS_THRESHOLD
        and int(_as_float(solver_stress.get("pressure_stress_count")) or 0) == 0
    )
    if not expensive_but_not_capped:
        return None
    relaxation = _conservative_relaxation_summary(root)
    return {
        "present": True,
        "reason": (
            "residual progress is weak or worsening after continuation while linear-solver work is expensive"
        ),
        "recent_residuals": residual_history,
        "improvement_ratios": improvement_ratios,
        "residual_worsened": residual_worsened,
        "weak_improvement": weak_improvement,
        "max_latest_continuity_error": max_latest_continuity,
        "continuity_safe_threshold": continuity_safe_threshold,
        "solver_stress": {
            **solver_stress,
            "expensive_but_not_capped": True,
            "expensive_iteration_threshold": expensive_threshold,
        },
        "conservative_relaxation": relaxation,
    }


def _effective_solver_continuations(
    workflow_events: list[dict[str, Any]],
    solver_continuations: int,
) -> int:
    historical = sum(
        1
        for event in workflow_events
        if event.get("type") == "workflow_solver_continuation_prepared"
        and str(event.get("status") or "").lower() == "success"
    )
    return max(solver_continuations, historical)


def _workflow_resume_state_from_events(
    workflow_events: list[dict[str, Any]],
    *,
    retry_last_solver_attempt: bool = False,
) -> _WorkflowResumeState:
    solver_attempts = [
        int(value)
        for event in workflow_events
        for value in [_as_int(event.get("attempt"))]
        if event.get("type") == "workflow_solver_attempt" and value is not None
    ]
    if not solver_attempts:
        solver_attempt = 0
    elif retry_last_solver_attempt:
        solver_attempt = max(solver_attempts)
    else:
        solver_attempt = max(solver_attempts) + 1

    repair_attempts = [
        int(value)
        for event in workflow_events
        for value in [_as_int(event.get("attempt"))]
        if event.get("type") in {"workflow_repair_attempt", "workflow_direct_numerical_repair"}
        and value is not None
    ]
    direct_numerical_repairs = sum(
        1 for event in workflow_events if event.get("type") == "workflow_direct_numerical_repair"
    )
    return _WorkflowResumeState(
        solver_attempt=solver_attempt,
        repair_attempts=max(repair_attempts, default=0),
        direct_numerical_repairs=direct_numerical_repairs,
        solver_continuations=_effective_solver_continuations(workflow_events, 0),
        repair_memory=_repair_memory_from_workflow_events(workflow_events),
        best_attempt=_best_attempt_from_workflow_events(workflow_events),
    )


def _repair_memory_from_workflow_events(workflow_events: list[dict[str, Any]]) -> _RepairMemory:
    latest_packet: dict[str, Any] | None = None
    latest_packet_index: int | None = None
    for index, event in enumerate(workflow_events):
        if event.get("type") != "workflow_repair_memory":
            continue
        packet = event.get("packet")
        if isinstance(packet, dict):
            latest_packet = packet
            latest_packet_index = index

    memory = _RepairMemory()
    if latest_packet is not None:
        memory.attempts = [dict(item) for item in latest_packet.get("attempts", []) if isinstance(item, dict)]
        memory.transitions = [
            dict(item) for item in latest_packet.get("transitions", []) if isinstance(item, dict)
        ]
        last_repair = latest_packet.get("last_repair")
        memory.last_repair = dict(last_repair) if isinstance(last_repair, dict) else None
        memory.rollback_count = max(0, int(_as_int(latest_packet.get("rollback_count")) or 0))
        memory.ineffective_count = max(0, int(_as_int(latest_packet.get("ineffective_count")) or 0))

    if not memory.attempts:
        for event in workflow_events:
            if event.get("type") != "workflow_solver_attempt":
                continue
            attempt = _as_int(event.get("attempt"))
            metrics = event.get("run_metrics") if isinstance(event.get("run_metrics"), dict) else {}
            log_files = event.get("log_files") if isinstance(event.get("log_files"), list) else []
            memory.attempts.append(
                {
                    "attempt": attempt,
                    "status": event.get("status"),
                    "solver": event.get("solver"),
                    "run_metrics": _compact_run_metrics(metrics),
                    "error": {},
                    "snapshot_path": str(event.get("snapshot_path") or ""),
                    "log_files": [str(item) for item in log_files],
                }
            )
        for before, after in zip(memory.attempts, memory.attempts[1:]):
            memory.transitions.append(_repair_memory_transition_record(before, after))

    trailing_events = workflow_events[(latest_packet_index + 1) if latest_packet_index is not None else 0 :]
    trailing_rollbacks = _trailing_workflow_event_count(trailing_events, "workflow_rollback_to_best_attempt")
    if trailing_rollbacks:
        memory.rollback_count = max(memory.rollback_count, trailing_rollbacks)
    return memory


def _best_attempt_from_workflow_events(workflow_events: list[dict[str, Any]]) -> _BestAttempt | None:
    for event in reversed(workflow_events):
        if event.get("type") != "workflow_best_attempt_updated":
            continue
        attempt = _as_int(event.get("attempt"))
        snapshot_value = event.get("snapshot_path")
        metrics = event.get("run_metrics") if isinstance(event.get("run_metrics"), dict) else {}
        if attempt is None or not snapshot_value or not metrics:
            continue
        snapshot_path = Path(str(snapshot_value))
        if not snapshot_path.exists():
            continue
        log_path = metrics.get("log_path")
        log_files = [str(log_path)] if log_path else []
        status_text = str(metrics.get("status") or event.get("status") or "success").lower()
        result_status = "success" if status_text == "success" else "failed"
        solver_state_checkpoint_value = event.get("solver_state_checkpoint")
        solver_state_checkpoint = (
            Path(str(solver_state_checkpoint_value))
            if solver_state_checkpoint_value and Path(str(solver_state_checkpoint_value)).exists()
            else None
        )
        return _BestAttempt(
            attempt=attempt,
            snapshot_path=snapshot_path,
            execution=MCPResult(
                action_id=f"workflow:resumed_best_attempt:{attempt}",
                tool_name="run_openfoam_solver",
                status=result_status,  # type: ignore[arg-type]
                artifacts={
                    "solver": event.get("solver") or "simpleFoam",
                    "log_files": log_files,
                    "log_path": str(log_path) if log_path else None,
                    "returncode": metrics.get("returncode"),
                },
                diagnostics=[],
            ),
            metrics=dict(metrics),
            solver_state_checkpoint=solver_state_checkpoint,
        )
    return None


def _trailing_workflow_event_count(workflow_events: list[dict[str, Any]], event_type: str) -> int:
    count = 0
    for event in reversed(workflow_events):
        if event.get("type") != event_type:
            break
        count += 1
    return count


def _recent_convergence_residual_history(
    workflow_events: list[dict[str, Any]],
    *,
    window: int,
) -> list[dict[str, float]]:
    records: list[dict[str, float]] = []
    for event in workflow_events:
        if event.get("type") != "workflow_postprocess_convergence_assessed":
            continue
        residual = _as_float(event.get("max_latest_initial_residual"))
        if residual is None or residual <= 0 or not math.isfinite(residual):
            continue
        latest_continuity = event.get("latest_continuity") if isinstance(event.get("latest_continuity"), dict) else {}
        time = _as_float(latest_continuity.get("time") if isinstance(latest_continuity, dict) else None)
        records.append(
            {
                "time": float(time) if time is not None and math.isfinite(time) else float(len(records)),
                "max_latest_initial_residual": residual,
            }
        )
    return records[-window:]


def _residual_improvement_ratios(records: list[dict[str, float]]) -> list[float]:
    ratios: list[float] = []
    for previous, current in zip(records, records[1:]):
        prev_residual = _as_float(previous.get("max_latest_initial_residual"))
        current_residual = _as_float(current.get("max_latest_initial_residual"))
        if (
            prev_residual is None
            or current_residual is None
            or prev_residual <= 0
            or current_residual <= 0
            or not math.isfinite(prev_residual)
            or not math.isfinite(current_residual)
        ):
            continue
        ratios.append(prev_residual / current_residual)
    return ratios


def _max_latest_continuity_from_assessment(convergence_assessment: dict[str, Any]) -> float | None:
    candidates = [_as_float(convergence_assessment.get("max_latest_continuity_error"))]
    latest = convergence_assessment.get("latest_continuity")
    if isinstance(latest, dict):
        candidates.extend(
            [
                _as_float(latest.get("sum_local")),
                _as_float(latest.get("local")),
                _as_float(latest.get("global")),
            ]
        )
    finite = [abs(value) for value in candidates if value is not None and math.isfinite(value)]
    return max(finite, default=None)


def _recent_solver_stress_summary(
    workflow_events: list[dict[str, Any]],
    budget: WorkflowBudget,
) -> dict[str, Any]:
    attempts = [
        event
        for event in workflow_events
        if event.get("type") == "workflow_solver_attempt" and isinstance(event.get("run_metrics"), dict)
    ][-3:]
    if not attempts:
        return {"low_solver_stress": False, "reason": "no_recent_solver_attempt_metrics"}
    max_iterations = max(
        (
            _as_float(event["run_metrics"].get("max_linear_solver_iterations"))
            for event in attempts
            if _as_float(event["run_metrics"].get("max_linear_solver_iterations")) is not None
        ),
        default=None,
    )
    pressure_stress_count = sum(
        int(_as_float(event["run_metrics"].get("pressure_stress_count")) or 0)
        for event in attempts
    )
    diagnostic_types = [
        str(item)
        for event in attempts
        for item in (event["run_metrics"].get("diagnostic_types") or [])
        if item
    ]
    low_solver_stress = (
        max_iterations is not None
        and max_iterations <= budget.slow_convergence_low_solver_iteration_threshold
        and pressure_stress_count == 0
        and not diagnostic_types
    )
    return {
        "low_solver_stress": low_solver_stress,
        "attempt_count": len(attempts),
        "max_linear_solver_iterations": max_iterations,
        "pressure_stress_count": pressure_stress_count,
        "diagnostic_types": diagnostic_types,
        "low_solver_iteration_threshold": budget.slow_convergence_low_solver_iteration_threshold,
    }


def _high_iteration_solver_stress_review(
    workflow_events: list[dict[str, Any]],
    budget: WorkflowBudget,
    *,
    solver_continuations: int,
) -> dict[str, Any] | None:
    if solver_continuations < budget.max_high_continuity_solver_continuations_before_agent:
        return None
    attempts = [
        event
        for event in workflow_events
        if event.get("type") == "workflow_solver_attempt" and isinstance(event.get("run_metrics"), dict)
    ][-3:]
    stressed_attempts = [
        event
        for event in attempts
        if event["run_metrics"].get("high_iteration_fields")
        or (_as_float(event["run_metrics"].get("max_linear_solver_iterations")) or 0.0) >= 1000.0
    ]
    if not stressed_attempts:
        return None
    field_counts: dict[str, int] = {}
    raw_field_counts: dict[str, int] = {}
    latest_records: list[dict[str, Any]] = []
    for event in stressed_attempts:
        metrics = event["run_metrics"]
        for field, count in (metrics.get("high_iteration_field_counts") or {}).items():
            canonical = _canonical_solver_field(str(field))
            field_counts[canonical] = field_counts.get(canonical, 0) + int(_as_float(count) or 0)
        for field, count in (metrics.get("raw_high_iteration_field_counts") or {}).items():
            raw_field_counts[str(field)] = raw_field_counts.get(str(field), 0) + int(_as_float(count) or 0)
        for record in metrics.get("high_iteration_latest_records") or []:
            if isinstance(record, dict):
                latest_records.append(record)
    if not field_counts and not raw_field_counts:
        return None
    fields = sorted(field_counts)
    raw_fields = sorted(raw_field_counts)
    reasons = _high_iteration_stress_reasons(fields)
    return {
        "present": True,
        "reasons": reasons,
        "reason": "recent solver attempts repeatedly reached the linear-solver iteration limit",
        "attempt_count": len(attempts),
        "stressed_attempt_count": len(stressed_attempts),
        "high_iteration_fields": fields,
        "raw_high_iteration_fields": raw_fields,
        "field_counts": field_counts,
        "raw_field_counts": raw_field_counts,
        "latest_records": latest_records[-12:],
        "iteration_limit": 1000,
    }


def _high_iteration_stress_reasons(fields: list[str]) -> list[str]:
    reasons: list[str] = []
    field_set = set(fields)
    if field_set & {"U"}:
        reasons.append("velocity_solver_iteration_limit")
    if field_set & {"p", "p_rgh", "pd", "rho", "pcorr"}:
        reasons.append("pressure_solver_iteration_limit")
    if field_set & {"nuTilda", "k", "epsilon", "omega", "R", "T", "h", "e", "alpha", "alpha.water"}:
        reasons.append("transport_solver_iteration_limit")
    known_fields = {
        "U",
        "p",
        "p_rgh",
        "pd",
        "rho",
        "pcorr",
        "nuTilda",
        "k",
        "epsilon",
        "omega",
        "R",
        "T",
        "h",
        "e",
        "alpha",
        "alpha.water",
    }
    other = sorted(field_set - known_fields)
    if other:
        reasons.append("field_solver_iteration_limit")
    return reasons or ["solver_iteration_limit"]


def _conservative_relaxation_summary(root: Path) -> dict[str, Any]:
    fv_solution = root / "system" / "fvSolution"
    if not fv_solution.is_file():
        return {"available": False, "over_conservative": False}
    try:
        text = fv_solution.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"available": False, "over_conservative": False, "error": type(exc).__name__}
    block = text[text.find("relaxationFactors") :] if "relaxationFactors" in text else ""
    relaxations = {
        key: value
        for key, value in {
            "p": _foam_scalar_after_key(block, "p"),
            "U": _foam_scalar_after_key(block, "U"),
            "nuTilda": _foam_scalar_after_key(block, "nuTilda"),
        }.items()
        if value is not None
    }
    over_conservative = (
        (relaxations.get("p") is not None and relaxations["p"] <= 0.2)
        or (relaxations.get("U") is not None and relaxations["U"] <= 0.3)
        or (relaxations.get("nuTilda") is not None and relaxations["nuTilda"] <= 0.5)
    )
    return {
        "available": True,
        "over_conservative": over_conservative,
        "relaxation_factors": relaxations,
        "thresholds": {"p": 0.2, "U": 0.3, "nuTilda": 0.5},
    }


def _apply_conservative_plateau_confirmation_gate(
    root: Path,
    execution: MCPResult,
    assessment: dict[str, Any],
    workflow_events: list[dict[str, Any]],
) -> dict[str, Any]:
    residual_trend = assessment.get("residual_trend") if isinstance(assessment.get("residual_trend"), dict) else {}
    if str(assessment.get("status") or "").lower() != "converged":
        return assessment
    if not bool(residual_trend.get("accepted")) or residual_trend.get("state") != "plateau":
        return assessment
    if bool(residual_trend.get("residual_reference_satisfied")):
        return assessment
    if not bool(residual_trend.get("above_reference_band")):
        return assessment

    relaxation = _conservative_relaxation_summary(root)
    if not relaxation.get("over_conservative"):
        return assessment

    iteration_history = _solver_iteration_limit_history(execution)
    previous_pending_count = _conservative_plateau_pending_count(workflow_events)
    requires_confirmation = previous_pending_count < CONSERVATIVE_PLATEAU_MIN_CONFIRMATION_NODES
    current_iteration_risk = bool(iteration_history.get("present"))
    if not requires_confirmation and not current_iteration_risk:
        return assessment

    reason = (
        "residuals reached a stable plateau above the residual-reference band under conservative "
        "SIMPLE controls; require another clean decision node before accepting convergence"
    )
    if current_iteration_risk:
        reason = (
            "residuals reached a stable plateau above the residual-reference band under conservative "
            "SIMPLE controls, but this solver segment still contains linear-solver high-iteration "
            "history; continue or review numerics before accepting convergence"
        )

    conservative_plateau = {
        "present": True,
        "pending": True,
        "reason": reason,
        "previous_pending_count": previous_pending_count,
        "required_confirmation_nodes": CONSERVATIVE_PLATEAU_MIN_CONFIRMATION_NODES,
        "requires_confirmation": requires_confirmation,
        "current_iteration_risk": current_iteration_risk,
        "conservative_relaxation": relaxation,
        "iteration_history": iteration_history,
        "residual_trend": residual_trend,
    }
    updated_trend = {
        **residual_trend,
        "state": "conservative_plateau_pending",
        "preliminary_state": residual_trend.get("state"),
        "accepted": False,
        "reason": reason,
    }
    diagnostics = [
        *(assessment.get("diagnostics") or []),
        {
            "type": "solver_conservative_plateau_pending",
            "message": reason,
            "recommended_action": "extend_or_continue_solver_before_physical_repair",
            "conservative_relaxation": relaxation,
            "iteration_history": iteration_history,
        },
    ]
    numerical_efficiency = {
        "present": True,
        "reason": reason,
        "conservative_plateau": conservative_plateau,
        "conservative_relaxation": relaxation,
        "solver_iteration_history": iteration_history,
    }
    return {
        **assessment,
        "status": "not_converged",
        "converged": False,
        "reason": reason,
        "recommended_action": "extend_or_continue_solver_before_physical_repair",
        "residual_trend": updated_trend,
        "conservative_plateau": conservative_plateau,
        "numerical_efficiency": numerical_efficiency,
        "diagnostics": diagnostics,
    }


def _conservative_plateau_pending_count(workflow_events: list[dict[str, Any]]) -> int:
    count = 0
    for event in workflow_events:
        if event.get("type") != "workflow_postprocess_convergence_assessed":
            continue
        plateau = event.get("conservative_plateau")
        if isinstance(plateau, dict) and plateau.get("pending"):
            count += 1
            continue
        trend = event.get("residual_trend")
        if isinstance(trend, dict) and trend.get("state") == "conservative_plateau_pending":
            count += 1
    return count


def _solver_iteration_limit_history(execution: MCPResult) -> dict[str, Any]:
    records = _solver_residual_records_with_time(_execution_log_text(execution))
    if not records:
        return {"available": False, "present": False}
    iterations = [int(record.get("iterations") or 0) for record in records]
    observed_max_iterations = max(iterations, default=0)
    observed_max_iteration_count = sum(1 for value in iterations if value == observed_max_iterations)
    adaptive_limit_detected = (
        observed_max_iterations >= CONSERVATIVE_PLATEAU_ADAPTIVE_ITERATION_CAP_MIN
        and observed_max_iterations < SOLVER_ITERATION_STRESS_THRESHOLD
        and observed_max_iteration_count >= CONSERVATIVE_PLATEAU_NEAR_ITERATION_MIN_COUNT
    )
    effective_iteration_limit = (
        observed_max_iterations if adaptive_limit_detected else SOLVER_ITERATION_STRESS_THRESHOLD
    )
    near_threshold = int(math.ceil(effective_iteration_limit * CONSERVATIVE_PLATEAU_NEAR_ITERATION_FRACTION))
    capped_records = [
        record
        for record in records
        if int(record.get("iterations") or 0) >= effective_iteration_limit
    ]
    near_records = [
        record
        for record in records
        if int(record.get("iterations") or 0) >= near_threshold
    ]
    recent_records = records[-CONSERVATIVE_PLATEAU_RECENT_RECORD_WINDOW:]
    recent_capped = [
        record
        for record in recent_records
        if int(record.get("iterations") or 0) >= SOLVER_ITERATION_STRESS_THRESHOLD
    ]
    recent_near = [
        record
        for record in recent_records
        if int(record.get("iterations") or 0) >= near_threshold
    ]
    field_counts: dict[str, int] = {}
    raw_field_counts: dict[str, int] = {}
    for record in near_records:
        raw_field = str(record.get("field") or "").strip()
        if not raw_field:
            continue
        canonical = _canonical_solver_field(raw_field)
        field_counts[canonical] = field_counts.get(canonical, 0) + 1
        raw_field_counts[raw_field] = raw_field_counts.get(raw_field, 0) + 1
    present = bool(capped_records) or len(near_records) >= CONSERVATIVE_PLATEAU_NEAR_ITERATION_MIN_COUNT
    return {
        "available": True,
        "present": present,
        "iteration_limit": effective_iteration_limit,
        "default_iteration_limit": SOLVER_ITERATION_STRESS_THRESHOLD,
        "adaptive_iteration_limit_detected": adaptive_limit_detected,
        "adaptive_iteration_cap_min": CONSERVATIVE_PLATEAU_ADAPTIVE_ITERATION_CAP_MIN,
        "observed_max_iterations": observed_max_iterations,
        "observed_max_iteration_count": observed_max_iteration_count,
        "near_iteration_threshold": near_threshold,
        "near_iteration_min_count": CONSERVATIVE_PLATEAU_NEAR_ITERATION_MIN_COUNT,
        "record_count": len(records),
        "capped_iteration_count": len(capped_records),
        "near_iteration_count": len(near_records),
        "recent_record_window": CONSERVATIVE_PLATEAU_RECENT_RECORD_WINDOW,
        "recent_capped_iteration_count": len(recent_capped),
        "recent_near_iteration_count": len(recent_near),
        "max_iterations": observed_max_iterations,
        "high_iteration_fields": sorted(field_counts),
        "raw_high_iteration_fields": sorted(raw_field_counts),
        "field_counts": field_counts,
        "raw_field_counts": raw_field_counts,
        "latest_records": near_records[-12:],
    }


def _foam_scalar_after_key(text: str, key: str) -> float | None:
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])\s+([^;\s]+)")
    match = pattern.search(text)
    if not match:
        return None
    return _as_float(match.group(1))


def _postprocess_feedback_execution_result(
    execution: MCPResult,
    comparison: MCPResult,
    *,
    convergence_assessment: dict[str, Any] | None = None,
) -> MCPResult:
    convergence_requires_repair = _postprocess_convergence_requires_repair(convergence_assessment)
    primary_diagnostic = (
        {
            "type": "postprocess_not_converged",
            "message": "Solver completed, but residual convergence was not sufficient for post-processing quality.",
            "convergence_status": (convergence_assessment or {}).get("status"),
            "recommended_action": (convergence_assessment or {}).get("recommended_action"),
        }
        if convergence_requires_repair
        else {
            "type": "postprocess_reference_mismatch",
            "message": "Solver completed, but requested physical reference quantities did not match.",
            "summary": comparison.artifacts.get("summary"),
        }
    )
    artifacts = {
        **execution.artifacts,
        "solver_execution_status": execution.status,
        "postprocess_comparison": {
            "quality_mode": comparison.artifacts.get("quality_mode"),
            "summary": comparison.artifacts.get("summary"),
            "comparisons": comparison.artifacts.get("comparisons", []),
            "series_comparisons": comparison.artifacts.get("series_comparisons", []),
            "physical_feedback": comparison.artifacts.get("physical_feedback", []),
            "output_path": comparison.artifacts.get("output_path"),
            "convergence_assessment": convergence_assessment or {},
        },
    }
    diagnostics = [
        *execution.diagnostics,
        primary_diagnostic,
        *_convergence_assessment_numerical_efficiency_diagnostics(convergence_assessment or {}),
        *comparison.diagnostics,
    ]
    return MCPResult(
        action_id=f"postprocess_quality_feedback:{execution.action_id}",
        tool_name="postprocess_quality_feedback",
        status="failed",
        artifacts=artifacts,
        diagnostics=diagnostics,
    )


def _postprocess_quality_history_record(
    *,
    solver_attempt: int,
    execution: MCPResult,
    comparison: MCPResult,
    convergence_assessment: dict[str, Any],
) -> dict[str, Any]:
    series_items = [
        _compact_postprocess_history_series(item)
        for item in comparison.artifacts.get("series_comparisons", []) or []
        if isinstance(item, dict)
    ][:6]
    return {
        "solver_attempt": solver_attempt,
        "solver_status": execution.status,
        "last_time": _execution_run_metrics(execution).get("last_time"),
        "comparison_status": comparison.status,
        "summary": comparison.artifacts.get("summary"),
        "quality_mode": comparison.artifacts.get("quality_mode"),
        "convergence_status": convergence_assessment.get("status"),
        "converged": convergence_assessment.get("converged"),
        "max_latest_initial_residual": convergence_assessment.get("max_latest_initial_residual"),
        "latest_continuity": convergence_assessment.get("latest_continuity"),
        "series": [item for item in series_items if item],
    }


def _postprocess_quality_attempt_metrics(comparison: MCPResult) -> dict[str, Any]:
    series_items = [
        _compact_postprocess_history_series(item)
        for item in comparison.artifacts.get("series_comparisons", []) or []
        if isinstance(item, dict)
    ]
    series_items = [item for item in series_items if item]
    mares = [
        value
        for value in (_as_float(item.get("mean_abs_relative_error")) for item in series_items)
        if value is not None and math.isfinite(value)
    ]
    rmses = [
        value
        for value in (_as_float(item.get("rmse")) for item in series_items)
        if value is not None and math.isfinite(value)
    ]
    tolerances = [
        value
        for value in (_as_float(item.get("tolerance_mean_abs_relative")) for item in series_items)
        if value is not None and math.isfinite(value)
    ]
    primary_values = [
        value
        for value in (
            _as_float(item.get(_postprocess_series_primary_metric(item)))
            for item in series_items
        )
        if value is not None and math.isfinite(value)
    ]
    primary_tolerances = [
        value
        for value in (
            _as_float(item.get("tolerance_rmse"))
            if _postprocess_series_primary_metric(item) == "rmse"
            else _as_float(item.get("tolerance_mean_abs_relative"))
            for item in series_items
        )
        if value is not None and math.isfinite(value)
    ]
    if not mares and not rmses:
        return {}
    best_mare = min(mares) if mares else None
    tolerance = min(tolerances) if tolerances else None
    summary = comparison.artifacts.get("summary")
    summary_passed = (
        isinstance(summary, dict)
        and summary.get("failed") == 0
        and summary.get("missing") == 0
        and summary.get("total", 0) != 0
    )
    return {
        "comparison_status": comparison.status,
        "summary": summary,
        "best_mean_abs_relative_error": best_mare,
        "best_rmse": min(rmses) if rmses else None,
        "best_primary_metric": min(primary_values) if primary_values else None,
        "tolerance_mean_abs_relative": tolerance,
        "tolerance_primary_metric": min(primary_tolerances) if primary_tolerances else None,
        "passed": summary_passed,
        "series": series_items[:6],
    }


def _compact_postprocess_history_series(item: dict[str, Any]) -> dict[str, Any]:
    bias = item.get("bias") if isinstance(item.get("bias"), dict) else {}
    keys = (
        "series_id",
        "quantity",
        "rmse",
        "quality_primary_metric",
        "pass_rmse",
        "pass_relative",
        "mean_abs_relative_error",
        "tolerance_rmse",
        "tolerance_mean_abs_relative",
        "relative_error_reference_floor",
        "relative_error_excluded_points",
        "mean_signed_relative_error",
        "paired_points",
        "shape_label",
        "actual_range",
        "reference_range",
        "x_range",
        "actual_kind",
        "actual_patch",
    )
    compact = {key: item.get(key) for key in keys if item.get(key) not in (None, "", [], {})}
    bias_direction = item.get("bias_direction") or bias.get("direction")
    bias_percent = item.get("bias_percent") or bias.get("mean_signed_relative_error_percent")
    if bias_direction not in (None, "", [], {}):
        compact["bias_direction"] = bias_direction
    if bias_percent not in (None, "", [], {}):
        compact["bias_percent"] = bias_percent
    return compact


def _solver_convergence_feedback_execution_result(
    execution: MCPResult,
    *,
    convergence_assessment: dict[str, Any],
) -> MCPResult:
    artifacts = {
        **execution.artifacts,
        "solver_execution_status": execution.status,
        "solver_convergence_assessment": convergence_assessment,
    }
    diagnostics = [
        *execution.diagnostics,
        {
            "type": "solver_not_converged",
            "message": "Solver completed, but run-to-convergence mode did not accept the residual convergence state.",
            "convergence_status": convergence_assessment.get("status"),
            "recommended_action": convergence_assessment.get("recommended_action"),
        },
        *_convergence_assessment_numerical_efficiency_diagnostics(convergence_assessment),
        *_convergence_assessment_numerical_instability_diagnostics(convergence_assessment),
    ]
    return MCPResult(
        action_id=f"solver_convergence_feedback:{execution.action_id}",
        tool_name="solver_convergence_feedback",
        status="failed",
        artifacts=artifacts,
        diagnostics=diagnostics,
    )


def _is_progressing_solver_timeout(execution: MCPResult) -> bool:
    if str(execution.artifacts.get("timeout_classification") or "") == "progressing":
        return True
    return any(
        isinstance(item, dict) and str(item.get("type") or "") == "solver_timeout_progressing"
        for item in execution.diagnostics
    )


def _progressing_timeout_convergence_assessment(execution: MCPResult, budget: WorkflowBudget) -> dict[str, Any]:
    current_time = _as_float(execution.artifacts.get("current_time"))
    end_time = _as_float(execution.artifacts.get("end_time"))
    progress_fraction = _as_float(execution.artifacts.get("progress_fraction"))
    log_text = _execution_log_text(execution)
    records = _solver_residual_records_with_time(log_text)
    latest_by_field: dict[str, dict[str, Any]] = {}
    for record in records:
        latest_by_field[str(record["field"])] = record
    field_status = {
        field: {
            "latest_initial_residual": record.get("initial_residual"),
            "latest_final_residual": record.get("final_residual"),
            "latest_time": record.get("time"),
            "iterations": record.get("iterations"),
            "converged": (
                isinstance(record.get("initial_residual"), (int, float))
                and abs(float(record["initial_residual"])) <= budget.convergence_residual_threshold
            ),
        }
        for field, record in sorted(latest_by_field.items())
    }
    continuity = _continuity_records(log_text)
    latest_continuity = continuity[-1] if continuity else None
    latest_continuity_values = [
        abs(value)
        for value in (
            _as_float(latest_continuity.get("local")) if latest_continuity else None,
            _as_float(latest_continuity.get("global")) if latest_continuity else None,
        )
        if value is not None and math.isfinite(value)
    ]
    max_latest_continuity = max(latest_continuity_values, default=None)
    max_continuity_values = [
        abs(value)
        for record in continuity
        for value in (_as_float(record.get("local")), _as_float(record.get("global")))
        if value is not None and math.isfinite(value)
    ]
    max_continuity = max(max_continuity_values, default=None)
    latest_continuity_high = (
        max_latest_continuity is not None
        and max_latest_continuity > budget.high_continuity_delegation_threshold
    )
    historical_continuity_unstable = (
        max_continuity is not None
        and max_continuity >= CONTINUITY_ERROR_NUMERICAL_INSTABILITY_THRESHOLD
    )
    recommended_action = "continue_solver_from_latest_time"
    reason = (
        "solver timed out while still advancing toward endTime; run-to-convergence mode should continue "
        "from latestTime before attempting physical repair"
    )
    if latest_continuity_high or historical_continuity_unstable:
        recommended_action = "numerical_stabilization_before_continuation"
        reason = (
            "solver timed out while still advancing, but parsed continuity errors are too high for blind "
            "latestTime continuation; numerical stabilization should inspect the case before extending it"
        )
    payload = {
        "status": "not_converged",
        "converged": False,
        "recommended_action": recommended_action,
        "reason": reason,
        "current_time": current_time,
        "end_time": end_time,
        "progress_fraction": progress_fraction,
        "residual_threshold": budget.convergence_residual_threshold,
        "field_status": field_status,
        "latest_continuity": latest_continuity,
        "max_latest_continuity_error": max_latest_continuity,
        "max_continuity_error": max_continuity,
        "record_count": len(records),
        "log_path": _execution_log_path(execution),
        "diagnostic_types": [
            str(item.get("type"))
            for item in execution.diagnostics
            if isinstance(item, dict) and item.get("type")
        ],
    }
    return {key: value for key, value in payload.items() if value not in (None, "", [], {})}


def _convergence_assessment_numerical_instability_diagnostics(
    convergence_assessment: dict[str, Any],
) -> list[dict[str, Any]]:
    numerical_stability = (
        convergence_assessment.get("numerical_stability")
        if isinstance(convergence_assessment.get("numerical_stability"), dict)
        else {}
    )
    if numerical_stability.get("present"):
        return [
            {
                "type": "solver_numerical_instability",
                "message": "run-to-convergence feedback found solver-log patterns consistent with numerical stress",
                "reasons": numerical_stability.get("reasons", []),
                "convergence_status": convergence_assessment.get("status"),
                "recommended_action": convergence_assessment.get("recommended_action"),
                "numerical_stability": numerical_stability,
            }
        ]
    continuity_values = [
        value
        for value in (
            _as_float(convergence_assessment.get("max_latest_continuity_error")),
            _as_float(convergence_assessment.get("max_continuity_error")),
        )
        if value is not None and math.isfinite(value)
    ]
    max_continuity = max((abs(value) for value in continuity_values), default=None)
    if max_continuity is None or max_continuity < CONTINUITY_ERROR_NUMERICAL_INSTABILITY_THRESHOLD:
        return []
    return [
        {
            "type": "solver_numerical_instability",
            "message": "run-to-convergence feedback found continuity-error growth consistent with numerical divergence",
            "reasons": ["continuity_error_high"],
            "convergence_status": convergence_assessment.get("status"),
            "recommended_action": convergence_assessment.get("recommended_action"),
            "max_continuity_error": max_continuity,
        }
    ]


def _convergence_assessment_numerical_efficiency_diagnostics(
    convergence_assessment: dict[str, Any],
) -> list[dict[str, Any]]:
    efficiency = convergence_assessment.get("numerical_efficiency")
    if not isinstance(efficiency, dict) or not efficiency.get("present"):
        return []
    return [
        {
            "type": "solver_numerical_efficiency_stalled",
            "message": (
                "stable residual convergence is inefficient under conservative numerical controls; "
                "review solver-control or relaxation strategy before more blind continuation"
            ),
            "convergence_status": convergence_assessment.get("status"),
            "recommended_action": convergence_assessment.get("recommended_action"),
            "numerical_efficiency": efficiency,
        }
    ]


def _convergence_assessment_requests_numerical_stabilization(convergence_assessment: dict[str, Any]) -> bool:
    if convergence_assessment.get("recommended_action") == "numerical_stabilization_before_continuation":
        return True
    numerical_stability = convergence_assessment.get("numerical_stability")
    return isinstance(numerical_stability, dict) and bool(numerical_stability.get("present"))


def _run_residual_vlm_gate(
    root: Path,
    execution: MCPResult,
    assessment: dict[str, Any],
    *,
    client: object,
    model: str,
    max_tokens: int,
) -> dict[str, Any]:
    deterministic_converged = bool(assessment.get("converged")) and str(
        assessment.get("status") or ""
    ).lower() == "converged"
    gate: dict[str, Any] = {
        "schema": "evocfd.residual_vlm_gate.v1",
        "enabled": True,
        "required": True,
        "accepted": False,
        "deterministic_converged": deterministic_converged,
        "model": getattr(client, "model", None) or model,
    }
    try:
        plot_packet = _write_residual_vlm_tail_artifacts(root, execution, assessment)
        gate.update(
            {
                "plot_path": plot_packet.get("plot_path"),
                "data_path": plot_packet.get("data_path"),
                "sample_count": plot_packet.get("sample_count"),
                "window_size": plot_packet.get("window_size"),
                "plotted_sample_count": plot_packet.get("plotted_sample_count"),
            }
        )
        if plot_packet.get("status") != "success":
            reason = str(plot_packet.get("reason") or "residual-tail plot could not be generated")
            gate.update(
                {
                    "visual_pass": False,
                    "visual_state": "unavailable",
                    "reason": reason,
                    "diagnostics": plot_packet.get("diagnostics") or [],
                }
            )
            return gate
        report = client.chat_json(
            _residual_vlm_gate_messages(
                Path(str(plot_packet["plot_path"])),
                plot_packet,
                assessment,
            ),
            temperature=0.0,
            max_tokens=max_tokens,
        )
        visual = _normalize_residual_vlm_report(report)
        visual_pass = bool(visual.get("visual_pass"))
        gate.update(
            {
                "visual_pass": visual_pass,
                "visual_state": visual.get("visual_state"),
                "confidence": visual.get("confidence"),
                "reason": visual.get("reason"),
                "evidence": visual.get("evidence"),
                "raw_report": report,
                "accepted": deterministic_converged and visual_pass,
                "_usage": getattr(client, "last_usage", None),
            }
        )
        return gate
    except Exception as exc:
        gate.update(
            {
                "visual_pass": False,
                "visual_state": "error",
                "reason": f"residual VLM gate failed: {type(exc).__name__}: {exc}",
                "diagnostics": [
                    {
                        "type": "residual_vlm_gate_failed",
                        "exception_type": type(exc).__name__,
                        "message": str(exc),
                    }
                ],
            }
        )
        return gate


def _write_residual_vlm_tail_artifacts(
    root: Path,
    execution: MCPResult,
    assessment: dict[str, Any],
) -> dict[str, Any]:
    field_status = assessment.get("field_status") if isinstance(assessment.get("field_status"), dict) else {}
    records = _solver_residual_records_with_time(_execution_log_text(execution))
    if not records:
        return {
            "status": "failed",
            "reason": "no solver residual records were available for residual-tail plotting",
            "diagnostics": [{"type": "residual_vlm_plot_no_residual_records"}],
        }
    target_fields = {
        _canonical_solver_field(str(field))
        for field, status in field_status.items()
        if isinstance(status, dict) and _as_float(status.get("latest_initial_residual")) is not None
    }
    samples = _max_initial_residual_samples_by_time(records, target_fields=target_fields)
    if len(samples) < 2:
        return {
            "status": "failed",
            "reason": "not enough residual samples were available for residual-tail plotting",
            "sample_count": len(samples),
            "diagnostics": [{"type": "residual_vlm_plot_insufficient_samples"}],
        }
    residual_trend = assessment.get("residual_trend") if isinstance(assessment.get("residual_trend"), dict) else {}
    window = _residual_vlm_window_size(len(samples), residual_trend)
    previous = samples[-2 * window : -window] if len(samples) >= 2 * window else []
    current = samples[-window:]
    plotted_sample_count = min(len(samples), max(2 * window, min(len(samples), 400)))
    plotted = samples[-plotted_sample_count:]
    previous_values = [float(item["max_initial_residual"]) for item in previous]
    current_values = [float(item["max_initial_residual"]) for item in current]
    previous_mean = sum(previous_values) / len(previous_values) if previous_values else None
    current_mean = sum(current_values) / len(current_values) if current_values else None
    history_dir = root / "postprocess_history" / RESIDUAL_VLM_GATE_DIR
    history_dir.mkdir(parents=True, exist_ok=True)
    stem = (
        "residual_tail_"
        f"t{_residual_vlm_slug(samples[-1].get('time'))}_"
        f"n{len(samples)}"
    )
    data_path = history_dir / f"{stem}.json"
    plot_path = history_dir / f"{stem}.png"
    packet: dict[str, Any] = {
        "status": "success",
        "schema": "evocfd.residual_tail_plot_data.v1",
        "sample_count": len(samples),
        "plotted_sample_count": len(plotted),
        "window_size": window,
        "previous_window": {
            "sample_count": len(previous),
            "mean_residual": previous_mean,
            "first_time": previous[0].get("time") if previous else None,
            "last_time": previous[-1].get("time") if previous else None,
        },
        "current_window": {
            "sample_count": len(current),
            "mean_residual": current_mean,
            "first_time": current[0].get("time") if current else None,
            "last_time": current[-1].get("time") if current else None,
        },
        "residual_threshold": assessment.get("residual_threshold"),
        "residual_trend": residual_trend,
        "log_path": assessment.get("log_path") or _execution_log_path(execution),
        "target_fields": sorted(target_fields),
        "samples": samples,
        "plotted_samples": plotted,
        "plot_path": str(plot_path),
        "data_path": str(data_path),
    }
    packet["plot_y_axis"] = _residual_vlm_tail_plot_y_axis(packet)
    data_path.write_text(json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        _save_residual_vlm_tail_plot(plot_path, packet)
    except Exception as exc:
        packet.update(
            {
                "status": "failed",
                "reason": f"residual-tail plot generation failed: {type(exc).__name__}: {exc}",
                "diagnostics": [
                    {
                        "type": "residual_vlm_plot_failed",
                        "exception_type": type(exc).__name__,
                        "message": str(exc),
                    }
                ],
            }
        )
        data_path.write_text(json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")
    return packet


def _residual_vlm_window_size(sample_count: int, residual_trend: dict[str, Any]) -> int:
    if sample_count < 4:
        return 1
    trend_window = _as_float(residual_trend.get("window_size"))
    if trend_window is not None and math.isfinite(trend_window) and trend_window >= 2:
        return max(2, min(int(trend_window), sample_count // 2 if sample_count >= 4 else sample_count))
    window = min(RESIDUAL_PLATEAU_MAX_WINDOW, max(5, sample_count // 4))
    if sample_count < 2 * window:
        window = sample_count // 2
    return max(2, min(window, sample_count // 2 if sample_count >= 4 else sample_count))


def _save_residual_vlm_tail_plot(plot_path: Path, packet: dict[str, Any]) -> None:
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    plotted = packet.get("plotted_samples") if isinstance(packet.get("plotted_samples"), list) else []
    if not plotted:
        raise ValueError("no plotted residual samples")
    x_values = [float(item.get("time", idx)) for idx, item in enumerate(plotted)]
    y_values = [float(item["max_initial_residual"]) for item in plotted]
    if not all(value > 0 and math.isfinite(value) for value in y_values):
        raise ValueError("residual samples must be positive and finite for semilog plotting")
    fig, ax = plt.subplots(figsize=(7.0, 4.2), dpi=160)
    matlab_blue = (0.000, 0.447, 0.741)
    matlab_orange = (0.850, 0.325, 0.098)
    matlab_yellow = (0.929, 0.694, 0.125)
    matlab_green = (0.466, 0.674, 0.188)
    ax.semilogy(
        x_values,
        y_values,
        color=matlab_blue,
        linewidth=1.8,
        marker="o",
        markersize=2.4,
        label="max initial residual",
    )
    _shade_residual_vlm_window(
        ax,
        packet.get("previous_window"),
        color=matlab_orange,
        label="previous window",
        linestyle="--",
    )
    _shade_residual_vlm_window(
        ax,
        packet.get("current_window"),
        color=matlab_green,
        label="current window",
        linestyle="-.",
    )
    y_axis = packet.get("plot_y_axis") if isinstance(packet.get("plot_y_axis"), dict) else {}
    limits = y_axis.get("limits") if isinstance(y_axis.get("limits"), list) else []
    if len(limits) == 2:
        y_min = _as_float(limits[0])
        y_max = _as_float(limits[1])
        if y_min is not None and y_max is not None and y_min > 0 and y_max > y_min:
            ax.set_ylim(y_min, y_max)
    threshold = _as_float(packet.get("residual_threshold"))
    if threshold is not None and threshold > 0:
        visibility = str(y_axis.get("residual_threshold_visibility") or "unknown")
        if visibility == "in_view":
            ax.axhline(
                threshold,
                color=matlab_yellow,
                linewidth=1.2,
                linestyle=":",
                label="residual threshold",
            )
        else:
            location = "below" if visibility == "below_view" else "above"
            y_text = 0.03 if location == "below" else 0.97
            va = "bottom" if location == "below" else "top"
            ax.text(
                0.02,
                y_text,
                f"residual threshold {threshold:.1e} {location} view",
                transform=ax.transAxes,
                color=matlab_yellow,
                fontsize=8.0,
                va=va,
                ha="left",
            )
    ax.set_xlabel("solver time / sample index")
    ax.set_ylabel("max initial residual")
    ax.set_title("Residual tail plateau check")
    ax.grid(True, which="both", linestyle=":", linewidth=0.6, alpha=0.65)
    ax.tick_params(direction="out")
    ax.legend(loc="best", frameon=False)
    fig.tight_layout()
    fig.savefig(plot_path, dpi=240, bbox_inches="tight")
    plt.close(fig)


def _residual_vlm_tail_plot_y_axis(packet: dict[str, Any]) -> dict[str, Any]:
    plotted = packet.get("plotted_samples") if isinstance(packet.get("plotted_samples"), list) else []
    values: list[float] = []
    for item in plotted:
        if not isinstance(item, dict):
            continue
        value = _as_float(item.get("max_initial_residual"))
        if value is not None and value > 0 and math.isfinite(value):
            values.append(value)
    for key in ("previous_window", "current_window"):
        window = packet.get(key) if isinstance(packet.get(key), dict) else {}
        value = _as_float(window.get("mean_residual"))
        if value is not None and value > 0 and math.isfinite(value):
            values.append(value)
    if not values:
        return {
            "scale": "log",
            "basis": "unavailable",
            "residual_threshold_visibility": "unknown",
        }

    log_min = math.log10(min(values))
    log_max = math.log10(max(values))
    center = 0.5 * (log_min + log_max)
    span = max(log_max - log_min, RESIDUAL_VLM_PLOT_MIN_LOG_SPAN_DECADES)
    padding = max(span * RESIDUAL_VLM_PLOT_LOG_PADDING_FRACTION, 0.02)
    lower = 10 ** (center - 0.5 * span - padding)
    upper = 10 ** (center + 0.5 * span + padding)
    threshold = _as_float(packet.get("residual_threshold"))
    if threshold is None or threshold <= 0:
        threshold_visibility = "unavailable"
    elif threshold < lower:
        threshold_visibility = "below_view"
    elif threshold > upper:
        threshold_visibility = "above_view"
    else:
        threshold_visibility = "in_view"
    return {
        "scale": "log",
        "limits": [lower, upper],
        "basis": "plotted residual tail and previous/current window means",
        "threshold_excluded_from_autoscale": True,
        "residual_threshold": threshold,
        "residual_threshold_visibility": threshold_visibility,
    }


def _shade_residual_vlm_window(
    ax: Any,
    window: Any,
    *,
    color: tuple[float, float, float],
    label: str,
    linestyle: str,
) -> None:
    if not isinstance(window, dict) or not window.get("sample_count"):
        return
    first_time = _as_float(window.get("first_time"))
    last_time = _as_float(window.get("last_time"))
    mean = _as_float(window.get("mean_residual"))
    if first_time is None or last_time is None:
        return
    if first_time == last_time:
        ax.axvline(first_time, color=color, linewidth=1.0, alpha=0.35)
    else:
        ax.axvspan(first_time, last_time, color=color, alpha=0.10, linewidth=0)
    if mean is not None and mean > 0:
        ax.hlines(mean, first_time, last_time, color=color, linewidth=1.7, linestyle=linestyle, label=f"{label} mean")


def _residual_vlm_gate_messages(
    plot_path: Path,
    plot_packet: dict[str, Any],
    assessment: dict[str, Any],
) -> list[dict[str, Any]]:
    image_uri = f"data:image/png;base64,{base64.b64encode(plot_path.read_bytes()).decode('ascii')}"
    trend = assessment.get("residual_trend") if isinstance(assessment.get("residual_trend"), dict) else {}
    prompt = {
        "task": "Judge whether the final residual-tail plot visually confirms a stable residual plateau.",
        "rules": [
            "Use the image as the primary evidence.",
            "Return visual_pass=true only when the current window is visually flat enough, has no clear ongoing decrease, no rebound larger than the configured bounded allowance, and no severe oscillatory spikes.",
            "Do not use the VLM result to loosen numerical thresholds or judge physical-reference accuracy.",
            "A small mean rebound within max_plateau_relative_worsening may still be a stable plateau; reject it only when the visual evidence indicates a larger rebound or an ongoing upward trend.",
            "If the plot is unreadable or ambiguous, return visual_pass=false and plateau_state='uncertain'.",
        ],
        "plot_encoding": {
            "y_axis": "log scale",
            "y_axis_limits": plot_packet.get("plot_y_axis"),
            "blue_line": "max initial residual grouped by solver time",
            "orange_band": "previous deterministic window",
            "green_band": "current deterministic window",
            "orange_mean_line": "previous window mean",
            "green_mean_line": "current window mean",
        },
        "deterministic_context": {
            "status": assessment.get("status"),
            "converged": assessment.get("converged"),
            "trend_state": trend.get("state"),
            "relative_improvement": trend.get("relative_improvement"),
            "max_plateau_relative_improvement": trend.get("max_plateau_relative_improvement"),
            "max_plateau_relative_worsening": trend.get("max_plateau_relative_worsening"),
            "current_coefficient_of_variation": trend.get("current_coefficient_of_variation"),
            "max_plateau_coefficient_of_variation": trend.get("max_plateau_coefficient_of_variation"),
        },
        "required_json_schema": {
            "visual_pass": "boolean",
            "plateau_state": "stable_plateau | still_improving | worsening | oscillatory | uncertain",
            "confidence": "number from 0 to 1",
            "evidence": ["short visual observations"],
            "reason": "one concise sentence",
        },
    }
    return [
        {
            "role": "system",
            "content": (
                "You are a conservative CFD residual-plot reviewer. Return only valid JSON. "
                "You only verify the visual residual-plateau evidence; you do not change CFD setup, "
                "solver settings, reference data, or numerical thresholds."
            ),
        },
        {
            "role": "user",
            "content": [
                {"type": "text", "text": json.dumps(prompt, ensure_ascii=False)},
                {"type": "image_url", "image_url": {"url": image_uri}},
            ],
        },
    ]


def _normalize_residual_vlm_report(report: Any) -> dict[str, Any]:
    report_dict = report if isinstance(report, dict) else {}
    state = str(report_dict.get("plateau_state") or report_dict.get("state") or "uncertain").strip().lower()
    if state not in {"stable_plateau", "still_improving", "worsening", "oscillatory", "uncertain"}:
        state = "uncertain"
    visual_pass_raw = _as_boolish(report_dict.get("visual_pass"))
    visual_pass = bool(visual_pass_raw) and state == "stable_plateau"
    confidence = _as_float(report_dict.get("confidence"))
    if confidence is None or not math.isfinite(confidence):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    evidence = report_dict.get("evidence") if isinstance(report_dict.get("evidence"), list) else []
    return {
        "visual_pass": visual_pass,
        "visual_state": state,
        "confidence": confidence,
        "evidence": [str(item) for item in evidence[:6] if item not in (None, "", [], {})],
        "reason": str(report_dict.get("reason") or f"visual plateau state is {state}"),
    }


def _as_boolish(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "yes", "1", "pass", "passed", "accepted"}:
            return True
        if lowered in {"false", "no", "0", "fail", "failed", "rejected"}:
            return False
    return None


def _residual_vlm_slug(value: Any) -> str:
    number = _as_float(value)
    if number is None or not math.isfinite(number):
        return "unknown"
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{number:.12g}")


def _residual_plateau_assessment_from_execution(
    execution: MCPResult,
    field_status: dict[str, Any],
    *,
    residual_threshold: float | None,
) -> dict[str, Any]:
    records = _solver_residual_records_with_time(_execution_log_text(execution))
    if not records:
        return {"state": "unknown", "reason": "no_solver_residual_records"}
    target_fields = {
        _canonical_solver_field(str(field))
        for field, status in field_status.items()
        if isinstance(status, dict) and _as_float(status.get("latest_initial_residual")) is not None
    }
    samples = _max_initial_residual_samples_by_time(records, target_fields=target_fields)
    if len(samples) < RESIDUAL_PLATEAU_MIN_SAMPLES:
        return {
            "state": "insufficient_history",
            "reason": "not_enough_time_samples_for_windowed_residual_trend",
            "sample_count": len(samples),
            "min_samples": RESIDUAL_PLATEAU_MIN_SAMPLES,
        }
    window = min(RESIDUAL_PLATEAU_MAX_WINDOW, max(5, len(samples) // 4))
    if len(samples) < 2 * window:
        window = len(samples) // 2
    if window < 2:
        return {
            "state": "insufficient_history",
            "reason": "not_enough_samples_for_two_residual_windows",
            "sample_count": len(samples),
        }
    previous = samples[-2 * window : -window]
    current = samples[-window:]
    previous_values = [float(item["max_initial_residual"]) for item in previous]
    current_values = [float(item["max_initial_residual"]) for item in current]
    previous_mean = sum(previous_values) / len(previous_values)
    current_mean = sum(current_values) / len(current_values)
    current_stddev = _population_stddev(current_values)
    relative_improvement = (
        (previous_mean - current_mean) / previous_mean
        if previous_mean > 0
        else 0.0
    )
    current_coefficient_of_variation = current_stddev / current_mean if current_mean > 0 else math.inf
    latest_residual = float(current[-1]["max_initial_residual"])
    reference_satisfied = (
        residual_threshold is not None
        and residual_threshold > 0
        and current_mean <= residual_threshold
        and latest_residual <= residual_threshold
    )
    reference_band_limit = (
        residual_threshold * RESIDUAL_PLATEAU_REFERENCE_BAND_MULTIPLIER
        if residual_threshold is not None and residual_threshold > 0
        else None
    )
    above_reference_band = (
        reference_band_limit is not None
        and max(current_mean, latest_residual) > reference_band_limit
    )
    high_residual_level = max(current_mean, latest_residual) >= SOLVER_RESIDUAL_STRESS_THRESHOLD
    if relative_improvement > RESIDUAL_PLATEAU_MAX_RELATIVE_IMPROVEMENT:
        state = "still_improving"
        reason = "windowed residual mean is still decreasing by a meaningful amount"
    elif relative_improvement < -RESIDUAL_PLATEAU_MAX_RELATIVE_WORSENING:
        state = "worsening"
        reason = "windowed residual mean increased beyond the bounded plateau allowance"
    elif current_coefficient_of_variation > RESIDUAL_PLATEAU_MAX_COEFFICIENT_OF_VARIATION and not reference_satisfied:
        state = "oscillatory"
        reason = "current residual window is too oscillatory to accept as a stable plateau"
    elif high_residual_level and not reference_satisfied:
        state = "high_plateau"
        reason = "residuals reached a plateau at a numerically high level"
    elif above_reference_band:
        state = "plateau"
        reason = (
            "windowed residual mean has entered a stable plateau; the configured residual "
            "threshold is recorded as reference evidence only"
        )
    else:
        state = "plateau"
        reason = "windowed residual mean has entered a stable plateau"
    return {
        "state": state,
        "accepted": state == "plateau",
        "reason": reason,
        "sample_count": len(samples),
        "window_size": window,
        "previous_mean_residual": previous_mean,
        "current_mean_residual": current_mean,
        "relative_improvement": relative_improvement,
        "max_plateau_relative_improvement": RESIDUAL_PLATEAU_MAX_RELATIVE_IMPROVEMENT,
        "max_plateau_relative_worsening": RESIDUAL_PLATEAU_MAX_RELATIVE_WORSENING,
        "current_stddev_residual": current_stddev,
        "current_coefficient_of_variation": current_coefficient_of_variation,
        "max_plateau_coefficient_of_variation": RESIDUAL_PLATEAU_MAX_COEFFICIENT_OF_VARIATION,
        "latest_residual": latest_residual,
        "residual_reference_threshold": residual_threshold,
        "residual_reference_satisfied": reference_satisfied,
        "residual_reference_band_limit": reference_band_limit,
        "above_reference_band": above_reference_band,
        "high_residual_level": high_residual_level,
        "first_time": samples[0].get("time"),
        "latest_time": samples[-1].get("time"),
    }


def _max_initial_residual_samples_by_time(
    records: list[dict[str, Any]],
    *,
    target_fields: set[str],
) -> list[dict[str, float]]:
    samples: list[dict[str, float]] = []
    current_key: tuple[str, float] | tuple[str, int] | None = None
    current_time: float | None = None
    current_values: list[float] = []
    synthetic_index = 0
    for record in records:
        field = _canonical_solver_field(str(record.get("field") or ""))
        if target_fields and field not in target_fields:
            continue
        residual = _as_float(record.get("initial_residual"))
        if residual is None or residual <= 0 or not math.isfinite(residual):
            continue
        time_value = _as_float(record.get("time"))
        key: tuple[str, float] | tuple[str, int]
        if time_value is not None and math.isfinite(time_value):
            key = ("time", float(time_value))
        else:
            synthetic_index += 1
            key = ("record", synthetic_index)
        if current_key is None:
            current_key = key
            current_time = float(time_value) if time_value is not None and math.isfinite(time_value) else None
        elif key != current_key:
            if current_values:
                samples.append(
                    {
                        "time": current_time if current_time is not None else float(len(samples)),
                        "max_initial_residual": max(current_values),
                    }
                )
            current_key = key
            current_time = float(time_value) if time_value is not None and math.isfinite(time_value) else None
            current_values = []
        current_values.append(abs(float(residual)))
    if current_values:
        samples.append(
            {
                "time": current_time if current_time is not None else float(len(samples)),
                "max_initial_residual": max(current_values),
            }
        )
    return samples


def _population_stddev(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / len(values))


def _strict_run_to_convergence_assessment(assessment: dict[str, Any]) -> dict[str, Any]:
    field_status = assessment.get("field_status") if isinstance(assessment.get("field_status"), dict) else {}
    if not field_status:
        return assessment
    residual_trend = assessment.get("residual_trend") if isinstance(assessment.get("residual_trend"), dict) else {}
    conservative_plateau = (
        assessment.get("conservative_plateau")
        if isinstance(assessment.get("conservative_plateau"), dict)
        else {}
    )
    if residual_trend.get("state") == "conservative_plateau_pending" or conservative_plateau.get("pending"):
        return assessment
    if bool(residual_trend.get("accepted")):
        return assessment
    unconverged_fields = [
        str(field)
        for field, status in field_status.items()
        if isinstance(status, dict) and not bool(status.get("converged"))
    ]
    if not unconverged_fields:
        return assessment
    updated = dict(assessment)
    updated["strict_original_status"] = assessment.get("status")
    updated["status"] = "not_converged"
    updated["converged"] = False
    if _convergence_assessment_requests_numerical_stabilization(assessment):
        updated["recommended_action"] = "numerical_stabilization_before_continuation"
        updated["reason"] = (
            "run-to-convergence mode found unconverged fields together with numerical-stability stress; "
            "numerical diagnosis or repair should run before extending the same solution"
        )
    else:
        updated["recommended_action"] = "extend_or_continue_solver_before_physical_repair"
        updated["reason"] = (
            "run-to-convergence mode requires every parsed field residual to satisfy the requested threshold; "
            "OpenFOAM solver convergence line alone is not sufficient"
        )
    updated["unconverged_fields"] = unconverged_fields
    return updated


def _postprocess_convergence_assessment_from_result(result: MCPResult, execution: MCPResult) -> dict[str, Any]:
    artifacts = result.artifacts if isinstance(result.artifacts, dict) else {}
    field_status = artifacts.get("field_status") if isinstance(artifacts.get("field_status"), dict) else {}
    latest_initials = [
        abs(value)
        for item in field_status.values()
        if isinstance(item, dict)
        for value in [_as_float(item.get("latest_initial_residual"))]
        if value is not None and math.isfinite(value)
    ]
    latest_continuity = artifacts.get("latest_continuity") if isinstance(artifacts.get("latest_continuity"), dict) else None
    latest_continuity_values = [
        abs(value)
        for value in (
            _as_float(latest_continuity.get("local")) if latest_continuity else None,
            _as_float(latest_continuity.get("global")) if latest_continuity else None,
        )
        if value is not None and math.isfinite(value)
    ]
    max_latest_initial = max(latest_initials, default=None)
    max_latest_continuity = max(latest_continuity_values, default=None)
    solver_reported_converged = bool(artifacts.get("converged"))
    field_converged_flags = [
        bool(item.get("converged"))
        for item in field_status.values()
        if isinstance(item, dict) and "converged" in item
    ]
    strict_fields_converged = bool(field_converged_flags) and all(field_converged_flags)
    converged = solver_reported_converged and (strict_fields_converged or not field_converged_flags)
    numerical_stress = _solver_log_numerical_stress(execution)
    residual_threshold = _as_float(artifacts.get("residual_threshold"))
    residual_trend = _residual_plateau_assessment_from_execution(
        execution,
        field_status,
        residual_threshold=residual_threshold,
    )
    residual_trend_accepted = bool(residual_trend.get("accepted")) and not numerical_stress
    if residual_trend_accepted:
        status = "converged"
        recommended_action = "compare_physical_reference"
        converged = True
        reason = "windowed residual trend has reached a stable plateau; residual threshold is treated as reference evidence"
    elif not latest_initials:
        if converged:
            status = "converged"
            recommended_action = "compare_physical_reference"
            reason = "solver convergence was reported, but no per-field residual records were available"
        else:
            status = "unknown"
            recommended_action = "collect_residuals_before_physical_repair"
            reason = "no solver residual records were available"
    elif residual_trend.get("state") == "still_improving":
        status = "not_converged"
        recommended_action = "extend_or_continue_solver_before_physical_repair"
        reason = "windowed residual trend is still improving; continue before judging physical quality"
    elif residual_trend.get("state") in {"worsening", "oscillatory", "high_plateau", "above_reference_band_plateau"}:
        if residual_trend.get("state") == "oscillatory" and converged and not numerical_stress:
            status = "converged"
            recommended_action = "compare_physical_reference"
            reason = (
                f"latest parsed residuals satisfy residual_threshold; the low-level residual window is "
                f"{residual_trend.get('state')}, so the threshold is used as fallback reference evidence"
            )
        else:
            status = "not_converged"
        if status == "not_converged" and numerical_stress:
            recommended_action = "numerical_stabilization_before_continuation"
            reason = (
                "windowed residual trend is unstable or plateaued at a high level, and solver-log "
                "patterns indicate numerical stress; stabilize numerics before continuation"
            )
        elif status == "not_converged":
            recommended_action = "extend_or_continue_solver_before_physical_repair"
            reason = "windowed residual trend is not acceptably plateaued"
    elif converged:
        status = "converged"
        recommended_action = "compare_physical_reference"
        reason = (
            "latest parsed residuals satisfy residual_threshold, but windowed residual history was "
            "insufficient; residual threshold is used only as fallback evidence"
        )
    elif (max_latest_initial is not None and max_latest_initial > 1e-4) or (
        max_latest_continuity is not None and max_latest_continuity > 1e-4
    ):
        status = "not_converged"
        if numerical_stress:
            recommended_action = "numerical_stabilization_before_continuation"
            reason = (
                "latest residuals or continuity errors remain above the convergence gate, and solver-log "
                "patterns indicate numerical stress; stabilize numerics before continuation"
            )
        elif solver_reported_converged and not strict_fields_converged:
            recommended_action = "extend_or_continue_solver_before_physical_repair"
            reason = (
                "OpenFOAM reported convergence, but parsed field residuals do not satisfy the requested "
                "postprocess convergence threshold"
            )
        else:
            recommended_action = "extend_or_continue_solver_before_physical_repair"
            reason = "latest residuals or continuity errors remain above the postprocess-feedback convergence gate"
    else:
        status = "uncertain"
        if numerical_stress:
            recommended_action = "numerical_stabilization_before_continuation"
            reason = (
                "residuals are close to the loose gate, but solver-log patterns indicate numerical stress; "
                "stabilize numerics before continuation"
            )
        elif solver_reported_converged and not strict_fields_converged:
            recommended_action = "extend_or_continue_solver_before_physical_repair"
            reason = (
                "OpenFOAM reported convergence, but parsed residual evidence is only loosely converged relative "
                "to the requested threshold"
            )
        else:
            recommended_action = "extend_or_continue_solver_before_physical_repair"
            reason = "latest residuals are below the loose gate but do not satisfy the requested convergence threshold"
    if status == "unknown" and result.tool_name != "workflow_log_fallback":
        fallback = _fallback_convergence_assessment_from_execution(execution)
        if fallback.get("status") != "unknown":
            return fallback
    payload = {
        "schema": "evocfd.postprocess_convergence_gate.v1",
        "source_tool": result.tool_name,
        "mcp_status": result.status,
        "status": status,
        "converged": converged,
        "reason": reason,
        "recommended_action": recommended_action,
        "residual_threshold": artifacts.get("residual_threshold"),
        "field_status": field_status,
        "latest_continuity": latest_continuity,
        "max_latest_initial_residual": max_latest_initial,
        "max_latest_continuity_error": max_latest_continuity,
        "residual_trend": residual_trend,
        "numerical_stability": numerical_stress,
        "record_count": artifacts.get("record_count"),
        "log_path": artifacts.get("log_path") or _execution_log_path(execution),
        "output_path": artifacts.get("output_path"),
    }
    if result.diagnostics:
        payload["diagnostics"] = result.diagnostics[:4]
    return {key: value for key, value in payload.items() if value not in (None, "", [], {})}


def _fallback_convergence_assessment_from_execution(execution: MCPResult) -> dict[str, Any]:
    log_text = _execution_log_text(execution)
    if not log_text:
        return {
            "schema": "evocfd.postprocess_convergence_gate.v1",
            "source_tool": "workflow_log_fallback",
            "status": "unknown",
            "converged": False,
            "reason": "no solver log text was available",
            "recommended_action": "collect_residuals_before_physical_repair",
            "log_path": _execution_log_path(execution),
        }
    records = _solver_residual_records_with_time(log_text)
    continuity = _continuity_records(log_text)
    latest_by_field: dict[str, dict[str, Any]] = {}
    for record in records:
        latest_by_field[str(record["field"])] = record
    field_status = {
        field: {
            "latest_initial_residual": record.get("initial_residual"),
            "latest_final_residual": record.get("final_residual"),
            "latest_time": record.get("time"),
            "converged": (
                isinstance(record.get("initial_residual"), (int, float))
                and abs(float(record["initial_residual"])) <= DEFAULT_CONVERGENCE_RESIDUAL_THRESHOLD
            ),
        }
        for field, record in sorted(latest_by_field.items())
    }
    synthetic = MCPResult(
        action_id="workflow_log_fallback",
        tool_name="workflow_log_fallback",
        status="success" if field_status and all(item["converged"] for item in field_status.values()) else "failed",
        artifacts={
            "converged": bool(field_status) and all(item["converged"] for item in field_status.values()),
            "residual_threshold": DEFAULT_CONVERGENCE_RESIDUAL_THRESHOLD,
            "field_status": field_status,
            "latest_continuity": continuity[-1] if continuity else None,
            "record_count": len(records),
            "log_path": _execution_log_path(execution),
        },
    )
    return _postprocess_convergence_assessment_from_result(synthetic, execution)


def _execution_log_path(result: MCPResult) -> str | None:
    log_path = result.artifacts.get("log_path")
    if log_path:
        return str(log_path)
    log_files = result.artifacts.get("log_files") or []
    if log_files:
        return str(log_files[-1])
    return None


def _execution_log_text(result: MCPResult) -> str:
    log_path = _execution_log_path(result)
    if log_path:
        path = Path(log_path)
        if path.is_file():
            try:
                return path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
    return str(result.artifacts.get("tail") or "")


def _solver_log_numerical_stress(execution: MCPResult) -> dict[str, Any]:
    log_text = _execution_log_text(execution)
    if not log_text:
        return {}
    records = _solver_residual_records_with_time(log_text)
    continuity = _continuity_records(log_text)
    recent_records = records[-24:]
    capped_records = [
        record
        for record in recent_records
        if int(record.get("iterations") or 0) >= SOLVER_ITERATION_STRESS_THRESHOLD
    ]
    recent_initials = [
        abs(value)
        for record in recent_records
        for value in (_as_float(record.get("initial_residual")),)
        if value is not None and math.isfinite(value)
    ]
    recent_finals = [
        abs(value)
        for record in recent_records
        for value in (_as_float(record.get("final_residual")),)
        if value is not None and math.isfinite(value)
    ]
    recent_capped_high_initial = [
        record
        for record in capped_records
        if (_as_float(record.get("initial_residual")) or 0.0) >= SOLVER_RESIDUAL_STRESS_THRESHOLD
    ]
    latest_continuity = continuity[-1] if continuity else None
    latest_continuity_values = [
        abs(value)
        for value in (
            _as_float(latest_continuity.get("local")) if latest_continuity else None,
            _as_float(latest_continuity.get("global")) if latest_continuity else None,
        )
        if value is not None and math.isfinite(value)
    ]
    max_latest_continuity = max(latest_continuity_values, default=None)
    reasons: list[str] = []
    if len(recent_capped_high_initial) >= 2:
        reasons.append("iteration_cap_with_high_initial_residual")
    if max_latest_continuity is not None and max_latest_continuity >= POSTPROCESS_CONTINUITY_NUMERICAL_STRESS_THRESHOLD:
        reasons.append("latest_continuity_error_high")
    if not reasons:
        return {}
    return {
        "present": True,
        "reasons": reasons,
        "recent_iteration_cap_count": len(capped_records),
        "recent_high_initial_iteration_cap_count": len(recent_capped_high_initial),
        "max_recent_initial_residual": max(recent_initials, default=None),
        "max_recent_final_residual": max(recent_finals, default=None),
        "max_latest_continuity_error": max_latest_continuity,
    }


def _solver_residual_records_with_time(log_text: str) -> list[dict[str, float | int | str | None]]:
    records: list[dict[str, float | int | str | None]] = []
    current_time: float | None = None
    residual_pattern = re.compile(
        r"Solving for\s+([A-Za-z_][A-Za-z0-9_]*)\s*,\s*Initial residual\s*=\s*([^,]+),\s*"
        r"Final residual\s*=\s*([^,]+),\s*No Iterations\s+(\d+)",
        flags=re.IGNORECASE,
    )
    for line in log_text.splitlines():
        time_match = re.match(r"\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$", line)
        if time_match:
            current_time = _as_float(time_match.group(1))
            continue
        residual_match = residual_pattern.search(line)
        if not residual_match:
            continue
        initial = _as_float(residual_match.group(2))
        final = _as_float(residual_match.group(3))
        iterations = int(residual_match.group(4))
        if initial is None or final is None:
            continue
        records.append(
            {
                "field": residual_match.group(1),
                "initial_residual": initial,
                "final_residual": final,
                "iterations": iterations,
                "time": current_time,
            }
        )
    return records


def _trailing_transition_decision_count(transitions: list[dict[str, Any]], decision: str) -> int:
    count = 0
    for transition in reversed(transitions):
        if transition.get("decision") != decision:
            break
        count += 1
    return count


def _repair_memory_hard_stop_reason(memory: _RepairMemory) -> str | None:
    if memory.rollback_count >= 3:
        return "repeated_regression_after_best_so_far_rollback"
    if memory.ineffective_count >= 4:
        return "repeated_same_failure_after_strategy_changes"
    return None


def _repair_memory_limited_repair_reason(memory: _RepairMemory) -> str | None:
    if memory.rollback_count >= 2:
        return "after_repeated_regression_allow_one_bounded_repair"
    if memory.ineffective_count >= 3:
        return "after_repeated_same_failure_allow_one_changed_strategy"
    return None


def _failed_workflow_status(final_execution: MCPResult | None) -> str:
    return "failed"


def _has_numerical_instability(result: MCPResult) -> bool:
    return any(item.get("type") == "solver_numerical_instability" for item in result.diagnostics)


def _repair_memory_attempt_record(
    *,
    attempt: int,
    execution: MCPResult,
    metrics: dict[str, Any],
    snapshot_path: Path,
) -> dict[str, Any]:
    return {
        "attempt": attempt,
        "status": execution.status,
        "solver": execution.artifacts.get("solver"),
        "run_metrics": _compact_run_metrics(metrics),
        "error": _compact_execution_error(execution),
        "snapshot_path": str(snapshot_path),
        "log_files": [str(item) for item in execution.artifacts.get("log_files", []) or []],
    }


def _repair_memory_repair_record(attempt: int, repair: Any) -> dict[str, Any]:
    plan = getattr(repair, "plan", None)
    modifications = getattr(plan, "modifications", []) if plan is not None else []
    touched_files = sorted(_repair_plan_touched_files(modifications))
    return {
        "repair_attempt": attempt,
        "status": getattr(repair, "status", None),
        "diagnosis": getattr(plan, "diagnosis", None) if plan is not None else None,
        "tool_names": [
            str(item.get("tool_name"))
            for item in modifications
            if isinstance(item, dict) and item.get("tool_name")
        ][:12],
        "touched_files": touched_files[:20],
    }


def _repair_memory_transition_record(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    before_metrics = before.get("run_metrics", {}) if isinstance(before.get("run_metrics"), dict) else {}
    after_metrics = after.get("run_metrics", {}) if isinstance(after.get("run_metrics"), dict) else {}
    before_steps = int(before_metrics.get("solver_step_count") or 0)
    after_steps = int(after_metrics.get("solver_step_count") or 0)
    before_status = str(before.get("status") or "")
    after_status = str(after.get("status") or "")
    before_error = before.get("error") if isinstance(before.get("error"), dict) else {}
    after_error = after.get("error") if isinstance(after.get("error"), dict) else {}
    before_sig = str(before_error.get("signature") or "")
    after_sig = str(after_error.get("signature") or "")
    before_failure_key = str(before_error.get("failure_key") or before_sig)
    after_failure_key = str(after_error.get("failure_key") or after_sig)
    before_score = _as_float(before_metrics.get("score")) or 0.0
    after_score = _as_float(after_metrics.get("score")) or 0.0
    value, decision, reason = _repair_transition_value(
        before_status=before_status,
        after_status=after_status,
        before_steps=before_steps,
        after_steps=after_steps,
        before_score=before_score,
        after_score=after_score,
        before_signature=before_failure_key,
        after_signature=after_failure_key,
    )
    value_evidence = _repair_transition_value_evidence(
        before_status=before_status,
        after_status=after_status,
        before_steps=before_steps,
        after_steps=after_steps,
        before_score=before_score,
        after_score=after_score,
        before_signature=before_failure_key,
        after_signature=after_failure_key,
    )
    return {
        "from_attempt": before.get("attempt"),
        "to_attempt": after.get("attempt"),
        "before_status": before_status,
        "after_status": after_status,
        "before_steps": before_steps,
        "after_steps": after_steps,
        "before_signature": before_sig,
        "after_signature": after_sig,
        "before_failure_key": before_failure_key,
        "after_failure_key": after_failure_key,
        "value_evidence": value_evidence,
        "value": value,
        "decision": decision,
        "reason": reason,
    }


def _repair_memory_packet(
    memory: _RepairMemory,
    *,
    best_attempt: _BestAttempt | None,
    current_attempt: int,
) -> dict[str, Any]:
    attempts = memory.attempts[-6:]
    transitions = memory.transitions[-5:]
    best = None
    if best_attempt is not None:
        best = {
            "attempt": best_attempt.attempt,
            "run_metrics": _compact_run_metrics(best_attempt.metrics),
            "snapshot_path": str(best_attempt.snapshot_path),
        }
    current = attempts[-1] if attempts else None
    recommendation = _repair_memory_recommendation(
        transitions=transitions,
        best_attempt=best,
        current_attempt=current,
    )
    constraints = _repair_memory_constraints(memory)
    return {
        "schema": "case_repair_memory.v1",
        "current_attempt": current_attempt,
        "best_attempt": best,
        "current_attempt_summary": current,
        "attempts": attempts,
        "transitions": transitions,
        "last_repair": memory.last_repair,
        "latest_transition_summary": transitions[-1] if transitions else None,
        "rollback_count": memory.rollback_count,
        "ineffective_count": memory.ineffective_count,
        "recommendation": recommendation,
        "repair_constraints": constraints,
        "instructions": [
            "Prefer continuing from best_attempt when the latest transition is a regression.",
            "If a transition is ineffective_same_failure, change strategy instead of repeating the same edit.",
            "If steps increased or status reached success, preserve the files touched by that useful repair unless new evidence contradicts them.",
            "Do not broaden edits after a syntax/static regression; rollback or repair only the newly introduced structural error.",
            "If repair_constraints.mode is limited_after_repeated_regression, make at most a small targeted edit in allowed_files and preserve the best-so-far state.",
            "If rollback_count >= 3 or ineffective_count >= 4, stop repeating the same repair family and keep the best-so-far case state.",
        ],
    }


def _repair_memory_constraints(memory: _RepairMemory) -> dict[str, Any] | None:
    reason = _repair_memory_limited_repair_reason(memory)
    if reason is None:
        return None
    allowed_files = _repair_memory_allowed_files(memory)
    return {
        "mode": "limited_after_repeated_regression",
        "reason": reason,
        "allowed_files": allowed_files,
        "instructions": [
            "Use one bounded repair step; do not rewrite unrelated case files.",
            "Prefer repairing the current fatal/static error over changing numerical strategy broadly.",
            "If no allowed file is clearly implicated, avoid write-capable tools unless the target file is explicitly named by the current error.",
        ],
    }


def _repair_memory_allowed_files(memory: _RepairMemory) -> list[str]:
    files: set[str] = set()
    current = memory.attempts[-1] if memory.attempts else {}
    error = current.get("error") if isinstance(current.get("error"), dict) else {}
    for key in ("signature", "last_nonempty_line", "tail_excerpt"):
        files.update(_openfoam_paths_from_text(str(error.get(key) or "")))
    if memory.last_repair and isinstance(memory.last_repair.get("touched_files"), list):
        files.update(str(item).replace("\\", "/") for item in memory.last_repair.get("touched_files") or [] if item)
    return sorted(file for file in files if file)[:12]


def _openfoam_paths_from_text(text: str) -> set[str]:
    paths: set[str] = set()
    if not text:
        return paths
    patterns = (
        r"\b(?:0|constant|system)/(?:include/)?[A-Za-z0-9_.+\-]+(?:/[A-Za-z0-9_.+\-]+)*\b",
        r"\b(?:fvSchemes|fvSolution|controlDict|transportProperties|turbulenceProperties|thermophysicalProperties)\b",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            value = match.group(0).replace("\\", "/").strip(" '\".,:;()[]{}")
            if value in {"fvSchemes", "fvSolution", "controlDict"}:
                value = f"system/{value}"
            elif value in {"transportProperties", "turbulenceProperties", "thermophysicalProperties"}:
                value = f"constant/{value}"
            paths.add(value)
    return paths


def _repair_memory_recommendation(
    *,
    transitions: list[dict[str, Any]],
    best_attempt: dict[str, Any] | None,
    current_attempt: dict[str, Any] | None,
) -> dict[str, Any]:
    latest = transitions[-1] if transitions else None
    if latest and latest.get("decision") == "rollback":
        return {
            "action": "rollback_to_best",
            "reason": latest.get("reason"),
            "best_attempt": best_attempt,
        }
    if latest and latest.get("decision") == "change_strategy":
        return {
            "action": "change_strategy",
            "reason": latest.get("reason"),
            "avoid_repeating_last_repair": True,
        }
    if latest and latest.get("decision") == "continue":
        return {
            "action": "continue_from_current",
            "reason": latest.get("reason"),
            "preserve_recent_useful_changes": True,
        }
    if current_attempt and best_attempt and current_attempt.get("attempt") != best_attempt.get("attempt"):
        current_metrics = current_attempt.get("run_metrics") if isinstance(current_attempt.get("run_metrics"), dict) else {}
        best_metrics = best_attempt.get("run_metrics") if isinstance(best_attempt.get("run_metrics"), dict) else {}
        if _is_regression(current_metrics, best_metrics):
            return {
                "action": "rollback_to_best",
                "reason": "current attempt is worse than best-so-far",
                "best_attempt": best_attempt,
            }
    return {"action": "repair_current_failure", "reason": "no prior transition requires rollback"}


def _repair_transition_value(
    *,
    before_status: str,
    after_status: str,
    before_steps: int,
    after_steps: int,
    before_score: float,
    after_score: float,
    before_signature: str,
    after_signature: str,
) -> tuple[str, str, str]:
    if after_status == "success":
        return ("valuable_solved", "accept", "repair led to a successful solver run")
    if before_status == "success" and after_status != "success":
        return ("harmful_regression", "rollback", "repair lost a previously successful run")
    if before_steps > 0 and after_steps == 0:
        return ("harmful_regression", "rollback", "repair lost all solver progress")
    if after_steps >= max(before_steps + 3, int(before_steps * 1.25)) and after_steps > before_steps:
        return ("valuable_numerical_progress", "continue", "solver progressed substantially farther")
    if before_steps == 0 and after_steps > 0:
        return ("valuable_unblocked_solver", "continue", "repair unblocked solver startup")
    if after_score < before_score - 100.0:
        return ("harmful_regression", "rollback", "attempt score dropped substantially")
    if before_signature and after_signature and before_signature == after_signature and after_steps <= before_steps:
        return ("ineffective_same_failure", "change_strategy", "same failure signature with no run progress")
    if before_signature and after_signature and before_signature != after_signature:
        return ("uncertain_changed_failure", "branch_or_limit_scope", "failure changed but evidence is insufficient")
    return ("uncertain_needs_evidence", "branch_or_limit_scope", "insufficient evidence to classify repair value")


def _repair_transition_value_evidence(
    *,
    before_status: str,
    after_status: str,
    before_steps: int,
    after_steps: int,
    before_score: float,
    after_score: float,
    before_signature: str,
    after_signature: str,
) -> dict[str, Any]:
    return {
        "before_status": before_status,
        "after_status": after_status,
        "step_delta": after_steps - before_steps,
        "score_delta": round(after_score - before_score, 6),
        "reached_success": after_status == "success" and before_status != "success",
        "lost_success": before_status == "success" and after_status != "success",
        "lost_all_solver_progress": before_steps > 0 and after_steps == 0,
        "substantial_progress": after_steps >= max(before_steps + 3, int(before_steps * 1.25)) and after_steps > before_steps,
        "unblocked_solver": before_steps == 0 and after_steps > 0,
        "same_failure_no_progress": bool(before_signature and after_signature and before_signature == after_signature and after_steps <= before_steps),
        "changed_failure_signature": bool(before_signature and after_signature and before_signature != after_signature),
    }


def _compact_run_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "status",
        "score",
        "solver_step_count",
        "last_time",
        "max_continuity_error",
        "pressure_max_iterations",
        "pressure_stress_count",
        "max_linear_solver_iterations",
        "diagnostic_types",
        "returncode",
    )
    return {key: metrics.get(key) for key in keys if key in metrics}


def _compact_execution_error(result: MCPResult) -> dict[str, Any]:
    diagnostic_types = [str(item.get("type")) for item in result.diagnostics if isinstance(item, dict)]
    tail = str(result.artifacts.get("tail") or "")
    signature = _compact_log_signature(tail)
    if not signature and diagnostic_types:
        signature = diagnostic_types[0]
    failure_key = _compact_failure_key(tail, signature=signature, diagnostic_types=diagnostic_types)
    return {
        "diagnostic_types": diagnostic_types[:8],
        "signature": signature,
        "failure_key": failure_key,
        "last_nonempty_line": result.artifacts.get("last_nonempty_line"),
        "tail_excerpt": tail[-800:] if tail else None,
    }


def _compact_log_signature(text: str) -> str | None:
    if not text:
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    generic = {
        "foam exiting",
        "end",
        "--> foam fatal error:",
        "--> foam fatal io error:",
    }
    for line in lines:
        low = line.lower()
        if low in generic:
            continue
        if any(
            token in low
            for token in (
                "entry ",
                "cannot find",
                "cannot open",
                "wrong token",
                "expected",
                "floating point",
                "bounding ",
                "sigfpe",
                "nan",
                "ill defined",
                "patch",
            )
        ):
            return line[:220]
    return lines[-1][:220] if lines else None


def _compact_failure_key(
    text: str,
    *,
    signature: str | None,
    diagnostic_types: list[str],
) -> str | None:
    """Return a stable, specific key for comparing repair attempts.

    Generic diagnostics such as solver_failed are too broad for startup repair:
    fixing one missing field often exposes the next one before any time step is
    reached. Distinguishing the implicated file prevents repair memory from
    rolling back useful sequential unblocking.
    """
    haystack = "\n".join(item for item in (text, signature or "") if item)
    if haystack:
        missing = re.search(r"cannot find file\s+\"?([^\"\n]+)\"?", haystack, flags=re.IGNORECASE)
        if missing:
            rel = _openfoam_case_relative_path(missing.group(1))
            return f"missing_file:{rel or missing.group(1).strip()}"[:260]
        cannot_open = re.search(
            r"(?:cannot open|Cannot open include file)\s+\"?([^\"\n]+)\"?",
            haystack,
            flags=re.IGNORECASE,
        )
        if cannot_open:
            rel = _openfoam_case_relative_path(cannot_open.group(1))
            return f"cannot_open:{rel or cannot_open.group(1).strip()}"[:260]
        internal_field = re.search(
            r"Expected keyword 'uniform' or 'nonuniform'.*?\bfile:\s*([^\s]+)",
            haystack,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if internal_field:
            rel = _openfoam_case_relative_path(internal_field.group(1))
            return f"invalid_internal_field_syntax:{rel or internal_field.group(1).strip()}"[:260]
        dim = re.search(
            r"(Different dimensions for '[^']+'|provided do not match expected dimensions)",
            haystack,
            flags=re.IGNORECASE,
        )
        if dim:
            rels = sorted(_openfoam_paths_from_text(haystack))
            suffix = f":{rels[0]}" if rels else ""
            return f"field_dimension_mismatch{suffix}"[:260]
    if diagnostic_types:
        return diagnostic_types[0]
    return signature


def _openfoam_case_relative_path(raw_path: str) -> str | None:
    value = raw_path.replace("\\", "/").strip(" '\".,:;()[]{}")
    for marker in ("/0/", "/constant/", "/system/"):
        index = value.find(marker)
        if index >= 0:
            return value[index + 1 :]
    if value.startswith(("0/", "constant/", "system/")):
        return value
    parts = [part for part in value.split("/") if part]
    for index, part in enumerate(parts):
        if part in {"0", "constant", "system"}:
            return "/".join(parts[index:])
    return None


def _repair_plan_touched_files(modifications: list[dict[str, Any]]) -> set[str]:
    touched: set[str] = set()
    for modification in modifications:
        if not isinstance(modification, dict):
            continue
        arguments = modification.get("arguments") if isinstance(modification.get("arguments"), dict) else {}
        for key in ("relative_path", "field_relative_path", "target_relative_path"):
            value = str(arguments.get(key) or "").replace("\\", "/").strip()
            if value:
                touched.add(value)
        field_name = str(arguments.get("field_name") or "").strip()
        if field_name:
            location = str(arguments.get("location") or "0").strip("/") or "0"
            touched.add(f"{location}/{field_name}")
    return touched


def _execution_run_metrics(result: MCPResult) -> dict[str, Any]:
    log_text = ""
    log_path = result.artifacts.get("log_path")
    if not log_path:
        log_files = result.artifacts.get("log_files") or []
        if log_files:
            log_path = log_files[-1]
    if log_path:
        path = Path(str(log_path))
        if path.is_file():
            try:
                log_text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                log_text = ""
    if not log_text:
        log_text = str(result.artifacts.get("tail") or "")

    times = _solver_times(log_text)
    continuity = _continuity_records(log_text)
    pressure_records = _solver_records(log_text, "p")
    solver_records = _all_solver_records(log_text)
    high_iteration_records = [record for record in solver_records if int(record.get("iterations") or 0) >= 1000]
    high_iteration_field_counts: dict[str, int] = {}
    raw_high_iteration_field_counts: dict[str, int] = {}
    for record in high_iteration_records:
        raw_field = str(record.get("field") or "").strip()
        if not raw_field:
            continue
        canonical = _canonical_solver_field(raw_field)
        high_iteration_field_counts[canonical] = high_iteration_field_counts.get(canonical, 0) + 1
        raw_high_iteration_field_counts[raw_field] = raw_high_iteration_field_counts.get(raw_field, 0) + 1
    diagnostic_types = [str(item.get("type")) for item in result.diagnostics]
    fatal_before_time = result.status != "success" and not times
    max_continuity = max(
        (
            abs(value)
            for record in continuity
            for value in (record.get("local"), record.get("global"), record.get("cumulative"))
            if isinstance(value, (int, float)) and math.isfinite(value)
        ),
        default=None,
    )
    final_continuity = continuity[-1] if continuity else None
    pressure_max_iterations = max((item.get("iterations") or 0 for item in pressure_records), default=0)
    pressure_stress_count = sum(1 for item in pressure_records if (item.get("iterations") or 0) >= 1000)
    score = _attempt_score(
        status=result.status,
        solver_step_count=len(times),
        last_time=times[-1] if times else None,
        fatal_before_time=fatal_before_time,
        max_continuity=max_continuity,
        pressure_stress_count=pressure_stress_count,
        diagnostic_types=diagnostic_types,
    )
    return {
        "status": result.status,
        "score": score,
        "solver_step_count": len(times),
        "last_time": times[-1] if times else None,
        "max_continuity_error": max_continuity,
        "final_continuity": final_continuity,
        "pressure_max_iterations": pressure_max_iterations,
        "pressure_stress_count": pressure_stress_count,
        "max_linear_solver_iterations": max((item.get("iterations") or 0 for item in solver_records), default=0),
        "high_iteration_fields": sorted(high_iteration_field_counts),
        "raw_high_iteration_fields": sorted(raw_high_iteration_field_counts),
        "high_iteration_field_counts": high_iteration_field_counts,
        "raw_high_iteration_field_counts": raw_high_iteration_field_counts,
        "high_iteration_latest_records": high_iteration_records[-8:],
        "diagnostic_types": diagnostic_types,
        "returncode": result.artifacts.get("returncode"),
        "log_path": log_path,
    }


def _attempt_score(
    *,
    status: str,
    solver_step_count: int,
    last_time: float | None,
    fatal_before_time: bool,
    max_continuity: float | None,
    pressure_stress_count: int,
    diagnostic_types: list[str],
) -> float:
    if status == "success":
        return 1_000_000_000.0 + solver_step_count
    score = float(solver_step_count * 1000)
    if last_time is not None:
        score += float(last_time)
    if fatal_before_time:
        score -= 100_000.0
    if max_continuity is not None and max_continuity > 0:
        score -= min(200.0, math.log10(max_continuity + 1.0) * 5.0)
    score -= float(pressure_stress_count * 10)
    if any(item in {"invalid_request", "mesh_patch_face_not_found"} for item in diagnostic_types):
        score -= 50_000.0
    return score


def _is_better_attempt(
    current: dict[str, Any],
    best: dict[str, Any],
    *,
    prefer_stabilized_numerical: bool = False,
) -> bool:
    postprocess_order = _compare_postprocess_attempt_quality(current, best)
    if postprocess_order is not None:
        return postprocess_order < 0
    if current.get("status") == "success" and best.get("status") != "success":
        return True
    if current.get("status") != "success" and best.get("status") == "success":
        return False
    current_steps = int(current.get("solver_step_count") or 0)
    best_steps = int(best.get("solver_step_count") or 0)
    if current_steps > best_steps:
        return True
    if current_steps < best_steps:
        return False
    if prefer_stabilized_numerical and _both_numerical_instability_attempts(current, best):
        current_continuity = _as_float(current.get("max_continuity_error"))
        best_continuity = _as_float(best.get("max_continuity_error"))
        current_pressure_stress = int(current.get("pressure_stress_count") or 0)
        best_pressure_stress = int(best.get("pressure_stress_count") or 0)
        if (
            current_continuity is not None
            and best_continuity is not None
            and current_continuity < best_continuity * 0.9
        ):
            return True
        if current_pressure_stress < best_pressure_stress:
            return True
    return float(current.get("score") or 0.0) > float(best.get("score") or 0.0) + 1.0


def _is_regression(
    current: dict[str, Any],
    best: dict[str, Any],
    *,
    tolerate_near_numerical_progress: bool = False,
) -> bool:
    postprocess_order = _compare_postprocess_attempt_quality(current, best)
    if postprocess_order is not None and postprocess_order > 0:
        return True
    if best.get("status") == "success":
        return current.get("status") != "success"
    current_steps = int(current.get("solver_step_count") or 0)
    best_steps = int(best.get("solver_step_count") or 0)
    if best_steps >= 5 and current_steps <= max(0, int(best_steps * 0.75)):
        return True
    if best_steps > 0 and current_steps == 0:
        return True
    current_time = _as_float(current.get("last_time"))
    best_time = _as_float(best.get("last_time"))
    if best_time is not None and current_time is not None and best_time >= 5 and current_time <= best_time * 0.75:
        return True
    if (
        tolerate_near_numerical_progress
        and _both_numerical_instability_attempts(current, best)
        and current_steps > 0
        and best_steps > 0
        and current_steps >= max(1, best_steps - 2)
    ):
        return False
    return float(current.get("score") or 0.0) < float(best.get("score") or 0.0) - 100.0


def _compare_postprocess_attempt_quality(current: dict[str, Any], best: dict[str, Any]) -> int | None:
    current_quality = current.get("postprocess_quality")
    best_quality = best.get("postprocess_quality")
    if not isinstance(current_quality, dict) and not isinstance(best_quality, dict):
        return None
    if isinstance(current_quality, dict) and not isinstance(best_quality, dict):
        return -1
    if not isinstance(current_quality, dict) and isinstance(best_quality, dict):
        return 1
    current_passed = bool(current_quality.get("passed"))
    best_passed = bool(best_quality.get("passed"))
    if current_passed != best_passed:
        return -1 if current_passed else 1
    current_primary = _as_float(current_quality.get("best_primary_metric"))
    best_primary = _as_float(best_quality.get("best_primary_metric"))
    if current_primary is not None and best_primary is not None:
        if current_primary < best_primary * 0.99:
            return -1
        if current_primary > best_primary * 1.01:
            return 1
    current_mare = _as_float(current_quality.get("best_mean_abs_relative_error"))
    best_mare = _as_float(best_quality.get("best_mean_abs_relative_error"))
    if current_mare is not None and best_mare is not None:
        if current_mare < best_mare * 0.99:
            return -1
        if current_mare > best_mare * 1.01:
            return 1
        current_rmse = _as_float(current_quality.get("best_rmse"))
        best_rmse = _as_float(best_quality.get("best_rmse"))
        if current_rmse is not None and best_rmse is not None:
            if current_rmse < best_rmse * 0.99:
                return -1
            if current_rmse > best_rmse * 1.01:
                return 1
        return 0
    if current_mare is not None:
        return -1
    if best_mare is not None:
        return 1
    current_rmse = _as_float(current_quality.get("best_rmse"))
    best_rmse = _as_float(best_quality.get("best_rmse"))
    if current_rmse is not None and best_rmse is not None:
        if current_rmse < best_rmse * 0.99:
            return -1
        if current_rmse > best_rmse * 1.01:
            return 1
        return 0
    if current_rmse is not None:
        return -1
    if best_rmse is not None:
        return 1
    return 0


def _both_numerical_instability_attempts(current: dict[str, Any], best: dict[str, Any]) -> bool:
    current_types = {str(item) for item in current.get("diagnostic_types") or []}
    best_types = {str(item) for item in best.get("diagnostic_types") or []}
    return "solver_numerical_instability" in current_types and "solver_numerical_instability" in best_types


def _solver_times(log_text: str) -> list[float]:
    values: list[float] = []
    for match in re.finditer(r"(?m)^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$", log_text):
        try:
            values.append(float(match.group(1)))
        except ValueError:
            continue
    return values


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    return int(numeric)


def _uses_smoke_controls(budget: WorkflowBudget) -> bool:
    if budget.run_to_convergence:
        return False
    return (
        budget.smoke_end_time is not None
        or budget.smoke_write_interval is not None
        or budget.smoke_max_steps is not None
    )


def _default_solver_continuation_additional_time(root: Path) -> float:
    latest_time = _latest_numeric_time_directory(root)
    end_time = _control_dict_numeric_entry(root / "system" / "controlDict", "endTime")
    start_time = _control_dict_numeric_entry(root / "system" / "controlDict", "startTime") or 0.0
    if end_time is not None and latest_time is not None:
        elapsed = max(end_time - start_time, end_time, latest_time)
        if elapsed > 0:
            return elapsed
    if end_time is not None and end_time > 0:
        return end_time
    if latest_time is not None and latest_time > 0:
        return latest_time
    return 100.0


def _solver_continuation_additional_time(root: Path, budget: WorkflowBudget) -> float:
    if budget.solver_continuation_additional_time is not None:
        return budget.solver_continuation_additional_time
    fraction_time = _fractional_solver_continuation_additional_time(root, budget)
    if fraction_time is not None:
        return fraction_time
    return _default_solver_continuation_additional_time(root)


def _remaining_control_dict_end_time(root: Path) -> float | None:
    latest_time = _latest_numeric_time_directory(root)
    if latest_time is None:
        return None
    end_time = _control_dict_numeric_entry(root / "system" / "controlDict", "endTime")
    if end_time is None:
        return None
    tolerance = max(1e-9, abs(end_time) * 1e-12)
    if end_time > latest_time + tolerance:
        return end_time
    return None


def _fractional_solver_continuation_additional_time(root: Path, budget: WorkflowBudget) -> float | None:
    fraction = _as_float(budget.solver_continuation_fraction_of_latest_time)
    if fraction is None or fraction <= 0:
        return None
    latest_time = _latest_numeric_time_directory(root)
    if latest_time is None or latest_time <= 0:
        return None
    return max(1.0, latest_time * fraction)


def _apply_solver_continuation_fraction_policy(
    root: Path,
    arguments: dict[str, Any],
    budget: WorkflowBudget,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    minimum_additional_time = _fractional_solver_continuation_additional_time(root, budget)
    if minimum_additional_time is None:
        return arguments, None
    latest_time = _latest_numeric_time_directory(root)
    if latest_time is None:
        return arguments, None
    adjusted = dict(arguments)
    requested = {
        "end_time": adjusted.get("end_time"),
        "additional_time": adjusted.get("additional_time"),
    }
    requested_additional_time = _as_float(requested["additional_time"])
    requested_end_time = _as_float(requested["end_time"])
    if requested_end_time is not None:
        requested_additional_time = max(0.0, requested_end_time - latest_time)
    selected_additional_time = max(
        minimum_additional_time,
        requested_additional_time if requested_additional_time is not None else 0.0,
    )
    adjusted.pop("end_time", None)
    adjusted["additional_time"] = selected_additional_time
    if (
        requested["end_time"] is None
        and requested_additional_time == selected_additional_time
    ):
        return arguments, None
    return adjusted, {
        "basis": "minimum_latest_time_fraction",
        "fraction": budget.solver_continuation_fraction_of_latest_time,
        "latest_time": latest_time,
        "requested": requested,
        "minimum_additional_time": minimum_additional_time,
        "selected_additional_time": selected_additional_time,
        "selected_end_time": latest_time + selected_additional_time,
    }


def _latest_numeric_time_directory(root: Path) -> float | None:
    latest = _latest_numeric_time_directory_path(root)
    return latest[0] if latest is not None else None


def _latest_numeric_time_directory_path(root: Path) -> tuple[float, Path] | None:
    required_fields = _initial_solver_field_names(root)
    candidates: list[tuple[float, Path]] = []
    if not root.is_dir():
        return None
    for item in root.iterdir():
        if not item.is_dir():
            continue
        if not _is_numeric_time_name(item.name):
            continue
        try:
            candidates.append((float(item.name), item))
        except ValueError:
            continue
    candidates.sort(key=lambda value: value[0], reverse=True)
    if required_fields:
        for value, path in candidates:
            if all((path / field).is_file() for field in required_fields):
                return value, path
        return None
    return candidates[0] if candidates else None


def _is_numeric_time_name(name: str) -> bool:
    return bool(re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", name))


def _initial_solver_field_names(root: Path) -> list[str]:
    fields_dir = root / "0"
    if not fields_dir.is_dir():
        return []
    fields: list[str] = []
    for item in fields_dir.iterdir():
        if not item.is_file():
            continue
        name = item.name
        if name.startswith(".") or name.endswith((".bak", ".orig", ".tmp")):
            continue
        fields.append(name)
    return sorted(fields)


def _control_dict_numeric_entry(path: Path, key: str) -> float | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = path.read_text(errors="replace")
    matches = re.findall(rf"(?m)^\s*{re.escape(key)}\s+([^;]+);", text)
    if not matches:
        return None
    try:
        return float(matches[-1].strip())
    except ValueError:
        return None


def _disable_function_objects_for_solver(budget: WorkflowBudget) -> bool:
    if not _uses_smoke_controls(budget):
        return False
    if not budget.enable_postprocess_feedback:
        return True
    return not bool(_workflow_postprocess_reference_spec(budget))


def _direct_numerical_failure_signature(report: dict[str, Any], *, solver: str) -> FailureSignature | None:
    raw_actions = report.get("recommended_mcp_actions")
    if not isinstance(raw_actions, list) or not raw_actions:
        return None
    tool_names = {
        str(action.get("tool_name") or "")
        for action in raw_actions
        if isinstance(action, dict)
    }
    mentioned_files: set[str] = set()
    log_patterns: set[str] = {"Foam::sigFpe::sigHandler"}
    fields: set[str] = set()
    for action in raw_actions:
        if not isinstance(action, dict):
            continue
        evidence = action.get("evidence") if isinstance(action.get("evidence"), dict) else {}
        tool_name = str(action.get("tool_name") or "")
        if tool_name in {
            "set_pressure_solver_fallback",
            "set_field_relaxation_factors",
            "set_transport_solver_fallback",
            "stabilize_spalart_allmaras_nutilda_transport",
        }:
            mentioned_files.add("system/fvSolution")
        if tool_name == "stabilize_spalart_allmaras_nutilda_transport":
            mentioned_files.update({"system/fvSchemes", "0/nuTilda"})
        if tool_name == "set_limited_nonorthogonal_schemes":
            mentioned_files.add("system/fvSchemes")
        if tool_name == "set_limit_velocity_startup_guard":
            mentioned_files.add("constant/fvOptions")
            log_patterns.add("limitVelocity")
        if tool_name == "initialize_positive_thermo_internal_energy":
            mentioned_files.update({"0/e", "0/T", "constant/thermophysicalProperties"})
            log_patterns.add("libfluidThermophysicalModels")
        for key in ("pressure_gamg_blocks", "transport_smooth_solver_blocks", "high_iteration_transport_fields"):
            value = evidence.get(key)
            if isinstance(value, list):
                fields.update(str(item).strip().strip('"') for item in value if str(item).strip())
        for key in ("high_iteration_fields", "turbulence_bounding_fields", "nuTilda_solver_blocks"):
            value = evidence.get(key)
            if isinstance(value, list):
                fields.update(str(item).strip().strip('"') for item in value if str(item).strip())
        if evidence.get("max_pressure_control_pmax") is not None:
            log_patterns.add("pressureControl: p max")
        if evidence.get("max_continuity_error") is not None:
            log_patterns.add("time step continuity errors")
        if str(evidence.get("matrix_type") or "").lower() == "asymmetric":
            log_patterns.add("Unknown asymmetric matrix solver type PCG")
    if solver == "rhoSimpleFoam" and (
        "set_pressure_solver_fallback" in tool_names
        or "set_field_relaxation_factors" in tool_names
        or "set_limit_velocity_startup_guard" in tool_names
        or "set_limited_nonorthogonal_schemes" in tool_names
    ):
        log_patterns.update({"transonic true", "GAMG:  Solving for p", "pressureControl: p max"})
        mentioned_files.update({"system/fvSolution", "system/fvSchemes", "0/U", "0/p", "0/e"})
        fields.update({"p", "rho", "U", "e"})
    if solver == "simpleFoam" and "set_transport_solver_fallback" in tool_names:
        log_patterns.update({"smoothSolver:  Solving for Ux", "No Iterations 1000"})
        mentioned_files.update({"system/fvSolution", "0/U"})
        fields.add("U")
    evidence = {
        "summary": report.get("summary"),
        "recommended_tool_names": sorted(tool_names),
        "hypotheses": report.get("hypotheses", []),
        "fields": sorted(fields),
    }
    return FailureSignature(
        error_type="floating_point_exception",
        solver=solver or None,
        mentioned_files=sorted(mentioned_files),
        log_patterns=sorted(log_patterns),
        evidence=evidence,
    )


def _continuity_records(log_text: str) -> list[dict[str, float]]:
    records: list[dict[str, float]] = []
    pattern = re.compile(
        r"time step continuity errors\s*:\s*sum local\s*=\s*([^,]+),\s*global\s*=\s*([^,]+),\s*cumulative\s*=\s*([^\s]+)",
        flags=re.IGNORECASE,
    )
    for match in pattern.finditer(log_text):
        try:
            records.append(
                {
                    "local": float(match.group(1)),
                    "global": float(match.group(2)),
                    "cumulative": float(match.group(3)),
                }
            )
        except ValueError:
            continue
    return records


def _solver_records(log_text: str, field: str) -> list[dict[str, float | int | str]]:
    return [record for record in _all_solver_records(log_text) if record.get("field") == field]


def _all_solver_records(log_text: str) -> list[dict[str, float | int | str]]:
    records: list[dict[str, float | int | str]] = []
    pattern = re.compile(
        r"Solving for\s+([A-Za-z_][A-Za-z0-9_]*)\s*,\s*Initial residual\s*=\s*([^,]+),\s*"
        r"Final residual\s*=\s*([^,]+),\s*No Iterations\s+(\d+)",
        flags=re.IGNORECASE,
    )
    for match in pattern.finditer(log_text):
        try:
            records.append(
                {
                    "field": match.group(1),
                    "initial_residual": float(match.group(2)),
                    "final_residual": float(match.group(3)),
                    "iterations": int(match.group(4)),
                }
            )
        except ValueError:
            continue
    return records


def _canonical_solver_field(field: str) -> str:
    if re.fullmatch(r"U[xyz]", str(field)):
        return "U"
    return str(field)
