from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from evocfd.traces import TraceStore


ExperimentType = Literal["setup", "repair", "setup_repair"]


@dataclass(frozen=True)
class BenchmarkSpec:
    benchmark_id: str
    experiment_type: ExperimentType
    dataset_name: str
    case_ids: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class BenchmarkCaseResult:
    case_id: str
    trace_id: str
    system_name: str
    success: bool
    outcome: str = "success"
    setup_success: bool | None = None
    repair_success: bool | None = None
    solver_success: bool | None = None
    repair_attempts: int = 0
    openfoam_executions: int = 0
    static_validations: int = 0
    mcp_actions: int = 0
    skill_retrievals: int = 0
    skill_adoptions: int = 0
    skill_policy_rejections: int = 0
    skill_final_successes: int = 0
    skill_final_failures: int = 0
    skill_final_neutral: int = 0
    skill_score_delta_total: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


def result_from_trace(
    trace_store: TraceStore,
    trace_id: str,
    *,
    case_id: str,
    system_name: str,
    success: bool,
    setup_success: bool | None = None,
    repair_success: bool | None = None,
    solver_success: bool | None = None,
) -> BenchmarkCaseResult:
    trace = trace_store.load(trace_id)
    llm_events = [event for event in trace.workflow_events if event.get("type") == "llm_call"]
    skill_events = trace.skill_events
    final_feedback = [event for event in skill_events if event.get("type") == "runtime_feedback_finalized"]
    diagnostics = [item for result in trace.results for item in result.diagnostics]
    return BenchmarkCaseResult(
        case_id=case_id,
        trace_id=trace_id,
        system_name=system_name,
        success=success,
        outcome=_case_outcome(success=success, diagnostics=diagnostics),
        setup_success=setup_success,
        repair_success=repair_success,
        solver_success=solver_success,
        repair_attempts=sum(1 for plan in trace.repair_plans if plan.modifications),
        openfoam_executions=sum(1 for action in trace.actions if action.tool_name == "run_openfoam_solver"),
        static_validations=sum(1 for action in trace.actions if action.tool_name == "validate_case_static"),
        mcp_actions=len(trace.actions),
        skill_retrievals=sum(1 for event in skill_events if event.get("type") == "retrieved"),
        skill_adoptions=sum(1 for event in skill_events if event.get("type") in {"adopted", "skill_invocation_started"}),
        skill_policy_rejections=sum(1 for event in skill_events if event.get("type") == "policy_rejected"),
        skill_final_successes=sum(1 for event in final_feedback if str(event.get("event_type", "")).startswith("success")),
        skill_final_failures=sum(1 for event in final_feedback if str(event.get("event_type", "")).startswith("failure")),
        skill_final_neutral=sum(1 for event in final_feedback if event.get("event_type") == "neutral"),
        skill_score_delta_total=sum(_int(event.get("score_delta")) for event in final_feedback),
        prompt_tokens=sum(_int(event.get("prompt_tokens")) for event in llm_events),
        completion_tokens=sum(_int(event.get("completion_tokens")) for event in llm_events),
        total_tokens=sum(_int(event.get("total_tokens")) for event in llm_events),
        diagnostics=diagnostics,
    )


def summarize_benchmark_results(
    spec: BenchmarkSpec,
    results: list[BenchmarkCaseResult],
    *,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    total = len(results)
    successes = sum(1 for item in results if item.success)
    outcome_counts = _outcome_counts(results)
    injection_failures = outcome_counts.get("injection_failed", 0)
    injection_noops = outcome_counts.get("injection_noop", 0)
    workflow_exceptions = outcome_counts.get("workflow_exception", 0)
    indeterminate = outcome_counts.get("progressing_timeout", 0)
    infrastructure_failures = injection_failures + injection_noops + workflow_exceptions
    conclusive_total = max(0, total - indeterminate - infrastructure_failures)
    excluded_total = total - conclusive_total
    skill_retrieval_count = sum(item.skill_retrievals for item in results)
    skill_adoption_count = sum(item.skill_adoptions for item in results)
    skill_policy_rejection_count = sum(item.skill_policy_rejections for item in results)
    skill_final_success_count = sum(item.skill_final_successes for item in results)
    skill_final_failure_count = sum(item.skill_final_failures for item in results)
    skill_final_neutral_count = sum(item.skill_final_neutral for item in results)
    summary = {
        "benchmark_id": spec.benchmark_id,
        "experiment_type": spec.experiment_type,
        "dataset_name": spec.dataset_name,
        "case_count": total,
        "success_count": successes,
        "success_rate": successes / total if total else 0.0,
        "outcome_counts": outcome_counts,
        "outcome_rates": {key: value / total for key, value in outcome_counts.items()} if total else {},
        "progressing_timeout_count": indeterminate,
        "progressing_timeout_rate": indeterminate / total if total else 0.0,
        "infrastructure_failure_count": infrastructure_failures,
        "infrastructure_failure_rate": infrastructure_failures / total if total else 0.0,
        "injection_failure_count": injection_failures,
        "injection_failure_rate": injection_failures / total if total else 0.0,
        "injection_noop_count": injection_noops,
        "injection_noop_rate": injection_noops / total if total else 0.0,
        "workflow_exception_count": workflow_exceptions,
        "workflow_exception_rate": workflow_exceptions / total if total else 0.0,
        "conclusive_case_count": conclusive_total,
        "conclusive_case_rate": conclusive_total / total if total else 0.0,
        "excluded_case_count": excluded_total,
        "excluded_case_rate": excluded_total / total if total else 0.0,
        "conclusive_success_rate": successes / conclusive_total if conclusive_total else None,
        "avg_repair_attempts": _avg(item.repair_attempts for item in results),
        "avg_openfoam_executions": _avg(item.openfoam_executions for item in results),
        "avg_static_validations": _avg(item.static_validations for item in results),
        "avg_mcp_actions": _avg(item.mcp_actions for item in results),
        "avg_total_tokens": _avg(item.total_tokens for item in results),
        "tokens_per_success": sum(item.total_tokens for item in results) / successes if successes else None,
        "skill_retrieval_count": skill_retrieval_count,
        "skill_adoption_count": skill_adoption_count,
        "skill_policy_rejection_count": skill_policy_rejection_count,
        "skill_final_success_count": skill_final_success_count,
        "skill_final_failure_count": skill_final_failure_count,
        "skill_final_neutral_count": skill_final_neutral_count,
        "skill_adoption_rate": skill_adoption_count / skill_retrieval_count if skill_retrieval_count else None,
        "skill_policy_rejection_rate": skill_policy_rejection_count / skill_retrieval_count if skill_retrieval_count else None,
        "skill_final_success_rate": skill_final_success_count / skill_adoption_count if skill_adoption_count else None,
        "skill_effective_success_rate": skill_final_success_count / skill_retrieval_count if skill_retrieval_count else None,
        "skill_score_delta_total": sum(item.skill_score_delta_total for item in results),
        "systems": sorted({item.system_name for item in results}),
        "cases": [item.__dict__ for item in results],
    }
    if output_path:
        import json

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


def _avg(values: Any) -> float:
    items = list(values)
    return sum(items) / len(items) if items else 0.0


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _case_outcome(*, success: bool, diagnostics: list[dict[str, Any]]) -> str:
    if success:
        return "success"
    diagnostic_types = {str(item.get("type") or "") for item in diagnostics}
    if "injection_failed" in diagnostic_types:
        return "injection_failed"
    if "injection_noop" in diagnostic_types:
        return "injection_noop"
    if "workflow_exception" in diagnostic_types:
        return "workflow_exception"
    if "solver_timeout_progressing" in diagnostic_types:
        return "progressing_timeout"
    if any(item.get("severity") == "fatal" for item in diagnostics):
        return "static_validation_failed"
    if "solver_failed" in diagnostic_types or "timeout" in diagnostic_types:
        return "solver_failed"
    if "invalid_request" in diagnostic_types:
        return "repair_failed"
    return "failed"


def _outcome_counts(results: list[BenchmarkCaseResult]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in results:
        counts[item.outcome] = counts.get(item.outcome, 0) + 1
    return dict(sorted(counts.items()))
