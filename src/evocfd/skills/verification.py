from __future__ import annotations

from dataclasses import dataclass, field
import shutil
from pathlib import Path
from typing import Any, Callable

from evocfd.contracts import MCPResult
from evocfd.mcp_server import MCPDispatcher
from evocfd.traces import TraceStore

from .executor import SkillPlanExecutor
from .records import read_skill_record, write_skill_record
from .registry import SkillRegistry


@dataclass(frozen=True)
class CandidateReplayResult:
    proposal_id: str
    status: str
    promoted_recommended: bool
    results: list[MCPResult] = field(default_factory=list)
    cost: dict[str, Any] = field(default_factory=dict)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class WorkflowRunSummary:
    status: str
    trace_id: str | None = None
    case_path: str | None = None
    openfoam_executions: int = 0
    static_validations: int = 0
    repair_attempts: int = 0
    mcp_actions: int = 0
    failed_mcp_actions: int = 0
    solver_step_count: int = 0
    last_time: float | None = None
    score: float | None = None


@dataclass(frozen=True)
class CandidateWorkflowDecision:
    proposal_id: str
    status: str
    promoted_recommended: bool
    improvement_type: str
    baseline: WorkflowRunSummary
    candidate: WorkflowRunSummary
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


def verify_candidate_by_replay(
    registry: SkillRegistry,
    proposal_id: str,
    *,
    case_path: str,
    dispatcher: MCPDispatcher,
    trace_store: TraceStore | None = None,
    trace_id: str | None = None,
    baseline_cost: dict[str, Any] | None = None,
    baseline_runner: Callable[[], list[MCPResult]] | None = None,
) -> CandidateReplayResult:
    proposal = registry.load_candidate(proposal_id)
    if baseline_runner and baseline_cost is None:
        baseline_cost = _cost_from_results(baseline_runner())
    executor = SkillPlanExecutor(dispatcher, trace_store=trace_store)
    try:
        execution = executor.execute(proposal.candidate_skill, {"case_path": case_path}, trace_id=trace_id)
    except Exception as exc:
        diagnostics = [{"type": "candidate_replay_exception", "message": str(exc)}]
        _write_candidate_review(
            registry,
            proposal_id,
            status="rejected",
            basis={
                "source_replay_status": "failed",
                "cost": {"mcp_action_count": 0, "failed_result_count": 1},
                "baseline_cost": baseline_cost or {},
                "trace_id": trace_id,
                "diagnostics": diagnostics,
            },
        )
        return CandidateReplayResult(
            proposal_id=proposal_id,
            status="failed",
            promoted_recommended=False,
            cost={"mcp_action_count": 0, "failed_result_count": 1},
            diagnostics=diagnostics,
        )
    existing_validation = next(
        (item for item in reversed(execution.results) if item.tool_name == "validate_case_static"),
        None,
    )
    if existing_validation is not None:
        validation = existing_validation
        results = list(execution.results)
    else:
        validation = dispatcher.dispatch("validate_case_static", {"case_path": case_path}, trace_id=trace_id)
        results = [*execution.results, validation]
    cost = _cost_from_results(results)
    promoted_recommended = execution.status == "success" and validation.status == "success" and _cost_not_worse(cost, baseline_cost)
    status = "success" if promoted_recommended else "failed"
    diagnostics = list(execution.diagnostics)
    if validation.status != "success":
        diagnostics.extend(validation.diagnostics)
    _write_candidate_review(
        registry,
        proposal_id,
        status="approved" if promoted_recommended else "rejected",
        basis={
            "source_replay_status": status,
            "cost": cost,
            "baseline_cost": baseline_cost or {},
            "trace_id": trace_id,
        },
    )
    return CandidateReplayResult(
        proposal_id=proposal_id,
        status=status,
        promoted_recommended=promoted_recommended,
        results=results,
        cost=cost,
        diagnostics=diagnostics,
    )


def prepare_candidate_workflow_registry(
    *,
    proposal_id: str,
    candidate_registry: SkillRegistry,
    evaluation_registry_root: str | Path,
    baseline_registry_root: str | Path | None = None,
    version: str = "baseline",
) -> Path:
    """Build an isolated active registry containing baseline skills plus one candidate."""

    target_root = Path(evaluation_registry_root)
    if target_root.exists():
        shutil.rmtree(target_root)
    if baseline_registry_root:
        shutil.copytree(Path(baseline_registry_root), target_root)
    else:
        SkillRegistry(target_root)

    source_candidate = candidate_registry.root / "candidates" / proposal_id
    if not source_candidate.is_dir():
        raise FileNotFoundError(f"candidate proposal not found: {proposal_id}")
    target_candidate = target_root / "candidates" / proposal_id
    if target_candidate.exists():
        shutil.rmtree(target_candidate)
    target_candidate.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source_candidate, target_candidate)
    SkillRegistry(target_root).promote_candidate(proposal_id, version=version)
    return target_root


def decide_candidate_workflow_improvement(
    *,
    proposal_id: str,
    baseline: WorkflowRunSummary,
    candidate: WorkflowRunSummary,
) -> CandidateWorkflowDecision:
    improvement_type = _workflow_improvement_type(baseline, candidate)
    promoted_recommended = improvement_type in {
        "candidate_solved_baseline_failed",
        "candidate_success_lower_cost",
    }
    diagnostics: list[dict[str, Any]] = []
    if improvement_type == "candidate_regressed":
        diagnostics.append(
            {
                "type": "candidate_workflow_regression",
                "message": "candidate workflow result is worse than baseline on the same replay case",
            }
        )
    elif improvement_type == "failed_but_progressed":
        diagnostics.append(
            {
                "type": "candidate_workflow_weak_improvement",
                "message": "candidate made more solver progress, but did not solve the case; do not auto-promote",
            }
        )
    return CandidateWorkflowDecision(
        proposal_id=proposal_id,
        status="approved" if promoted_recommended else "rejected",
        promoted_recommended=promoted_recommended,
        improvement_type=improvement_type,
        baseline=baseline,
        candidate=candidate,
        diagnostics=diagnostics,
    )


def record_candidate_workflow_decision(
    registry: SkillRegistry,
    decision: CandidateWorkflowDecision,
    *,
    trace_id: str | None = None,
) -> None:
    _write_candidate_review(
        registry,
        decision.proposal_id,
        status="approved" if decision.promoted_recommended else "rejected",
        basis={
            "source_replay_status": decision.status,
            "verification_mode": "workflow_replay",
            "improvement_type": decision.improvement_type,
            "baseline": decision.baseline.__dict__,
            "candidate": decision.candidate.__dict__,
            "trace_id": trace_id,
            "diagnostics": decision.diagnostics,
        },
    )


def _cost_from_results(results: list[MCPResult]) -> dict[str, Any]:
    costed_results = [
        item for item in results if item.tool_name != "validate_case_modification_legality"
    ]
    return {
        "mcp_action_count": len(costed_results),
        "openfoam_execution_count": sum(1 for item in costed_results if item.tool_name == "run_openfoam_solver"),
        "static_validation_count": sum(1 for item in results if item.tool_name == "validate_case_static"),
        "legality_validation_count": sum(
            1 for item in results if item.tool_name == "validate_case_modification_legality"
        ),
        "failed_result_count": sum(1 for item in results if item.status != "success"),
    }


def _cost_not_worse(cost: dict[str, Any], baseline: dict[str, Any] | None) -> bool:
    if not baseline:
        return True
    for key in ("openfoam_execution_count", "mcp_action_count", "failed_result_count"):
        if key in baseline and cost.get(key, 0) > baseline[key]:
            return False
    return True


def _workflow_improvement_type(baseline: WorkflowRunSummary, candidate: WorkflowRunSummary) -> str:
    if baseline.status != "success" and candidate.status == "success":
        return "candidate_solved_baseline_failed"
    if baseline.status == "success" and candidate.status != "success":
        return "candidate_regressed"
    if baseline.status == "success" and candidate.status == "success":
        if _workflow_cost_tuple(candidate) < _workflow_cost_tuple(baseline):
            return "candidate_success_lower_cost"
        if _workflow_cost_tuple(candidate) > _workflow_cost_tuple(baseline):
            return "candidate_success_higher_cost"
        return "equivalent_success"
    if _workflow_progress_tuple(candidate) > _workflow_progress_tuple(baseline):
        return "failed_but_progressed"
    if _workflow_progress_tuple(candidate) < _workflow_progress_tuple(baseline):
        return "candidate_regressed"
    return "no_measurable_improvement"


def _workflow_cost_tuple(summary: WorkflowRunSummary) -> tuple[int, int, int, int]:
    return (
        summary.openfoam_executions,
        summary.repair_attempts,
        summary.failed_mcp_actions,
        summary.mcp_actions,
    )


def _workflow_progress_tuple(summary: WorkflowRunSummary) -> tuple[int, float, float]:
    score = float(summary.score or 0.0)
    last_time = float(summary.last_time or 0.0)
    return (summary.solver_step_count, last_time, score)


def _write_candidate_review(
    registry: SkillRegistry,
    proposal_id: str,
    *,
    status: str,
    basis: dict[str, Any],
) -> None:
    skill_dir = registry.root / "candidates" / proposal_id / "skill"
    if not (skill_dir / "metadata.yaml").is_file():
        return
    record = read_skill_record(skill_dir)
    record.review["review_status"] = "candidate"
    record.review.setdefault("promotion_decision", {})["status"] = status
    record.review.setdefault("promotion_decision", {})["basis"] = [basis]
    if status == "approved":
        record.review.setdefault("approval", {})["approved"] = True
    write_skill_record(skill_dir, record)
