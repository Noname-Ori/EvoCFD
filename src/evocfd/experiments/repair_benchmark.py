from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from hashlib import sha1
import re
from uuid import uuid4

from evocfd.controller import WorkflowBudget, WorkflowController
from evocfd.experiments.metrics import BenchmarkCaseResult, BenchmarkSpec, result_from_trace, summarize_benchmark_results
from evocfd.experiments.repair_injection import InjectedErrorType, create_injected_repair_case
from evocfd.mcp_server import MCPDispatcher
from evocfd.mcp_server.tools.common import read_text
from evocfd.skills import SkillRegistry, run_skill_evolution_from_trace
from evocfd.traces import TraceStore


@dataclass(frozen=True)
class RepairBenchmarkItem:
    case_id: str
    source_case: Path
    error_type: InjectedErrorType
    solver: str | None = None


@dataclass(frozen=True)
class RepairBenchmarkRun:
    spec: BenchmarkSpec
    results: list[BenchmarkCaseResult] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    evolution_records: list[dict[str, Any]] = field(default_factory=list)


def run_repair_benchmark(
    items: list[RepairBenchmarkItem],
    *,
    output_root: str | Path,
    trace_root: str | Path = "artifacts/traces",
    registry_root: str | Path | None = None,
    registry_version: str = "baseline",
    system_name: str = "repair-seed-skill",
    backend: str = "auto",
    solver_timeout_seconds: int = 120,
    max_repair_attempts: int = 5,
    repair_client: object | None = None,
    skill_context_top_n: int = 3,
    evolve_successful_skills: bool = False,
    skill_evolution_client: object | None = None,
    evolution_auto_promote: bool = True,
    allow_rule_fallback: bool = False,
    max_quality_feedback_revisions: int = 2,
    smoke_end_time: float | None = None,
    summary_path: str | Path | None = None,
) -> RepairBenchmarkRun:
    output = Path(output_root)
    trace_store = TraceStore(trace_root)
    dispatcher = MCPDispatcher(trace_store=trace_store)
    registry = SkillRegistry(registry_root) if registry_root else None
    results: list[BenchmarkCaseResult] = []
    evolution_records: list[dict[str, Any]] = []
    used_case_ids: set[str] = set()
    for item in items:
        trace_id = f"repair-benchmark-{uuid4().hex[:12]}"
        injected_case_id = _unique_injected_case_id(item, used_case_ids)
        try:
            injected = create_injected_repair_case(
                item.source_case,
                output / "cases",
                case_id=injected_case_id,
                error_type=item.error_type,
            )
            smoke_control = _apply_smoke_end_time(injected.working_case, smoke_end_time)
        except Exception as exc:
            trace_store.create(trace_id, f"{item.case_id}__{item.error_type}")
            trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "repair_benchmark_injection_failed",
                    "case_id": injected_case_id,
                    "source_case": str(item.source_case),
                    "error_type": item.error_type,
                    "exception_type": type(exc).__name__,
                    "message": str(exc),
                },
            )
            results.append(
                BenchmarkCaseResult(
                    case_id=injected_case_id,
                    trace_id=trace_id,
                    system_name=system_name,
                    success=False,
                    outcome="injection_failed",
                    repair_success=False,
                    solver_success=False,
                    diagnostics=[
                        {
                            "type": "injection_failed",
                            "exception_type": type(exc).__name__,
                            "message": str(exc),
                        }
                    ],
                )
            )
            continue
        controller = WorkflowController(
            dispatcher=dispatcher,
            trace_store=trace_store,
            skill_registry=registry,
            skill_registry_version=registry_version,
            repair_client=repair_client,
            budget=WorkflowBudget(
                max_repair_attempts=max_repair_attempts,
                solver_timeout_seconds=solver_timeout_seconds,
                backend=backend,
                require_static_validation_before_solver=True,
                skill_context_top_n=skill_context_top_n,
                external_repair_evidence={
                    "injected_error_type": injected.error_type,
                    "injected_files": injected.injected_files,
                    "source_case_path": str(injected.source_case),
                    "injection": injected.metadata or {},
                    "smoke_control": smoke_control,
                },
            ),
        )
        try:
            run = controller.run_existing_case(
                injected.working_case,
                trace_id=trace_id,
                solver=item.solver,
                log_suffix_prefix=item.error_type,
            )
        except Exception as exc:
            _ensure_trace(trace_store, trace_id, injected.case_id)
            trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "repair_benchmark_workflow_exception",
                    "case_id": injected.case_id,
                    "source_case": str(injected.source_case),
                    "error_type": injected.error_type,
                    "exception_type": type(exc).__name__,
                    "message": str(exc),
                },
            )
            results.append(
                BenchmarkCaseResult(
                    case_id=injected.case_id,
                    trace_id=trace_id,
                    system_name=system_name,
                    success=False,
                    outcome="workflow_exception",
                    repair_success=False,
                    solver_success=False,
                    diagnostics=[
                        {
                            "type": "workflow_exception",
                            "exception_type": type(exc).__name__,
                            "message": str(exc),
                        }
                    ],
                )
            )
            continue
        trace_after_run = trace_store.load(trace_id)
        injection_noop = _is_injection_noop(trace_after_run, run)
        if injection_noop:
            trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "repair_benchmark_injection_noop",
                    "case_id": injected.case_id,
                    "source_case": str(injected.source_case),
                    "error_type": injected.error_type,
                    "message": "Injected repair error did not make the case fail before any repair action.",
                },
            )
        if (
            evolve_successful_skills
            and registry is not None
            and run.status == "success"
            and not injection_noop
        ):
            evolution = run_skill_evolution_from_trace(
                trace_store.load(trace_id),
                registry=registry,
                dispatcher=dispatcher,
                trace_store=trace_store,
                case_path=injected.working_case,
                version=registry_version,
                skill_types=["repair"],
                skill_evolution_client=skill_evolution_client,
                allow_rule_fallback=allow_rule_fallback,
                auto_promote=evolution_auto_promote,
                max_quality_feedback_revisions=max_quality_feedback_revisions,
            )
            evolution_records.extend(
                {
                    "trace_id": evolution.trace_id,
                    "segment_id": getattr(record, "segment_id", None),
                    "proposal_id": getattr(record, "proposal_id", None),
                    "skill_id": getattr(record, "skill_id", None),
                    "review_status": getattr(record, "review_status", None),
                    "promoted": getattr(record, "promoted", False),
                    "rejected": getattr(record, "rejected", False),
                    "diagnostics": getattr(record, "diagnostics", []),
                }
                for record in evolution.candidate_records
            )
        case_result = result_from_trace(
            trace_store,
            trace_id,
            case_id=injected.case_id,
            system_name=system_name,
            success=run.status == "success",
            repair_success=_repair_success_from_run(run),
            solver_success=run.final_execution.status == "success" if run.final_execution else False,
        )
        if injection_noop:
            case_result = replace(
                case_result,
                success=False,
                outcome="injection_noop",
                repair_success=False,
                diagnostics=[
                    *case_result.diagnostics,
                    {
                        "type": "injection_noop",
                        "message": "Injected repair error did not make the case fail before any repair action.",
                        "error_type": injected.error_type,
                        "injected_files": injected.injected_files,
                    },
                ],
            )
        results.append(case_result)
    spec = BenchmarkSpec(
        benchmark_id=f"repair-{uuid4().hex[:8]}",
        experiment_type="repair",
        dataset_name="openfoam_injected",
        case_ids=[item.case_id for item in items],
        notes=[
            "Controlled repair benchmark generated from valid OpenFOAM cases.",
            f"smoke_end_time={smoke_end_time:g}" if smoke_end_time is not None else "smoke_end_time=None",
        ],
    )
    summary = summarize_benchmark_results(spec, results, output_path=summary_path)
    summary["skill_evolution_record_count"] = len(evolution_records)
    summary["skill_evolution_candidate_count"] = sum(1 for item in evolution_records if item.get("skill_id"))
    summary["skill_evolution_no_candidate_count"] = sum(1 for item in evolution_records if item.get("review_status") == "no_candidate")
    summary["skill_evolution_no_segment_count"] = sum(1 for item in evolution_records if item.get("review_status") == "no_segment")
    summary["skill_evolution_promoted_count"] = sum(1 for item in evolution_records if item.get("promoted"))
    summary["skill_evolution_rejected_count"] = sum(1 for item in evolution_records if item.get("rejected"))
    summary["skill_evolution_records"] = evolution_records
    summary["injection_failure_count"] = sum(
        1 for item in results for diagnostic in item.diagnostics if diagnostic.get("type") == "injection_failed"
    )
    summary["injection_noop_count"] = sum(
        1 for item in results for diagnostic in item.diagnostics if diagnostic.get("type") == "injection_noop"
    )
    if summary_path:
        Path(summary_path).write_text(__import__("json").dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return RepairBenchmarkRun(spec=spec, results=results, summary=summary, evolution_records=evolution_records)


def _ensure_trace(trace_store: TraceStore, trace_id: str, case_id: str) -> None:
    try:
        trace_store.load(trace_id)
    except FileNotFoundError:
        trace_store.create(trace_id, case_id)


def _is_injection_noop(trace: Any, run: Any) -> bool:
    if getattr(run, "status", None) != "success":
        return False
    final_execution = getattr(run, "final_execution", None)
    if final_execution is None or getattr(final_execution, "status", None) != "success":
        return False
    has_repair_modification = any(getattr(plan, "modifications", None) for plan in getattr(trace, "repair_plans", []))
    if has_repair_modification:
        return False
    solver_runs = [
        action for action in getattr(trace, "actions", []) if getattr(action, "tool_name", None) == "run_openfoam_solver"
    ]
    return len(solver_runs) == 1


def _apply_smoke_end_time(case_path: Path, smoke_end_time: float | None) -> dict[str, Any]:
    if smoke_end_time is None:
        return {"applied": False, "reason": "disabled"}
    if smoke_end_time <= 0:
        raise ValueError("smoke_end_time must be positive")
    control_dict = case_path / "system" / "controlDict"
    if not control_dict.is_file():
        return {"applied": False, "reason": "missing_controlDict"}
    text = read_text(control_dict)
    original = _control_dict_float(text, "endTime")
    start_time = _control_dict_float(text, "startTime") or 0.0
    if original is None:
        return {"applied": False, "reason": "missing_endTime"}
    if original <= smoke_end_time or start_time >= smoke_end_time:
        return {
            "applied": False,
            "reason": "not_reduced",
            "startTime": start_time,
            "original_endTime": original,
            "smoke_endTime": smoke_end_time,
        }
    updated = _replace_control_dict_entry(text, "endTime", f"{smoke_end_time:g}")
    control_dict.write_text(updated, encoding="utf-8")
    return {
        "applied": True,
        "startTime": start_time,
        "original_endTime": original,
        "smoke_endTime": smoke_end_time,
    }


def _control_dict_float(text: str, key: str) -> float | None:
    match = re.search(rf"(?m)^\s*{re.escape(key)}\s+([^;]+);", text)
    if not match:
        return None
    try:
        return float(match.group(1).strip())
    except ValueError:
        return None


def _replace_control_dict_entry(text: str, key: str, value: str) -> str:
    pattern = re.compile(rf"(?m)^(\s*){re.escape(key)}\s+[^;]+;")
    if pattern.search(text):
        return pattern.sub(lambda match: f"{match.group(1)}{key} {value};", text, count=1)
    return text.rstrip() + f"\n{key} {value};\n"


def _repair_success_from_run(run: Any) -> bool | None:
    if run.status == "success":
        return True
    final_execution = getattr(run, "final_execution", None)
    diagnostics = getattr(final_execution, "diagnostics", []) if final_execution is not None else []
    if any(item.get("type") == "solver_timeout_progressing" for item in diagnostics):
        return None
    return False


def _unique_injected_case_id(item: RepairBenchmarkItem, used_case_ids: set[str]) -> str:
    base = f"{item.case_id}__{item.error_type}"
    if base not in used_case_ids:
        used_case_ids.add(base)
        return base
    digest = sha1(str(Path(item.source_case).resolve()).encode("utf-8")).hexdigest()[:8]
    candidate = f"{item.case_id}_{digest}__{item.error_type}"
    suffix = 2
    while candidate in used_case_ids:
        candidate = f"{item.case_id}_{digest}_{suffix}__{item.error_type}"
        suffix += 1
    used_case_ids.add(candidate)
    return candidate
