from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from evocfd.skills import SkillRegistry, run_skill_evolution_from_trace
from evocfd.skills.evolution import CandidateEvolutionRecord, SkillEvolutionResult
from evocfd.traces import TraceStore

from .setup_controller import SetupController, SetupRunResult
from .workflow_controller import WorkflowController, WorkflowRunResult


@dataclass(frozen=True)
class EndToEndWorkflowRunResult:
    trace_id: str
    setup: SetupRunResult
    workflow: WorkflowRunResult
    skill_evolution: Any | None = None

    @property
    def case_path(self) -> Path:
        return self.setup.construction.artifact.case_path

    @property
    def status(self) -> str:
        return self.workflow.status


class EndToEndWorkflowController:
    """Requirement-to-execution controller for the main EvoCFD workflow."""

    def __init__(
        self,
        *,
        setup_controller: SetupController,
        workflow_controller: WorkflowController,
        trace_store: TraceStore,
        skill_registry: SkillRegistry | None = None,
        skill_registry_version: str = "baseline",
        skill_evolution_client: object | None = None,
        allow_rule_fallback: bool = False,
        evolution_auto_promote: bool = True,
        skill_evolution_timeout_seconds: float | None = None,
        max_quality_feedback_revisions: int = 2,
    ) -> None:
        self.setup_controller = setup_controller
        self.workflow_controller = workflow_controller
        self.trace_store = trace_store
        self.skill_registry = skill_registry
        self.skill_registry_version = skill_registry_version
        self.skill_evolution_client = skill_evolution_client
        self.allow_rule_fallback = allow_rule_fallback
        self.evolution_auto_promote = evolution_auto_promote
        self.skill_evolution_timeout_seconds = skill_evolution_timeout_seconds
        self.max_quality_feedback_revisions = max_quality_feedback_revisions

    def run(
        self,
        user_requirement: str,
        output_root: str | Path,
        *,
        mesh_path: str | Path | None = None,
        trace_id: str | None = None,
        case_name: str | None = None,
        solver: str | None = None,
        evolve_successful_skills: bool = False,
    ) -> EndToEndWorkflowRunResult:
        setup_repair_evidence = _setup_stage_external_repair_evidence(self.workflow_controller)
        setup = self.setup_controller.prepare_case(
            user_requirement,
            output_root,
            mesh_path=mesh_path,
            solver=solver,
            trace_id=trace_id,
            case_name=case_name,
            external_repair_evidence=setup_repair_evidence,
        )
        self.trace_store.append_workflow_event(
            setup.trace_id,
            {
                "type": "end_to_end_setup_finished",
                "case_path": str(setup.construction.artifact.case_path),
                "static_validation_status": setup.static_validation.status,
            },
        )
        effective_solver = solver or setup.intent.solver_hint
        if solver is None and effective_solver:
            self.trace_store.append_workflow_event(
                setup.trace_id,
                {
                    "type": "workflow_solver_from_intent",
                    "solver": effective_solver,
                    "source": "case_intent.solver_hint",
                },
            )
        previous_budget = self.workflow_controller.budget
        self.workflow_controller.budget = replace(
            previous_budget,
            external_repair_evidence={
                **previous_budget.external_repair_evidence,
                **_reference_repair_evidence(setup),
            },
        )
        try:
            workflow = self.workflow_controller.run_existing_case(
                setup.construction.artifact.case_path,
                trace_id=setup.trace_id,
                solver=effective_solver,
                log_suffix_prefix="workflow",
            )
        finally:
            self.workflow_controller.budget = previous_budget
        evolution = None
        if evolve_successful_skills and self.skill_registry is not None and workflow.status == "success":
            trace = self.trace_store.load(setup.trace_id)
            evolution = self._run_skill_evolution_with_timeout(
                trace,
                registry=self.skill_registry,
                dispatcher=self.workflow_controller.dispatcher,
                trace_store=self.trace_store,
                case_path=setup.construction.artifact.case_path,
                version=self.skill_registry_version,
                skill_types=["setup", "repair"],
                skill_evolution_client=self.skill_evolution_client,
                allow_rule_fallback=self.allow_rule_fallback,
                auto_promote=self.evolution_auto_promote,
                max_quality_feedback_revisions=self.max_quality_feedback_revisions,
            )
        return EndToEndWorkflowRunResult(
            trace_id=setup.trace_id,
            setup=setup,
            workflow=workflow,
            skill_evolution=evolution,
        )

    def _run_skill_evolution_with_timeout(self, trace: Any, *args: Any, **kwargs: Any) -> SkillEvolutionResult:
        timeout = self.skill_evolution_timeout_seconds
        if timeout is None or timeout <= 0:
            return run_skill_evolution_from_trace(trace, *args, **kwargs)

        result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

        def worker() -> None:
            try:
                result_queue.put(("result", run_skill_evolution_from_trace(trace, *args, **kwargs)))
            except Exception as exc:
                result_queue.put(("error", exc))

        thread = threading.Thread(
            target=worker,
            name=f"skill-evolution-{trace.trace_id}",
            daemon=True,
        )
        thread.start()
        try:
            kind, payload = result_queue.get(timeout=timeout)
        except queue.Empty:
            diagnostic = {
                "type": "skill_evolution_timeout",
                "timeout_seconds": timeout,
                "message": "skill evolution exceeded the configured wall-clock timeout after workflow success",
            }
            self.trace_store.append_workflow_event(
                trace.trace_id,
                diagnostic,
            )
            return SkillEvolutionResult(
                trace_id=trace.trace_id,
                candidate_records=[
                    CandidateEvolutionRecord(
                        proposal_id=f"skill-evolution-timeout:{trace.trace_id}",
                        source_trace_id=trace.trace_id,
                        review_status="timeout",
                        diagnostics=[diagnostic],
                    )
                ],
            )

        if kind == "result":
            return payload

        diagnostic = {
            "type": "skill_evolution_failed",
            "message": str(payload),
            "exception_type": type(payload).__name__,
        }
        self.trace_store.append_workflow_event(trace.trace_id, diagnostic)
        return SkillEvolutionResult(
            trace_id=trace.trace_id,
            candidate_records=[
                CandidateEvolutionRecord(
                    proposal_id=f"skill-evolution-error:{trace.trace_id}",
                    source_trace_id=trace.trace_id,
                    review_status="error",
                    diagnostics=[diagnostic],
                )
            ],
        )


def _reference_repair_evidence(setup: SetupRunResult) -> dict[str, Any]:
    source_path = setup.construction.artifact.provenance.get("source_path")
    selected = setup.references[0] if setup.references else None
    evidence: dict[str, Any] = {
        "case_intent": setup.intent.model_dump(mode="json"),
    }
    if source_path:
        evidence["source_case_path"] = str(source_path)
    if selected is not None:
        evidence["selected_reference"] = selected.model_dump(mode="json")
    return evidence


def _setup_stage_external_repair_evidence(workflow_controller: WorkflowController) -> dict[str, Any]:
    budget = workflow_controller.budget
    evidence = dict(budget.external_repair_evidence)
    if budget.enable_postprocess_feedback and budget.postprocess_reference_spec and "postprocess_reference_spec" not in evidence:
        evidence["postprocess_reference_spec"] = dict(budget.postprocess_reference_spec)
    return evidence
